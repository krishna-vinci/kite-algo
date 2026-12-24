"""Opt-in NIFTY 50 minute capture for saved movement rules. All I/O is faked."""

import asyncio
from datetime import datetime, time, timedelta, timezone
import json
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from backend.broker_api.market import candle_aggregator as module

INDEX = 256265
MEMBERS = set(range(1001, 1051))
UNIVERSE = MEMBERS | {INDEX}
RULE = dict(kind="analysis", analysis="movement", schedule="interval", retention=7)
OPEN = datetime(2025, 3, 3, 3, 45, tzinfo=timezone.utc)  # 09:15 IST


def minute(n):
    return OPEN + timedelta(minutes=n)


class Redis:
    def __init__(self):
        self.writes = []

    async def set(self, key, *args, **kwargs):
        self.writes.append(key)

    async def delete(self, key):
        self.writes.append(key)

    async def publish(self, channel, payload):
        self.writes.append(channel)

    async def get(self, key):
        return None


class Runtime:
    def __init__(self):
        self.limit = None
        self.synced = []

    async def set_owner_subscriptions(self, owner, tokens):
        if self.limit is not None and len(tokens) > self.limit:
            raise httpx.HTTPError("capacity")
        self.synced.append(set(tokens))


class Database:
    """Stands in for psycopg2: records each batched statement."""

    def __init__(self):
        self.batches = []
        self.fail = False

    def connect(self):
        class Context:
            rowcount = 0

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def cursor(self):
                return Context()

            def close(self):
                pass

        return Context()

    def execute_values(self, cursor, sql, rows, template, page_size):
        if self.fail:
            raise RuntimeError("db down")
        assert page_size == len(rows)  # one statement, never paged
        self.batches.append(list(rows))
        cursor.rowcount = len(rows)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    monkeypatch.setenv("KITE_ASSISTANT_WATCHES", "1")
    engine = create_engine("sqlite://")
    with engine.begin() as db:
        db.execute(text("CREATE TABLE assistant_workflows (recipe TEXT, paused INT, archived INT)"))
        db.execute(text("CREATE TABLE kite_ticker_tickers (instrument_token INT, source_list TEXT, exchange TEXT)"))
        db.execute(text("CREATE TABLE kite_indices (instrument_token INT, tradingsymbol TEXT, exchange TEXT)"))
        for token in MEMBERS:
            db.execute(text("INSERT INTO kite_ticker_tickers VALUES (:t, 'Nifty50', 'NSE')"), {"t": token})
        db.execute(text("INSERT INTO kite_indices VALUES (:t, 'NIFTY 50', 'NSE')"), {"t": INDEX})

    def get_db():
        with Session(engine) as session:
            yield session

    runtime, database, redis = Runtime(), Database(), Redis()
    calendar = []

    def session_window(exchange, day):
        calendar.append(day)
        if day.year != 2025:
            raise RuntimeError("CALENDAR_DAY_NOT_COVERED")
        return time(9, 15), time(15, 30)

    async def client():
        return runtime

    monkeypatch.setattr(module, "get_db", get_db)
    monkeypatch.setattr(module, "get_market_runtime_client", client)
    monkeypatch.setattr(module, "get_db_connection", database.connect)
    monkeypatch.setattr(module, "execute_values", database.execute_values)
    monkeypatch.setattr(
        "backend.strategies.market_session.verified_session_window", session_window
    )

    aggregator = module.CandleAggregator("key")
    aggregator.owner_id = "candles:test"
    aggregator.redis = redis
    aggregator.intervals = ["minute", "5minute"]
    base, alert = set(), set()

    async def watchlist():
        return set(base)

    async def alerts():
        return set(alert)

    aggregator._get_watchlist_tokens = watchlist
    aggregator._get_alert_tokens = alerts

    def save(recipe, paused=False, archived=False):
        with engine.begin() as db:
            db.execute(
                text("INSERT INTO assistant_workflows VALUES (:r, :p, :a)"),
                dict(r=json.dumps(recipe), p=paused, a=archived),
            )

    def sql(statement):
        with engine.begin() as db:
            db.execute(text(statement))

    return SimpleNamespace(
        aggregator=aggregator, runtime=runtime, database=database, redis=redis,
        calendar=calendar, base=base, alert=alert, save=save, sql=sql,
    )


def refresh(env):
    asyncio.run(env.aggregator._refresh_subscriptions())
    return env.aggregator.subscribed_tokens


def tick(env, token, at, price=100.0):
    asyncio.run(
        env.aggregator._process_ticks(
            [dict(instrument_token=token, last_price=price, exchange_timestamp=at.isoformat())]
        )
    )


def flush(env):
    asyncio.run(env.aggregator._flush_capture())


def stored(env):
    return [(row[0], row[1]) for batch in env.database.batches for row in batch]


@pytest.mark.parametrize(
    "change",
    [
        dict(kind="brief"),
        dict(analysis="technicals"),
        dict(schedule="manual"),
        dict(retention=0),
        dict(retention=None),
    ],
)
def test_other_rules_do_not_capture(env, change):
    env.save({**RULE, **change})
    assert refresh(env) == set()
    assert env.runtime.synced == []


@pytest.mark.parametrize("state", [dict(paused=True), dict(archived=True)])
def test_inactive_rule_does_not_capture(env, state):
    env.save(RULE, **state)
    assert refresh(env) == set()


