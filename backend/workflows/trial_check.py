"""Check one finished trading day: was any alert missed, false or sent twice?

    python -m backend.workflows.trial_check [YYYY-MM-DD]

Reads only. What should have fired is worked out again from Kite's own candles,
fetched after the close, not from what the alert worker saw during the day:

- a candle alert runs again in a private in-memory database;
- a fixed-price alert is compared with each minute's high and low;
- a scan is compared with the runs its schedule asked for;
- each message is compared with the alert it belongs to.

An alert it cannot check this way is listed as not checked, never as correct.
The exit code is 1 when anything was found.
"""

from __future__ import annotations

import asyncio
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, or_, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.alerts.predicates import Observation
from backend.notifications.repository import HELD, ChannelReference, Delivery, DeliveryAttempt
from backend.workflows import registry
from backend.workflows.parser import parse_workflow_dict
from backend.workflows.repository import (
    IN_FORCE_STATUSES,
    AlertSubscription,
    Base,
    SignalEvent,
    SqlAlchemyWorkflowRepository,
    Workflow,
    WorkflowRevision,
)
from backend.workflows.screener_repository import ScreenerRun
from backend.workflows.service import EvaluationService

__all__ = ["check_day", "expected_candle_times", "price_findings"]

IST = ZoneInfo("Asia/Kolkata")
#: Earlier candles read to settle an indicator before the day begins, in days.
LOOK_BACK = {"minute": 5, "3minute": 8, "5minute": 10, "10minute": 15, "15minute": 20, "30minute": 30, "60minute": 60, "day": 500}
#: A message later than this after its alert was recorded is reported.
SLOW_MESSAGE_S = 60.0
_ABOVE, _BELOW = ("crosses_above", "gt", "gte"), ("crosses_below", "lt", "lte")

#: ``(instrument, candle size, start, end) -> [{date, open, high, low, close, volume}]``
Candles = Callable[[str, str, datetime, datetime], Sequence[Dict[str, Any]]]


def _utc(moment: Any) -> datetime:
    if isinstance(moment, str):
        moment = datetime.fromisoformat(moment.replace("Z", "+00:00"))
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _clock(moment: datetime) -> str:
    return _utc(moment).astimezone(IST).strftime("%H:%M:%S")


