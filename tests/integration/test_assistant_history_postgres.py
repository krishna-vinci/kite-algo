"""Dated data must never pick up later membership or earnings."""

import os
from datetime import date, datetime, timezone
from importlib import import_module
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from backend.assistant.market_history import (
    capture_earnings,
    capture_members,
    last_completed,
    load_history,
)


@pytest.fixture
def db():
    if os.getenv("ASSISTANT_TEST_PG") != "1":
        pytest.skip("Disposable server only")
    engine = create_engine("postgresql://postgres:testonly@127.0.0.1:15433/postgres")
    with engine.connect() as conn:
        schema = "market_test_" + uuid4().hex
        conn.execute(text("SET LOCAL TIME ZONE 'UTC'"))
        conn.execute(text("CREATE SCHEMA " + schema))
        conn.execute(text("SET LOCAL search_path = " + schema))
        with Operations.context(MigrationContext.configure(conn)):
            import_module("backend.alembic.versions.20261220_market_history").upgrade()
        conn.execute(
            text("""
            CREATE TABLE exchange_calendar_source_documents AS SELECT 'NSE' exchange,
                'CM' segment, 1 calendar_version, '2026-01-01'::timestamptz imported_at;
            CREATE TABLE exchange_calendar_sessions AS SELECT 'NSE' exchange,'CM' segment,
                1 calendar_version, d::date session_date, TRUE verified,
                time '09:15' opens_at, time '15:30' closes_at
                FROM generate_series('2026-01-05'::timestamptz,'2026-01-06','1 day') d;
            CREATE TABLE kite_indices AS SELECT 100 instrument_token, 'NSE' exchange,
                'NIFTY 50' tradingsymbol, now() last_updated;
            CREATE TABLE kite_ticker_tickers AS SELECT 'S'||n tradingsymbol,
                n instrument_token, 'BANK' sector, 'X'||n isin_code, 2 index_weight,
                now() last_updated, FALSE needs_weight_review, 1 baseline_ff_factor,
                '2026-01-02'::date baseline_as_of_date, 'url' source_url, 'Nifty50' source_list,
                'manual_normalized_seed' weight_source
                FROM generate_series(1,50) n;
            CREATE TABLE index_refresh_state AS SELECT source_list, TRUE complete,
                '2026-01-04 09:00+00'::timestamptz last_success_at,
                size expected_member_count, size actual_member_count
                FROM (VALUES ('NiftyBank',14), ('Nifty50',50)) AS s(source_list,size);
            INSERT INTO kite_ticker_tickers SELECT 'S'||n, n, 'BANK', 'X'||n, 1, now(),
                FALSE, 1, '2026-01-02', 'url', 'NiftyBank', 'manual_confirmed'
                FROM generate_series(1,14) n;
            CREATE TABLE historical_candles AS SELECT n instrument_token, d ts, 'day' interval,
                d+interval '11 hours' updated_at, 99 open, 103 high, 98 low, 100 close
                FROM generate_series(1,100) n,
                generate_series('2026-01-05'::timestamptz,'2026-01-06','1 day') d;
            CREATE TABLE fundamentals_features AS SELECT 'S1' symbol,
                'consolidated' statement_scope, '2026-01-05 09:00+00'::timestamptz scraped_at,
                50 latest_quarter_net_profit, 5 quarterly_profit_yoy_pct;
            CREATE TABLE fundamentals_metrics AS SELECT *, 'quarterly' dataset, 'net profit' metric_key,
                '2025-09-30'::date period_end FROM fundamentals_features;
        """)
        )
        with Session(conn) as session:
            yield session
        conn.rollback()  # Includes schema creation.
    engine.dispose()


