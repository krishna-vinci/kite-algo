"""Operator-only local coverage inspection and opt-in repair of final NSE bars.

Run python -m backend.assistant.candles --help. No assistant or HTTP tool calls
this module. A rerun computes remaining gaps from the committed bars.
"""

import argparse
import asyncio
from datetime import date, datetime, time, timedelta
from itertools import groupby
import json
from math import isfinite

from psycopg2.extras import execute_values
from sqlalchemy import text

from backend.market.market_hours import IST

FIVE = timedelta(minutes=5)


def expected_slots(sessions, interval, now):
    """Verified exchange sessions only. Never import a provisional close."""
    if interval not in {"day", "5minute"}:
        raise ValueError("unsupported interval")
    slots = []
    for s in sessions:
        if not s["verified"]:
            raise ValueError("unverified calendar")
        if s["session_type"] == "HOLIDAY":
            continue
        day = date.fromisoformat(s["session_date"])
        start = datetime.combine(day, time.fromisoformat(s["opens_at"]), IST)
        end = datetime.combine(day, time.fromisoformat(s["closes_at"]), IST)
        if now < end + timedelta(minutes=15):
            raise ValueError(f"{day} is not final yet")
        if interval == "day":
            slots.append(datetime.combine(day, time.min, IST))
        else:
            while start < end:
                slots.append(start)
                start += FIVE
    return slots


def hourly(slots, rows):
    """Aggregate complete hours from the expected five-minute grid per session."""
    by_ts = {r["ts"]: r for r in rows}
    bars = []
    for _, group in groupby(slots, key=datetime.date):
        day = list(group)
        for i in range(0, len(day), 12):
            stamps = day[i : i + 12]
            if not all(t in by_ts for t in stamps):
                continue
            parts = [by_ts[t] for t in stamps]
            bars.append(
                dict(
                    ts=stamps[0],
                    open=parts[0]["open"],
                    high=max(p["high"] for p in parts),
                    low=min(p["low"] for p in parts),
                    close=parts[-1]["close"],
                    volume=sum(p["volume"] for p in parts)
                    if all(p["volume"] is not None for p in parts)
                    else None,
                )
            )
    return bars


def missing_ranges(slots, present):
    return [
        list(group)
        for missing, group in groupby(slots, key=lambda t: t not in present)
        if missing
    ][::-1]


def _key(stamp, interval):
    local = stamp.astimezone(IST)
    return datetime.combine(local.date(), time.min, IST) if interval == "day" else local


def local_rows(engine, token, interval, slots):
    if not slots:
        return []
    with engine.connect() as db:
        return (
            db.execute(
                text("""
            SELECT ts,open,high,low,close,volume FROM historical_candles
            WHERE instrument_token=:token AND interval=:interval AND ts>=:start AND ts<:end
            ORDER BY ts
        """),
                dict(
                    token=token,
                    interval=interval,
                    start=slots[0],
                    end=slots[-1] + (timedelta(days=1) if interval == "day" else FIVE),
                ),
            )
            .mappings()
            .all()
        )


def _save(engine, token, interval, rows):
    # CandleStorage's connection bootstraps schema and its upsert replaces
    # conflicting data. A concurrent finalizer must win any such race.
    with engine.begin() as db, db.connection.cursor() as cursor:
        execute_values(
            cursor,
            """
            INSERT INTO historical_candles (instrument_token,interval,ts,open,high,low,close,volume)
            VALUES %s ON CONFLICT (instrument_token,interval,ts) DO NOTHING
            """,
            [
                (
                    token,
                    interval,
                    r["ts"],
                    r["open"],
                    r["high"],
                    r["low"],
                    r["close"],
                    r["volume"],
                )
                for r in rows
            ],
            page_size=500,
        )


