"""Trading-time questions a rule needs answered: opens, closes and shut days."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from backend.alerts.engine import _parse_dt
from backend.alerts.market_stream import SESSION_WINDOWS
from backend.strategies.market_session import (
    is_calendar_backed_exchange,
    session_window,
    verified_session_window,
)
from backend.workflows.watch import WATCH_EXCHANGES

__all__ = ["closed_on", "is_session_break", "market_hours", "watching_since_open", "weekend"]

IST = ZoneInfo("Asia/Kolkata")

#: ``closed(exchange, day)``: True only when the market is known to be shut.
ClosedDay = Callable[[str, date], bool]


def _venue(exchange: Any) -> str:
    """A calculated number keeps the hours of the contracts it is made of."""
    name = str(exchange or "").strip().upper()
    return "NFO" if name in WATCH_EXCHANGES else name


def to_ist(moment: datetime) -> datetime:
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)
    return aware.astimezone(IST)


def market_hours(exchange: str, day: date) -> tuple:
    """Usual open and close (IST) of an exchange on ``day``."""
    exchange = _venue(exchange)
    if exchange in ("CDS", "BCD"):
        return SESSION_WINDOWS[exchange]
    return session_window(exchange, day)


def weekend(exchange: str, day: date) -> bool:
    return day.weekday() >= 5


def closed_on(exchange: str, day: date) -> bool:
    """Whether the imported calendar says the market is shut on ``day``.

    A day the NSE calendar cannot answer for is not called shut. Exchanges
    without an imported calendar are known to be shut only at weekends.
    """
    exchange = _venue(exchange)
    try:
        return verified_session_window(exchange, day) is None
    except Exception:
        return not is_calendar_backed_exchange(exchange) and weekend(exchange, day)


def is_session_break(
    exchange: str, previous: datetime, current: datetime, bar_seconds: int, closed: ClosedDay
) -> bool:
    """Whether two bars are neighbours with only shut hours between them.

    True for the last bar of one session and the first bar of the next. False
    when a bar that should exist is missing, which is a real hole in the data.
    """
    last, first = to_ist(previous), to_ist(current)
    if first.date() <= last.date():
        return False
    day = last.date() + timedelta(days=1)
    while day < first.date():
        if not closed(exchange, day):
            return False
        day += timedelta(days=1)
    if bar_seconds >= 86400:
        return True
    bar = timedelta(seconds=bar_seconds)
    closes = datetime.combine(last.date(), market_hours(exchange, last.date())[1], tzinfo=IST)
    opens = datetime.combine(first.date(), market_hours(exchange, first.date())[0], tzinfo=IST)
    return last + bar >= closes and first - opens < bar


def watching_since_open(sub: Any, at: datetime) -> bool:
    """Whether this alert was already on when ``at``'s trading day opened."""
    config = getattr(sub, "config", None) or {}
    starts = [_parse_dt(config.get("watching_since")), getattr(sub, "created_at", None)]
    known = [to_ist(moment) for moment in starts if moment is not None]
    if not known:
        return False
    day = to_ist(at).date()
    opens = datetime.combine(day, market_hours(sub.instrument_exchange, day)[0], tzinfo=IST)
    return max(known) < opens
