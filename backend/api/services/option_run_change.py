"""What changed an open option run's P&L recently, from marks already on record.

Read-only. It compares two recorded marks of one run and, only when the evidence
allows, estimates the part the underlying's move explains. Time decay and
volatility are never split: their history is not recorded.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Any, Optional

from sqlalchemy import text

from backend.api.schemas.strategy_option_runs import (
    OptionRunChangeEstimateResponse,
    OptionRunChangeResponse,
    OptionRunGreeksResponse,
)

logger = logging.getLogger(__name__)

WINDOW = timedelta(hours=1)
MIN_WINDOW = timedelta(minutes=5)
#: Current Greeks only describe a mark taken about now.
MARK_MAX_AGE = timedelta(seconds=60)
#: The P&L and index marks can be recorded as separate rows.
INDEX_MAX_GAP = timedelta(seconds=10)
#: Beyond this move, one set of Greeks is too rough an estimate.
MAX_MOVE_FRACTION = 0.005

# Each read seeks the (option_run_id, observed_at) primary key and stops at one row.
_LATEST = """
    SELECT observed_at, mtm FROM public.journal_v3_protection_observations
    WHERE option_run_id = :run AND observed_at <= :until AND mtm IS NOT NULL
    ORDER BY observed_at DESC LIMIT 1
"""
_EARLIEST = """
    SELECT observed_at, mtm FROM public.journal_v3_protection_observations
    WHERE option_run_id = :run AND observed_at >= :since AND observed_at <= :until AND mtm IS NOT NULL
    ORDER BY observed_at LIMIT 1
"""
_INDEX = """
    SELECT index_ltp FROM public.journal_v3_protection_observations
    WHERE option_run_id = :run AND observed_at >= :since AND observed_at <= :until AND index_ltp IS NOT NULL
    ORDER BY observed_at DESC LIMIT 1
"""


def _time(value: Any) -> Optional[datetime]:
    """An aware time, or ``None``. A time without a zone is not guessed at."""
    try:
        value = datetime.fromisoformat(value) if isinstance(value, str) else value
        return value.astimezone(timezone.utc) if value.tzinfo else None
    except (AttributeError, TypeError, ValueError):
        return None


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _mark(db: Any, query: str, params: dict) -> Optional[tuple[datetime, float]]:
    row = db.execute(text(query), params).first()
    at, mtm = (_time(row[0]), _number(row[1])) if row else (None, None)
    return None if at is None or mtm is None else (at, mtm)


def _index_at(db: Any, run_id: str, at: datetime) -> Optional[float]:
    row = db.execute(text(_INDEX), {
        "run": run_id, "since": at - INDEX_MAX_GAP, "until": at + INDEX_MAX_GAP,
    }).first()
    price = _number(row[0]) if row else None
    return price if price is not None and price > 0 else None


def _estimate_blocker(run, greeks, start, end, index_from, index_to, now) -> str:
    """Why the underlying's share cannot be estimated, or an empty string."""
    fills = [_time(trade.get("recorded_at")) for trade in run.trades]
    if not fills or None in fills:
        return "fill_times_unknown"
    if max(fills) >= start:
        return "fills_in_window"
    if run.status != "entered" or run.pending_legs or run.failed_legs:
        return "orders_in_progress"
    if now - end > MARK_MAX_AGE:
        return "mark_stale"
    if not greeks.available or greeks.delta is None or greeks.gamma is None:
        return "greeks_unavailable"
    if index_from is None or index_to is None:
        return "index_missing"
    if abs(index_to - index_from) > MAX_MOVE_FRACTION * index_from:
        return "move_too_large"
    return ""


def recent_change(
    session_factory: Any, run: Any, greeks: OptionRunGreeksResponse, *, now: datetime
) -> OptionRunChangeResponse:
    """The run's P&L change over up to an hour before its last recorded mark."""
    if run is None:
        return OptionRunChangeResponse(reason="option_run_unreadable")
    run_id = str(run.strategy_run_id)
    try:
        with session_factory() as db:
            last = _mark(db, _LATEST, {"run": run_id, "until": now})
            if last is None:
                return OptionRunChangeResponse(reason="no_recorded_marks")
            end, mtm_to = last
            first = _mark(db, _EARLIEST, {"run": run_id, "since": end - WINDOW, "until": end})
            if first is None or end - first[0] < MIN_WINDOW:
                return OptionRunChangeResponse(reason="too_little_history", to_at=end, mtm_to=mtm_to)
            start, mtm_from = first
            index_from, index_to = _index_at(db, run_id, start), _index_at(db, run_id, end)
    except Exception:  # noqa: BLE001 - unreadable marks are not "no change"
        logger.exception("option_run_marks_read_failed", extra={"option_run_id": run_id})
        return OptionRunChangeResponse(reason="marks_unreadable")

    change = mtm_to - mtm_from
    move = None if index_from is None or index_to is None else index_to - index_from
    blocker = _estimate_blocker(run, greeks, start, end, index_from, index_to, now)
    estimate = None
    if not blocker:
        # The Greeks are read at the END of the window, so the gamma term is subtracted.
        underlying = greeks.delta * move - 0.5 * greeks.gamma * move**2
        estimate = OptionRunChangeEstimateResponse(
            underlying=round(underlying, 2), remainder=round(change - underlying, 2)
        )
    return OptionRunChangeResponse(
        available=True,
        from_at=start,
        to_at=end,
        stale=now - end > MARK_MAX_AGE,
        mtm_from=mtm_from,
        mtm_to=mtm_to,
        mtm_change=round(change, 2),
        index_change=None if move is None else round(move, 2),
        estimate=estimate,
        estimate_reason=blocker,
    )
