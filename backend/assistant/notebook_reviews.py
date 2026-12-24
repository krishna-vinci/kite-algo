"""Traceable IST summaries of original notes, never averages of summaries."""

import calendar
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from sqlalchemy import text

from backend.assistant import notebook, notebook_predictions
from backend.market.market_hours import IST


def bounds(day, period):
    if period == "week":
        start = day - timedelta(days=day.weekday())
        return start, start + timedelta(days=6)
    if period == "month":
        return day.replace(day=1), day.replace(
            day=calendar.monthrange(day.year, day.month)[1]
        )
    if period == "year":
        return date(day.year, 1, 1), date(day.year, 12, 31)
    return day, day


def sessions(db, start, end):
    # A single range read using the same latest imported version as get_calendar_sessions.
    return db.execute(
        text("""
        SELECT session_date,session_type,closes_at FROM public.exchange_calendar_sessions
        WHERE exchange='NSE' AND segment='CM' AND verified
          AND calendar_version=(SELECT MAX(calendar_version)
            FROM public.exchange_calendar_source_documents WHERE exchange='NSE' AND segment='CM')
          AND session_date BETWEEN :start AND :end
    """),
        dict(start=start, end=end),
    ).all()


def build(db, owner, day, period, now):
    start, end = bounds(day, period)
    local = now.astimezone(IST)
    until = min(end, local.date())
    if start > until:
        raise HTTPException(422, "Select a period that has already started.")
    rows = (
        db.execute(
            text("""
        SELECT id,day,version,created_at,payload->>'range_pct' AS range_pct,payload->>'title' AS title,payload->'outcomes' AS outcomes,
            payload->'tags' AS tags FROM assistant_notes
        WHERE owner=:owner AND day BETWEEN :start AND :end AND period IS NULL
        ORDER BY day,created_at,id LIMIT 2501
    """),
            dict(owner=owner, start=start, end=until),
        )
        .mappings()
        .all()
    )
    if len(rows) > 2500:
        raise HTTPException(422, "More than 2,500 sources. Choose a shorter period.")
    calendar_rows = sessions(db, start, end)
    hours = [row for row in calendar_rows if row[0] <= until]
    expected = {d for d, kind, _ in hours if kind in ("REGULAR", "SPECIAL")}
    missing = sorted(expected - {r["day"] for r in rows})
    unknown = (until - start).days + 1 - len(hours)
    partial = (
        len(calendar_rows) < (end - start).days + 1
        or any(d > until and kind != "HOLIDAY" for d, kind, _ in calendar_rows)
        or unknown
        or any(
            d == local.date() and close and local.time() < close
            for d, _, close in hours
        )
    )
    lines = [
        f"{len(rows)} notes · {len(expected) - len(missing)}/{len(expected)} verified sessions covered.",
        f"{unknown} dates without verified hours." if unknown else "",
        "Missing sessions · " + ", ".join(map(str, missing)) if missing else "",
    ]
    checks = notebook_predictions.scores(db, rows, now)
    if checks:
        counts = Counter(result["status"] for result in checks.values())
        partial = partial or counts["pending"] > 0
        lines.append(
            f"NIFTY 50 closing ranges · {counts['met']}/{counts['met'] + counts['missed']} "
            f"scored checks met, {counts['pending']} pending."
        )
        misses = 0
        for r in rows:
            score = checks.get(r["id"])
            if score and score["status"] == "missed":
                lines.append(
                    f"Outside range · {r['day']} · {score['move_pct']:+.4f}% "
                    f"against ±{score['range_pct']}%."
                )
                misses += 1
                if misses == 3:
                    break
    for mode, label in (("paper", "Practice"), ("live", "Real money")):
        # A correction supersedes the previous assessment on the same note.
        latest = {}
        pnl = {}
        for r in rows:
            for item in r["outcomes"]:
                if item["mode"] == mode:
                    latest[(r["id"], item["trade_id"])] = item
                    trade = item["trade_id"]
                    if (
                        trade not in pnl
                        or item["created_at"] >= pnl[trade]["created_at"]
                    ):
                        pnl[trade] = item
        if not latest:
            continue
        pnl = {
            trade: Decimal(str(item["net"]))
            for trade, item in pnl.items()
            if item.get("net") is not None
        }
        scored = [v for v in latest.values() if v["met"] is not None]
        met = sum(v["met"] for v in scored)
        lines.append(
            f"{label} · {met}/{len(scored)} user-scored expectations met, "
            f"{len(latest) - len(scored)} unresolved. "
            + (
                f"₹{sum(pnl.values()):,.2f} net across {len(pnl)} distinct closed trades."
                if pnl
                else "No settled P&L."
            )
        )
        for item in [v for v in scored if v["met"] is False][:3]:
            lines.append(f"Exception · {item['strategy']} · {item['definition']}")
    unlinked = sum(not r["outcomes"] for r in rows)
    if unlinked:
        lines.append(f"{unlinked} notes without a linked outcome.")

    tags = Counter(tag for r in rows for tag in sorted(set(r["tags"])))
    repeated = [f"{tag} ({count})" for tag, count in tags.most_common(5) if count > 1]
    if repeated:
        lines.append("Recurring tags · " + ", ".join(repeated))
    title = f"{period.title()} review · {start}" + (" · partial" if partial else "")
    data = notebook.blank(title, "\n".join(filter(None, lines)))
    data["links"] = [
        dict(
            id=r["id"],
            title=r["title"] if len(rows) < 800 else r["title"][:26],
            version=r["version"],
        )
        for r in rows
    ]
    return data


def record(db, owner, key, day, period, now, template=None):
    start, _ = bounds(day, period)
    note_id = uuid5(NAMESPACE_URL, f"research:{owner}:{period}:{start}").hex
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:id,0))"), dict(id=note_id)
    )
    row = (
        db.execute(
            text("""
        SELECT payload,updated_at,version FROM assistant_notes WHERE owner=:owner AND id=:id
    """),
            dict(owner=owner, id=note_id),
        )
        .mappings()
        .first()
    )
    data = build(db, owner, day, period, now)
    if not template and row:
        template = row["payload"].get("template")
    if template:
        data["template"] = template
    if row and row["payload"] == dict(data, subjects=[]):
        db.execute(
            text("""
            INSERT INTO assistant_note_changes(owner,request_id,note_id,changed_at)
            VALUES(:owner,:key,:id,:now)
        """),
            dict(owner=owner, key=key, id=note_id, now=now),
        )
        return note_id
    previous = dict(row) if row else None
    return notebook.save(
        db,
        owner,
        key,
        start,
        data,
        now,
        note_id=note_id,
        period=period,
        previous=previous,
    )
