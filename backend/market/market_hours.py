"""Is the NSE cash market open? Uses the imported exchange calendar, weekday hours as fallback."""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta, timezone

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
OPEN_TTL_SECONDS = 5
OFF_HOURS_TTL_SECONDS = 600

_session_cache: dict[date, tuple[datetime, datetime] | None] = {}


def _load_session(day: date) -> tuple[datetime, datetime] | None:
    from backend.app.database import get_db_connection
    from backend.broker_api.market.exchange_calendar import get_calendar_sessions

    conn = get_db_connection()
    try:
        calendar = get_calendar_sessions(conn, exchange="NSE", segment="CM", from_date=day, to_date=day)
    finally:
        conn.close()
    session = calendar["sessions"][0]
    if not session.get("opens_at") or not session.get("closes_at"):
        return None  # holiday
    return datetime.fromisoformat(session["opens_at"]), datetime.fromisoformat(session["closes_at"])


def _fallback_session(day: date) -> tuple[datetime, datetime] | None:
    if day.weekday() >= 5:
        return None
    return datetime.combine(day, time(9, 15), IST), datetime.combine(day, time(15, 30), IST)


async def is_market_open(now: datetime | None = None) -> bool:
    now = (now or datetime.now(IST)).astimezone(IST)
    day = now.date()
    if day not in _session_cache:
        try:
            _session_cache.clear()
            _session_cache[day] = await asyncio.to_thread(_load_session, day)
        except Exception:  # noqa: BLE001 - calendar missing: fall back to weekday hours
            logger.debug("exchange calendar unavailable; using weekday hours", exc_info=True)
            _session_cache.clear()
            _session_cache[day] = _fallback_session(day)
    session = _session_cache[day]
    return session is not None and session[0] <= now <= session[1]


async def live_ttl(deps, open_ttl: float = OPEN_TTL_SECONDS) -> float:
    """Short TTL while the market is open, ten minutes otherwise."""
    return open_ttl if await deps.is_market_open() else OFF_HOURS_TTL_SECONDS
