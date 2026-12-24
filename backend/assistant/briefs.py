"""One NIFTY calculation for Ask, scheduled reports and close observations."""

import asyncio
from datetime import datetime, timedelta
import json
import logging

from sqlalchemy import text

from backend.assistant import evidence, market_context, market_history, newsy, store, watches
from backend.assistant.nifty_report import build_nifty_report
from backend.market import calendar, movers
from backend.market.market_hours import IST

log = logging.getLogger(__name__)
VERSION = 2


def calculate(factory, now):
    with factory() as db:
        session = market_history.last_completed(db, now)
        day = now.astimezone(IST).date()
        verified = db.scalar(
            text("""
            SELECT count(*) FROM exchange_calendar_sessions
            WHERE exchange='NSE' AND segment='CM' AND session_date BETWEEN :start AND :day
              AND verified AND calendar_version=(
                  SELECT max(calendar_version) FROM exchange_calendar_source_documents
                  WHERE exchange='NSE' AND segment='CM' AND imported_at <= :now)
        """),
            dict(start=session, day=day, now=now),
        )
        if verified != (day - session).days + 1:
            raise ValueError("Calendar coverage is incomplete")
        inputs = market_history.load_history(db, as_of=now, session=session)
    report = build_nifty_report(**inputs)
    if not report["members"]:
        raise ValueError(
            "No complete, fresh NIFTY membership observed before the session"
        )
    report.update(
        observed_at=now.isoformat(),
        calculation_version=VERSION,
        pending_close=session == day
        and (
            report["index_close"] is None
            or sum(r["close"] is not None for r in report["members"]) < 50
        )
        and now.astimezone(IST).hour < 22,
    )
    return report


def summary(report):
    known = report["breadth"]["qualified"]
    index = report["index_change_pct"]
    breadth = report["breadth"]["advancing"]
    lead = f"NIFTY 50 · {report['as_of']} close"
    if index is not None:
        lead += f" · {index:+.2f}%"
    if breadth["known"]:
        lead += f" · {breadth['count']}/{breadth['known']} advancing"
    if not known["known"]:
        return lead + ". Checklist unavailable for all 50 stocks."
    result = (
        lead
        + f". {known['count']} meet the checklist among {known['known']} assessed. "
        f"{50 - known['known']} unknown."
    )
    # The checklist uses earnings recorded up to the run, which can be days after the close.
    if report.get("observed_at"):
        read = datetime.fromisoformat(report["observed_at"]).astimezone(IST)
        result += f" Prices are from that close. Earnings are as recorded by {read:%d %b %Y %H:%M} IST."
    return result


def capture_close(factory, now):
    day = now.astimezone(IST).date()
    with factory() as db:
        due = db.scalar(
            text("""
            SELECT EXISTS (SELECT 1 FROM exchange_calendar_sessions
            WHERE session_date=:day AND exchange='NSE' AND segment='CM' AND verified
              AND calendar_version=(SELECT max(calendar_version) FROM exchange_calendar_source_documents
                  WHERE exchange='NSE' AND segment='CM' AND imported_at <= :now)
              AND (session_date + closes_at) AT TIME ZONE 'Asia/Kolkata' <= :cutoff
              AND NOT EXISTS (SELECT 1 FROM assistant_daily_briefs WHERE session_date=:day))
        """),
            dict(day=day, now=now, cutoff=now - timedelta(minutes=15)),
        )
    if not due:
        return
    report = calculate(factory, now)
    # Wait for final daily bars. Preserve explicit partial coverage late in the day.
    if report["as_of"] != day.isoformat() or report["pending_close"]:
        return
    with factory.begin() as db:
        db.execute(
            text("""
            INSERT INTO assistant_daily_briefs VALUES (:day,:now,:version,:summary,CAST(:data AS jsonb))
            ON CONFLICT DO NOTHING
        """),
            dict(
                day=day,
                now=now,
                version=VERSION,
                summary=summary(report),
                data=json.dumps(report, allow_nan=False),
            ),
        )


def recent(factory):
    with factory() as db:
        return list(
            db.scalars(
                text("""
            SELECT report FROM assistant_daily_briefs
            WHERE calculation_version=:version ORDER BY session_date DESC LIMIT 60
        """),
                dict(version=VERSION),
            )
        )


async def live_breadth(deps):
    """One fresh quote batch. Never mix a live index and stored stock prices."""
    if not await deps.is_market_open():
        return None
    rows, warnings = await deps.constituents(movers.SOURCE_LISTS["NIFTY 50"])
    if (
        warnings
        or len(rows) != 50
        or any(row.get("tradingsymbol") == "NIFTY 50" for row in rows)
    ):
        return None
    index = "NSE:NIFTY 50"
    quotes = await deps.kite.quote(
        [index] + ["NSE:" + row["tradingsymbol"] for row in rows]
    )
    now = store.now()
    count = watches.fresh_count(rows, quotes, 50, now)
    green = watches.fresh_count([{"tradingsymbol": "NIFTY 50"}], quotes, 1, now)
    if count is None or green is None or not await deps.is_market_open():
        return None
    return now, count, green, quotes[index], (rows, quotes)


