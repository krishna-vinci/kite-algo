"""NSE cash market status for market data and alerts. Require verified session hours."""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta, timezone
from time import monotonic

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
OPEN_TTL_SECONDS = 5
OFF_HOURS_TTL_SECONDS = 600

SESSION_TTL_SECONDS = 60
_session_cache: dict[date, tuple[float, tuple[datetime, datetime] | None]] = {}


def _load_session(day: date) -> tuple[datetime, datetime] | None:
    from backend.app.database import get_db_connection
    from backend.broker_api.market.exchange_calendar import get_calendar_sessions

    conn = get_db_connection()
    try:
        calendar = get_calendar_sessions(conn, exchange="NSE", segment="CM", from_date=day, to_date=day)
    finally:
        conn.close()
    session = calendar["sessions"][0]
    if session["session_type"] == "HOLIDAY":
        return None  # holiday
    opens = datetime.combine(day, time.fromisoformat(session["opens_at"]), IST)
    closes = datetime.combine(day, time.fromisoformat(session["closes_at"]), IST)
    return opens, closes


async def is_market_open(now: datetime | None = None) -> bool:
    now = (now or datetime.now(IST)).astimezone(IST)
    day = now.date()
    cached = _session_cache.get(day)
    if cached and cached[0] > monotonic():
        session = cached[1]
    else:
        try:
            session = await asyncio.to_thread(_load_session, day)
            ttl = SESSION_TTL_SECONDS
        except Exception:
            logger.debug("exchange calendar unavailable; treating market as closed", exc_info=True)
            session, ttl = None, OPEN_TTL_SECONDS
        _session_cache.clear()
        _session_cache[day] = (monotonic() + ttl, session)
    return session is not None and session[0] <= now < session[1]


async def live_ttl(deps, open_ttl: float = OPEN_TTL_SECONDS) -> float:
    """Short TTL while the market is open, ten minutes otherwise."""
    return open_ttl if await deps.is_market_open() else OFF_HOURS_TTL_SECONDS
