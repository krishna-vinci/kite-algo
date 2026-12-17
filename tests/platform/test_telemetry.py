import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from backend.platform.telemetry import telemetry_view


OWNER = "app:operator"
ACCOUNT = "kite:TEST123"
NOW = datetime(2026, 12, 17, 10, tzinfo=timezone.utc)
WRITER_MODULE = "backend.broker_api.orders.writer"


@pytest.fixture
def store():
    engine = create_engine("sqlite:///:memory:")
    with engine.connect() as conn:
        conn.exec_driver_sql("ATTACH DATABASE ':memory:' AS public")
        for table in (
            "strategy_run_bindings (strategy_run_id, account_id, owner_id, strategy_id)",
            "worker_execution_events (cursor, strategy_run_id, account_id, "
            "event_kind, event_source, event_type, created_at)",
            "strategy_jobs (id, strategy_id, owner_id, account_scope, "
            "status, attempt, lease_until, last_progress_at)",
            "hosted_execution_requests (owner_id, account_id, execution_environment, status, created_at)",
            "kite_write_claims (claim_id, account_id, exchange, tradingsymbol, product, state, created_at)",
            "journal_v3_protection_triggers (worker_run_id, option_run_id, claim_key, triggered_at, state)",
            "canonical_order_events (id, account_id, order_id, status, created_at, processing_state, "
            "processed_at, quantity INTEGER, filled_quantity INTEGER)",
            "account_close_operations (operation_id, account_id, actor, state, updated_at)",
        ):
            conn.exec_driver_sql(f"CREATE TABLE public.{table}")
        factory = sessionmaker(bind=conn)
        yield factory
    engine.dispose()


def read(store):
    return telemetry_view(store, now=NOW, owner_id=OWNER, account_id=ACCOUNT)


def set_writer_snapshot(monkeypatch, read_snapshot):
    writer = SimpleNamespace(health_snapshot=read_snapshot)
    monkeypatch.setitem(sys.modules, WRITER_MODULE, SimpleNamespace(kite_writer=writer))


def test_owner_and_account_scope_and_distinct_runtime_evidence(store):
    with store.begin() as db:
        for sql in (
            """INSERT INTO public.strategy_run_bindings VALUES
                ('mine', 'kite:TEST123', 'app:operator', 'setup'),
                ('other_owner', 'kite:TEST123', 'app:other', 'private_strategy'),
                ('other_account', 'kite:OTHER', 'app:operator', 'other_setup')""",
            """INSERT INTO public.worker_execution_events VALUES
                (1, 'mine', 'kite:TEST123', 'decision', 'worker', 'decision.skip', '2026-12-17 09:00:00'),
                (2, 'mine', 'kite:TEST123', 'execution', 'worker', 'execution.filled', '2026-12-17 09:03:00'),
                (3, 'other_owner', 'kite:TEST123', 'decision', 'worker', 'decision.skip', '2026-12-17 09:04:00'),
                (4, 'other_account', 'kite:OTHER', 'decision', 'worker', 'decision.skip', '2026-12-17 09:04:00')""",
            """INSERT INTO public.strategy_jobs VALUES
                ('expired', 'setup', 'app:operator', 'kite:TEST123', 'running', 1, '2026-12-17 09:30:00', NULL),
                ('healthy', 'setup', 'app:operator', 'kite:TEST123', 'running', 2,
                 '2026-12-17 10:30:00', '2026-12-17 09:15:00'),
                ('unrelated', 'private', 'app:other', 'kite:TEST123', 'running', 1,
                 '2026-12-17 09:01:00', '2026-12-17 09:55:00')""",
            """INSERT INTO public.hosted_execution_requests VALUES
                ('app:operator', 'kite:TEST123', 'live', 'queued', '2026-12-17 09:20:00'),
                ('app:operator', 'kite:TEST123', 'live', 'dispatching', '2026-12-17 09:22:00'),
                ('app:operator', 'kite:TEST123', 'paper', 'queued', '2026-12-17 09:23:00'),
                ('app:other', 'kite:TEST123', 'live', 'queued', '2026-12-17 09:24:00'),
                ('app:operator', 'kite:OTHER', 'live', 'queued', '2026-12-17 09:25:00')""",
            """INSERT INTO public.journal_v3_protection_triggers VALUES
                ('mine', 'option_run', 'claim', '2026-12-17 09:26:00', '{"exit_claimed_at":"2026-12-17T09:26:00Z"}'),
                ('mine', 'option_run', 'fallback', '2026-12-17 09:55:00', '{}'),
                ('other_owner', 'private', 'private', '2026-12-17 09:56:00',
                 '{"exit_claimed_at":"2026-12-17T09:56:00Z"}')""",
        ):
            db.execute(text(sql))

    view = read(store)
    assert view["account_scope"] == "kite:TES***"
    assert view["last_decision"]["run_id"] == "mine"
    assert view["last_decision"]["event_type"] == "decision.skip"
    assert view["supervisor_lease"]["state"] == "expired"
    assert view["supervisor_lease"]["job_id"] == "expired"
    assert view["strategy_progress"]["job_id"] == "healthy"
    assert view["dispatch_queue"]["depth"] == 1
    assert view["writer_queue"]["scope"] == "process"
    assert view["last_trigger"]["claim_key"] == "claim"
    assert view["confirmed_flat"]["state"] == "unknown"