@pytest.mark.parametrize("flag", ["KITE_ASSISTANT_ENABLED", "KITE_ASSISTANT_WATCHES"])
def test_both_flags_required(env, monkeypatch, flag):
    env.save(RULE)
    monkeypatch.delenv(flag)
    assert refresh(env) == set()


def test_opt_in_adds_universe_and_pause_keeps_other_tokens(env):
    env.base.add(5)
    env.aggregator.external_token_sources["other"] = {6}
    env.save(RULE)
    assert refresh(env) == UNIVERSE | {5, 6}
    env.sql("UPDATE assistant_workflows SET paused=1")
    assert refresh(env) == {5, 6}
    assert env.runtime.synced[-1] == {5, 6}


def test_incomplete_universe_captures_nothing(env):
    env.save(RULE)
    env.sql("DELETE FROM kite_ticker_tickers WHERE instrument_token=1001")
    env.base.add(5)
    assert refresh(env) == {5}


def test_failed_opt_in_read_fails_closed(env):
    env.alert.add(7)
    env.save(RULE)
    refresh(env)
    env.sql("DROP TABLE assistant_workflows")
    assert refresh(env) == {7}
    assert env.runtime.synced[-1] == {7}


def test_rejected_capture_still_syncs_alert_tokens(env):
    env.alert.add(7)
    env.save(RULE)
    env.runtime.limit = 10
    assert refresh(env) == {7}
    assert env.aggregator.get_status()["assistant_capture_tokens"] == 0


def test_capture_only_uses_no_redis_and_one_statement_per_flush(env):
    env.save(RULE)
    refresh(env)
    for n in range(3):
        for token in UNIVERSE:
            tick(env, token, minute(n))
    assert env.redis.writes == []
    assert env.database.batches == []  # nothing per tick or per stock
    flush(env)
    assert len(env.database.batches) == 1
    assert set(stored(env)) == {(t, minute(n)) for t in UNIVERSE for n in range(2)}
    assert env.calendar == [OPEN.date()]
    assert env.aggregator._capture_pending == {}
    tick(env, INDEX, minute(3))
    flush(env)
    assert env.calendar == [OPEN.date()]  # cached for the date


def test_alert_token_keeps_redis_output(env):
    env.alert.add(1001)
    env.save(RULE)
    refresh(env)
    tick(env, 1001, minute(0))
    tick(env, 1001, minute(1))
    assert "realtime_candles:1001:minute" in env.redis.writes
    flush(env)
    assert stored(env) == [(1001, minute(0))]


def test_added_minute_for_shared_token_stays_out_of_redis(env):
    env.base.add(1001)
    env.aggregator.intervals = ["5minute"]
    env.save(RULE)
    refresh(env)
    for n in (0, 1, 5):
        tick(env, 1001, minute(n))
    assert "realtime_candles:1001:5minute" in env.redis.writes
    assert not any(":minute" in key for key in env.redis.writes)
    flush(env)
    assert stored(env) == [(1001, minute(0)), (1001, minute(1))]


def test_only_session_minutes_are_stored_using_ist(env):
    env.save(RULE)
    refresh(env)
    for n in (-5, 0, 374, 375, 376):  # 09:10, 09:15, 15:29, 15:30, 15:31 IST
        tick(env, INDEX, minute(n))
    flush(env)
    assert stored(env) == [(INDEX, minute(0)), (INDEX, minute(374))]


@pytest.mark.parametrize("shared", [False, True])
def test_late_tick_does_not_reopen_a_capture_minute(env, shared):
    if shared:
        env.alert.add(INDEX)
    env.save(RULE)
    refresh(env)
    tick(env, INDEX, minute(0), 100)
    tick(env, INDEX, minute(1), 101)
    tick(env, INDEX, minute(0), 50)
    tick(env, INDEX, minute(2), 102)
    flush(env)
    assert [(row[1], row[4]) for row in env.database.batches[0]] == [
        (minute(0), 100.0),
        (minute(1), 101.0),
    ]


def test_unverified_date_is_discarded_without_blocking_others(env):
    env.save(RULE)
    refresh(env)
    tick(env, 1001, OPEN.replace(year=2024))
    tick(env, 1001, minute(0))
    tick(env, 1001, minute(1))
    flush(env)
    assert stored(env) == [(1001, minute(0))]
    assert env.aggregator._capture_pending == {}


def test_store_failure_retries_with_bounded_buffer(env, monkeypatch):
    monkeypatch.setattr(module, "CAPTURE_MAX_ROWS", 3)
    env.save(RULE)
    refresh(env)
    env.database.fail = True
    for n in range(6):
        tick(env, INDEX, minute(n))
    flush(env)
    assert len(env.aggregator._capture_pending) == 3
    assert env.aggregator.stats["persist_errors"] == 1
    env.database.fail = False
    flush(env)
    assert stored(env) == [(INDEX, minute(n)) for n in (2, 3, 4)]
    assert env.aggregator._capture_pending == {}


@pytest.mark.parametrize("now, delay", [(120.0, 5.0), (125.0, 60), (170.0, 15.0)])
def test_flush_runs_once_per_minute(env, monkeypatch, now, delay):
    delays = []

    async def sleep(seconds):
        delays.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr(module.time, "time", lambda: now)
    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    env.aggregator.running = True
    asyncio.run(env.aggregator._capture_flush_loop())
    assert delays == [delay]
