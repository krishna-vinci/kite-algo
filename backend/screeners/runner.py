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
from backend.workflows.feature_engine import FeatureEngine
from backend.workflows.feature_planner import build_subscription_plan, stage_chain
from backend.workflows.models import Operand, WorkflowDocument

logger = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")
__all__ = [
    "ScreenerPipeline",
    "MemberResult",
    "compute_screener_bucket",
]

DEFAULT_WINDOW_BARS = 120
_DEFAULT_WINDOW_BARS = DEFAULT_WINDOW_BARS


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
    ) -> None:
        self.candle_history = candle_history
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
        terminal = self._terminal_stage(document)
        session = str(getattr(document, "session", "") or "")
        universe_members = [str(m) for m in members]
        if member_limit is not None:
            universe_members = sorted(universe_members)[: int(member_limit)]
        expected = len(universe_members)

        warming = None
        if self.warmer is not None and universe_members:
            try:
                warming = self.warmer.ensure_members(
                    universe_members, session=session, as_of=as_of
                )
            except Exception:  # warming must never fail the run
                logger.exception("screener candle warming failed")
                warming = None

        results: List[MemberResult] = []
        candle_max_ts: Optional[datetime] = None
        candle_dates = set()
        rank = document.screener.rank if document.screener else None
        uses_weekly = bool(rank and rank.by.name == "weekly_change_pct") or any(
            operand and operand.name == "weekly_change_pct"
            for stage in document.stages
            for condition in (*stage.conditions, *stage.any_conditions, *stage.not_conditions)
            for operand in (condition.left, condition.right)
        )
        forming_excluded = 0
        # One calendar read for the whole scan. A missing close must not turn
        # observations several sessions apart into a one-day move or cross.
        calendar = getattr(self.candle_history, "completed_nse_days", None)
        days = calendar(as_of, self.window_bars) if session == "nse_equity" and calendar else None

        for key in universe_members:
            bars, dropped_forming = self._bars(key, as_of, session=session, days=days)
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
                        exclusion_reason="no_data",
                        values={"expected_bars": self.window_bars},
                    )
                )
                continue
            context = dict(context_loader(key) or {}) if context_loader is not None else {}
            result = self._evaluate_member(document, terminal, key, bars, context, as_of, uses_weekly)
            results.append(result)

        if terminal is not None and document.screener is not None and document.screener.rank is not None:
            self._rank(results, document.screener.rank, document.screener.top_n)

        evaluated = sum(1 for r in results if r.exclusion_reason != "no_data")
        unavailable = expected - evaluated
        unknown_conditions = sum(1 for r in results if r.exclusion_reason in ("insufficient_history", "condition_unknown", "fundamentals_unknown"))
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
    def _bars(
        self, instrument_key: str, as_of: datetime, *, session: str = "", days=None
    ) -> tuple[List[Observation], int]:
        """Bars a run may consume, and how many were dropped as still forming.

        Coherent cutoff: no candle at/after the as-of instant, so a run never
        consumes future data whatever its bucket time is. For feed-driven
        sessions (MCX, currency) the schedule is anchored to the NSE calendar,
        so a bucket can fire mid-session; that session's daily bar is dropped
        until the exchange has closed and the provider row has settled
        (``applies_daily_finality``). For NSE equities, use consecutive sessions
        ending at the last verified close, including on manual intraday runs.
        """
        recent = self.candle_history.recent_bars(instrument_key, "day", self.window_bars)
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
        return consumed, forming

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

    def _prior_point(
        self, bars: Sequence[Observation], index: int, computed: dict, uses_weekly: bool
    ) -> ScanPoint:
        """An earlier bar as it stood then, using no later data.

        Fundamentals are left out: only the latest snapshot is stored, so its
        value on an earlier bar is unknown.
        """
        features = dict(computed)
        features["field:change_pct"], features["field:turnover"] = self._stored_fields(bars, index)
        if uses_weekly:
            weekly = self._weekly_change(bars[: index + 1], bar_session_date(bars[index].ts))
            if weekly is not None:
                features["field:weekly_change_pct"] = weekly[1]
        return ScanPoint(bars[index], self._previous_levels(bars, index), features)

    def _evaluate_member(
        self,
        document: WorkflowDocument,
        terminal,
        instrument_key: str,
        bars: Sequence[Observation],
        context: dict,
        as_of: datetime,
        uses_weekly: bool,
    ) -> MemberResult:
        latest = bars[-1]
        engine = FeatureEngine()
        features: Dict[str, Any] = {}
        layers: List = []
        bar_features: List[dict] = []
        depth = 1
        if terminal is not None:
            plan = build_subscription_plan(document, terminal.id)
            for timeframe, spec in plan.specs:
                engine.declare(instrument_key, timeframe, spec)
            # Each result only covers the bars fed so far, so it is also the
            # point-in-time value the earlier bars are compared with.
            bar_features = [engine.on_bar(instrument_key, "day", bar) for bar in bars]
            for timeframe in plan.feature_timeframes:
                snapshot = engine.snapshot(instrument_key, timeframe)
                for feature_id, value in snapshot.items():
                    features.setdefault(feature_id, value)
                for name, value in engine.field_snapshot(instrument_key, timeframe).items():
                    features.setdefault(name, value)
            for ancestor, _tf in plan.layers:
                layers.append((ancestor, None))
            depth = max(scan_depth(stage) for stage in (terminal, *(a for a, _ in layers)))

        values = {
            "close": _finite(getattr(latest, "close", None)),
            "open": _finite(getattr(latest, "open", None)),
            "high": _finite(getattr(latest, "high", None)),
            "low": _finite(getattr(latest, "low", None)),
            "volume": _finite(getattr(latest, "volume", None)),
            "candle_ts": self._ts(latest).isoformat() if self._ts(latest) else None,
        }
        change_pct, turnover = self._stored_fields(bars, len(bars) - 1)
        if change_pct is not None:
            features.setdefault("field:change_pct", change_pct)
        if turnover is not None:
            features.setdefault("field:turnover", turnover)
        if uses_weekly:
            weekly = self._weekly_change(bars, bar_session_date(as_of))
            if weekly is not None:
                values["weekly_close_dates"], values["weekly_change_pct"] = weekly
                features["field:weekly_change_pct"] = values["weekly_change_pct"]
        values["change_pct"] = change_pct
        values["turnover"] = turnover
        for meta_key in ("fundamentals.acquired_at", "fundamentals.as_of_date"):
            if context.get(meta_key) is not None:
                values[meta_key] = context[meta_key]

        if terminal is None:
            return MemberResult(instrument_key, None, "no_pipeline_stage", values)

        last = len(bars) - 1
        points = [
            self._prior_point(bars, index, bar_features[index], uses_weekly)
            for index in range(max(0, len(bars) - depth), last)
        ]
        points.append(
            ScanPoint(latest, {**context, **self._previous_levels(bars, last)}, features)
        )
        matched = evaluate_scan_stage(terminal, points)
        for ancestor, _ancestor_features in layers:
            ancestor_matched = evaluate_scan_stage(ancestor, points)
            if matched is None or ancestor_matched is None:
                matched = None  # unknown propagates through the layer AND
            else:
                matched = bool(matched and ancestor_matched)
        if matched is None:
            if _uses_fundamentals(document, terminal) and not any(
                str(k).startswith("fundamentals.") for k in context
            ):
                reason = "fundamentals_unknown"
            elif len(bars) < depth or any(
                value is None
                for point in points
                for feature_id, value in point.features.items()
                if not str(feature_id).startswith("field:")
            ):
                reason = "insufficient_history"
            else:
                reason = "condition_unknown"
            return MemberResult(instrument_key, None, reason, values)

        values["matched"] = bool(matched)
        if not matched:
            return MemberResult(instrument_key, False, "condition_filter", values)

        screener = document.screener
        if screener is not None and screener.rank is not None:
            score = self._score(screener.rank.by, latest, context, features)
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
