"""Screener pipeline (Phase 3 F9): stored data -> filters -> deterministic rank.

A screener document reuses the canonical workflow schema (stages, operands,
three-valued conditions, feature functions) but is evaluated as a SCHEDULED
SCAN over stored completed candles — never live ticks:

    stored daily candles + latest fundamentals snapshot
      -> per-member filter/signal stage chain (3VL, layered)
      -> deterministic ranking (ties break by instrument identity)
      -> persisted run with coverage, freshness and per-member evidence.

Honest data semantics:

- coherent cutoff: only completed daily candles with ``ts <= as_of`` are
  consumed — a run never sees future or incomplete candles;
- today's prices so far are added only when the scan asks for them, and are
  marked as unfinished; candles within the day are read after the daily rules,
  for the stocks that passed them, and only completed ones count;
- missing data is NOT a failed match: a member without data, with unknown
  conditions (insufficient history, missing fundamentals) or without a rank
  value is EXCLUDED with a typed reason and reported in run coverage;
- fundamentals are the latest stored snapshot (§5.8) and their acquisition
  metadata is copied into member values.

Run status is precise (E-18):

- ``complete`` — every expected member had data, every condition resolved,
  every passing member had a rank value (when ranking is configured);
- ``partial``  — results exist but at least one member was excluded for a
  data reason; visible, never drives attachments or downstream universes;
- ``failed``   — the pipeline itself errored (recorded, retried by claim).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from zoneinfo import ZoneInfo

from backend.alerts.predicates import (
    Observation,
    ScanPoint,
    evaluate_scan_stage,
    scan_depth,
)
from backend.screeners.candle_warming import (
    applies_daily_finality,
    bar_session_date,
    daily_session_is_final,
)
from backend.alerts import predicates as _predicates
from backend.alerts.explain import candle_words, describe_condition, describe_reading, describe_value
from backend.alerts.rule_features import CROSS_SECTION, DELIVERY
from backend.workflows.feature_engine import FeatureSpec, feature_series, required_history, series_value
from backend.workflows.feature_planner import build_subscription_plan, collect_operand_specs, stage_chain
from backend.workflows.models import Operand, WorkflowDocument
from backend.workflows.registry import (
    MAX_SCAN_BARS, TIMEFRAME_SECONDS, feature_params, is_option_scan, operand_uses_fundamentals, uses_events,
)

logger = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")
__all__ = [
    "ScreenerPipeline",
    "MemberResult",
    "compute_screener_bucket",
]

DEFAULT_WINDOW_BARS = 120
_DEFAULT_WINDOW_BARS = DEFAULT_WINDOW_BARS
NIFTY = "NSE:NIFTY 50"
# Fewer than this many stocks with a return do not make a sector average.
MIN_SECTOR_STOCKS = 3
SPARE_BARS = 10
# Stocks one scan reads candles within the day for, and for how long. Each takes
# one of the three history requests a second the whole app shares.
MAX_INTRADAY_STOCKS = 60
INTRADAY_SECONDS = 90.0
# A previous close this far from the stored one means a split or a bonus.
PRICE_BASIS_GAP = 0.02
DAY_MINUTES = 375
UNKNOWN_REASONS = (
    "insufficient_history", "condition_unknown", "fundamentals_unknown", "delivery_unknown",
    "no_intraday_candles", "no_candle_yet", "intraday_limit", "option_data_old", "no_option_data",
    "company_dates_unknown",
)
# How long after a match its result is measured, in sessions.
RESULT_SESSIONS = (1, 5, 20)


@dataclass(frozen=True)
class _Plan:
    """What one scan reads and evaluates."""

    terminal: Any
    specs: tuple = ()
    aliases: tuple = ()
    depth: int = 1
    bars: int = DEFAULT_WINDOW_BARS
    uses_weekly: bool = False
    stages: tuple = ()  # the stages this plan evaluates
    intraday: tuple = ()  # (candle size, _Plan) for candles within the day


class _KnownAt(dict):
    """Computed values as they stood at one bar, read from whole series."""

    def __init__(self, series: Dict[str, list], index: int) -> None:
        super().__init__()
        self._series, self._index = series, index

    def __bool__(self) -> bool:
        return True

    def __contains__(self, key: object) -> bool:
        return key in self._series

    def __getitem__(self, key: str) -> Optional[float]:
        return series_value(self._series[key], self._index)

    def get(self, key: str, default: Any = None) -> Any:
        return self[key] if key in self._series else default


@dataclass
class MemberResult:
    instrument_key: str
    matched: Optional[bool]  # None = unknown (3VL)
    exclusion_reason: Optional[str]
    values: dict = field(default_factory=dict)
    score: Optional[float] = None
    rank: Optional[int] = None
    passed: bool = False


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def compute_screener_bucket(
    every_s: int,
    at: Optional[str],
    now: datetime,
    *,
    session_gate=None,
    session_hours=None,
    activated_at: Optional[datetime] = None,
) -> Optional[datetime]:
    """Return only today's latest due slot. Never catch up across IST dates."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    local = now.astimezone(IST)
    day = local.date()
    intraday = every_s < 86400
    if session_hours is not None:
        hours = session_hours(day)
        if hours is None:
            return None
        opened, closed = (datetime.combine(day, clock, IST) for clock in hours)
        if local < opened or (intraday and local > closed):
            return None
    else:
        closed = local.replace(hour=15, minute=30, second=0, microsecond=0)

    if intraday and (not at or at == "session_close"):
        # Older editors emitted the default daily close even on interval scans.
        epoch = int(now.timestamp()) // every_s * every_s
        candidate = datetime.fromtimestamp(epoch, IST)
    else:
        candidate = closed
        if at and at != "session_close":
            hour, minute = map(int, at.split(":"))
            candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate > local:
            return None
        if intraday:
            step = timedelta(seconds=every_s)
            candidate += ((local - candidate) // step) * step
        elif every_s > 86400 and activated_at is not None:
            if activated_at.tzinfo is None:
                activated_at = activated_at.replace(tzinfo=timezone.utc)
            days = (day - activated_at.astimezone(IST).date()).days
            if days < 0 or (days * 86400) % every_s:
                return None

    if candidate.date() != day:
        return None
    if session_hours is not None and not opened <= candidate <= closed:
        return None
    bucket = candidate.astimezone(timezone.utc)
    if session_gate is not None and not session_gate(bucket)[0]:
        return None
    return bucket


class ScreenerPipeline:
    """Evaluate screener documents over stored candles (no live state).

    ``warmer`` is optional: when present, the members that need daily history
    acquire it (bounded) before evaluation, and the outcome records what was
    warmed, skipped or unavailable — so a run that evaluates nothing because the
    data was never fetched is distinguishable from a run where nothing matched.
    """

    def __init__(
        self,
        *,
        candle_history,
        window_bars: int = _DEFAULT_WINDOW_BARS,
        warmer: Any = None,
        market: Any = None,
        options: Any = None,
    ) -> None:
        self.candle_history = candle_history
        self.market = market  # MarketReads: today's prices, candles within the day, delivery
        self.options = options  # OptionArchive
        self.window_bars = max(30, int(window_bars))
        self.warmer = warmer

    # ------------------------------------------------------------------
    def evaluate(
        self,
        document: WorkflowDocument,
        members: Sequence[str],
        *,
        as_of: datetime,
        context_loader=None,
        member_limit: Optional[int] = None,
    ) -> dict:
        """Run the pipeline; returns members, coverage and freshness.

        ``context_loader(instrument_key) -> Optional[dict]`` supplies the
        fundamentals context (production: FundamentalsLoader). The result is
        pure — persistence and attachments live with the caller.
        """
        if is_option_scan(document):
            return self._evaluate_options(document, members, as_of)
        plan = self._plan(document)
        terminal = plan.terminal
        session = str(getattr(document, "session", "") or "")
        universe_members = [str(m) for m in members]
        if member_limit is not None:
            universe_members = sorted(universe_members)[: int(member_limit)]
        expected = len(universe_members)

        warming = None
        if self.warmer is not None and universe_members:
            try:
                warming = self.warmer.ensure_members(
                    universe_members, session=session, as_of=as_of, required_bars=plan.bars
                )
            except Exception:  # warming must never fail the run
                logger.exception("screener candle warming failed")
                warming = None

        results: List[MemberResult] = []
        candle_max_ts: Optional[datetime] = None
        candle_dates = set()
        # A stock whose exchange history starts inside the window has no more to
        # fetch. It cannot meet a longer rule, and it is not missing data either.
        young = {m.instrument_key for m in warming.members if m.recently_listed} if warming is not None else set()
        forming_excluded = 0
        # One calendar read for the whole scan. A missing close must not turn
        # observations several sessions apart into a one-day move or cross.
        calendar = getattr(self.candle_history, "completed_nse_days", None)
        days = calendar(as_of, plan.bars) if session == "nse_equity" and calendar else None
        today, barred = None, {}
        if document.screener is not None and document.screener.live and days is not None:
            days, today, barred = self._today(plan, universe_members, as_of, days, session)
        others = self._cross_section(plan, universe_members, as_of, session=session, days=days, today=today)

        events = self.market.events(as_of) if self.market is not None and uses_events(document) else None
        for key in universe_members:
            bars, dropped_forming = self._bars(key, as_of, session=session, days=days, limit=plan.bars, today=today)
            forming_excluded += dropped_forming
            if bars:
                latest_ts = bars[-1].ts
                candle_dates.add(bar_session_date(latest_ts).isoformat())
                if candle_max_ts is None or latest_ts > candle_max_ts:
                    candle_max_ts = latest_ts
            if not bars:
                results.append(
                    MemberResult(
                        instrument_key=key,
                        matched=None,
                        exclusion_reason=barred.get(key, "no_data"),
                        values={"expected_bars": plan.bars},
                    )
                )
                continue
            context = dict(context_loader(key) or {}) if context_loader is not None else {}
            if events is not None:
                context.update(events(key))
            result = self._evaluate_member(document, plan, key, bars, context, as_of, others)
            if result.exclusion_reason == "insufficient_history" and key in young:
                result.exclusion_reason = "listed_recently"
            results.append(result)

        if plan.intraday:
            self._within_the_day(document, plan, results, as_of)
        if terminal is not None and document.screener is not None and document.screener.rank is not None:
            self._rank(results, document.screener.rank, document.screener.top_n)

        evaluated = sum(1 for r in results if r.exclusion_reason not in ("no_data", *barred.values()))
        unavailable = expected - evaluated
        unknown_conditions = sum(1 for r in results if r.exclusion_reason in UNKNOWN_REASONS)
        rank_missing = sum(1 for r in results if r.exclusion_reason == "rank_value_missing")
        passed = [r for r in results if r.passed]
        complete = unavailable == 0 and unknown_conditions == 0 and rank_missing == 0
        coverage = {
            "expected": expected,
            "evaluated": evaluated,
            "unavailable": unavailable,
            "unknown_conditions": unknown_conditions,
            "rank_value_missing": rank_missing,
            "qualifying": len(passed),
            "complete": complete,
        }
        listed_recently = sum(1 for r in results if r.exclusion_reason == "listed_recently")
        if listed_recently:
            coverage["listed_recently"] = listed_recently
        if warming is not None:
            coverage["candle_warming"] = warming.to_coverage()
        freshness = {
            "candle_max_ts": candle_max_ts.isoformat() if candle_max_ts else None,
            "as_of": as_of.isoformat(),
        }
        if complete and member_limit is None:
            # A revision number alone is local to a universe. Bind the entire
            # input set, including members filtered out before ranking.
            encoded = json.dumps(sorted(universe_members), separators=(",", ":"))
            freshness["input_members_sha256"] = hashlib.sha256(encoded.encode()).hexdigest()
        # A maximum alone can conceal a late member behind another symbol.
        freshness["candle_dates"] = sorted(candle_dates)
        if today:
            freshness["today_so_far"] = max(bar.received_at for bar, _close in today.values()).isoformat()
        candles = [r.values["intraday_ts"] for r in results if "intraday_ts" in r.values]
        if candles:
            freshness["intraday_ts"] = max(candles)
        weekly = {tuple(r.values["weekly_close_dates"]) for r in results if "weekly_close_dates" in r.values}
        if weekly:
            freshness["weekly_close_dates"] = list(next(iter(weekly))) if len(weekly) == 1 else []
        if applies_daily_finality(session) or forming_excluded:
            freshness["candle_finality_session"] = session
            freshness["forming_candles_excluded"] = forming_excluded
        return {
            "members": results,
            "coverage": coverage,
            "data_freshness": freshness,
            "status": "complete" if complete else ("partial" if evaluated > 0 else "failed"),
        }

    # ------------------------------------------------------------------
    def past_results(
        self,
        document: WorkflowDocument,
        members: Sequence[str],
        *,
        as_of: datetime,
        sessions: int = 60,
        latest: int = 50,
    ) -> dict:
        """What this scan would have listed on earlier days, and what followed.

        Each day is evaluated with the bars known at its close, ranked and cut
        like a real run. A stock counts once when it joins the list, not on every
        day it stays. Later returns run from that close to the close 1, 5 and 20
        sessions on; a day too recent to have one is left out of that average.
        Nothing is fetched and nothing is saved.
        """
        if any(_uses_fundamentals(document, stage) for stage in document.stages if stage.type in ("signal", "filter")) or (
            document.screener and document.screener.rank and operand_uses_fundamentals(document.screener.rank.by)
        ):
            raise ValueError(
                "Past results need rules based on price and volume. Only the latest company "
                "results are stored, so using them for earlier days would be looking ahead."
            )
        if uses_events(document):
            raise ValueError("Past results cannot use company dates. Only dates still to come are known.")
        if is_option_scan(document):
            raise ValueError("Past results are for stocks. The option archive is too short to test a scan on.")
        sessions = max(5, min(int(sessions), 250))
        plan = self._plan(document, extra_bars=sessions)
        if plan.terminal is None:
            raise ValueError("This scan has no rules to test.")
        if plan.intraday:
            raise ValueError("Past results need rules on daily candles. Candles within the day are not stored.")
        if room := self._delivery_reach(plan):
            sessions = min(sessions, room)
        session = str(getattr(document, "session", "") or "")
        calendar = getattr(self.candle_history, "completed_nse_days", None)
        days = calendar(as_of, plan.bars) if session == "nse_equity" and calendar else None
        others = self._cross_section(plan, members, as_of, session=session, days=days, tail=sessions + 1)
        rank = document.screener.rank if document.screener else None
        top_n = document.screener.top_n if document.screener else None

        def closes_of(key: str):
            bars, _ = self._bars(key, as_of, session=session, days=days, limit=plan.bars)
            return bars, [bar_session_date(bar.ts) for bar in bars], [_finite(bar.close) for bar in bars]

        _nifty_bars, nifty_days, nifty_closes = closes_of(NIFTY)
        nifty_at = {day: index for index, day in enumerate(nifty_days)}
        listed: Dict[Any, list] = {}
        history: Dict[str, tuple] = {}
        known_days: Dict[Any, int] = {}
        for key in members:
            bars, dates, closes = closes_of(key)
            if not bars:
                continue
            series = self._series(plan, key, bars, others, dates[-1])
            # One extra day first, so the first tested day can tell who is new.
            first = max(plan.depth - 1, len(bars) - sessions - 1)
            points = self._points(bars, series, {}, first - plan.depth + 1)
            shift = len(bars) - len(points)
            history[key] = (dates, closes)
            for index in range(first, len(bars)):
                at = index - shift
                matched = self._matches(plan, points[max(0, at + 1 - plan.depth) : at + 1])
                if matched is None:
                    continue
                known_days[dates[index]] = known_days.get(dates[index], 0) + 1
                if not matched:
                    continue
                score = self._score(rank.by, bars[index], {}, points[at].features) if rank else 0.0
                if score is not None:
                    listed.setdefault(dates[index], []).append((score, key, index))

        tested = sorted(known_days)[-(sessions + 1):]
        reverse = rank is None or rank.direction == "desc"
        previous: Optional[set] = None
        entries: List[dict] = []
        sizes = []
        for day in tested:
            rows = sorted(listed.get(day, []), key=lambda row: (-row[0] if reverse else row[0], row[1]))
            rows = rows[:top_n] if top_n else rows
            if previous is not None:
                sizes.append(len(rows))
                for _score_value, key, index in rows:
                    if key not in previous:
                        entries.append(self._outcome(key, day, index, history[key], nifty_at, nifty_closes))
            previous = {key for _score_value, key, _index in rows}
        return {
            "sessions": max(0, len(tested) - 1),
            "from": tested[1].isoformat() if len(tested) > 1 else None,
            "to": tested[-1].isoformat() if tested else None,
            "stocks": len(members),
            "stocks_with_history": len(history),
            "average_list_size": sum(sizes) / len(sizes) if sizes else 0.0,
            "matches": len(entries),
            "after": [_summary(entries, ahead) for ahead in RESULT_SESSIONS],
            "latest": entries[-latest:][::-1],
        }

    @staticmethod
    def _outcome(key: str, day, index: int, history: tuple, nifty_at: dict, nifty_closes: list) -> dict:
        dates, closes = history
        start = closes[index]
        row = {"instrument_key": key, "date": day.isoformat(), "close": start, "after": {}}
        for ahead in RESULT_SESSIONS:
            later = index + ahead
            if later >= len(closes) or not start or closes[later] is None:
                continue
            found = {"return_pct": 100.0 * (closes[later] / start - 1.0)}
            begin, end = nifty_at.get(day), nifty_at.get(dates[later])
            if begin is not None and end is not None and nifty_closes[begin] and nifty_closes[end] is not None:
                found["nifty_pct"] = 100.0 * (nifty_closes[end] / nifty_closes[begin] - 1.0)
            row["after"][str(ahead)] = found
        return row

    # ------------------------------------------------------------------
    def _bars(
        self, instrument_key: str, as_of: datetime, *, session: str = "", days=None, limit: Optional[int] = None,
        today: Optional[dict] = None,
    ) -> tuple[List[Observation], int]:
        """Bars a run may consume, and how many were dropped as still forming.

        Coherent cutoff: no candle at/after the as-of instant, so a run never
        consumes future data whatever its bucket time is. For feed-driven
        sessions (MCX, currency) the schedule is anchored to the NSE calendar,
        so a bucket can fire mid-session; that session's daily bar is dropped
        until the exchange has closed and the provider row has settled
        (``applies_daily_finality``). For NSE equities, use consecutive sessions
        ending at the last verified close, including on manual intraday runs.
        ``today`` holds each stock's unfinished candle when the scan asked for it;
        a stock without one has no bars at all.
        """
        if today is not None and instrument_key not in today:
            return [], 0
        # A stored candle on a day the calendar calls closed is dropped below, so
        # read a few more than needed or the oldest session would be missing.
        wanted = limit or self.window_bars
        recent = self.candle_history.recent_bars(
            instrument_key, "day", wanted + SPARE_BARS if days is not None else wanted
        )
        cutoff = applies_daily_finality(session)
        now = datetime.now(timezone.utc)
        consumed: List[Observation] = []
        forming = 0
        for bar in recent:
            ts = self._ts(bar)
            if ts is None or ts > as_of:
                continue
            if getattr(bar, "final", True) is False or (
                cutoff and not daily_session_is_final(session, bar_session_date(ts), now)
            ):
                forming += 1
                continue
            consumed.append(bar)
        if days is not None:
            by_day = {bar_session_date(bar.ts): bar for bar in consumed}
            if days:
                forming += sum(day > days[0] for day in by_day)
            consumed = []
            for day in days:
                if day not in by_day:
                    break
                consumed.append(by_day[day])
            consumed.reverse()
        if today is not None and consumed:
            consumed.append(today[instrument_key][0])
        return consumed, forming

    def _today(self, plan: _Plan, members: Sequence[str], as_of: datetime, days: list, session: str) -> tuple:
        """Completed days before today, today's unfinished candles, and why a stock has none.

        Before the market opens, or on a day without trading, there is no "today"
        and the scan reads the last completed day."""
        day = as_of.astimezone(IST).date()
        hours = self.market.hours(day) if self.market is not None else None
        if hours is None or as_of.astimezone(IST).time() < hours[0]:
            return days, None, {}
        days = [item for item in days if item != day]
        wanted = [*members, *([NIFTY] if any(s.function == "vs_nifty" for s in plan.specs) else [])]
        found = self.market.quotes(wanted, as_of)
        today, barred = {}, {}
        for key in wanted:
            if key not in found:
                barred[key] = "no_price_today"
                continue
            stored, _ = self._bars(key, as_of, session=session, days=days, limit=1)
            before, close = _finite(stored[-1].close) if stored else None, found[key][1]
            if before and close and abs(close / before - 1.0) > PRICE_BASIS_GAP:
                barred[key] = "price_basis_changed"
                continue
            today[key] = found[key]
        return days, today, barred

    def _within_the_day(self, document: WorkflowDocument, plan: _Plan, results: List[MemberResult], as_of: datetime) -> None:
        """Check the rules on 5, 15 or 60 minute candles, for stocks that met the daily ones."""
        started = time.monotonic()
        rank = document.screener.rank if document.screener else None
        waiting = [result for result in results if result.passed]
        if rank is not None:
            best_first = rank.direction == "desc"
            waiting.sort(key=lambda r: (-(r.score or 0.0) if best_first else r.score or 0.0, r.instrument_key))
        local = as_of.astimezone(IST)
        hours = self.market.hours(local.date()) if self.market is not None else None
        open_today = hours is not None and local.time() >= hours[0]
        calendar = getattr(self.candle_history, "completed_nse_days", None)

        def drop(result: MemberResult, reason: str) -> None:
            result.matched, result.passed, result.exclusion_reason = None, False, reason

        for position, result in enumerate(waiting):
            if position >= MAX_INTRADAY_STOCKS or time.monotonic() - started > INTRADAY_SECONDS:
                drop(result, "intraday_limit")
                continue
            for size, layer in plan.intraday:
                per_day = DAY_MINUTES * 60 / TIMEFRAME_SECONDS[size]
                days = list(calendar(as_of, max(2, math.ceil(layer.bars / per_day) + 1))) if calendar else []
                if open_today and local.date() not in days:
                    days.append(local.date())
                try:
                    candles = self.market.candles(result.instrument_key, size, days, as_of) if self.market else []
                except Exception:
                    logger.warning("no %s candles for %s", size, result.instrument_key, exc_info=True)
                    candles = []
                if not candles:
                    drop(result, "no_intraday_candles")
                    break
                if open_today and bar_session_date(candles[-1].ts) != local.date():
                    drop(result, "no_candle_yet")
                    break
                series = self._series(layer, result.instrument_key, candles, {}, local.date())
                points = [
                    ScanPoint(candles[index], {}, _KnownAt(series, index))
                    for index in range(max(0, len(candles) - layer.depth), len(candles))
                ]
                matched = self._matches(layer, points)
                if matched is None:
                    drop(result, "insufficient_history")
                    break
                if not matched:
                    result.matched, result.passed, result.exclusion_reason = False, False, "condition_filter"
                    break
                ended = candles[-1].ts + timedelta(seconds=TIMEFRAME_SECONDS[size])
                result.values["intraday_ts"] = max(result.values.get("intraday_ts", ""), ended.isoformat())
                result.values["checks"] = result.values.get("checks", []) + _checks(layer, points, size)

    # ------------------------------------------------------------------
    def _evaluate_options(self, document: WorkflowDocument, members: Sequence[str], as_of: datetime) -> dict:
        """Check option contracts against the recorded five-minute samples."""
        terminal = self._terminal_stage(document)
        stages = (terminal, *stage_chain(document, terminal.id)) if terminal is not None else ()
        plan = _Plan(terminal, depth=max((scan_depth(stage) for stage in stages), default=1), stages=stages)
        local = as_of.astimezone(IST)
        calendar = getattr(self.candle_history, "completed_nse_days", None)
        last = next(iter(calendar(as_of, 1)), None) if calendar else None
        hours = self.market.hours(local.date()) if self.market is not None else None
        samples = self.options.current(as_of, hours, last) if self.options is not None else []
        ranks = [self.options.iv_rank(sample) for sample in samples[-plan.depth:]]
        rank = document.screener.rank if document.screener else None
        results: List[MemberResult] = []
        for key in [str(member) for member in members]:
            if not samples or not plan.stages:
                results.append(MemberResult(key, None, "option_data_old" if plan.stages else "no_pipeline_stage"))
                continue
            points = []
            for sample, (iv_rank, _sessions) in zip(samples[-plan.depth:], ranks):
                context = self.options.values(sample, key)
                if iv_rank is not None:
                    context["option.iv_rank"] = iv_rank
                points.append(ScanPoint(Observation(
                    ts=sample.slot, epoch_id="options", close=context.get("option.premium"), final=True), context, {}))
            newest = points[-1].context
            values = {**newest, "close": newest.get("option.premium"), "change_pct": newest.get("option.premium_change_pct"), "candle_ts": samples[-1].observed_at.isoformat()}
            if key not in samples[-1].contracts:
                results.append(MemberResult(key, None, "no_option_data", values))
                continue
            matched = self._matches(plan, points)
            if not matched:
                results.append(MemberResult(
                    key, matched, "condition_unknown" if matched is None else "condition_filter", values))
                continue
            values["checks"] = _checks(plan, points, "5minute")
            score = self._score(rank.by, points[-1].obs, newest, {}) if rank else None
            if rank is not None and score is None:
                results.append(MemberResult(key, True, "rank_value_missing", values))
                continue
            if score is not None:
                values["score"] = score
            results.append(MemberResult(key, True, None, values, score=score, passed=True))
        if rank is not None:
            self._rank(results, rank, document.screener.top_n)
        counted = {name: sum(r.exclusion_reason == name for r in results) for name in (*UNKNOWN_REASONS, "rank_value_missing")}
        missing = counted.pop("rank_value_missing")
        without = counted.pop("option_data_old") + counted.pop("no_option_data")
        unknown = sum(counted.values())
        complete = bool(results) and not (without or missing or unknown)
        coverage = {
            "expected": len(results), "evaluated": len(results) - without, "unavailable": without,
            "unknown_conditions": unknown, "rank_value_missing": missing,
            "qualifying": sum(r.passed for r in results), "complete": complete,
        }
        freshness = {"as_of": as_of.isoformat(), "candle_max_ts": None, "candle_dates": []}
        if samples:
            freshness.update(
                candle_max_ts=samples[-1].observed_at.isoformat(), option_expiry=samples[-1].expiry,
                iv_rank_sessions=ranks[-1][1],
            )
        return {
            "members": results, "coverage": coverage, "data_freshness": freshness,
            "status": "complete" if complete else "partial" if len(results) > without else "failed",
        }

    @staticmethod
    def _ts(bar: Any) -> Optional[datetime]:
        ts = getattr(bar, "ts", None)
        if isinstance(ts, datetime):
            return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)
        return None

    def _terminal_stage(self, document: WorkflowDocument):
        candidates = [s for s in document.stages if s.type in ("signal", "filter")]
        return candidates[-1] if candidates else None

    # ------------------------------------------------------------------
    @staticmethod
    def _stored_fields(
        bars: Sequence[Observation], index: int
    ) -> Tuple[Optional[float], Optional[float]]:
        """``change_pct`` and ``turnover`` of one bar."""
        close = _finite(getattr(bars[index], "close", None))
        volume = _finite(getattr(bars[index], "volume", None))
        before = _finite(getattr(bars[index - 1], "close", None)) if index else None
        change_pct = None
        if close is not None and before not in (None, 0):
            change_pct = (close - before) / before * 100.0
        turnover = close * volume if close is not None and volume is not None else None
        return change_pct, turnover

    @staticmethod
    def _weekly_change(bars: Sequence[Observation], day) -> Optional[Tuple[List[str], float]]:
        """Close dates and change between the two ISO weeks before ``day``.

        Excludes the evaluation week even on Friday. Never bridges an absent week.
        """
        monday = day - timedelta(days=day.weekday())
        closes: Dict[int, tuple] = {}
        for bar in reversed(bars):
            date = bar_session_date(bar.ts)
            days_back = (monday - date).days
            if days_back > 14:
                break
            if days_back > 0:
                week = 1 if days_back <= 7 else 2
                closes.setdefault(week, (date, _finite(bar.close)))
        if len(closes) != 2:
            return None
        (start, first), (end, last) = closes[2], closes[1]
        if not first or first <= 0 or last is None:
            return None
        return [start.isoformat(), end.isoformat()], 100 * (last / first - 1)

    @staticmethod
    def _previous_levels(bars: Sequence[Observation], index: int) -> dict:
        """Previous completed daily bar's high/low (None when there is none)."""
        before = bars[index - 1] if index else None
        return {
            "prev_day_high": _finite(getattr(before, "high", None)),
            "prev_day_low": _finite(getattr(before, "low", None)),
        }

    # ------------------------------------------------------------------
    def history_bars(self, document: WorkflowDocument) -> int:
        """Daily candles each stock needs for this scan."""
        return self._plan(document).bars

    def _plan(self, document: WorkflowDocument, *, extra_bars: int = 0) -> _Plan:
        """Everything the scan computes, and how many daily candles that takes."""
        terminal = self._terminal_stage(document)
        rank = document.screener.rank if document.screener else None
        uses_weekly = bool(rank and rank.by.name == "weekly_change_pct") or any(
            operand and operand.name == "weekly_change_pct"
            for stage in document.stages
            for condition in (*stage.conditions, *stage.any_conditions, *stage.not_conditions)
            for operand in (condition.left, condition.right)
        )
        if terminal is None:
            return _Plan(None, bars=self.window_bars, uses_weekly=uses_weekly)
        subscription = build_subscription_plan(document, terminal.id)
        chain = (terminal, *(stage for stage, _timeframe in subscription.layers))
        daily = tuple(stage for stage in chain if stage.timeframe in (None, "day"))
        intraday = []
        for size in sorted({stage.timeframe for stage in chain if stage not in daily}, key=lambda s: -TIMEFRAME_SECONDS[s]):
            stages = tuple(stage for stage in chain if stage.timeframe == size)
            inside = tuple(spec for timeframe, spec in subscription.specs if timeframe == size)
            reach = max(scan_depth(stage) for stage in stages)
            intraday.append((size, _Plan(
                stages[0], specs=inside, depth=reach, stages=stages,
                bars=min(MAX_SCAN_BARS, required_history(inside)[1] + reach - 1),
            )))
        needs = {("day", "", spec) for timeframe, spec in subscription.specs if timeframe == "day"}
        if rank is not None:
            collect_operand_specs(rank.by, "day", needs)
        specs = tuple({spec.feature_id: spec for _tf, _tag, spec in needs}.values())
        depth = max((scan_depth(stage) for stage in daily), default=1)
        _least, wanted = required_history(specs)
        bars = max(self.window_bars, min(MAX_SCAN_BARS, wanted + depth - 1) + extra_bars)
        aliases = tuple((name, feature_id) for name, timeframe, feature_id in subscription.stage_aliases if timeframe == "day")
        return _Plan(terminal, specs, aliases, depth, bars, uses_weekly, daily, tuple(intraday))

    @staticmethod
    def _delivery_reach(plan: _Plan) -> int:
        """Past sessions the delivery files kept in memory can cover, or 0 without such a rule."""
        from backend.screeners.market_reads import DELIVERY_DAYS

        spans = [int(feature_params(s.function, s.params).get("period", 0)) for s in plan.specs if s.function in DELIVERY]
        return max(5, DELIVERY_DAYS - max(spans) - plan.depth - 2) if spans else 0

    def _delivery(self, plan: _Plan, members: Sequence[str], days, today: Optional[dict], tail: int) -> dict:
        """Delivery percentages as they were known at each close: the day before's."""
        wanted = [spec for spec in plan.specs if spec.function in DELIVERY]
        if not wanted or self.market is None or not days:
            return {spec.feature_id: {} for spec in wanted}
        spans = {spec.feature_id: int(feature_params(spec.function, spec.params).get("period", 0)) for spec in wanted}
        now = [bar_session_date(bar.ts) for bar, _close in (today or {}).values()][:1]
        dates = [*now, *days]  # newest first; the newest day's own file is never read
        read = self.market.delivery(dates[1 : tail + max(spans.values()) + 1])
        out: dict = {}
        for spec in wanted:
            over = spans[spec.feature_id]
            values: Dict[str, dict] = {}
            for key in members:
                rows = values.setdefault(key, {})
                for index, day in enumerate(dates[:tail]):
                    # The average leaves out the day it is compared with.
                    used = dates[index + 2 : index + 2 + over] if over else dates[index + 1 : index + 2]
                    found = [read(key, item) for item in used]
                    if len(found) == (over or 1) and None not in found:
                        rows[day] = sum(found) / len(found)
            out[spec.feature_id] = values
        return out

    def _cross_section(
        self, plan: _Plan, members: Sequence[str], as_of: datetime, *, session: str, days,
        today: Optional[dict] = None, tail: int = 0,
    ) -> dict:
        """Values that compare a stock with others: ``{feature_id: {stock: {day: value}}}``.

        Every return covers the same sessions for both sides. A side that has no
        candle on either end is left out, never estimated.
        """
        offset = max((spec.offset for spec in plan.specs if spec.function in DELIVERY), default=0)
        out = self._delivery(plan, members, days, today, tail + plan.depth + offset)
        wanted = [spec for spec in plan.specs if spec.function in CROSS_SECTION and spec.function not in DELIVERY]
        if not wanted:
            return out
        periods = {int(feature_params(spec.function, spec.params)["period"]) for spec in wanted}
        needs_list = any(spec.function != "vs_nifty" for spec in wanted)

        def returns(key: str) -> Dict[int, dict]:
            bars, _ = self._bars(key, as_of, session=session, days=days, limit=plan.bars, today=today)
            closes = [(bar_session_date(bar.ts), _finite(bar.close)) for bar in bars]
            out: Dict[int, dict] = {}
            for period in periods:
                rows = {}
                for (start, first), (day, last) in zip(closes, closes[period:]):
                    if first and first > 0 and last is not None:
                        rows[day] = (start, 100.0 * (last / first - 1.0))
                out[period] = rows
            return out

        nifty = returns(NIFTY) if any(spec.function == "vs_nifty" for spec in wanted) else {}
        listed = {key: returns(key) for key in members}
        sectors: Dict[str, str] = {}
        if any(spec.function == "vs_sector" for spec in wanted):
            sectors = getattr(self.candle_history, "sectors", dict)()
        for spec in wanted:
            period = int(feature_params(spec.function, spec.params)["period"])
            values: Dict[str, dict] = {key: {} for key in members}
            if spec.function == "vs_nifty":
                index = nifty.get(period, {})
                for key in members:
                    for day, (start, change) in listed[key][period].items():
                        if day in index and index[day][0] == start:
                            values[key][day] = change - index[day][1]
            elif needs_list:
                groups: Dict[tuple, list] = {}
                for key in members:
                    name = sectors.get(key) if spec.function == "vs_sector" else ""
                    if name is None:
                        continue
                    for day, (_start, change) in listed[key][period].items():
                        groups.setdefault((name, day), []).append((change, key))
                for (_name, day), rows in groups.items():
                    if spec.function == "vs_sector":
                        if len(rows) >= MIN_SECTOR_STOCKS:
                            average = sum(change for change, _ in rows) / len(rows)
                            for change, key in rows:
                                values[key][day] = change - average
                    elif len(rows) > 1:
                        ordered = sorted(change for change, _ in rows)
                        for change, key in rows:
                            values[key][day] = 100.0 * bisect_left(ordered, change) / (len(rows) - 1)
            out[spec.feature_id] = values
        return out

    def _series(self, plan: _Plan, key: str, bars: Sequence[Observation], others: dict, as_of_day) -> Dict[str, list]:
        """Every value the rules read, at every bar, using no later data."""
        rows = [
            {"ts": bar.ts, "open": bar.open, "high": bar.high, "low": bar.low, "close": bar.close, "volume": bar.volume}
            for bar in bars
        ]
        dates = [bar_session_date(bar.ts) for bar in bars]
        series: Dict[str, list] = {}
        for spec in plan.specs:
            if spec.function in CROSS_SECTION:
                known = others.get(spec.feature_id, {}).get(key, {})
                shift = max(0, int(spec.offset))
                series[spec.feature_id] = [known.get(day) for day in (dates[: len(dates) - shift] if shift else dates)]
                if shift:
                    series[spec.feature_id] = [None] * shift + series[spec.feature_id]
                continue
            values = feature_series(spec, rows) or [None] * len(rows)
            series[spec.feature_id] = [None] * spec.offset + values[: len(values) - spec.offset] if spec.offset else values
        for name, feature_id in plan.aliases:
            series[name] = series.get(feature_id, [None] * len(rows))
        stored = [self._stored_fields(bars, index) for index in range(len(bars))]
        series["field:change_pct"] = [change for change, _ in stored]
        series["field:turnover"] = [turnover for _, turnover in stored]
        if plan.uses_weekly:
            weekly: list = [None] * len(bars)
            for index in range(max(0, len(bars) - plan.depth), len(bars)):
                last = index == len(bars) - 1
                found = self._weekly_change(bars[: index + 1], as_of_day if last else dates[index])
                weekly[index] = found[1] if found else None
            series["field:weekly_change_pct"] = weekly
        return series

    def _points(self, bars: Sequence[Observation], series: Dict[str, list], context: dict, start: int) -> List[ScanPoint]:
        """Bars from ``start`` on, each as it stood then.

        Fundamentals sit on the newest bar only: just the latest snapshot is
        stored, so their value on an earlier bar is unknown.
        """
        last = len(bars) - 1
        return [
            ScanPoint(
                bars[index],
                {**(context if index == last else {}), **self._previous_levels(bars, index)},
                _KnownAt(series, index),
            )
            for index in range(max(0, start), len(bars))
        ]

    @staticmethod
    def _matches(plan: _Plan, points: Sequence[ScanPoint]) -> Optional[bool]:
        """Whether the newest point meets every layer. Unknown stays unknown."""
        flags = [evaluate_scan_stage(stage, points) for stage in plan.stages]
        return None if None in flags else all(flags)

    def _evaluate_member(
        self,
        document: WorkflowDocument,
        plan: _Plan,
        instrument_key: str,
        bars: Sequence[Observation],
        context: dict,
        as_of: datetime,
        others: dict,
    ) -> MemberResult:
        latest = bars[-1]
        last = len(bars) - 1
        as_of_day = bar_session_date(as_of)
        series = self._series(plan, instrument_key, bars, others, as_of_day)
        change_pct, turnover = self._stored_fields(bars, last)
        values = {
            "close": _finite(getattr(latest, "close", None)),
            "open": _finite(getattr(latest, "open", None)),
            "high": _finite(getattr(latest, "high", None)),
            "low": _finite(getattr(latest, "low", None)),
            "volume": _finite(getattr(latest, "volume", None)),
            "candle_ts": self._ts(latest).isoformat() if self._ts(latest) else None,
        }
        if getattr(latest, "received_at", None) is not None:
            values["so_far"] = latest.received_at.isoformat()
        if plan.uses_weekly:
            weekly = self._weekly_change(bars, as_of_day)
            if weekly is not None:
                values["weekly_close_dates"], values["weekly_change_pct"] = weekly
        values["change_pct"] = change_pct
        values["turnover"] = turnover
        for meta_key in ("fundamentals.acquired_at", "fundamentals.as_of_date"):
            if context.get(meta_key) is not None:
                values[meta_key] = context[meta_key]

        if plan.terminal is None:
            return MemberResult(instrument_key, None, "no_pipeline_stage", values)

        points = self._points(bars, series, context, len(bars) - plan.depth)
        matched = self._matches(plan, points)
        if matched is None:
            if _uses_fundamentals(document, plan.terminal) and not any(
                str(k).startswith("fundamentals.") for k in context
            ):
                reason = "fundamentals_unknown"
            elif uses_events(document) and not any(str(k).startswith("event.") for k in context):
                reason = "company_dates_unknown"
            elif any(
                point.features.get(spec.feature_id) is None
                for point in points for spec in plan.specs if spec.function in DELIVERY
            ):
                reason = "delivery_unknown"
            elif len(bars) < plan.depth or any(
                point.features.get(spec.feature_id) is None for point in points for spec in plan.specs
            ):
                reason = "insufficient_history"
            else:
                reason = "condition_unknown"
            return MemberResult(instrument_key, None, reason, values)

        values["matched"] = bool(matched)
        if not matched:
            return MemberResult(instrument_key, False, "condition_filter", values)
        values["checks"] = _checks(plan, points)

        screener = document.screener
        if screener is not None and screener.rank is not None:
            score = self._score(screener.rank.by, latest, context, points[-1].features)
            if score is None:
                return MemberResult(instrument_key, True, "rank_value_missing", values)
            values["score"] = score
            return MemberResult(instrument_key, True, None, values, score=score, passed=True)
        return MemberResult(instrument_key, True, None, values, passed=True)

    @staticmethod
    def _score(operand: Operand, obs: Observation, context: dict, features: dict) -> Optional[float]:
        value = _predicates._resolve_operand(operand, obs, context, features)
        return _finite(value)

    # ------------------------------------------------------------------
    def _rank(self, results: List[MemberResult], rank_spec, top_n: Optional[int]) -> None:
        """Deterministic ranking: null scores never rank; ties break by
        stable instrument identity ascending regardless of direction."""
        candidates = [r for r in results if r.passed and r.score is not None]
        reverse = rank_spec.direction == "desc"
        candidates.sort(key=lambda r: (-(r.score) if reverse else r.score, r.instrument_key))
        limit = top_n if top_n is not None else len(candidates)
        for position, member in enumerate(candidates, start=1):
            member.rank = position
            if position <= limit:
                member.passed = True
            else:
                member.passed = False
                member.exclusion_reason = "beyond_top_n"