def test_dated_market_inputs(db, monkeypatch):
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    with db.connection().connection.cursor() as cur:
        capture_members(cur)
        cur.execute(
            "UPDATE assistant_nifty_history SET observed_at='2026-01-04 10:00+00'"
        )
        cur.execute(
            "UPDATE kite_ticker_tickers SET tradingsymbol='NEW' WHERE instrument_token=1"
        )
        capture_members(cur)
        capture_earnings(cur, "S1", "2026-01-05 09:00+00", "url")
        cur.execute(
            "UPDATE fundamentals_features SET latest_quarter_net_profit=-4, scraped_at='2026-01-06 13:00+00'"
        )
        capture_earnings(cur, "S1", "2026-01-06 13:00+00", "url")
    now = datetime(2026, 1, 6, 12, tzinfo=timezone.utc)
    day = last_completed(db, now)
    assert day == date(2026, 1, 6)
    args = load_history(db, as_of=now, session=day)
    assert args["candles"]["NIFTY 50"][day]["low"] == 98
    assert args["members"][day][0]["symbol"] == "S1"
    assert args["members"][day][0]["weight_pct"] == 2
    assert args["members"][day][0]["in_bank"] is True
    assert args["members"][day][-1]["in_bank"] is True
    assert (
        next(m for m in args["members"][day] if m["symbol"] == "S15")["in_bank"]
        is False
    )
    assert args["members"][day][0]["factor_date"] == "2026-01-02"
    assert args["members"][day][0]["factor_source"] == "manual_normalized_seed"
    assert args["fundamentals"]["S1"]["latest_quarter_net_profit"] == 50
    assert args["fundamentals"]["S1"]["as_of_date"] == "2025-09-30"
    later = load_history(db, as_of=now.replace(hour=14), session=day)
    assert later["fundamentals"]["S1"]["latest_quarter_net_profit"] == -4
    assert (
        later["fundamentals_by_session"][date(2026, 1, 5)]["S1"][
            "latest_quarter_net_profit"
        ]
        == 50
    )

    db.execute(
        text("UPDATE historical_candles SET updated_at=ts WHERE instrument_token=50")
    )
    assert (
        load_history(db, as_of=now, session=day)["members"][day][0]["weight_pct"]
        is None
    )
    with pytest.raises(ValueError):
        load_history(db, as_of=now.replace(hour=9), session=day)


@pytest.mark.parametrize("new_token", [51, 1])
def test_refresh_preserves_prior_universe_and_invalidates_unreviewed_weights(
    db, monkeypatch, new_token
):
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    with db.connection().connection.cursor() as cur:
        capture_members(cur)
        cur.execute(
            "UPDATE assistant_nifty_history SET observed_at='2026-01-04 10:00+00'"
        )
        cur.execute(
            "DELETE FROM kite_ticker_tickers WHERE source_list='NiftyBank' AND instrument_token=2"
        )
        cur.execute(
            """
            UPDATE kite_ticker_tickers SET tradingsymbol='NEW', instrument_token=%s,
                weight_source='unknown'
            WHERE source_list='Nifty50' AND instrument_token=1
        """,
            (new_token,),
        )
        capture_members(cur)
        cur.execute(
            "UPDATE assistant_nifty_history SET observed_at='2026-01-05 10:00+00' WHERE observed_at>'2026-01-05'"
        )
    now = datetime(2026, 1, 6, 12, tzinfo=timezone.utc)
    data = load_history(db, as_of=now, session=now.date())
    before, after = data["members"].values()
    assert before[0]["symbol"] == "S1" and before[0]["in_bank"] is True
    assert after[0]["symbol"] == "NEW"
    assert all(m["weight_pct"] is None and m["in_bank"] is None for m in after)
    if new_token == 1:
        assert "NEW" not in data["candles"] and "S1" not in data["candles"]
    else:
        assert "NEW" in data["candles"] and "S1" in data["candles"]


def test_daily_snapshot_does_not_extend_stale_membership(db, monkeypatch):
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    with db.connection().connection.cursor() as cur:
        cur.execute(
            "UPDATE index_refresh_state SET last_success_at='2026-01-02 10:00+00'"
        )
        capture_members(cur)
        cur.execute(
            "UPDATE assistant_nifty_history SET observed_at='2026-01-04 10:00+00'"
        )
    now = datetime(2026, 1, 6, 12, tzinfo=timezone.utc)
    data = load_history(db, as_of=now, session=now.date())
    assert list(data["members"]) == [date(2026, 1, 5)]


def test_capture_off_or_unmigrated_does_not_break_ingestion(db, monkeypatch, caplog):
    with db.connection().connection.cursor() as cur:
        monkeypatch.delenv("KITE_ASSISTANT_ENABLED", raising=False)
        capture_members(cur)
        cur.execute("SELECT count(*) FROM assistant_nifty_history")
        assert cur.fetchone() == (0,)
        monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
        cur.execute("ALTER TABLE assistant_nifty_history RENAME TO missing_for_test")
        cur.execute("UPDATE kite_ticker_tickers SET sector='Other'")
        capture_members(cur)
        assert "Skipped assistant observation" in caplog.text
        cur.execute("SELECT DISTINCT sector FROM kite_ticker_tickers")
        assert cur.fetchall() == [("Other",)]
