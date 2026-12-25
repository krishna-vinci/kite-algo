"""The owner's trigger feed: every alert and scan that fired, newest first.

Read-only. One screener run is one entry however many stocks it changed.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import select

from backend.alerts.explain import explain_evidence
from backend.notifications.repository import HELD
from backend.workflows.repository import AlertSubscription, SignalEvent, Workflow

#: Stocks listed on one screener entry; ``member_count`` carries the total.
MEMBERS_SHOWN = 50
_FAILED = ("failed", "expired")


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _load_events(
    session: Any, workflow_ids: List[str], limit: int, before: Optional[datetime]
) -> tuple[List[Any], bool]:
    """One page plus every event sharing its last time, so a run never splits."""
    statement = (
        select(SignalEvent)
        .where(SignalEvent.workflow_id.in_(workflow_ids))
        # A corrected candle is an audit note on an old trigger, not a new one.
        .where(SignalEvent.occurrence_key.notlike("correction:%"))
    )
    page = statement if before is None else statement.where(SignalEvent.fired_at < before)
    rows = session.execute(
        page.order_by(SignalEvent.fired_at.desc(), SignalEvent.id).limit(limit + 1)
    ).scalars().all()
    if len(rows) <= limit:
        return list(rows), False
    last = rows[limit - 1].fired_at
    kept = [row for row in rows[:limit] if row.fired_at != last]
    kept += session.execute(
        statement.where(SignalEvent.fired_at == last).order_by(SignalEvent.id)
    ).scalars().all()
    more = session.execute(
        statement.where(SignalEvent.fired_at < last).with_only_columns(SignalEvent.id).limit(1)
    ).first()
    return kept, more is not None


def _member(evidence: dict) -> dict:
    values = evidence.get("values") or {}
    return {
        "instrument_key": evidence.get("instrument_key"),
        "action": evidence.get("action"),
        "rank": evidence.get("rank"),
        "prev_rank": evidence.get("prev_rank"),
        "close": values.get("close"),
        "change_pct": values.get("change_pct"),
    }


def _screener_entry(events: List[Any]) -> Dict[str, Any]:
    group = next((e.evidence for e in events if (e.evidence or {}).get("members")), None)
    if group is not None:
        members = [_member(m) for m in group["members"] if isinstance(m, dict)]
        total = max(int(group.get("member_count") or 0), len(members))
    else:
        members = [_member(e.evidence or {}) for e in events]
        total = len(members)
    members.sort(key=lambda m: (str(m["action"]), m["rank"] is None, m["rank"] or 0))
    return {
        "kind": "screener",
        "instrument_key": None,
        "reasons": [],
        "others": [],
        "basis": None,
        "members": members[:MEMBERS_SHOWN],
        "member_count": total,
    }


def _event_entry(event: Any, instruments: Dict[str, str]) -> Dict[str, Any]:
    evidence = event.evidence or {}
    if evidence.get("message_kind") == "breadth":
        names = [str(name) for name in evidence.get("instruments") or []]
        return {
            "kind": "breadth",
            "instrument_key": None,
            "reasons": [
                f"{evidence.get('count')} stocks met the rule; {evidence.get('threshold')} were needed"
            ],
            "others": [],
            "basis": None,
            "members": [_member({"instrument_key": name}) for name in names[:MEMBERS_SHOWN]],
            "member_count": len(names),
        }
    binding = evidence.get("instrument_binding") or {}
    return {
        "kind": "alert",
        "instrument_key": instruments.get(str(event.subscription_id)) or binding.get("public_key"),
        **explain_evidence(evidence),
        "members": [],
        "member_count": 0,
    }


def _deliveries(session: Any, event_ids: List[str]) -> Dict[str, List[Any]]:
    from backend.notifications.repository import ChannelReference, Delivery

    found: Dict[str, List[Any]] = {}
    if event_ids:
        for delivery, channel in session.execute(
            select(Delivery, ChannelReference)
            .outerjoin(ChannelReference, Delivery.channel_id == ChannelReference.id)
            .where(Delivery.event_id.in_(event_ids))
        ).all():
            found.setdefault(str(delivery.event_id), []).append((delivery, channel))
    return found


def _delivery_summary(rows: List[Any]) -> List[Dict[str, Any]]:
    """Outcome per destination. ``sent`` means the provider accepted it."""
    channels: Dict[str, Dict[str, Any]] = {}
    for delivery, channel in rows:
        # Waiting for quiet hours or the daily message, not stuck.
        held = delivery.status == "pending" and delivery.last_error == HELD and delivery.next_attempt_at is not None
        entry = channels.setdefault(
            str(delivery.channel_id),
            {
                "channel": getattr(channel, "name", None),
                "provider": getattr(channel, "provider", None),
                "total": 0, "sent": 0, "failed": 0, "pending": 0, "error": None, "held_until": None,
            },
        )
        entry["total"] += 1
        if delivery.status == "delivered":
            entry["sent"] += 1
        elif delivery.status in _FAILED:
            entry["failed"] += 1
            entry["error"] = entry["error"] or delivery.last_error
        else:
            entry["pending"] += 1
            if held:
                entry["held_until"] = _utc(delivery.next_attempt_at).isoformat()
    return list(channels.values())


def list_triggers(
    session: Any,
    owner_id: str,
    *,
    limit: int,
    before: Optional[datetime] = None,
    workflow_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Newest-first entries; ``next_before`` is the cursor for older ones."""
    owned = select(Workflow).where(Workflow.owner_id == owner_id)
    if workflow_id is not None:
        owned = owned.where(Workflow.id == workflow_id)
    workflows = {str(w.id): w for w in session.execute(owned).scalars()}
    if not workflows:
        return {"triggers": [], "next_before": None}
    events, more = _load_events(session, list(workflows), limit, before)

    groups: Dict[tuple, List[Any]] = {}
    for event in events:
        evidence = event.evidence or {}
        if evidence.get("message_kind") == "screener_attachment":
            key = (str(event.workflow_id), evidence.get("run_id"), evidence.get("attachment_id"))
        else:
            key = (str(event.id),)
        groups.setdefault(key, []).append(event)

    subscription_ids = {str(e.subscription_id) for e in events if e.subscription_id}
    instruments = {
        str(sub_id): key
        for sub_id, key in session.execute(
            select(AlertSubscription.id, AlertSubscription.instrument_key)
            .where(AlertSubscription.id.in_(subscription_ids))
        ).all()
    } if subscription_ids else {}
    deliveries = _deliveries(session, [str(e.id) for e in events])

    triggers = []
    for members in groups.values():
        first = members[0]
        screener = (first.evidence or {}).get("message_kind") == "screener_attachment"
        workflow = workflows[str(first.workflow_id)]
        triggers.append({
            "id": str(first.id),
            "workflow_id": str(workflow.id),
            "workflow_name": workflow.name,
            "fired_at": _utc(first.fired_at).isoformat(),
            **(_screener_entry(members) if screener else _event_entry(first, instruments)),
            "deliveries": _delivery_summary(
                [row for event in members for row in deliveries.get(str(event.id), [])]
            ),
        })
    return {
        "triggers": triggers,
        "next_before": _utc(events[-1].fired_at).isoformat() if more else None,
    }