def _uses_fundamentals(document: WorkflowDocument, terminal) -> bool:
    from backend.workflows.registry import stage_uses_fundamentals

    if terminal is None:
        return False
    chain = [terminal, *stage_chain(document, terminal.id)]
    return any(stage_uses_fundamentals(stage) for stage in chain)


def _summary(entries: Sequence[dict], ahead: int) -> dict:
    """Average outcome ``ahead`` sessions later, over the matches that have one."""
    rows = [entry["after"][str(ahead)] for entry in entries if str(ahead) in entry["after"]]
    returns = sorted(row["return_pct"] for row in rows)
    paired = [(row["return_pct"], row["nifty_pct"]) for row in rows if "nifty_pct" in row]
    count = len(returns)
    return {
        "sessions": ahead,
        "matches": count,
        "average_pct": sum(returns) / count if count else None,
        "median_pct": (returns[(count - 1) // 2] + returns[count // 2]) / 2 if count else None,
        "rose_pct": 100.0 * sum(value > 0 for value in returns) / count if count else None,
        "nifty_average_pct": sum(index for _, index in paired) / len(paired) if paired else None,
        "beat_nifty_pct": 100.0 * sum(own > index for own, index in paired) / len(paired) if paired else None,
    }


def _checks(plan: _Plan, points: Sequence[ScanPoint], size: str = "day") -> List[dict]:
    """Why a stock matched: each rule in words with the values that were used."""
    rows = []
    with candle_words(size):
        for stage in plan.stages:
            for group, cond, met, value, level, point in _predicates.scan_checks(stage, points):
                row = {"rule": describe_condition(cond), "name": describe_value(cond.left), "met": met, "value": value}
                if size != "day":
                    row["candles"] = size
                if value is not None:
                    row["shown"] = describe_reading(cond, value)
                if group == "not_conditions":
                    row["unwanted"] = True
                if cond.right.kind != "value":
                    row["against"], row["limit"] = describe_value(cond.right), level
                if point is not points[-1]:
                    row["on"] = bar_session_date(point.obs.ts).isoformat() if size == "day" else point.obs.ts.isoformat()
                rows.append(row)
    return rows
