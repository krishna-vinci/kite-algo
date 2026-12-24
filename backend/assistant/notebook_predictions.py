"""Score explicit NIFTY close checks locally, separately from trade outcomes."""

from datetime import datetime, timedelta
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import text

from backend.market.market_hours import IST


def _hours(db, start, end):
    rows = db.execute(
        text("""
        SELECT session_date, session_type, closes_at FROM exchange_calendar_sessions
        WHERE exchange='NSE' AND segment='CM' AND verified
          AND calendar_version=(SELECT MAX(calendar_version)
            FROM exchange_calendar_source_documents WHERE exchange='NSE' AND segment='CM')
          AND session_date BETWEEN :start AND :end
    """),
        dict(start=start, end=end),
    )
    return {day: (kind, close) for day, kind, close in rows}


def _close(hours, day):
    kind, close = hours.get(day, (None, None))
    if close and kind in ("REGULAR", "SPECIAL"):
        return datetime.combine(day, close, IST)


def validate(db, day, now):
    if day == now.astimezone(IST).date():
        close = _close(_hours(db, day, day), day)
        if close and now < close:
            return
    raise HTTPException(422, "Set a range for today before a verified NSE close.")


def _prices(db, hours, start, end, now):
    rows = db.execute(
        text("""
        SELECT (ts AT TIME ZONE 'Asia/Kolkata')::date AS day, close, updated_at
        FROM historical_candles
        WHERE instrument_token=(SELECT instrument_token FROM kite_indices
            WHERE exchange='NSE' AND UPPER(tradingsymbol)='NIFTY 50'
            ORDER BY last_updated DESC NULLS LAST LIMIT 1)
          AND interval='day' AND updated_at <= :now
          AND ts >= (CAST(:start AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')
          AND ts < ((CAST(:end AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')
        ORDER BY updated_at, ts
    """),
        dict(start=start, end=end, now=now),
    )
    prices = {}
    for day, value, updated in rows:
        close = _close(hours, day)
        if close and updated >= close and value is not None:
            price = Decimal(str(value))
            if price.is_finite() and price > 0:
                prices[day] = price
    return prices


def scores(db, rows, now):
    checks = [r for r in rows if r.get("range_pct") is not None]
    if not checks:
        return {}
    start = min(r["day"] for r in checks) - timedelta(days=30)
    end = max(r["day"] for r in checks)
    hours = _hours(db, start, end)
    prices = (
        _prices(db, hours, start, end, now)
        if any(
            close and close <= now
            for close in (_close(hours, r["day"]) for r in checks)
        )
        else {}
    )
    results = {}
    for r in checks:
        day = r["day"]
        limit = Decimal(r["range_pct"])
        score = results[r["id"]] = dict(
            range_pct=float(limit),
            previous_day=None,
            move_pct=None,
            status="pending",
            reason=None,
        )
        close = _close(hours, day)
        created = r["created_at"]
        if not close or created >= close or created.astimezone(IST).date() != day:
            score["reason"] = "Could not verify a pre-close check."
            continue
        previous = day - timedelta(days=1)
        while hours.get(previous) == ("HOLIDAY", None):
            previous -= timedelta(days=1)
        if not _close(hours, previous):
            score["reason"] = "Previous trading session unverified."
            continue
        score["previous_day"] = previous.isoformat()
        if now < close:
            score["reason"] = "Waiting for the NSE close."
        elif previous not in prices or day not in prices:
            score["reason"] = "Waiting for both verified NIFTY 50 closes."
        else:
            base = prices[previous]
            change = (prices[day] - base) * 100
            score.update(
                move_pct=float(change / base),
                status="met" if abs(change) <= limit * base else "missed",
            )
    return results
