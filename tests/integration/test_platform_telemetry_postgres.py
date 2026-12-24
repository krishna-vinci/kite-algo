"""Verify telemetry and watchdog queries against the migrated PostgreSQL schema.

    PLATFORM_TELEMETRY_PG_TEST=1 PYTHON_DOTENV_DISABLED=1 \
        .venv/bin/python -m pytest tests/integration/test_platform_telemetry_postgres.py -q -x

The opt-in always uses the disposable server at 127.0.0.1:15433 and a unique
database. No configuration from an existing deployment is used.
"""

import json
import os
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool


pytestmark = pytest.mark.skipif(
    os.getenv("PLATFORM_TELEMETRY_PG_TEST") != "1",
    reason="set PLATFORM_TELEMETRY_PG_TEST=1 to use the disposable PostgreSQL server",
)
NOW = datetime(2026, 12, 17, 10, tzinfo=timezone.utc)
OWNER = "app:operator"
ACCOUNT = "kite:TEST123"


@pytest.fixture(scope="module")
def pg():
    import psycopg2
    from alembic import command
    from alembic.config import Config
    from psycopg2 import sql

    name = f"platform_telemetry_{uuid4().hex}"
    endpoint = dict(host="127.0.0.1", port=15433, user="postgres", password="testonly", connect_timeout=5)

    def connect_db():
        return psycopg2.connect(dbname=name, **endpoint)

    admin = psycopg2.connect(dbname="postgres", **endpoint)
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        url = f"postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/{name}"
        try:
            with pytest.MonkeyPatch.context() as patch:
                patch.setenv("DATABASE_URL", url)
                patch.setenv("PYTHON_DOTENV_DISABLED", "1")
                command.upgrade(Config("backend/alembic.ini"), "head")
                engine = create_engine(url, poolclass=NullPool)
                try:
                    yield sessionmaker(bind=engine), connect_db
                finally:
                    engine.dispose()
        finally:
            with admin.cursor() as cur:
                cur.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
    finally:
        admin.close()


def test_telemetry_reads_migrated_account_evidence(pg):
    from backend.platform.telemetry import telemetry_view

    factory, _ = pg
    scope = dict(now=NOW, owner_id=OWNER, account_id=ACCOUNT)
    empty = telemetry_view(factory, **scope)
    assert empty["dispatch_queue"]["depth"] == 0
    assert empty["confirmed_flat"]["state"] == "unknown"

    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO public.canonical_order_events (
                account_id, source, source_event_key, order_id, status, event_timestamp, quantity,
                filled_quantity, payload_json, created_at, processing_state, processed_at
            ) VALUES
                (:account, 'ws', 'placed', 'order', 'OPEN', '2026-12-17 09:00:00Z',
                 10, 0, '{}', '2026-12-17 09:00:00Z', 'processed', '2026-12-17 09:00:01Z'),
                (:account, 'ws', 'partial', 'order', 'OPEN', '2026-12-17 09:00:02Z',
                 10, 4, '{}', '2026-12-17 09:00:02Z', 'processed', '2026-12-17 09:00:05Z'),
                (:account, 'ws', 'queued', 'pending', 'REJECTED', '2026-12-17 09:00:18Z',
                 10, 0, '{}', '2026-12-17 09:00:18Z', 'pending', NULL),
                ('kite:OTHER', 'ws', 'private', 'other_order', 'OPEN', '2026-12-17 09:00:25Z',
                 10, 5, '{}', '2026-12-17 09:00:25Z', 'processed', '2026-12-17 09:00:56Z'),
                (:account, 'ws', 'failed', 'failed_order', 'UNKNOWN', '2026-12-17 09:00:01Z',
                 10, 0, '{}', '2026-12-17 09:00:01Z', 'failed', NULL),
                ('kite:OTHER', 'ws', 'foreign_failure', 'foreign_failure', 'UNKNOWN', '2026-12-17 09:00:26Z',
                 10, 0, '{}', '2026-12-17 09:00:26Z', 'failed', NULL)
        """), {"account": ACCOUNT})
        db.execute(text("""
            UPDATE public.canonical_order_events SET last_error = 'private processing detail'
            WHERE source_event_key = 'failed'
        """))
        db.execute(text("""
            INSERT INTO public.kite_write_claims (
                claim_id, account_id, exchange, tradingsymbol, product, side,
                quantity, purpose, client_order_ref, state, source, created_at, broker_order_id
            ) VALUES
                ('never_sent', :account, 'NSE', 'TEST', 'MIS', 'BUY', 10, 'entry',
                 'tag1', 'not_sent', 'test', '2026-12-15 02:00:00Z', NULL),
                ('older_cnc', :account, 'NSE', 'DELIVERY', 'CNC', 'BUY', 10, 'entry',
                 'tag3', 'placed', 'test', '2026-12-15 04:00:00Z', 'cnc-order'),
                ('stale_working', :account, 'NSE', 'TEST', 'MIS', 'BUY', 10, 'entry',
                 'tag2', 'working', 'test', '2026-12-16 02:00:00Z', NULL)
        """), {"account": ACCOUNT})
        db.execute(text("""
            INSERT INTO public.account_close_operations (
                operation_id, account_id, actor, reason, trading_day, state, manifest, created_at, updated_at
            ) VALUES
                ('my_close', :account, :owner, 'test', '2026-12-17',
                 'complete', '{}', '2026-12-17 09:29:59Z', '2026-12-17 09:30:00Z'),
                ('other_close', :account, 'app:other', 'test', '2026-12-17',
                 'complete', '{}', '2026-12-17 09:31:59Z', '2026-12-17 09:32:00Z')
        """), {"account": ACCOUNT, "owner": OWNER})

    assert telemetry_view(factory, **scope)["oldest_unknown"]["claim_id"] == "older_cnc"
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO public.order_trade_fills (
                account_id, trade_id, order_id, instrument_token, exchange, tradingsymbol,
                product, transaction_type, quantity, price, fill_timestamp, applied_to_position
            ) VALUES (
                :account, 'cnc-trade', 'cnc-order', 42, 'NSE', 'DELIVERY',
                'CNC', 'BUY', 10, 100, '2026-12-15 04:01:00Z', TRUE
            )
        """), {"account": ACCOUNT})

    view = telemetry_view(factory, **scope)
    assert view["broker_acceptance"]["recorded_at"] == "2026-12-17T09:00:00+00:00"
    assert view["partial_fill"]["filled_quantity"] == 4
    assert view["ingestion_lag"]["delay_seconds"] == 3
    assert view["ingestion_backlog"]["age_seconds"] == 3582
    failure = view["ingestion_failure"]
    assert failure["order_id"] == "failed_order"
    assert failure["received_at"] == "2026-12-17T09:00:01+00:00"
    assert "last_error" not in failure
    assert "private processing detail" not in str(failure)
    assert view["oldest_unknown"]["claim_id"] == "stale_working"
    assert view["confirmed_flat"]["operation_id"] == "my_close"


