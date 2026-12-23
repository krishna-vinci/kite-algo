"""The capture write against real PostgreSQL, isolated in a temporary table."""

from datetime import datetime, time, timedelta, timezone
import os

import pytest


@pytest.mark.skipif(os.getenv("ASSISTANT_TEST_PG") != "1", reason="disposable PostgreSQL only")
def test_capture_keeps_final_bars_and_replaces_provisional_ones(monkeypatch):
    import psycopg2

    from backend.broker_api.market import candle_aggregator as module

    raw = psycopg2.connect("postgresql://postgres:testonly@127.0.0.1:15433/postgres")

    class Shared:
        """Keep the session, and so the temporary table, open across writes."""

        def __enter__(self):
            return raw.__enter__()

        def __exit__(self, *exc):
            return raw.__exit__(*exc)

        def cursor(self):
            return raw.cursor()

        def close(self):
            pass

    monkeypatch.setattr(module, "get_db_connection", Shared)
    monkeypatch.setattr(
        "backend.strategies.market_session.verified_session_window",
        lambda exchange, day: (time(9, 15), time(15, 30)),
    )
    final, provisional, new = (
        datetime(2025, 3, 3, 3, 45, tzinfo=timezone.utc) + timedelta(minutes=i)
        for i in range(3)
    )
    try:
        with raw, raw.cursor() as cur:
            cur.execute(
                """CREATE TEMP TABLE historical_candles (
                instrument_token bigint, interval text, ts timestamptz,
                open numeric, high numeric, low numeric, close numeric, volume bigint,
                oi bigint, updated_at timestamptz DEFAULT now(),
                PRIMARY KEY (instrument_token, interval, ts))"""
            )
            for ts, written in (
                (final, final + timedelta(minutes=1)),
                (provisional, provisional + timedelta(seconds=30)),
            ):
                cur.execute(
                    "INSERT INTO historical_candles VALUES (1,'minute',%s,1,1,1,1,1,NULL,%s)",
                    (ts, written),
                )
        rows = [(1, ts, 5, 7, 4, 6, 10, None) for ts in (final, provisional, new)]
        # More than execute_values' default page, still one counted statement.
        rows += [(token, new, 5, 7, 4, 6, 10, None) for token in range(2, 152)]
        aggregator = module.CandleAggregator("key")
        assert aggregator._save_capture_batch(rows) == 152  # the final bar is skipped
        assert aggregator._save_capture_batch(rows) == 0  # replay changes nothing
        with raw, raw.cursor() as cur:
            cur.execute(
                "SELECT ts, close FROM historical_candles WHERE instrument_token=1 ORDER BY ts"
            )
            assert cur.fetchall() == [(final, 1), (provisional, 6), (new, 6)]
    finally:
        raw.close()
