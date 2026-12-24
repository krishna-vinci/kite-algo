"""Read a saved ranked NSE daily scan. No refreshes, new subscriptions or orders."""

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Optional

from .cadence import instant

IST = timezone(timedelta(hours=5, minutes=30))


@dataclass(frozen=True)
class RankedScan:
    workflow_id: Optional[str]
    run_id: Optional[str]
    universe_revision: Optional[int]
    as_of: Optional[str]
    completed_at: Optional[str]
    coverage: dict
    freshness: dict
    reasons: dict
    # None means unknown. An empty tuple means a verified scan with no matches.
    ranked: Optional[tuple]

    def notify(self, source, callback, tokens, *, now=None):
        """Pass only verified membership observations to the session EventSource."""
        if self.ranked is None:
            return {"status": "unavailable"}
        members = [tokens[key] for key in self.ranked]
        if len(set(members)) != len(members):
            raise ValueError("ambiguous instrument tokens")
        return source.screener(callback, name=self.workflow_id, members=members,
                               revision=int(instant(self.as_of).timestamp() * 1_000_000),
                               occurred_at=self.completed_at, now=now)


def _closed_days(client, now):
    today = now.astimezone(IST).date()
    start = today - timedelta(days=20)
    calendar = client.get_market_calendar_snapshot(start, today)
    if calendar.complete is False or len(calendar.sessions) != 21:
        return []
    closed = []
    for i, session in enumerate(calendar.sessions):
        day = start + timedelta(days=i)
        if not session.verified or session.session_date != day.isoformat():
            return []
        if session.session_type == "HOLIDAY":
            continue
        if session.session_type not in {"REGULAR", "SPECIAL"} or not session.closes_at:
            return []
        close = datetime.combine(day, time.fromisoformat(session.closes_at), IST)
        if close <= now:
            closed.append(close)
    return closed


def read_scan(ctx, universe, *, now=None):
    """Read the last complete published screener universe via hosted data scope.

    Partial runs never replace the published revision. Only a complete scan
    covering the latest closed NSE session can provide a shortlist.
    """
    now = instant(now or datetime.now(timezone.utc))
    saved = ctx.client.get_universe(universe)
    coverage = saved.get("latest_coverage") or {}
    source = coverage.get("source_freshness") or {}
    ranked = source.get("ranked")
    reasons = {}
    if (not saved["enabled"] or saved["kind"] != "screener"
            or not source.get("source_run_id") or not source.get("source_workflow_id")):
        reasons["universe"] = "no_published_scan"
    if (source.get("coverage", {}).get("complete") is not True or coverage.get("rejected") != 0
            or not source.get("source_run_universe_revision")):
        reasons["coverage"] = "incomplete"
    members = saved.get("latest_members")
    if ranked is None or members is None or sorted(ranked) != sorted(members):
        reasons["rank"] = "membership_changed_or_unranked"
    if not reasons:
        days = _closed_days(ctx.client, now)
        if (not days or not source.get("as_of") or not source.get("completed_at")
                or not days[-1] <= instant(source["as_of"]) <= instant(source["completed_at"]) <= now):
            reasons["session"] = "unverified_or_late"
        elif source.get("candle_dates") != [days[-1].date().isoformat()]:
            reasons["session"] = "late_or_forming_candle"
        elif source.get("weekly_close_dates") is not None:
            monday = days[-1].date() - timedelta(days=days[-1].weekday())
            weeks = {}
            for close in days:
                if close.date() < monday:
                    weeks[close.date().isocalendar()[:2]] = close.date().isoformat()
            if source["weekly_close_dates"] != list(weeks.values())[-2:]:
                reasons["session"] = "late_weekly_candle"
    return RankedScan(source.get("source_workflow_id"), source.get("source_run_id"),
                      source.get("source_run_universe_revision"), source.get("as_of"),
                      source.get("completed_at"), coverage, source, reasons,
                      None if reasons else tuple(ranked))
