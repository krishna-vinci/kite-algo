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


@pytest.mark.skipif(os.getenv("ASSISTANT_TEST_PG") != "1", reason="disposable PostgreSQL only")
def test_nifty500_prioritizes_missing_sessions_and_never_invents_listing_history(monkeypatch):
    from backend.broker_api.market import index_history
    from backend.broker_api.market.candle_ingestion import CandleIngestion

    engine = create_engine(
        "postgresql://postgres:testonly@127.0.0.1:15433/kite_test", poolclass=StaticPool
    )
    now = datetime(2026, 12, 21, 16, 30, tzinfo=IST)
    days = [(now - timedelta(days=i)).date() for i in reversed(range(253))]
    sessions = [dict(session_date=d.isoformat(), verified=True, session_type="REGULAR",
                     opens_at="09:15", closes_at="15:30") for d in days]
    monkeypatch.setattr(index_history, "get_calendar_sessions", lambda *_a, **_kw: dict(sessions=sessions))
    calls = []

    class Source(CandleIngestion):
        async def fetch_raw_records(self, token, interval, start, end):
            calls.append((token, start.date(), end.date()))
            if token == 1:  # Newly listed, nothing before its first bar.
                return []
            return [dict(date=start, open=10, high=11, low=9, close=10, volume=100)]

    def run(budget, **options):
        return asyncio.run(index_history.repair_member_history(
            engine, Source(None), days[-1], now=now, budget=budget, **options))

    try:
        with engine.begin() as db:
            db.execute(text("""
                CREATE TEMP TABLE index_refresh_state AS
                  SELECT 'Nifty500' AS source_list, true AS complete, 500 AS expected_member_count,
                         500 AS actual_member_count, CAST(:now AS timestamptz) AS last_success_at;
                CREATE TEMP TABLE kite_indices (instrument_token bigint, exchange text, tradingsymbol text);
                INSERT INTO kite_indices VALUES
                  (503,'NSE','NIFTY 500'), (504,'NSE','NIFTY 50'), (505,'NSE','NIFTY BANK');
                CREATE TEMP TABLE kite_ticker_tickers AS
                  SELECT 'Nifty500' AS source_list, 'NSE' AS exchange, i AS instrument_token,
                         'S' || i AS tradingsymbol, CAST(:now AS timestamptz) AS last_refreshed_at
                  FROM generate_series(1,500) i;
                CREATE TEMP TABLE historical_candles (
                    instrument_token bigint, interval text, ts timestamptz, open numeric, high numeric,
                    low numeric, close numeric, volume bigint, PRIMARY KEY(instrument_token,interval,ts));
                INSERT INTO historical_candles
                SELECT i, 'day', date_trunc('day', CAST(:now AS timestamptz), 'Asia/Kolkata')
                    - n * interval '1 day', 10,11,9,10,100
                FROM generate_series(1,500) i CROSS JOIN generate_series(0,252) n
                WHERE NOT (i=1 AND n>4) AND NOT (i=2 AND n=8);
                INSERT INTO historical_candles
                  SELECT i, interval, ts, open, high, low, close, volume
                  FROM historical_candles CROSS JOIN generate_series(503,505) i
                  WHERE instrument_token=3 AND
                    (i=503 OR ts < date_trunc('day', CAST(:now AS timestamptz), 'Asia/Kolkata'));
            """), {"now": now})
        short_only = dict(requests=1, short_history=["S1"], pending=[],
                          listing_dates_verified=False, unavailable_rosters=["Nifty50", "NiftyBank"])
        assert run(1) == short_only
        assert calls == [(2, days[-9], days[-9])]
        assert run(2) == short_only
        assert calls[-1] == (1, days[0], days[-6])
        # Shared names should cost one request, even when all three rosters contain them.
        # Each smaller basket also has one member missing from the 500.
        with engine.begin() as db:
            db.execute(text("""
                INSERT INTO index_refresh_state VALUES
                   ('Nifty50', true, 50, 50, :now), ('NiftyBank', true, 14, 14, :now);
                INSERT INTO kite_ticker_tickers
                  SELECT s.source_list, 'NSE', i, 'S' || i, :now
                  FROM index_refresh_state s, generate_series(1,49) i
                  WHERE s.source_list='Nifty50' OR (s.source_list='NiftyBank' AND i<=13);
                INSERT INTO kite_ticker_tickers VALUES
                  ('Nifty50','NSE',501,'S501',:now), ('NiftyBank','NSE',502,'S502',:now);
                INSERT INTO historical_candles
                  SELECT i, interval, ts, open, high, low, close, volume
                  FROM historical_candles CROSS JOIN generate_series(501,502) i
                  WHERE instrument_token=2 AND ts < date_trunc('day', CAST(:now AS timestamptz), 'Asia/Kolkata');
            """), {"now": now})
        # A restricted pass must not fetch the other basket or its index.
        assert run(2, source_lists=["Nifty50"]) == {**short_only, "requests": 2, "unavailable_rosters": []}
        assert sorted(calls[2:4]) == [(i, days[-1], days[-1]) for i in (501, 504)]
        assert run(3) == {**short_only, "requests": 3, "unavailable_rosters": []}
        assert sorted(calls[4:6]) == [(i, days[-1], days[-1]) for i in (502, 505)]
        assert calls[6] == (1, days[0], days[-6])
        with engine.begin() as db:
            db.execute(text("INSERT INTO kite_indices VALUES (506,'NSE','NIFTY BANK')"))
        assert run(0)["pending"] == ["NIFTY BANK"]
        with engine.begin() as db:
            db.execute(text("UPDATE index_refresh_state SET complete=false"))
        with pytest.raises(ValueError, match="roster"):
            run(2)
        assert len(calls) == 7
    finally:
        engine.dispose()


