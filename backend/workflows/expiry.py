"""Ending alerts: chosen end dates, contract expiry and closed positions.

An alert on a dated contract ends when the contract expires, and an alert on a
position ends when the position is closed. Both say so once. It never moves to
another contract, unless a moving at-the-money strike was chosen. An end date
the owner chose ends the alert without a message, because they already know.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Callable, Dict, Optional, Sequence

from sqlalchemy import select, update

from backend.alerts.engine import _parse_dt
from backend.workflows.repository import (
    IN_FORCE_STATUSES,
    DomainConflict,
    TERMINAL_SUBSCRIPTION_STATES,
    AlertSubscription,
    Workflow,
    WorkflowRevision,
)
from backend.workflows.trading_time import market_hours, to_ist
from backend.workflows.watch import static_keys

__all__ = ["end_finished_alerts", "resume_snoozed_alerts"]

#: Exchanges whose contracts carry an expiry date.
DATED_EXCHANGES = ("NFO", "BFO", "MCX", "CDS", "BCD")


def _contract_over(exchange: str, expiry: Optional[date], now: datetime) -> bool:
    if expiry is None:
        return False
    local = to_ist(now)
    if expiry != local.date():
        return expiry < local.date()
    return local.time() >= market_hours(exchange, expiry)[1]


def _contracts(sub: Any, watch: Optional[dict]) -> Sequence[str]:
    """Dated contracts this alert depends on."""
    if watch is None:
        keys: Sequence[str] = [sub.instrument_key]
    else:
        keys = static_keys(watch) if watch["kind"] in ("legs", "position") else [
            watch["instrument"]] if watch.get("instrument") else []
    return [key for key in keys if key.partition(":")[0] in DATED_EXCHANGES]


def _expiry(sub: Any, watch: Optional[dict], expiries: Dict[str, date]) -> tuple:
    """``(exchange, day)`` of the first contract to end, or of the chosen expiry."""
    if watch is not None and watch["kind"] == "atm" and watch["expiry"] != "nearest":
        return "NFO", date.fromisoformat(watch["expiry"])
    known = [(expiries[key], key.partition(":")[0]) for key in _contracts(sub, watch) if key in expiries]
    if not known:
        return "", None
    day, exchange = min(known)
    return exchange, day


def _alert_spec(document: Any, alert_id: str) -> dict:
    alerts = (document or {}).get("alerts") or []
    return next((a for a in alerts if isinstance(a, dict) and a.get("id") == alert_id), {})


def resume_snoozed_alerts(repo: Any, session_factory: Callable[[], Any], *, now: datetime) -> int:
    """Switch on again every alert whose snooze is over; returns how many.

    It is an ordinary resume, so what the price did meanwhile fires nothing."""
    with session_factory() as session:
        rows = session.execute(
            select(WorkflowRevision.workflow_id, AlertSubscription.config)
            .join(WorkflowRevision, AlertSubscription.revision_id == WorkflowRevision.id)
            .join(Workflow, WorkflowRevision.workflow_id == Workflow.id)
            .where(
                AlertSubscription.state == "paused",
                WorkflowRevision.status.in_(IN_FORCE_STATUSES),
                Workflow.archived_at.is_(None),
            )
        ).all()
        due = {
            str(workflow_id) for workflow_id, config in rows
            if (until := _parse_dt((config or {}).get("snoozed_until"))) is not None and until <= now
        }
        resumed = 0
        for workflow_id in sorted(due):
            try:
                with session.begin_nested():
                    repo.set_workflow_paused(workflow_id, False, db=session)
                resumed += 1
            except DomainConflict:
                continue  # it was changed or finished in the meantime
        session.commit()
        return resumed


def end_finished_alerts(
    repo: Any,
    session_factory: Callable[[], Any],
    resolve_channels: Callable[[str, Sequence[str]], Sequence[str]],
    contract_expiries: Callable[[set], Dict[str, date]],
    *,
    now: datetime,
    position_open: Optional[Callable[[dict], Optional[bool]]] = None,
) -> int:
    """End every alert whose end date, contract or position is over; returns how many."""
    with session_factory() as session:
        rows: Sequence[Any] = session.execute(
            select(AlertSubscription, Workflow, WorkflowRevision.document)
            .join(WorkflowRevision, AlertSubscription.revision_id == WorkflowRevision.id)
            .join(Workflow, WorkflowRevision.workflow_id == Workflow.id)
            .where(
                AlertSubscription.state.notin_(TERMINAL_SUBSCRIPTION_STATES),
                WorkflowRevision.status.in_(IN_FORCE_STATUSES),
                Workflow.archived_at.is_(None),
            )
        ).all()
        dated = {
            key for sub, _workflow, document in rows
            for key in _contracts(sub, (document or {}).get("watch"))
        }
        expiries = contract_expiries(dated) if dated else {}
        ended = 0
        for sub, workflow, document in rows:
            spec = _alert_spec(document, sub.alert_id)
            watch = (document or {}).get("watch")
            exchange, expiry = _expiry(sub, watch, expiries)
            contract = _contract_over(exchange, expiry, now)
            closed = bool(
                not contract and watch is not None and position_open is not None
                and watch["kind"] in ("position", "run") and position_open(watch) is False
            )
            end_date = _parse_dt(spec.get("expires_at"))
            if not contract and not closed and (end_date is None or now < end_date):
                continue
            was_paused = sub.state == "paused"
            changed = session.execute(
                update(AlertSubscription)
                .where(
                    AlertSubscription.id == sub.id,
                    AlertSubscription.state.notin_(TERMINAL_SUBSCRIPTION_STATES),
                )
                .values(state="expired")
                .execution_options(synchronize_session=False)
            ).rowcount
            if not changed:
                continue
            kind = "contract_expired" if contract else "position_closed"
            # A position can be opened, closed and watched again.
            key = f"{kind}:{sub.id}" if contract else f"{kind}:{sub.id}:{now.isoformat()}"
            if (contract or closed) and repo.get_signal_by_occurrence(key, db=session) is None:
                names = [] if was_paused else spec.get("channels") or []
                repo.record_signal(
                    sub.id,
                    key,
                    fired_at=now,
                    evidence={
                        "message_kind": kind, **({"expiry": expiry.isoformat()} if contract else {}),
                    },
                    channel_ids=resolve_channels(workflow.owner_id, names),
                    workflow_id=str(workflow.id),
                    now=now,
                    db=session,
                )
            ended += 1
        session.commit()
        return ended