def test_broker_observation_ingestion_and_confirmed_flat_use_distinct_evidence(store):
    with store.begin() as db:
        db.execute(text("""
            INSERT INTO public.canonical_order_events VALUES
                (1, 'kite:TEST123', 'accepted', 'OPEN', '2026-12-17 09:00:00',
                 'processed', '2026-12-17 09:00:01', 10, 0),
                (2, 'kite:TEST123', 'accepted', 'OPEN', '2026-12-17 09:00:02',
                 'processed', '2026-12-17 09:00:05', 10, 4),
                (3, 'kite:TEST123', 'accepted', 'COMPLETE', '2026-12-17 09:00:10',
                 'processed', '2026-12-17 09:00:17', 10, 10),
                (4, 'kite:TEST123', 'rejected', 'REJECTED', '2026-12-17 09:00:18',
                 'pending', NULL, 10, 0),
                (5, 'kite:OTHER', 'private', 'OPEN', '2026-12-17 09:00:20',
                 'processed', '2026-12-17 09:00:30', 10, 5),
                (6, 'kite:TEST123', 'failed_ingestion', 'UNKNOWN', '2026-12-17 09:00:07',
                 'failed', NULL, 10, 0),
                (7, 'kite:OTHER', 'foreign_failure', 'UNKNOWN', '2026-12-17 09:00:22',
                 'failed', NULL, 10, 0)
        """))
        db.execute(text("""
            INSERT INTO public.kite_write_claims VALUES
                ('not_sent', 'kite:TEST123', 'NSE', 'TEST', 'MIS', 'not_sent', '2026-12-15 02:00:00'),
                ('old_unknown', 'kite:OTHER', 'NSE', 'OTHER', 'MIS', 'unknown', '2026-12-15 03:00:00'),
                ('oldest', 'kite:TEST123', 'NSE', 'TEST', 'MIS', 'working', '2026-12-16 02:00:00'),
                ('new_unknown', 'kite:TEST123', 'NSE', 'TEST', 'MIS', 'unknown', '2026-12-17 09:01:00')
        """))
        db.execute(text("""
            INSERT INTO public.account_close_operations VALUES
                ('owned_close', 'kite:TEST123', 'app:operator', 'complete', '2026-12-17 09:30:00'),
                ('other_owner', 'kite:TEST123', 'app:other', 'complete', '2026-12-17 09:35:00'),
                ('other_account', 'kite:OTHER', 'app:operator', 'complete', '2026-12-17 09:40:00'),
                ('incomplete', 'kite:TEST123', 'app:operator', 'working', '2026-12-17 09:55:00')
        """))

    view = read(store)
    assert view["broker_acceptance"]["order_id"] == "accepted"
    assert view["broker_acceptance"]["recorded_at"].startswith("2026-12-17 09:00:00")
    assert view["partial_fill"]["filled_quantity"] == 4
    assert view["partial_fill"]["recorded_at"].startswith("2026-12-17 09:00:02")
    assert view["ingestion_lag"]["delay_seconds"] == 7
    assert view["ingestion_backlog"]["order_id"] == "rejected"
    assert view["ingestion_backlog"]["age_seconds"] == 3582
    assert view["ingestion_failure"] == {
        "state": "recorded",
        "source": "historical_canonical_event_failure",
        "event_id": 6,
        "order_id": "failed_ingestion",
        "received_at": "2026-12-17 09:00:07",
        "next_action": "Inspect the canonical event and reconcile the affected order.",
    }
    assert view["oldest_unknown"]["claim_id"] == "oldest"
    assert view["oldest_unknown"]["next_action"]
    assert view["confirmed_flat"]["operation_id"] == "owned_close"


def test_absent_scope_and_absent_evidence_leave_no_event_timestamp(store, monkeypatch):
    def should_not_open():
        pytest.fail("Read telemetry without owner and account scope")

    with monkeypatch.context() as isolated:
        set_writer_snapshot(isolated, should_not_open)
        unscoped = telemetry_view(should_not_open, now=NOW, owner_id=OWNER, account_id="")
    assert unscoped["dispatch_queue"]["state"] == "unknown"
    assert unscoped["writer_queue"]["state"] == "unknown"
    monkeypatch.delitem(sys.modules, WRITER_MODULE, raising=False)
    with store.begin() as db:
        db.execute(text("""
            INSERT INTO public.canonical_order_events VALUES
                (9, 'kite:TEST123', 'old_failure', 'UNKNOWN', '2026-12-16 09:59:59',
                 'failed', NULL, 10, 0)
        """))
    view = read(store)
    assert WRITER_MODULE not in sys.modules
    assert view["writer_queue"]["state"] == "unknown"
    assert view["dispatch_queue"]["depth"] == 0
    for key in ("last_decision", "supervisor_lease", "strategy_progress",
                "ingestion_lag", "ingestion_backlog", "ingestion_failure",
                "oldest_unknown", "last_trigger", "broker_acceptance",
                "partial_fill", "confirmed_flat"):
        assert view[key]["state"] == "unknown"
        assert "recorded_at" not in view[key]


def test_process_writer_evidence_survives_database_failure_and_only_returns_aggregates(monkeypatch):
    set_writer_snapshot(monkeypatch, lambda: {
        "scope": "process",
        "owns_writer_lock": True,
        "ready": True,
        "queued": {"reduction": 2, "normal": 3, "unknown_priority": 99},
        "in_flight": 1,
        "account_id": "kite:OTHER",
        "order_id": "private_order",
    })

    def unavailable():
        raise OperationalError(None, None, OSError("database unavailable"))

    view = read(unavailable)
    assert view["writer_queue"] == {
        "state": "recorded",
        "source": "in_process_kite_writer_queue",
        "scope": "process",
        "owns_writer_lock": True,
        "ready": True,
        "queued": {"reduction": 2, "normal": 3},
        "in_flight": 1,
        "next_action": None,
    }
    assert view["dispatch_queue"]["state"] == "unknown"