@pytest.mark.skipif(
    os.getenv("ASSISTANT_TEST_PG") != "1", reason="disposable PostgreSQL only"
)
def test_chat_uses_saved_daily_closes_only_for_daily_requests(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from sqlalchemy.orm import sessionmaker

    from backend.assistant import price_history, store
    from backend.market.cache import MarketCache
    from backend.market.envelope import MarketSourceUnavailable

    engine = create_engine(
        "postgresql://postgres:testonly@127.0.0.1:15433/postgres", poolclass=StaticPool
    )
    factory = sessionmaker(bind=engine)
    now = datetime(2026, 12, 25, 12, tzinfo=IST)
    monkeypatch.setattr(store, "now", lambda: now)
    kite = SimpleNamespace(
        resolve_token=AsyncMock(return_value=123),
        history=AsyncMock(side_effect=MarketSourceUnavailable("kite")),
    )
    deps = SimpleNamespace(kite=kite, cache=MarketCache())
    try:
        with engine.begin() as db:
            db.execute(text("""CREATE TEMP TABLE historical_candles (
                instrument_token bigint, interval text, ts timestamptz,
                open numeric, high numeric, low numeric, close numeric)"""))
            db.execute(text("""INSERT INTO historical_candles
                VALUES (:token, 'day', :day, :c, :c, :c, :c)"""), [
                dict(token=token, day=now.replace(day=d, hour=0), c=c)
                for token, d, c in [(123, 17, 100), (123, 24, 105), (123, 25, 300), (456, 24, 500)]
            ])
        _, prices = asyncio.run(price_history.report(
            deps, ["INFY"], "INFY price on December 24", now, factory
        ))
        assert "saved daily bars" in prices and "close 105" in prices
        card, answer = asyncio.run(price_history.period_returns(
            deps, ["INFY"], "INFY one week", ["1W"], factory
        ))
        assert card["as_of"] == "2026-12-24" and "+5.00%" in answer
        with pytest.raises(ValueError, match="1h bars"):
            asyncio.run(price_history.report(
                deps, ["INFY"], "INFY hourly RSI over the last 90 days", now, factory
            ))
    finally:
        engine.dispose()
