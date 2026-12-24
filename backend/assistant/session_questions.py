"""Exact NSE cash calendar questions, answered only from the verified imported calendar."""

import asyncio
from datetime import date, datetime, time, timedelta
import re

from backend.market.market_hours import IST

NEXT_DAYS = 14
_NSE = r"(?:the )?(?:nse(?: cash)?(?: market)?|(?:stock )?market)"
_DAY = r"(?:on |for )?(?P<day>today|tomorrow|[0-9]{4}-[0-9]{2}-[0-9]{2})"
# The whole question must fit. Live status, other markets and other dates keep their route.
_QUESTIONS = [
    re.compile(pattern, re.I)
    for pattern in (
        rf"(?:is|will) {_NSE} (?:be )?(?:open|closed) {_DAY}",
        rf"is {_DAY} an? (?:nse|(?:nse |stock )?market) holiday",
        rf"is {_DAY} an? (?:nse )?trading day",
        rf"(?:what are )?(?:the )?(?:nse|market) (?:trading )?(?:hours|timings) {_DAY}",
        r"(?:when is )?(?:the )?next nse (?:cash )?(?:trading )?session",
    )
]


def wanted(text):
    """'today', 'tomorrow', an ISO date or 'next' for an exact calendar question, else None."""
    text = " ".join(text.split()).rstrip("?.! ")
    for question in _QUESTIONS:
        if match := question.fullmatch(text):
            return match.groupdict().get("day", "next").lower()
    return None


def _read(conn, first, last):
    """One read of every day from first to last. Refuse a reply about anything else."""
    from backend.broker_api.market.exchange_calendar import get_calendar_sessions

    found = get_calendar_sessions(conn, exchange="NSE", segment="CM", from_date=first, to_date=last)
    expected = [(first + timedelta(days=n)).isoformat() for n in range((last - first).days + 1)]
    if (found["exchange"], found["segment"]) != ("NSE", "CM") or [
        session["session_date"] for session in found["sessions"]
    ] != expected:
        raise ValueError("Unexpected calendar reply")
    return found


def _opens(session):
    """The opening time, or None for a verified day without a session. Refuse anything unclear."""
    kind, hours = session["session_type"], (session["opens_at"], session["closes_at"])
    if session["verified"] is True:
        if kind == "HOLIDAY" and hours == (None, None):
            return None
        if kind in ("REGULAR", "SPECIAL"):
            opens, closes = map(time.fromisoformat, hours)
            if opens < closes:
                return opens
    raise ValueError("Malformed calendar session")


def _find(days, after=None):
    """The first day, or the first session opening after a time. No session if a day is unverified."""
    from backend.app.database import get_db_connection
    from backend.broker_api.market.exchange_calendar import CalendarUnavailable

    conn = get_db_connection()
    try:
        try:
            whole = _read(conn, days[0], days[-1])
        except CalendarUnavailable:
            if len(days) == 1:
                return days[0], None, None
            # A range fails as a whole, for example before next year is imported.
            # Read day by day instead, and stop at the first gap.
            whole = None
        for n, day in enumerate(days):
            try:
                found = whole or _read(conn, day, day)
            except CalendarUnavailable:
                return day, None, None
            session = found["sessions"][n if whole else 0]
            opens = _opens(session)
            if after is None or (opens is not None and datetime.combine(day, opens, IST) > after):
                return day, session, found["source_as_of"]
    finally:
        conn.close()
    return None, None, None


async def lookup(question, now):
    now = now.astimezone(IST)
    upcoming = question == "next"
    if upcoming:
        days = [now.date() + timedelta(days=n) for n in range(NEXT_DAYS)]
    elif question in ("today", "tomorrow"):
        days = [now.date() + timedelta(days=question == "tomorrow")]
    else:
        try:
            days = [date.fromisoformat(question)]
        except ValueError:
            return dict(answer=f"{question} is not a valid date. Use YYYY-MM-DD.")
    try:
        day, session, as_of = await asyncio.to_thread(_find, days, now if upcoming else None)
    except Exception:
        return dict(answer="The NSE cash calendar could not be read. Nothing was checked.")
    if day is None:
        return dict(answer=f"The verified NSE cash calendar has no session opening in the next {NEXT_DAYS} days.")
    name = f"{day:%a} {day.day} {day:%b %Y}"
    if session is None:
        gap = "the next session" if upcoming else "whether it is a trading day"
        return dict(answer=f"No verified NSE cash calendar entry for {name}, so I can’t confirm {gap}.")
    if session["session_type"] == "HOLIDAY":
        reason = "weekend" if day.weekday() >= 5 else "market holiday"
        answer, value = f"NSE cash has no session on {name} ({reason}).", f"No session, {reason}"
    else:
        kind = session["session_type"].lower()
        value = f"{kind.capitalize()} session, {session['opens_at'][:5]} to {session['closes_at'][:5]} IST"
        answer = (
            f"The next NSE cash session opens on {name}. {value}."
            if upcoming
            else f"NSE cash schedule for {name}: {value}."
        )
    return dict(
        answer=answer + " Scheduled calendar only, not live market status.",
        card=dict(
            title="NSE cash calendar",
            source="Imported official NSE calendar",
            as_of=as_of,
            rows=[dict(label=name, value=value)],
            warnings=[],
        ),
    )
