"""Evidence classification + collector tests (no HTTP, no database).

The pure `assess` function is exercised across the four explicit cases and every
evidence axis; the connector is then driven with fake worker/paper services to
show how persisted state maps to evidence (including unavailable sources).
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from backend.strategies import service as strategy_service
from backend.strategies.reconciliation import (
    BLOCK_AUTHORITY_ACTIVE,
    BLOCK_EVIDENCE_UNAVAILABLE,
    BLOCK_EXECUTION_QUIESCENCE_UNVERIFIED,
    BLOCK_JOB_ACTIVE,
    BLOCK_OPEN_EXPOSURE,
    BLOCK_OUTSTANDING_WORK,
    BLOCK_PROCESS_CLEANUP_UNKNOWN,
    BLOCK_PROCESS_CLEANUP_UNRESOLVED,
    BLOCK_WORK_UNKNOWN,
    CASE_BLOCKED,
    CASE_DATA_ONLY_COMPLETED,
    CASE_TRADING_SETTLED_FLAT,
    CASE_UNLAUNCHED,
    ReconciliationEvidence,
    assess,
)
from backend.strategies.reconciliation_service import ReconciliationEvidenceCollector


def _ev(**overrides) -> ReconciliationEvidence:
    base = dict(
        job_id="hsj_1",
        strategy_id="hs_1",
        attempt=1,
        replacement_blocked=True,
        job_status="recovery_required",
        launched=True,
        trade_capable=True,
        process_cleanup_state="confirmed",
        authority_state="revoked",
        work_state="settled",
        exposure_state="flat",
        protection_state="settled",
    )
    base.update(overrides)
    return ReconciliationEvidence(**base)


# ---------------------------------------------------------------------------
# pure assessment
# ---------------------------------------------------------------------------


def test_case_unlaunched_allowed():
    result = assess(_ev(launched=False, work_state="none", exposure_state="not_applicable", process_cleanup_state=None))
    assert result.allowed and result.case == CASE_UNLAUNCHED


def test_case_data_only_completed_allowed():
    result = assess(_ev(trade_capable=False, exposure_state="not_applicable"))
    assert result.allowed and result.case == CASE_DATA_ONLY_COMPLETED


def test_trading_capable_requires_verified_quiescence():
    # No durable execution-settlement barrier exists, so quiescence is unverified
    # and a trading-capable attempt stays blocked.
    blocked = assess(_ev())
    assert not blocked.allowed
    assert BLOCK_EXECUTION_QUIESCENCE_UNVERIFIED in blocked.blocking_reasons
    # If a real barrier ever establishes quiescence, the case becomes allowed.
    allowed = assess(_ev(quiescence_state="verified"))
    assert allowed.allowed and allowed.case == CASE_TRADING_SETTLED_FLAT


def test_open_exposure_blocked():
    result = assess(_ev(exposure_state="open"))
    assert not result.allowed and BLOCK_OPEN_EXPOSURE in result.blocking_reasons


def test_outstanding_work_blocked():
    result = assess(_ev(work_state="outstanding"))
    assert not result.allowed and BLOCK_OUTSTANDING_WORK in result.blocking_reasons


def test_unknown_work_blocked():
    result = assess(_ev(work_state="unknown"))
    assert not result.allowed and BLOCK_WORK_UNKNOWN in result.blocking_reasons


def test_cleanup_unknown_and_unresolved_blocked():
    assert assess(_ev(process_cleanup_state=None)).reason_code == BLOCK_PROCESS_CLEANUP_UNKNOWN
    assert assess(_ev(process_cleanup_state="unresolved")).reason_code == BLOCK_PROCESS_CLEANUP_UNRESOLVED


def test_authority_active_blocked():
    result = assess(_ev(authority_state="active"))
    assert not result.allowed and BLOCK_AUTHORITY_ACTIVE in result.blocking_reasons


def test_unavailable_evidence_blocked_and_wins():
    result = assess(_ev(unavailable=["paper_runtime"], evidence_complete=False))
    assert not result.allowed and result.reason_code == BLOCK_EVIDENCE_UNAVAILABLE


def test_active_job_not_a_reconciliation_target():
    result = assess(_ev(job_status="running"))
    assert not result.allowed and result.reason_code == BLOCK_JOB_ACTIVE


def test_not_blocked_when_terminal():
    result = assess(_ev(job_status="stopped", replacement_blocked=False))
    assert not result.allowed and result.reason_code == "HOSTED_JOB_NOT_BLOCKED"


def test_terminal_label_alone_does_not_unblock():
    """A terminal status with unknown cleanup/work must still be blocked."""
    result = assess(_ev(job_status="recovery_required", process_cleanup_state=None, work_state="unknown"))
    assert not result.allowed


# ---------------------------------------------------------------------------
# collector (fake worker + paper services)
# ---------------------------------------------------------------------------


class FakeWorker:
    def __init__(self, *, run=None, token_status=None, live_positions=None):
        self.run = run
        self.token_status = token_status
        self.live_positions = live_positions or []
        self.raise_run = False
        self.raise_token = False

    async def get_run(self, run_id):
        if self.raise_run:
            raise RuntimeError("run store down")
        return self.run

    async def get_token_status(self, token_id):
        if self.raise_token:
            raise RuntimeError("token store down")
        return self.token_status

    async def list_live_strategy_broker_positions(self, *, strategy_run_id, account_id):
        return list(self.live_positions)


class FakePaper:
    """Production-shaped read-only settlement view (no ensure_account)."""

    def __init__(self, payload=None, *, raise_error=False):
        self.payload = payload
        self.raise_error = raise_error
        self.calls = 0

    async def get_strategy_run_settlement_readonly(self, account_scope, strategy_run_id):
        self.calls += 1
        if self.raise_error:
            raise RuntimeError("paper down")
        return self.payload


def _settlement(*, run_state, order_count=0, pending_order_count=0, account="kite:paper", run_id="run_1", coverage_complete=True):
    return {
        "account_scope": account,
        "strategy_run_id": run_id,
        "run_state": run_state,
        "order_count": order_count,
        "pending_order_count": pending_order_count,
        "coverage_complete": coverage_complete,
    }


class _Missing:
    pass


_MISSING = _Missing()


def _run_state(positions, *, run_id="run_1", is_stale=False, last_event_at="2026-09-15T10:00:00+00:00"):
    open_qty = 0
    if isinstance(positions, list):
        for position in positions:
            if isinstance(position, dict):
                try:
                    open_qty += abs(int(position.get("net_quantity") or 0))
                except (TypeError, ValueError):
                    pass
    state = {
        "strategy_run_id": run_id,
        "strategy_id": run_id,
        "is_stale": is_stale,
        "status": "open" if open_qty else "closed",
        "last_event_at": last_event_at,
    }
    if positions is not _MISSING:
        state["positions"] = positions
    return state


def _job(**overrides):
    base = dict(
        id="hsj_1",
        strategy_id="hs_1",
        attempt=1,
        status="recovery_required",
        desired_state="started",
        execution_mode="paper",
        account_scope="kite:paper",
        run_id="run_1",
        token_id="worker_1",
        handoff_at=datetime.now(timezone.utc),
        reconciled_at=None,
        process_cleanup_state="confirmed",
        process_cleanup_at=datetime.now(timezone.utc),
        process_cleanup_actor="sup-1",
        capabilities_snapshot=strategy_service.build_capabilities_snapshot(trade=True),
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _collector(worker, paper):
    return ReconciliationEvidenceCollector(worker_repo=worker, paper_runtime=paper)


@pytest.mark.asyncio
async def test_collector_trading_evidence_but_quiescence_unverified_blocks():
    job = _job()
    worker = FakeWorker(run={"status": "closed", "runtime_state": {}}, token_status="revoked")
    paper = FakePaper(_settlement(run_state=_run_state([{"net_quantity": 0}]), order_count=2))
    evidence = await _collector(worker, paper).collect(job)
    assert evidence.work_state == "settled"
    assert evidence.exposure_state == "flat"
    assert evidence.evidence_complete
    assert evidence.quiescence_state == "unverified"
    result = assess(evidence)
    assert not result.allowed
    assert BLOCK_EXECUTION_QUIESCENCE_UNVERIFIED in result.blocking_reasons
    # Read-only path used; no ensure_account-style PnL call.
    assert paper.calls == 1


@pytest.mark.asyncio
async def test_collector_nested_positions_nonzero_stays_blocked():
    job = _job()
    worker = FakeWorker(run={"status": "closed", "runtime_state": {}}, token_status="revoked")
    paper = FakePaper(_settlement(run_state=_run_state([{"net_quantity": 75}]), order_count=2))
    evidence = await _collector(worker, paper).collect(job)
    assert evidence.exposure_state == "open"
    result = assess(evidence)
    assert not result.allowed and BLOCK_OPEN_EXPOSURE in result.blocking_reasons


@pytest.mark.asyncio
async def test_collector_none_and_missing_and_malformed_stay_unknown():
    job = _job()
    worker = FakeWorker(run={"status": "closed", "runtime_state": {}}, token_status="revoked")

    # None payload (blank run id) → unknown, not flat.
    evidence = await _collector(worker, FakePaper(None)).collect(job)
    assert evidence.exposure_state == "unknown" and not assess(evidence).allowed

    # run_state missing but orders exist → unknown.
    evidence = await _collector(worker, FakePaper(_settlement(run_state=None, order_count=3))).collect(job)
    assert evidence.exposure_state == "unknown" and "paper_run_state" in evidence.unavailable

    # positions key missing → unknown.
    evidence = await _collector(worker, FakePaper(_settlement(run_state=_run_state(_MISSING), order_count=1))).collect(job)
    assert evidence.exposure_state == "unknown" and "paper_positions" in evidence.unavailable

    # malformed quantity → unknown.
    bad = _settlement(run_state=_run_state([{"net_quantity": "not-a-number"}]), order_count=1)
    evidence = await _collector(worker, FakePaper(bad)).collect(job)
    assert evidence.exposure_state == "unknown" and not assess(evidence).allowed


@pytest.mark.asyncio
async def test_collector_confirmed_empty_run_state_is_flat_not_unknown():
    job = _job()
    worker = FakeWorker(run={"status": "closed", "runtime_state": {}}, token_status="revoked")
    paper = FakePaper(_settlement(run_state=None, order_count=0))
    evidence = await _collector(worker, paper).collect(job)
    assert evidence.work_state == "none"
    assert evidence.exposure_state == "flat"
    assert evidence.evidence_complete
    # Trading-capable, so still blocked on unverified quiescence (not on evidence).
    assert assess(evidence).reason_code == BLOCK_EXECUTION_QUIESCENCE_UNVERIFIED


@pytest.mark.asyncio
async def test_collector_truncated_coverage_is_blocked():
    job = _job()
    worker = FakeWorker(run={"status": "closed", "runtime_state": {}}, token_status="revoked")
    paper = FakePaper(
        _settlement(run_state=_run_state([{"net_quantity": 0}]), order_count=1, coverage_complete=False)
    )
    evidence = await _collector(worker, paper).collect(job)
    assert "paper_settlement_incomplete" in evidence.unavailable
    assert evidence.exposure_state == "unknown" and evidence.work_state == "unknown"
    assert assess(evidence).reason_code == BLOCK_EVIDENCE_UNAVAILABLE


@pytest.mark.asyncio
async def test_collector_closed_run_with_pending_work_stays_blocked():
    job = _job()
    # Worker status is closed, but authoritative order evidence shows work pending.
    worker = FakeWorker(run={"status": "closed", "runtime_state": {}}, token_status="revoked")
    paper = FakePaper(_settlement(run_state=_run_state([{"net_quantity": 0}]), order_count=2, pending_order_count=1))
    evidence = await _collector(worker, paper).collect(job)
    assert evidence.work_state == "outstanding"
    assert BLOCK_OUTSTANDING_WORK in assess(evidence).blocking_reasons


@pytest.mark.asyncio
async def test_collector_unavailable_paper_is_blocked():
    job = _job()
    worker = FakeWorker(run={"status": "closed", "runtime_state": {}}, token_status="revoked")
    evidence = await _collector(worker, None).collect(job)
    assert "paper_settlement" in evidence.unavailable
    assert evidence.exposure_state == "unknown"
    assert assess(evidence).reason_code == BLOCK_EVIDENCE_UNAVAILABLE


@pytest.mark.asyncio
async def test_collector_attribution_mismatch_is_blocked():
    job = _job()
    worker = FakeWorker(run={"status": "closed", "runtime_state": {}}, token_status="revoked")
    paper = FakePaper(_settlement(run_state=_run_state([], run_id="run_OTHER"), order_count=1))
    evidence = await _collector(worker, paper).collect(job)
    assert "paper_run_state_attribution" in evidence.unavailable
    assert not assess(evidence).allowed


@pytest.mark.asyncio
async def test_collector_authority_active_blocked():
    job = _job()
    worker = FakeWorker(run={"status": "closed", "runtime_state": {}}, token_status="active")
    paper = FakePaper(_settlement(run_state=_run_state([{"net_quantity": 0}]), order_count=1))
    evidence = await _collector(worker, paper).collect(job)
    assert evidence.authority_state == "active"
    assert BLOCK_AUTHORITY_ACTIVE in assess(evidence).blocking_reasons


@pytest.mark.asyncio
async def test_data_only_completion_does_not_require_closed_run():
    job = _job(
        handoff_at=None,
        run_id="run_1",
        token_id=None,
        capabilities_snapshot=strategy_service.build_capabilities_snapshot(trade=False),
    )
    # Trading worker run is still open, but data-only has no trading work.
    worker = FakeWorker(run={"status": "open", "runtime_state": {}}, token_status=None)
    evidence = await _collector(worker, None).collect(job)
    assert evidence.trade_capable is False
    assert evidence.work_state == "none"
    assert evidence.exposure_state == "not_applicable"
    result = assess(evidence)
    # Unlaunched (no handoff) is case 1; a launched data-only attempt is case 2.
    assert result.case in {CASE_UNLAUNCHED, CASE_DATA_ONLY_COMPLETED}


# ---------------------------------------------------------------------------
# authoritative strategy-attributed order query (coverage detection)
# ---------------------------------------------------------------------------


def test_attributed_order_query_filters_by_strategy_and_flags_truncation():
    from sqlalchemy import create_engine, event, text
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from backend.paper_runtime.repository import SqlAlchemyPaperRepository

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _attach(dbapi_connection, connection_record):
        _ = connection_record
        cursor = dbapi_connection.cursor()
        cursor.execute("ATTACH DATABASE ':memory:' AS public")
        cursor.close()

    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE public.paper_orders (
                    account_scope TEXT NOT NULL,
                    order_id TEXT PRIMARY KEY,
                    instrument_token INTEGER,
                    exchange TEXT,
                    tradingsymbol TEXT,
                    product TEXT,
                    transaction_type TEXT,
                    order_type TEXT,
                    quantity INTEGER,
                    filled_quantity INTEGER,
                    pending_quantity INTEGER,
                    price TEXT,
                    trigger_price TEXT,
                    average_price TEXT,
                    status TEXT,
                    placed_at TEXT,
                    updated_at TEXT,
                    completed_at TEXT,
                    metadata_json TEXT
                )
                """
            )
        )
        for index, run_id in enumerate(["run_1", "run_1", "run_2"]):
            conn.execute(
                text(
                    "INSERT INTO public.paper_orders "
                    "(account_scope, order_id, instrument_token, transaction_type, quantity, status, "
                    " placed_at, updated_at, metadata_json) "
                    "VALUES ('kite:paper', :oid, 1, 'buy', 1, 'filled', :ts, :ts, :meta)"
                ),
                {
                    "oid": f"o{index}",
                    "ts": f"2026-09-15T10:0{index}:00+00:00",
                    "meta": '{"strategy_run_id": "%s"}' % run_id,
                },
            )

    repo = SqlAlchemyPaperRepository(session_factory=sessionmaker(bind=engine))
    orders, complete = repo.list_orders_for_strategy("kite:paper", "run_1")
    assert len(orders) == 2 and complete is True

    # Truncation is reported as incomplete coverage, never as "settled".
    orders, complete = repo.list_orders_for_strategy("kite:paper", "run_1", limit=1)
    assert len(orders) == 1 and complete is False