async def inspect_series(engine, token, interval, slots, *, ingestion=None, budget=0):
    """Commit one range at a time. Empty responses halt repairs on possible outages."""

    def read():
        return {
            _key(r["ts"], interval) for r in local_rows(engine, token, interval, slots)
        }

    present = read()
    requests = 0
    stalled = False
    if ingestion is not None:
        for gap in missing_ranges(slots, present)[:budget]:
            # Stay within one Kite chunk, including single-slot gaps.
            width = timedelta(days=1) if interval == "day" else FIVE
            raw = await ingestion.fetch_raw_records(
                token, interval, gap[0], gap[-1] + width - timedelta(seconds=1)
            )
            requests += 1
            wanted = set(gap)
            rows = {}
            for row in ingestion._convert_records_to_candles(raw):
                stamp = _key(row["ts"], interval)
                if stamp not in wanted:
                    continue
                o, h, low, c = (row[k] for k in ("open", "high", "low", "close"))
                if not (
                    all(isfinite(v) for v in (o, h, low, c))
                    and 0 < low <= min(o, c) <= max(o, c) <= h
                ):
                    raise ValueError(f"invalid historical candle at {stamp}")
                rows[stamp] = dict(row, ts=stamp)
            if not rows:
                stalled = True
                break
            _save(engine, token, interval, rows.values())
        if requests:
            present = read()
    gaps = missing_ranges(slots, present)
    available = present.intersection(slots)
    return dict(
        token=token,
        interval=interval,
        expected=len(slots),
        present=len(available),
        first=min(available, default=None),
        last=max(available, default=None),
        gap_count=len(gaps),
        gaps=[(g[0], g[-1]) for g in gaps[:10]],
        requests=requests,
        stalled=stalled,
    )


def _universe(db, interval):
    indices = db.execute(
        text("""
        SELECT tradingsymbol, instrument_token FROM kite_indices
        WHERE tradingsymbol IN ('NIFTY 50','NIFTY BANK') AND exchange='NSE'
    """)
    ).all()
    if len(indices) != 2 or len(dict(indices)) != 2:
        raise ValueError("both NSE spot index tokens required")
    if interval == "day":
        members = db.execute(
            text("""
            SELECT tradingsymbol, instrument_token FROM kite_ticker_tickers
            WHERE source_list='Nifty50' AND exchange='NSE' ORDER BY tradingsymbol
        """)
        ).all()
        if len(members) != 50 or len(dict(members)) != 50:
            raise ValueError("complete current Nifty50 member list required")
        indices.extend(members)
    return indices


def _system_ingestion():
    from backend.app.database import SessionLocal
    from backend.broker_api.market.candle_ingestion import CandleIngestion
    from backend.broker_api.session.kite_session import (
        build_kite_client,
        get_system_access_token,
    )

    with SessionLocal() as db:
        token = get_system_access_token(db)
    if not token:
        raise RuntimeError("system Kite session required for repair")
    return CandleIngestion(build_kite_client(token, session_id="system"))


async def main():
    parser = argparse.ArgumentParser(
        description="Inspect local NSE coverage. Use verified final sessions only."
    )
    parser.add_argument("interval", choices=["day", "5minute"])
    parser.add_argument("start", type=date.fromisoformat, help="inclusive IST date")
    parser.add_argument("end", type=date.fromisoformat, help="inclusive IST date")
    parser.add_argument(
        "--repair", action="store_true", help="fetch missing ranges and insert bars"
    )
    parser.add_argument("--max-ranges", type=int, default=10)
    parser.add_argument(
        "--symbol", help="Limit to one symbol from the selected universe"
    )
    args = parser.parse_args()
    limit = 550 if args.interval == "day" else 90
    if not 0 <= (args.end - args.start).days < limit or not 1 <= args.max_ranges <= 60:
        parser.error(f"choose 1–{limit} calendar days and 1–60 ranges")

    from backend.app.database import engine
    from backend.broker_api.market.exchange_calendar import get_calendar_sessions

    with engine.connect() as db:
        calendar = get_calendar_sessions(
            db.connection,
            exchange="NSE",
            segment="CM",
            from_date=args.start,
            to_date=args.end,
        )
        universe = _universe(db, args.interval)
    if args.symbol:
        universe = [row for row in universe if row[0] == args.symbol.upper()]
        if not universe:
            parser.error("symbol is outside the selected universe")
    slots = expected_slots(calendar["sessions"], args.interval, datetime.now(IST))
    ingestion = _system_ingestion() if args.repair and slots else None
    remaining = args.max_ranges
    incomplete = False
    for symbol, token in universe:
        result = await inspect_series(
            engine, token, args.interval, slots, ingestion=ingestion, budget=remaining
        )
        print(
            json.dumps(
                dict(
                    result, symbol=symbol, calendar_version=calendar["calendar_version"]
                ),
                default=str,
            ),
            flush=True,
        )
        remaining -= result["requests"]
        if result["stalled"]:
            remaining = 0
        incomplete |= bool(result["gap_count"])
    return int(incomplete)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
