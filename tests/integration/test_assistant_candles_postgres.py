"""Exercise the actual insert path using a connection-local scratch table."""

import asyncio
from datetime import datetime, timedelta
import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from backend.assistant.candles import IST, inspect_series


@pytest.mark.skipif(
    os.getenv("ASSISTANT_TEST_PG") != "1", reason="disposable PostgreSQL only"
)
def test_gap_repair_commits_and_resumes_without_replacing_stored_bars():
    from backend.broker_api.market.candle_ingestion import CandleIngestion

    engine = create_engine(
        "postgresql://postgres:testonly@127.0.0.1:15433/postgres", poolclass=StaticPool
    )
    slots = [
        datetime(2026, 12, 18, 9, 15, tzinfo=IST) + timedelta(minutes=i * 5)
        for i in range(3)
    ]
    calls = []

    class Source(CandleIngestion):
        async def fetch_raw_records(self, token, interval, start, end):
            calls.append(start)
            if len(calls) == 2:
                raise TimeoutError()
            # Duplicate timestamps and an out-of-range existing bar cannot overwrite the DB.
            return [
                dict(date=ts, open=5, high=7, low=4, close=6, volume=10)
                for ts in (start, start, slots[1])
            ]

    def run():
        return asyncio.run(
            inspect_series(
                engine, 123, "5minute", slots, ingestion=Source(None), budget=3
            )
        )

    try:
        with engine.begin() as db:
            db.execute(
                text("""CREATE TEMP TABLE historical_candles (
                instrument_token bigint, interval text, ts timestamptz,
                open numeric, high numeric, low numeric, close numeric, volume bigint,
                PRIMARY KEY(instrument_token,interval,ts))""")
            )
            db.execute(
                text(
                    "INSERT INTO historical_candles VALUES (123,'5minute',:ts,1,3,1,2,5)"
                ),
                dict(ts=slots[1]),
            )
        with pytest.raises(TimeoutError):
            run()
        assert run()["present"] == 3
        assert run()["requests"] == 0
        assert calls == [slots[2], slots[0], slots[0]]
        with engine.connect() as db:
            assert (
                db.scalar(
                    text("SELECT close FROM historical_candles WHERE ts=:ts"),
                    dict(ts=slots[1]),
                )
                == 2
            )
    finally:
        engine.dispose()