@pytest.fixture
def live_book(monkeypatch):
    from backend.strategies.attribution import PositionKey, SqlAttributionStore

    monkeypatch.setattr(SqlAttributionStore, "iter_adjustment_facts", lambda self, **kw: [])
    monkeypatch.setattr(SqlAttributionStore, "resolve_fact_identity", lambda self, fact, **kw:
                        PositionKey("live", "canonical", fact.tradingsymbol, fact.product))
    from sqlalchemy import create_engine, event, text
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _attach(dbapi_connection, connection_record):
        _ = connection_record
        cursor = dbapi_connection.cursor()
        cursor.execute("ATTACH DATABASE ':memory:' AS public")
        cursor.close()

    with engine.begin() as conn:
        for table in ("worker_live_execution_links", "live_order_intents"):
            conn.execute(text(f"CREATE TABLE public.{table} (account_id, broker_order_id, strategy_run_id)"))
        conn.execute(text("""CREATE TABLE public.order_trade_fills (
            account_id, order_id, trade_id, instrument_token, exchange, tradingsymbol,
            product, transaction_type, quantity, fill_timestamp, payload_json)"""))
        conn.execute(text("""CREATE TABLE public.option_protection_owners (
            account_id, strategy_id, execution_environment, state, option_run_id, action_state)"""))
        conn.execute(text("CREATE TABLE public.option_run_states (strategy_run_id, status)"))
        conn.execute(
            text(
                """
                CREATE TABLE public.strategy_run_bindings (
                    strategy_run_id TEXT PRIMARY KEY,
                    strategy_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    execution_environment TEXT NOT NULL
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE public.strategy_projection_state (
                    account_id TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    execution_environment TEXT NOT NULL,
                    projection_version INTEGER NOT NULL, last_rebuild_at TEXT
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE public.strategy_position_projection (
                    account_id TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    execution_environment TEXT NOT NULL,
                    net_quantity INTEGER NOT NULL, identity_kind, identity_key, product
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE public.order_request_steps (
                    account_id TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    execution_environment TEXT NOT NULL,
                    state TEXT NOT NULL
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE public.account_ingest_state (
                    account_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    last_complete_ingest_at TEXT
                )
                """
            )
        )
        params = {
            "account": "kite:live",
            "strategy": "hs_live",
            "run": "run_live",
        }
        conn.execute(
            text(
                """
                INSERT INTO public.strategy_run_bindings
                    (strategy_run_id, strategy_id, owner_id, account_id, execution_environment)
                VALUES (:run, :strategy, 'owner', :account, 'live')
                """
            ),
            params,
        )
        conn.execute(
            text(
                """
                INSERT INTO public.strategy_projection_state
                    (account_id, strategy_id, execution_environment, projection_version)
                VALUES (:account, :strategy, 'live', 1)
                """
            ),
            params,
        )
        conn.execute(
            text(
                """
                INSERT INTO public.order_request_steps
                    (account_id, strategy_id, execution_environment, state)
                VALUES (:account, :strategy, 'live', 'residual_abandoned')
                """
            ),
            params,
        )
        conn.execute(
            text(
                """
                INSERT INTO public.account_ingest_state
                    (account_id, status, last_complete_ingest_at)
                VALUES (:account, 'idle', '2026-12-07T04:30:00+00:00')
                """
            ),
            params,
        )

    collector = ReconciliationEvidenceCollector(
        worker_repo=None,
        session_factory=sessionmaker(bind=engine),
    )
    job = _job(strategy_id="hs_live", account_scope="kite:live", run_id="run_live", execution_mode="live")
    return engine, lambda: collector._live_settlement(job)


