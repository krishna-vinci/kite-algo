"""Material changes between the last two verified NIFTY closes, one section at a time."""

from datetime import timedelta
from math import isfinite

from sqlalchemy import text

from backend.assistant import briefs

SECTIONS = ("breadth", "leaders", "low40")
SIZE = 50
STEP = 5  # Net change in advancing stocks that counts as material.
WINDOW = "30"
SHOWN = 10


def previous(factory, day, now):
    """The report recorded for the session just before day, never an older one."""
    with factory() as db:
        rows = db.execute(
            text("""
            SELECT session_date, verified, opens_at, closes_at
            FROM exchange_calendar_sessions
            WHERE exchange='NSE' AND segment='CM' AND session_date < :day
              AND calendar_version=(
                  SELECT max(calendar_version) FROM exchange_calendar_source_documents
                  WHERE exchange='NSE' AND segment='CM' AND imported_at <= :now)
            ORDER BY session_date DESC LIMIT 15
        """),
            dict(day=day, now=now),
        ).all()
        session, expected = None, day
        for row in rows:
            expected -= timedelta(days=1)
            opened, closed = row.opens_at is not None, row.closes_at is not None
            if row.session_date != expected or not row.verified or opened != closed:
                break
            if opened:
                session = row.session_date
                break
        if session is None:
            raise ValueError("The previous session could not be verified.")
        report = db.scalar(
            text("""
            SELECT report FROM assistant_daily_briefs
            WHERE session_date=:session AND calculation_version=:version
        """),
            dict(session=session, version=briefs.VERSION),
        )
    if not isinstance(report, dict) or report.get("as_of") != session.isoformat():
        raise ValueError(f"No close report was recorded for {session}.")
    return report


def _values(report, key, valid):
    values = {m["symbol"]: m[key] for m in report["members"]}
    known = sum(valid(value) for value in values.values())
    if not len(values) == known == SIZE:
        raise ValueError(
            f"{known} of {SIZE} stocks are verified at the {report['as_of']} close."
        )
    return values


def _breadth(before, after):
    old, new = (
        _values(report, "advancing", lambda v: type(v) is bool)
        for report in (before, after)
    )
    if old.keys() != new.keys():
        raise ValueError("Index membership changed between the two closes.")
    was, now = sum(old.values()), sum(new.values())
    return abs(now - was) >= STEP, f"Advancing stocks {was} to {now}"


def _ends(report):
    info = report["attribution"][WINDOW]
    if info["status"] != "complete":
        raise ValueError(
            f"{info['covered_sessions']} of {WINDOW} sessions are complete at the {report['as_of']} close."
        )
    return [
        rows[0]["symbol"] if rows else "None"
        for rows in (info["leaders"], info["laggards"])
    ]


def _leaders(before, after):
    old, new = _ends(before), _ends(after)
    detail = ", ".join(
        f"{label} {now}" if was == now else f"{label} {was} to {now}"
        for label, was, now in zip(("Added most", "removed most"), old, new)
    )
    return old != new, detail


def _low40(before, after):
    old, new = (
        _values(
            report,
            "above_low_40d_pct",
            lambda v: type(v) in (int, float) and isfinite(v),
        )
        for report in (before, after)
    )
    was, now = (
        sorted(values, key=lambda symbol: (values[symbol], symbol))[:SHOWN]
        for values in (old, new)
    )
    entered = [symbol for symbol in now if symbol not in was]
    left = [symbol for symbol in was if symbol not in now]
    if not entered:
        return False, f"Same {SHOWN} stocks"
    detail = f"Entered {', '.join(entered)}. Left {', '.join(left)}"
    if old.keys() != new.keys():
        detail += ". Index membership also changed"
    return True, detail


COMPARE = {"breadth": _breadth, "leaders": _leaders, "low40": _low40}


def compare(name, before, after):
    """(changed, detail). Changed is None when either close is incomplete."""
    try:
        return COMPARE[name](before, after)
    except ValueError as exc:
        return None, str(exc)
    except (KeyError, TypeError, IndexError, AttributeError):
        return None, "A close report has incomplete fields."