def expected_candle_times(
    document: dict, alert_id: str, key: str, candles: Sequence[Dict[str, Any]], since: datetime,
    size_s: int, *, session_provider: Any = None, closed_on: Any = None,
) -> Set[datetime]:
    """Start times of the candles on which this alert fires, from ``since`` on."""
    engine = create_engine(
        "sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    try:
        Base.metadata.create_all(engine)
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        repo = SqlAlchemyWorkflowRepository(factory)
        workflow, revision = repo.create_workflow("trial", "trial", document, "trial")
        options = {"closed_on": closed_on} if closed_on is not None else {}
        service = EvaluationService(repo, factory, owner_id="trial", session_provider=session_provider, **options)
        service.ensure_subscriptions(repo.activate_revision(workflow.id, revision.id))
        for candle in candles:
            sub = next(
                (item for item in repo.list_active_subscriptions()
                 if item.alert_id == alert_id and item.instrument_key == key), None)
            if sub is None:
                break  # a one-time alert has finished
            start = _utc(candle["date"])
            close = float(candle["close"])
            service.handle_observation(
                sub,
                Observation(
                    ts=start, epoch_id="candle", ltp=close, open=float(candle["open"]), high=float(candle["high"]),
                    low=float(candle["low"]), close=close, volume=float(candle.get("volume") or 0), final=True),
                allow_emit=start + timedelta(seconds=size_s) > since,
            )
        with factory() as session:
            rows = session.execute(select(SignalEvent.fired_at, SignalEvent.occurrence_key)).all()
        return {_utc(fired_at) for fired_at, key_ in rows if not key_.startswith("correction:")}
    finally:
        engine.dispose()


def price_findings(
    op: str, level: float, minutes: Sequence[Dict[str, Any]], since: datetime, opened: datetime,
    fired: Sequence[datetime], *, already: bool = False,
) -> List[str]:
    """Compare a fixed-price alert with each minute's traded range on the day from ``opened``.

    Earlier minutes only say which side the price was on. ``already``: the alert
    also fires for a price that was past the level when it was switched on.
    """
    above = op in _ABOVE
    ranges = {_utc(row["date"]): (float(row["low"]), float(row["high"])) for row in minutes}
    found = []
    for moment in fired:
        minute = _utc(moment).replace(second=0, microsecond=0)
        # The trade's own time can fall on either side of a minute's edge.
        near = [ranges[at] for at in (minute - timedelta(minutes=1), minute, minute + timedelta(minutes=1)) if at in ranges]
        if near and not any(high >= level if above else low <= level for low, high in near):
            found.append(f"fired at {_clock(moment)}, but the price did not reach {level:g} then")
    if not fired:
        inside: Optional[bool] = None
        for row in minutes:
            start = _utc(row["date"])
            if start < since:
                inside = None
                continue
            close = float(row["close"])
            beyond = float(row["high"]) > level if above else float(row["low"]) < level
            # The alert fires on the way through, so the price must be on the near side first.
            if start >= opened and beyond and (inside or already):
                found.append(f"did not fire, but the price passed {level:g} in the minute from {_clock(start)}")
                break
            inside = close < level if above else close > level
    return found


def _fixed_price(document: Any, stage: Any) -> Optional[Tuple[str, float]]:
    if stage.clock != "ltp" or len(stage.conditions) != 1 or stage.any_conditions or stage.not_conditions:
        return None
    condition = stage.conditions[0]
    if condition.left.kind != "field" or condition.left.name != "ltp" or condition.right.kind != "value":
        return None
    return (condition.op, float(condition.right.value)) if condition.op in _ABOVE + _BELOW else None


def _alert_findings(sub: Any, revision: Any, fired: List[datetime], day: date, end: datetime, candles: Candles, **options: Any) -> List[str]:
    """What is wrong with one alert; raises ``LookupError`` when it cannot be checked."""
    document = parse_workflow_dict(revision.document)
    if document.watch or document.universe is not None:
        raise LookupError("follows more than one price")
    stage = next(item for item in document.stages if item.id == sub.stage_id)
    config = sub.config or {}
    opened = datetime.combine(day, time(0), IST).astimezone(timezone.utc)
    since = max(_utc(moment) for moment in (sub.created_at, config.get("watching_since")) if moment)
    fixed = _fixed_price(document, stage)
    if fixed is not None:
        minutes = candles(sub.instrument_key, "minute", opened - timedelta(days=LOOK_BACK["minute"]), end)
        if not minutes or _utc(minutes[-1]["date"]) < opened:
            raise LookupError("Kite has no candles for the day")
        if not fired and (config.get("rearm_level") is not None or config.get("cooldown_s")):
            raise LookupError("was silent and may still have been waiting to start again")
        return price_findings(*fixed, minutes, since, opened, fired, already=bool(config.get("notify_if_already_true")))
    if stage.clock != "candle_close" or stage.timeframe not in LOOK_BACK or len(document.stages) != 1:
        raise LookupError("uses a rule this check cannot repeat")
    rows = candles(sub.instrument_key, stage.timeframe, opened - timedelta(days=LOOK_BACK[stage.timeframe]), end)
    size = registry.timeframe_seconds(stage.timeframe)
    rows = [row for row in rows if stage.timeframe == "day" or _utc(row["date"]) + timedelta(seconds=size) <= end]
    if not rows or _utc(rows[-1]["date"]) < opened:
        raise LookupError("Kite has no candles for the day")
    expected = expected_candle_times(revision.document, sub.alert_id, sub.instrument_key, rows, since, size, **options)
    expected = {moment for moment in expected if moment >= opened}
    got = {_utc(moment) for moment in fired}
    return [f"did not fire for the candle from {_clock(moment)}" for moment in sorted(expected - got)] + [
        f"fired for the candle from {_clock(moment)}, which does not meet the rule" for moment in sorted(got - expected)]


def _scan_findings(revision: Any, runs: List[Any], day: date, end: datetime, hours: Any) -> List[str]:
    from backend.screeners.runner import compute_screener_bucket
    from backend.screeners.scheduler import parse_duration_seconds

    schedule = parse_workflow_dict(revision.document).screener.schedule
    if schedule is None:
        return []
    start = datetime.combine(day, time(0), IST)
    due: Set[datetime] = set()
    active = _utc(revision.activated_at or revision.created_at)
    for minute in range(24 * 60):
        now = start + timedelta(minutes=minute)
        if now > end:
            break
        bucket = compute_screener_bucket(
            parse_duration_seconds(schedule.every), schedule.at, now, session_hours=hours, activated_at=revision.activated_at)
        if bucket is not None and _utc(bucket) >= active:
            due.add(_utc(bucket))
    by_time = {_utc(run.scheduled_for): run for run in runs if run.triggered_by == "schedule"}
    found = [f"did not run at {_clock(moment)}" for moment in sorted(due - set(by_time))]
    for moment, run in sorted(by_time.items()):
        if run.status != "complete":
            found.append(f"run at {_clock(moment)} ended as {run.status}{f': {run.failure_reason}' if run.failure_reason else ''}")
    return found


def _message_findings(session: Any, events: List[Any], now: datetime) -> Tuple[List[str], List[float]]:
    ids = [event.id for event in events]
    rows = session.execute(select(Delivery).where(Delivery.event_id.in_(ids))).scalars().all() if ids else []
    names = dict(session.execute(select(ChannelReference.id, ChannelReference.name)).all())
    by_event = {event.id: event for event in events}
    accepted = Counter(session.execute(
        select(DeliveryAttempt.delivery_id).where(
            DeliveryAttempt.delivery_id.in_([row.id for row in rows]), DeliveryAttempt.outcome == "accepted")
    ).scalars().all()) if rows else Counter()
    unsure = set(session.execute(
        select(DeliveryAttempt.delivery_id).where(
            DeliveryAttempt.delivery_id.in_([row.id for row in rows]), DeliveryAttempt.outcome == "unknown")
    ).scalars().all()) if rows else set()
    found, waits = [], []
    for row in rows:
        event = by_event[row.event_id]
        what = f"message to {names.get(row.channel_id, 'a deleted destination')} for {_clock(event.fired_at)}"
        if accepted[row.id] > 1:
            found.append(f"{what} was sent {accepted[row.id]} times")
        elif row.id in unsure:
            found.append(f"{what} may have been sent twice: the service did not confirm the first try")
        if row.status in ("failed", "expired"):
            found.append(f"{what} was not sent{f': {row.last_error}' if row.last_error else ''}")
        elif row.status != "delivered" and not (
            row.last_error == HELD and row.next_attempt_at is not None and _utc(row.next_attempt_at) > now
        ):
            found.append(f"{what} is still waiting")
        elif row.delivered_at is not None and row.last_error != HELD:
            waits.append((_utc(row.delivered_at) - _utc(event.created_at)).total_seconds())
    return found, waits


def check_day(
    session_factory: Any, day: date, candles: Candles, *, hours: Any, now: Optional[datetime] = None,
    session_provider: Any = None, closed_on: Any = None,
) -> Dict[str, Any]:
    """``{problems, not_checked, alerts, scans, events, slowest_message_s}`` for one day."""
    now = _utc(now or datetime.now(timezone.utc))
    start = datetime.combine(day, time(0), IST).astimezone(timezone.utc)
    end = min(now, start + timedelta(days=1))
    problems: List[str] = []
    not_checked: List[str] = []
    with session_factory() as session:
        events = session.execute(
            select(SignalEvent).where(
                SignalEvent.fired_at >= start, SignalEvent.fired_at < start + timedelta(days=1))
        ).scalars().all()
        fired: Dict[str, List[datetime]] = {}
        for event in events:
            if event.subscription_id and not event.occurrence_key.startswith("correction:"):
                fired.setdefault(event.subscription_id, []).append(event.fired_at)
        in_force = session.execute(
            select(Workflow, WorkflowRevision)
            .join(WorkflowRevision, WorkflowRevision.workflow_id == Workflow.id)
            .where(Workflow.archived_at.is_(None), WorkflowRevision.status.in_(IN_FORCE_STATUSES))
        ).all()
        names = {revision.id: workflow.name for workflow, revision in in_force}
        revisions = {revision.id: revision for _, revision in in_force}

        for (owner, _hash), count in Counter((workflow.owner_id, revision.canonical_hash) for workflow, revision in in_force).items():
            if count > 1:
                same = sorted(workflow.name for workflow, revision in in_force if (workflow.owner_id, revision.canonical_hash) == (owner, _hash))
                problems.append(f"{', '.join(same)}: the same rule is switched on {count} times")

        subs = session.execute(
            select(AlertSubscription).where(
                AlertSubscription.revision_id.in_(list(names)),
                or_(AlertSubscription.state == "active", AlertSubscription.id.in_(list(fired))),
            )
        ).scalars().all()
        for sub in subs:
            label = f"{names[sub.revision_id]} ({sub.instrument_key})"
            times = fired.get(sub.id, [])
            for moment, count in Counter(times).items():
                if count > 1:
                    problems.append(f"{label}: recorded {count} times for {_clock(moment)}")
            try:
                found = _alert_findings(
                    sub, revisions[sub.revision_id], times, day, end, candles,
                    session_provider=session_provider, closed_on=closed_on)
            except Exception as exc:
                not_checked.append(f"{label}: {exc if isinstance(exc, LookupError) else type(exc).__name__}")
                continue
            problems += [f"{label}: {text}" for text in found]

        scans = [(workflow, revision) for workflow, revision in in_force
                 if revision.status == "active" and (revision.document or {}).get("screener")]
        for workflow, revision in scans:
            runs = session.execute(select(ScreenerRun).where(
                ScreenerRun.workflow_id == workflow.id, ScreenerRun.scheduled_for >= start,
                ScreenerRun.scheduled_for < start + timedelta(days=1))).scalars().all()
            problems += [f"{workflow.name}: {text}" for text in _scan_findings(revision, runs, day, end, hours)]

        found, waits = _message_findings(session, events, now)
        problems += found
        slowest = max(waits, default=None)
        if slowest is not None and slowest > SLOW_MESSAGE_S:
            problems.append(f"the slowest message took {slowest:.0f} s after its alert was recorded")
    return {
        "problems": problems, "not_checked": not_checked, "alerts": len(subs), "scans": len(scans),
        "events": len(events), "slowest_message_s": slowest,
    }


def main(argv: Sequence[str]) -> int:
    from backend.app.database import SessionLocal, engine
    from backend.screeners.candle_warming import build_screener_warmer
    from backend.strategies.market_session import verified_session_window
    from backend.workflows.catalog_token_map import CatalogTokenMap
    from backend.workflows.runtime import PgCandleHistory, build_market_session_provider
    from backend.workflows.trading_time import closed_on

    day = date.fromisoformat(argv[0]) if argv else datetime.now(IST).date()
    if verified_session_window("NSE", day) is None:
        print(f"{day:%d %b %Y}: the market was shut.")
        return 0
    if datetime.now(IST) < datetime.combine(day, time(15, 45), IST):
        print("Run this after 15:45 India time, when the day's candles are final.")
        return 2
    history = PgCandleHistory(engine, CatalogTokenMap(SessionLocal))
    kite: List[Any] = []

    def candles(key: str, size: str, start: datetime, end: datetime) -> Sequence[Dict[str, Any]]:
        token = history._token_for(key)
        if token is None:
            raise LookupError("no longer in the instrument list")
        if not kite:
            kite.append(build_screener_warmer(history, required_bars=1)._ingestion())
        return asyncio.run(kite[0].fetch_raw_records(token, size, start, end))

    result = check_day(
        SessionLocal, day, candles, hours=lambda value: verified_session_window("NSE", value),
        session_provider=build_market_session_provider(engine), closed_on=closed_on)
    slowest = result["slowest_message_s"]
    print(
        f"{day:%d %b %Y}: {result['alerts']} alerts, {result['scans']} scans, {result['events']} recorded events"
        + (f", slowest message {slowest:.0f} s" if slowest is not None else ""))
    print(f"Problems: {len(result['problems'])}")
    for text in result["problems"]:
        print(f"  - {text}")
    if result["not_checked"]:
        print(f"Not checked: {len(result['not_checked'])}")
        for text in result["not_checked"]:
            print(f"  - {text}")
    return 1 if result["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