def test_live_collector_counts_residual_abandoned_as_resolved(live_book):
    _, collect = live_book
    settlement = collect()
    assert settlement["work_state"] == "settled"
    assert settlement["exposure_state"] == "flat"
    assert settlement["unavailable"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("reason,quantity,required", [
    ("live_stale_unprotected", 0, False), ("live_stale_unprotected", 75, True), ("other", 0, True),
])
async def test_missing_protection_flag_is_moot_only_for_a_flat_book(reason, quantity, required):
    worker = FakeWorker(token_status="revoked", run={"status": "closed", "runtime_state": {
        "runtime_recovery": {"reason": reason, "action_required": True},
    }})
    paper = FakePaper(_settlement(run_state=_run_state([{"net_quantity": quantity}]), order_count=2))
    assert (await _collector(worker, paper).collect(_job())).recovery_action_required is required


def test_late_option_fills_invalidate_flat_and_open_publications(live_book):
    from backend.options.protection.staged_exit import StagedStructureExit

    engine, collect = live_book
    run = SimpleNamespace(status="exiting", trades=[])

    def fill(conn, order, side):
        run.trades.append({"leg_id": "call", "transaction_type": side, "quantity": 75})
        conn.exec_driver_sql("INSERT INTO public.worker_live_execution_links VALUES ('kite:live', ?, 'run_live')", (order,))
        conn.exec_driver_sql("""INSERT INTO public.order_trade_fills VALUES (
            'kite:live', ?, ?, 123, 'NFO', 'INDEXCE', 'NRML', ?, 75, '2026-12-07T04:25:00+00:00', '{}')""",
            (order, order, side))

    with engine.begin() as conn:
        fill(conn, "entry", "BUY")
    assert collect()["unavailable"] == ["live_attribution_stale"]
    with engine.begin() as conn:
        conn.exec_driver_sql("""INSERT INTO public.strategy_position_projection VALUES
            ('kite:live', 'hs_live', 'live', 75, 'canonical', 'INDEXCE', 'NRML')""")
    assert collect()["exposure_state"] == "open"
    with engine.begin() as conn:
        fill(conn, "exit", "SELL")
        conn.exec_driver_sql("""INSERT INTO public.option_protection_owners VALUES
            ('kite:live', 'hs_live', 'live', 'active', 'option-1', 'none')""")
    assert StagedStructureExit.own_open_by_leg(run) == {"call": 0}
    result = collect()
    assert result["exposure_state"] == "unknown"
    assert "live_attribution_stale" in result["unavailable"]
    with engine.begin() as conn:
        assert conn.exec_driver_sql("SELECT net_quantity FROM public.strategy_position_projection").scalar() == 75
        conn.exec_driver_sql("DELETE FROM public.strategy_position_projection")
    assert collect()["unavailable"] == ["live_option_protection_active"]


def test_shared_option_order_conflict_cannot_leave_a_flat_book(live_book):
    engine, collect = live_book
    with engine.begin() as conn:
        conn.exec_driver_sql("""INSERT INTO public.worker_live_execution_links VALUES
            ('kite:live', 'exit', 'run_live')""")
        conn.exec_driver_sql("""INSERT INTO public.live_order_intents VALUES
            ('kite:live', 'exit', 'other_run')""")
        conn.exec_driver_sql("""INSERT INTO public.order_trade_fills VALUES (
            'kite:live', 'exit', 'trade', 123, 'NFO', 'INDEXCE', 'NRML', 'SELL', 75,
            '2026-12-07T04:25:00+00:00', '{}')""")
    assert collect()["unavailable"] == ["live_attribution_ambiguous"]


@pytest.mark.asyncio
async def test_balanced_live_book_reports_active_option_owner_despite_settled_worker(live_book):
    from sqlalchemy.orm import sessionmaker

    engine, _ = live_book
    with engine.begin() as conn:
        conn.exec_driver_sql("UPDATE public.account_ingest_state SET last_complete_ingest_at='2026-12-16T06:40:00+00:00'")
        conn.exec_driver_sql("UPDATE public.strategy_projection_state SET last_rebuild_at='2026-12-16T06:13:24+00:00'")
        conn.exec_driver_sql("""INSERT INTO public.option_protection_owners VALUES
            ('kite:live', 'hs_live', 'live', 'active', 'option-1', 'staging'),
            ('kite:live', 'peer', 'live', 'active', 'other-option', 'none')""")
        conn.exec_driver_sql("INSERT INTO public.option_run_states VALUES ('option-1', 'exiting')")
        conn.exec_driver_sql("""INSERT INTO public.strategy_position_projection VALUES
            ('kite:live', 'peer', 'live', 75, 'canonical', 'INDEXCE', 'NRML')""")
        for side, at in (("SELL", "06:13:28"), ("BUY", "06:38:17")):
            conn.exec_driver_sql("INSERT INTO public.worker_live_execution_links VALUES ('kite:live', ?, 'run_live')", (side,))
            conn.exec_driver_sql("""INSERT INTO public.order_trade_fills VALUES
                ('kite:live', ?, ?, 123, 'NFO', 'INDEXCE', 'NRML', ?, 75, ?, '{}')""",
                (side, side, side, f"2026-12-16T{at}+00:00"))
    collector = ReconciliationEvidenceCollector(
        worker_repo=FakeWorker(run={"status": "closed"}, token_status="revoked"),
        session_factory=sessionmaker(bind=engine), settlement_barrier=SimpleNamespace(state=lambda **kw: {"proof_valid": True}),
    )
    job = _job(strategy_id="hs_live", account_scope="kite:live", run_id="run_live", execution_mode="live")
    evidence = await collector.collect(job)
    assert evidence.protection_state == "active"
    assert evidence.unavailable == ["live_option_protection_active"]
    verdict = assess(evidence)
    assert not verdict.allowed
    notes = " ".join(verdict.notes)
    assert "option-1" in notes and "exiting" in notes and "other-option" not in notes
    assert "action staging" in notes
    assert "06:13:24" in notes and "0 published positions" in notes and "0 open positions from 2 records" in notes
    with engine.begin() as conn:
        conn.exec_driver_sql("UPDATE public.account_ingest_state SET status='stale'")
    stale = await collector.collect(job)
    assert stale.protection_state == "active"
    assert "live_account_ingest_stale" in stale.unavailable

    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE public.option_protection_owners RENAME TO missing_owners")
    missing = await collector.collect(job)
    assert missing.protection_state == "unknown"
    assert not assess(missing).allowed