def test_watchdog_scope_includes_worker_protection_and_held_positions(pg, monkeypatch):
    from backend.app import database
    from backend.platform import status
    from backend.platform.telemetry import telemetry_view
    from backend.strategies import market_session

    factory, connect_db = pg
    monkeypatch.setattr(database, "get_db_connection", connect_db)
    monkeypatch.setattr(market_session, "_CALENDAR_DAYS", {})
    account = "kite:WATCH123"
    bindings = {"account": account, "owner": OWNER}
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO public.kite_sessions (session_id, access_token, broker_user_id)
            VALUES ('system', 'fixture-session-placeholder', 'WATCH123')
        """))
        db.execute(text("""
            WITH sources AS (
                INSERT INTO public.exchange_calendar_source_documents (
                    exchange, segment, official_source_reference, official_source_document_sha256,
                    canonical_csv_sha256, parser_version, calendar_version, actor, reason
                ) VALUES
                    ('NSE', 'CM', 'test', repeat('a', 64), repeat('b', 64), 'test', 1, :owner, 'test'),
                    ('MCX', 'COM', 'test', repeat('a', 64), repeat('b', 64), 'test', 1, :owner, 'test')
                RETURNING exchange, segment, source_document_id
            )
            INSERT INTO public.exchange_calendar_sessions (
                exchange, segment, source_document_id, session_date, calendar_version,
                session_type, opens_at, closes_at, verified
            )
            SELECT exchange, segment, source_document_id, DATE '2026-12-17', 1,
                   'REGULAR', TIME '09:15',
                   CASE WHEN exchange = 'MCX' THEN TIME '23:55' ELSE TIME '15:30' END, true
            FROM sources
        """), bindings)
        db.execute(text("""
            INSERT INTO public.strategies (id, owner_id, name, account_scope)
            VALUES ('setup', :owner, 'test setup', :account)
        """), bindings)
        db.execute(text("""
            INSERT INTO public.account_positions
                (account_id, instrument_token, product, exchange, tradingsymbol, net_quantity)
            VALUES ('kite:OTHER', 9, 'MIS', 'MCX', 'OTHER', 1)
        """))
        db.execute(text("""
            INSERT INTO public.strategy_position_projection (
                account_id, strategy_id, execution_environment, identity_kind, identity_key, product,
                instrument_token, exchange, tradingsymbol, net_quantity, projection_version
            ) VALUES (:account, 'setup', 'paper', 'raw', 'paper-book', 'MIS', 8, 'NFO', 'PAPER', 1, 1)
        """), bindings)

    sessions, exposure, held, work_pending = status._watch_scope(factory, NOW)
    assert sessions == dict(NSE="closed", BSE="closed", NFO="closed", BFO="closed", MCX="open")
    assert (exposure, held) == ("none_recorded", [])
    assert not work_pending

    after_hours = NOW.replace(hour=18, minute=27)  # 23:57 IST, after the verified MCX close.
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO public.kite_write_claims
                (claim_id, account_id, exchange, tradingsymbol, product, side, quantity,
                 purpose, client_order_ref, state, source)
            VALUES ('watchdog-unknown', :account, 'NSE', 'TEST', 'MIS', 'SELL', 1,
                    'reduction', 'watchdog-order', 'unknown', 'test')
        """), bindings)
    sessions, exposure, held, work_pending = status._watch_scope(factory, after_hours)
    assert set(sessions.values()) == {"closed"}
    assert (exposure, held, work_pending) == ("outstanding", [], True)
    with factory.begin() as db:
        db.execute(text("""
            UPDATE public.kite_write_claims SET state = 'not_sent' WHERE claim_id = 'watchdog-unknown'
        """))
    _, exposure, held, work_pending = status._watch_scope(factory, after_hours)
    assert (exposure, held, work_pending) == ("none_recorded", [], False)

    state = {
        "backend_protection_state": {
            "status": "triggered",
            "triggered_rule": "stop_loss",
            "exit_claim_id": "exit-claim",
            "exit_claimed_at": "2026-12-17T09:45:00+00:00",
            "details": {"option_run_id": "option-run"},
        }
    }
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO public.algo_worker_runs
                (strategy_run_id, token_id, template_id, account_scope, execution_mode)
            VALUES ('worker-run', 'fixture-token-placeholder', 'template', :account, 'live')
        """), bindings)
        db.execute(text("""
            INSERT INTO public.strategy_run_bindings (
                strategy_run_id, strategy_id, owner_id, account_id, execution_environment, bound_by, binding_source
            ) VALUES ('worker-run', 'setup', :owner, :account, 'live', :owner, 'hosted_job')
        """), bindings)
        db.execute(text("""
            INSERT INTO public.option_run_states (strategy_run_id, strategy_name, product, status)
            VALUES ('option-run', 'test option run', 'MIS', 'entered')
        """))
        db.execute(text("""
            INSERT INTO public.option_protection_owners (
                option_run_id, strategy_id, account_id, execution_environment, owner_run_id,
                policy_version, policy, action_state
            ) VALUES ('option-run', 'setup', :account, 'live', 'worker-run', 'v1', '{}', 'claimed')
        """), bindings)
        db.execute(text("""
            UPDATE public.algo_worker_runs
            SET runtime_state_json = CAST(:state AS jsonb)
            WHERE strategy_run_id = 'worker-run'
        """), {"state": json.dumps(state)})

    _, exposure, held, work_pending = status._watch_scope(factory, NOW)
    assert exposure == "outstanding"
    assert held == [(None, None)]
    assert not work_pending
    trigger = telemetry_view(factory, now=NOW, owner_id=OWNER, account_id=account)["last_trigger"]
    assert trigger["recorded_at"] == "2026-12-17T09:45:00+00:00"
    assert trigger["claim_key"] == "exit-claim"
    assert trigger["option_run_id"] == "option-run"

    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO public.account_positions
                (account_id, instrument_token, product, exchange, tradingsymbol, net_quantity)
            VALUES (:account, 100, 'MIS', 'MCX', 'HELD', -1)
        """), bindings)
        db.execute(text("""
            INSERT INTO public.strategy_position_projection (
                account_id, strategy_id, execution_environment, identity_kind, identity_key, product,
                instrument_token, exchange, tradingsymbol, net_quantity, projection_version
            ) VALUES (:account, 'setup', 'live', 'raw', 'live-book', 'MIS', 200, 'NFO', 'HELD', 1, 1)
        """), bindings)
    _, exposure, held, work_pending = status._watch_scope(factory, NOW)
    assert exposure == "outstanding"
    assert set(held) == {(None, None), ("MCX", 100), ("NFO", 200)}
    assert not work_pending


def test_session_stream_row_version_fences_restart_after_rotation(pg, monkeypatch):
    from backend.broker_api.session import restart_probe

    factory, _ = pg
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO public.kite_sessions(session_id, access_token, broker_user_id)
            VALUES ('system', 'fake-a', 'SIM')
            ON CONFLICT(session_id) DO UPDATE SET access_token='fake-a', broker_user_id='SIM'
        """))
        version = restart_probe._session(db)[2]
    monkeypatch.setattr(restart_probe.trading_readiness, "entry_gate_cached", lambda: (True, {}))
    monkeypatch.setattr(restart_probe, "_evidence", ("kite:SIM", version, restart_probe.monotonic() + 10))
    with factory.begin() as db:
        assert restart_probe.session_restart_ready("kite:SIM", db=db)
        db.execute(text("UPDATE public.kite_sessions SET access_token='fake-b' WHERE session_id='system'"))
        assert not restart_probe.session_restart_ready("kite:SIM", db=db)