async def intraday(deps):
    if not await deps.is_market_open():
        return []
    data = await live_breadth(deps)
    if not data:
        return None
    when, count, _, index, (rows, quotes) = data
    live = [
        dict(
            label=f"Live · {when.astimezone(IST):%H:%M} IST",
            value=f"{count}/50 advancing",
        )
    ]
    prices = {
        key[4:]: dict(ltp=q["last_price"], prev_close=q["ohlc"]["close"])
        for key, q in quotes.items()
        if key.startswith("NSE:")
    }
    changes = movers.compute_movers(
        rows,
        prices,
        float(index["ohlc"]["close"]),
        float(index["last_price"]),
        strict_prev=True,
    )
    stocks = changes["stocks"]
    if (
        len(stocks) != len(rows)
        or not all(
            s["points"] is not None and 0 < (s["weight_pct"] or 0) <= 100
            for s in stocks
        )
        or abs(sum(s["weight_pct"] for s in stocks) - 100) > 0.5
    ):
        return live
    live.append(
        dict(
            label="Intraday estimates · previous-close weights",
            value=", ".join(
                f"{row['symbol']} {row['points']:+.1f} pts"
                for row in [*stocks[:2], *stocks[-2:]]
            ),
        )
    )
    return live


async def context(report, deps, now):
    day = now.astimezone(IST).date().isoformat()
    baseline = report["members"][0].get("factor_date") if report["members"] else None
    warnings = [
        f"Estimated weights use prior closes and a free-float baseline dated {baseline}. Later factor changes may be missing."
        if baseline
        else "Weights unavailable. A complete dated baseline and all prior closes are required.",
        "Corporate-action adjustments are unverified. Large price jumps interrupt the series.",
    ]
    if any(
        row.get("factor_source") == "manual_normalized_seed"
        for row in report["members"]
    ):
        warnings.append(
            "Legacy baseline estimate. Verify weights against the current index factsheet."
        )
    if any(row.get("in_bank") is None for row in report["members"]):
        warnings.append("Bank membership could not be verified for this session.")
    known = report["breadth"]["qualified"]
    if known["known"] < 50:
        warnings.append("Incomplete checklist coverage. Missing inputs are unknown.")
    rows = []

    async def events():
        result = await calendar.get_calendar(deps, start=day, end=day, countries="IN")
        card = evidence.events_card(result.to_envelope(), now)
        # The card hides past releases. Keep timed names for deduplication so a
        # just-released event never returns as a date-only preview.
        card["timed_names"] = {
            " ".join(event["name"].casefold().split())
            for event in result.data
            if event.get("country") == "IN" and event.get("name") and event.get("time_exact")
            and (stamp := evidence._parse_exact(event.get("time")))
            and stamp.astimezone(IST).date().isoformat() == day
        }
        return card

    async def bounded(coro):
        try:
            async with asyncio.timeout(10):
                return await coro
        except Exception:
            return None

    agenda, headlines, live, public = await asyncio.gather(
        bounded(events()),
        bounded(newsy.member_headlines([r["symbol"] for r in report["members"]], now)),
        bounded(intraday(deps)),
        bounded(market_context.snapshot(deps, now)),
    )
    if live is None:
        warnings.append("Current-session estimate unavailable.")
    else:
        rows.extend(live)
    if agenda is None:
        warnings.append("India event calendar unavailable.")
    else:
        warnings.extend(agenda["warnings"])
        rows.append(
            dict(label="India events · " + agenda["as_of"], value=agenda["summary"])
        )
        rows.extend(agenda["rows"][:8])
    if public is None:
        warnings.append("Zerodha calendar and broker notices unavailable.")
    else:
        # This card also shows another India calendar, so say whose warning it is.
        warnings.extend(f"Zerodha: {warning}" for warning in public["warnings"])
        rows.extend(market_context.brief_rows(public, day, agenda))
    if headlines is None:
        warnings.append("Newsy unavailable.")
    else:
        warnings.append(
            "Limited Newsy sample from the past 24 hours. Verify headline matches."
        )
        rows.extend(
            dict(label=item["published_at"], value=item["title"], url=item["url"])
            for item in headlines
        )
        if not headlines:
            rows.append(dict(label="Newsy", value="No member matches in the sample."))
    return dict(
        title="NIFTY 50 · sources and events",
        as_of=now.isoformat(),
        source="Kite · NSE · Screener · Newsy · Biquote · Zerodha",
        rows=rows,
        warnings=warnings,
    )


async def collect(factory, app):
    from backend.assistant import observations

    previous = None
    while watches.enabled():
        now = store.now()
        try:
            await observations.tick(
                now,
                factory=factory,
                manager=getattr(app.state, "options_session_manager", None),
            )
        except Exception as exc:
            log.warning("Option observation unavailable (%s)", type(exc).__name__)
        if previous is None or now - previous >= timedelta(minutes=5):
            previous = now
            try:
                await asyncio.to_thread(market_history.observe_roster, factory, now)
                await asyncio.to_thread(capture_close, factory, now)
            except Exception as exc:
                log.warning("Close report unavailable (%s)", type(exc).__name__)
        await asyncio.sleep(30)
