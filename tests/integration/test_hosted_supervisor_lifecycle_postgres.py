"""Supervisor lifecycle preparation on PostgreSQL: real concurrency.

SQLite serialises writers, so it cannot show whether the credential-handoff
markers and the token-reservation CAS hold under two supervisors racing. This
module creates a DISPOSABLE, uniquely named database, runs ``alembic upgrade
head`` (which now includes ``20260915_000020``'s handoff markers), asserts the
columns exist, and drops the database afterwards.

    HOSTED_FOUNDATION_PG_URL='postgresql://postgres:testonly@127.0.0.1:15433/kite_test' \\
        pytest tests/integration/test_hosted_supervisor_lifecycle_postgres.py -q

Run in its own pytest invocation (other suites stub ``psycopg2``). Skipped when
no URL is configured.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
import psycopg2  # real psycopg2 BEFORE the stubs
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from backend.api.services import hosted_lifecycle  # noqa: E402
from backend.api.routers.hosted_lifecycle import router  # noqa: E402
from backend.api.services.owner_actions import _job_stop_view  # noqa: E402
from backend.strategies.supervisor_auth import HEADER_NAME  # noqa: E402
from backend.strategies.repository import (  # noqa: E402
    SqlAlchemyStrategyRepository,
    StrategyConflict,
    StrategyFenceError,
    StrategyIdempotencyConflict,
)
from tests.support.hosted_fakes import (  # noqa: E402
    FakeWorkerRepository,
    StubJournalService,
    make_request,
)

PG_URL = os.environ.get("HOSTED_FOUNDATION_PG_URL") or os.environ.get(
    "ALERTS_TEST_DATABASE_URL", ""
)

if not getattr(psycopg2, "__file__", None):
    pytest.skip(
        "psycopg2 is stubbed in this process; run this PostgreSQL suite in its own "
        "pytest invocation",
        allow_module_level=True,
    )

pytestmark = pytest.mark.skipif(
    not PG_URL,
    reason="no disposable PostgreSQL URL set; hosted supervisor PostgreSQL suite skipped",
)

OWNER = "app:admin"


def _parts():
    return urlsplit(PG_URL)


def _connect(dbname):
    parts = _parts()
    return psycopg2.connect(
        host=parts.hostname,
        port=parts.port or 5432,
        user=parts.username,
        password=parts.password,
        dbname=dbname,
    )


def _sqlalchemy_url(dbname):
    parts = _parts()
    return (
        f"postgresql+psycopg2://{parts.username}:{parts.password}"
        f"@{parts.hostname}:{parts.port or 5432}/{dbname}"
    )


def _admin_dbname():
    return _parts().path.lstrip("/") or "postgres"


@pytest.fixture(scope="module")
def temp_db():
    admin = _admin_dbname()
    name = f"hosted_life_{uuid.uuid4().hex[:10]}"
    conn = _connect(admin)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{name}"')
    conn.close()

    original_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = _sqlalchemy_url(name)
    cfg = Config("backend/alembic.ini")
    try:
        command.upgrade(cfg, "head")
        yield _sqlalchemy_url(name), name
    finally:
        if original_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = original_url
        conn = _connect(admin)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (name,),
            )
            cur.execute(f'DROP DATABASE IF EXISTS "{name}"')
        conn.close()


@pytest.fixture()
def env(temp_db):
    url, name = temp_db
    engine = create_engine(url, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory, engine
    engine.dispose()


def _seed_job(factory, *, autonomous=False, mode="paper", account="kite:paper"):
    repo = SqlAlchemyStrategyRepository(factory)
    strategy = repo.create_strategy(
        owner_id=OWNER,
        name=f"s-{uuid.uuid4().hex[:8]}",
        description=None,
        execution_mode=mode,
        job_kind="finite",
        account_scope=account,
        max_duration_s=21600,
        progress_deadline_s=600,
        stale_exit_policy="exit_on_worker_stale",
    )
    version = repo.create_version(
        strategy_id=strategy.id,
        source="x",
        source_sha256="a" * 64,
        parameters_schema={"type": "object"},
        capabilities_snapshot={
            "schema_version": 2,
            "capabilities": {"trade": True, "notify": False, "data": True},
        },
        created_by=OWNER,
    )
    if autonomous:
        from backend.strategies.admission import AdmissionService
        from backend.strategies.execution_authorization import ExecutionAuthorizationService

        AdmissionService(factory).upsert_policy(
            strategy_id=strategy.id, account_id=account, allocation_inr=100000, updated_by=OWNER,
        )
        service = ExecutionAuthorizationService(factory)
        service.set_mode(OWNER, strategy.id, "autonomous", actor=OWNER)
        service.issue_grant(OWNER, strategy.id, actor=OWNER, idempotency_key=uuid.uuid4().hex,
                            version_id=version.id, execution_environment=mode)
    job = repo.create_job(
        strategy_id=strategy.id,
        version_id=version.id,
        owner_id=OWNER,
        job_kind="finite",
        execution_mode=mode,
        params={},
    )
    claimed = repo.claim_job(
        job.id,
        lease_owner="sup-A",
        expected_lease_epoch=0,
        expected_attempt=1,
        lease_until=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    assert claimed is not None
    return repo, job


def test_migration_adds_handoff_columns(env):
    _factory, engine = env
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'strategy_jobs'"
            )
        ).fetchall()
    columns = {row[0] for row in rows}
    assert {"handoff_at", "last_error"} <= columns


def test_concurrent_prepare_yields_one_credential(env):
    factory, _engine = env
    repo, job = _seed_job(factory)

    worker = FakeWorkerRepository()
    app = FastAPI()
    app.state.strategies_session_factory = factory
    app.state.algo_worker_repository = worker
    app.state.journal_service = StubJournalService()
    request = make_request(app)

    results = []
    errors = []
    barrier = threading.Barrier(2)

    def _attempt():
        try:
            barrier.wait(timeout=10)
            results.append(
                asyncio.run(
                    hosted_lifecycle.prepare_launch(
                        request,
                        strategy_repo=SqlAlchemyStrategyRepository(factory),
                        worker_repo=worker,
                        job_id=job.id,
                        lease_owner="sup-A",
                        lease_epoch=1,
                        attempt=1,
                    )
                )
            )
        except hosted_lifecycle.HostedLifecycleError as exc:
            errors.append(exc.detail["rejection_reason"])

    threads = [threading.Thread(target=_attempt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    # Exactly one authorized attempt: one config, one credential, one run.
    assert len(results) == 1
    assert errors == ["HOSTED_PREPARE_INCOMPLETE"]
    assert len(worker.tokens) == 1
    assert len(worker.runs) == 1
    persisted = repo.get_job(OWNER, job.id)
    assert persisted.status == "running" and persisted.handoff_at is not None
    assert persisted.run_id == results[0]["run_id"]


def test_reservation_cas_admits_one_winner(env):
    factory, _engine = env
    repo, job = _seed_job(factory)

    outcomes = []
    barrier = threading.Barrier(2)

    def _reserve(token_id):
        barrier.wait(timeout=10)
        outcomes.append(
            repo.reserve_child_token(
                job.id,
                lease_owner="sup-A",
                expected_lease_epoch=1,
                expected_attempt=1,
                token_id=token_id,
            )
        )

    threads = [threading.Thread(target=_reserve, args=(f"worker_{i}",)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(outcomes) == [False, True]


def _prepare_context(factory, repo, job):
    worker = FakeWorkerRepository()
    app = FastAPI()
    app.state.strategies_session_factory = factory
    app.state.algo_worker_repository = worker
    app.state.journal_service = StubJournalService()
    request = make_request(app)
    asyncio.run(
        hosted_lifecycle.prepare_launch(
            request,
            strategy_repo=SqlAlchemyStrategyRepository(factory),
            worker_repo=worker,
            job_id=job.id,
            lease_owner="sup-A",
            lease_epoch=1,
            attempt=1,
        )
    )
    return worker, request


def test_launched_release_blocks_replacement_pg(env):
    factory, _engine = env
    repo, job = _seed_job(factory)
    worker, _request = _prepare_context(factory, repo, job)

    result = asyncio.run(
        hosted_lifecycle.release(
            strategy_repo=SqlAlchemyStrategyRepository(factory),
            worker_repo=worker,
            job_id=job.id,
            lease_owner="sup-A",
            lease_epoch=1,
            attempt=1,
        )
    )
    assert result["status"] == "recovery_required"
    assert result["replacement_blocked"] is True

    # The replacement block survives: create_job is refused in its own txn.
    with pytest.raises(StrategyFenceError):
        repo.create_job(
            strategy_id=job.strategy_id,
            version_id=job.version_id,
            owner_id=OWNER,
            job_kind="finite",
            execution_mode="paper",
            params={},
            attempt=2,
        )


def test_racing_recover_fences_once(env):
    factory, engine = env
    repo, job = _seed_job(factory)
    _prepare_context(factory, repo, job)

    with engine.begin() as conn:
        conn.execute(
            text("UPDATE strategy_jobs SET lease_until = now() - interval '1 minute' WHERE id = :id"),
            {"id": job.id},
        )

    results = []
    errors = []
    barrier = threading.Barrier(2)

    def _recover():
        try:
            barrier.wait(timeout=10)
            results.append(
                asyncio.run(
                    hosted_lifecycle.expire(
                        strategy_repo=SqlAlchemyStrategyRepository(factory),
                        worker_repo=FakeWorkerRepository(),
                        job_id=job.id,
                        lease_owner="sup-A",
                        lease_epoch=1,
                        attempt=1,
                    )
                )
            )
        except hosted_lifecycle.HostedLifecycleError as exc:
            errors.append(exc.detail["rejection_reason"])

    threads = [threading.Thread(target=_recover) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    # Exactly one durable fence; the loser is refused (already fenced or CAS lost).
    assert len(results) == 1
    assert len(errors) == 1
    assert repo.get_job(OWNER, job.id).status == "recovery_required"


@pytest.fixture()
def orphan_api(env, monkeypatch):
    factory, _engine = env
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.state.strategies_session_factory = factory
    app.state.algo_worker_repository = FakeWorkerRepository()
    monkeypatch.setenv("HOSTED_SUPERVISOR_CREDENTIAL", "orphan-test")
    alerts = []
    monkeypatch.setattr(hosted_lifecycle, "alert_owner_nowait", lambda **kw: alerts.append(kw))

    async def request(method, path, *, authenticated=True, **kwargs):
        headers = {HEADER_NAME: "orphan-test"} if authenticated else {}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.request(method, f"/api/hosted-supervisor/jobs/{path}", headers=headers, **kwargs)

    async def recover(job_id, *, epoch=1):
        return await request("POST", f"{job_id}/recover", json={
            "lease_owner": "sup-B", "lease_epoch": epoch, "attempt": 1, "orphan_cleanup_confirmed": True,
        })

    return request, recover, alerts


def _age_job_lease(conn, job_id):
    conn.execute(text("UPDATE strategy_jobs SET lease_until = :lease WHERE id = :id"), {
        "id": job_id,
        "lease": datetime.now(timezone.utc) - timedelta(seconds=hosted_lifecycle.DEAD_LEASE_GRACE_S + 60),
    })


def test_supervisor_closes_orphan_with_confirmed_cleanup_and_revokes_authority(env, orphan_api):
    factory, engine = env
    repo, job = _seed_job(factory)
    _prepare_context(factory, repo, job)
    launched = repo.get_job(OWNER, job.id)
    assert launched.stop_requested_at is None
    with engine.begin() as conn:
        _age_job_lease(conn, job.id)
        conn.execute(text("""
            INSERT INTO algo_worker_tokens (token_id, name, token_hash) VALUES (:token, 'test', :token)
        """), {"token": launched.token_id})
        conn.execute(text("""
            INSERT INTO algo_worker_runs (strategy_run_id, token_id, template_id, account_scope, execution_mode,
                                          worker_session_nonce, worker_session_claimed_at)
            VALUES (:run, :token, 'test', 'kite:paper', 'paper', 'fake-nonce', NOW())
        """), {"run": launched.run_id, "token": launched.token_id})

    request, recover, alerts = orphan_api

    async def race():
        assert (await request("POST", "restore-sessions", authenticated=False)).status_code == 401
        assert (await request("POST", "restore-sessions")).json() == {"examined": 0, "queued": 0}
        assert (await request("GET", "orphan-candidates", authenticated=False)).status_code == 401
        candidates = (await request("GET", "orphan-candidates")).json()["jobs"]
        assert {"job_id": job.id, "lease_epoch": 1, "attempt": 1} in candidates
        assert (await recover(job.id, epoch=0)).status_code == 409
        return await asyncio.gather(recover(job.id), recover(job.id))

    replies = asyncio.run(race())
    assert sorted(reply.status_code for reply in replies) == [200, 409]
    assert next(reply for reply in replies if reply.is_success).json()["reason"] == "lease_expired_orphan"
    closed = repo.get_job(OWNER, job.id)
    assert closed.status == "recovery_required"
    assert closed.process_cleanup_state == "confirmed" and closed.process_cleanup_actor == "sup-B"
    assert closed.last_error == "lease_expired_orphan" and closed.lease_until is None
    assert _job_stop_view(closed)["proven_stopped"]
    assert [alert["key"] for alert in alerts] == [f"hosted-orphan:{job.id}"]
    assert alerts[0]["title"] == "A strategy job was lost in a restart and was closed"
    with engine.connect() as conn:
        assert conn.execute(text("SELECT status FROM algo_worker_tokens WHERE token_id = :token"),
                            {"token": launched.token_id}).scalar_one() == "revoked"
        session = conn.execute(text("""
            SELECT worker_session_nonce, worker_session_claimed_at FROM algo_worker_runs WHERE strategy_run_id = :run
        """), {"run": launched.run_id}).one()
        assert tuple(session) == (None, None)


def test_orphan_recovery_leaves_a_fresh_lease_untouched(env, orphan_api):
    factory, engine = env
    repo, job = _seed_job(factory)
    request, recover, alerts = orphan_api
    original = repo.get_job(OWNER, job.id)
    listed = asyncio.run(request("GET", "orphan-candidates")).json()["jobs"]
    assert all(candidate["job_id"] != job.id for candidate in listed)
    assert asyncio.run(recover(job.id)).status_code == 409
    after = repo.get_job(OWNER, job.id)
    assert (after.status, after.lease_until, after.process_cleanup_state) == ("starting", original.lease_until, None)
    with engine.begin() as conn:
        conn.execute(text("UPDATE strategy_jobs SET lease_until = NOW() - interval '1 second' WHERE id = :id"),
                     {"id": job.id})
    assert asyncio.run(recover(job.id)).status_code == 409  # Still inside the grace period.
    assert alerts == []


def test_orphan_recovery_waits_for_open_kite_write_claim(env, orphan_api):
    factory, engine = env
    repo, job = _seed_job(factory)
    assert repo.request_stop_active(job.id, owner_id=OWNER, expected_attempt=1, actor=OWNER)
    with engine.begin() as conn:
        _age_job_lease(conn, job.id)
        conn.execute(text("UPDATE strategy_jobs SET status = 'fencing' WHERE id = :id"), {"id": job.id})
        conn.execute(text("""
            INSERT INTO kite_write_claims (claim_id, account_id, exchange, tradingsymbol, product, side, quantity,
                                           purpose, client_order_ref, state, source)
            VALUES (:id, :account, 'NSE', 'TEST', 'CNC', 'BUY', 1, 'other', :id, 'pending', 'test')
        """), {"id": job.id, "account": job.account_scope})
    request, recover, alerts = orphan_api
    assert {"job_id": job.id, "lease_epoch": 1, "attempt": 1} in asyncio.run(request("GET", "orphan-candidates")).json()["jobs"]
    reply = asyncio.run(recover(job.id))
    assert reply.status_code == 409
    assert reply.json()["detail"]["rejection_reason"] == "HOSTED_ORPHAN_WRITE_CLAIM_OPEN"
    assert repo.get_job(OWNER, job.id).status == "fencing"
    assert alerts == []

    with engine.begin() as conn:
        conn.execute(text("UPDATE kite_write_claims SET state = 'not_sent' WHERE claim_id = :id"), {"id": job.id})
    assert asyncio.run(recover(job.id)).status_code == 200
    assert len(alerts) == 1


def test_concurrent_reconcile_and_replacement(env):
    factory, _engine = env
    repo, job = _seed_job(factory)
    assert repo.mark_recovery_required(
        job.id, lease_owner="sup-A", expected_lease_epoch=1, expected_attempt=1
    )

    # Replacement is blocked while unreconciled.
    with pytest.raises(StrategyFenceError):
        repo.create_job(
            strategy_id=job.strategy_id,
            version_id=job.version_id,
            owner_id=OWNER,
            job_kind="finite",
            execution_mode="paper",
            params={},
            attempt=2,
        )

    outcomes = []
    barrier = threading.Barrier(2)

    def _reconcile():
        barrier.wait(timeout=10)
        outcomes.append(
            repo.reconcile_recovery(
                job.id, owner_id=OWNER, expected_lease_epoch=1, expected_attempt=1
            )
        )

    threads = [threading.Thread(target=_reconcile) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    # Exactly one reconciliation clears the block; the other CAS loses.
    assert sorted(outcomes) == [False, True]
    assert repo.get_job(OWNER, job.id).status == "stopped"
    new_job = repo.create_job(
        strategy_id=job.strategy_id,
        version_id=job.version_id,
        owner_id=OWNER,
        job_kind="finite",
        execution_mode="paper",
        params={},
        attempt=2,
    )
    assert new_job.id != job.id


def test_reconciliation_audit_is_append_only(env):
    factory, _engine = env
    repo, job = _seed_job(factory)
    assert repo.mark_recovery_required(
        job.id, lease_owner="sup-A", expected_lease_epoch=1, expected_attempt=1
    )
    repo.record_reconciliation(
        job_id=job.id,
        strategy_id=job.strategy_id,
        owner_id=OWNER,
        attempt=1,
        run_id=job.run_id,
        outcome="blocked",
        reason_code="OPEN_EXPOSURE",
        evidence={"exposure_state": "open"},
        actor_id=OWNER,
    )
    repo.record_reconciliation(
        job_id=job.id,
        strategy_id=job.strategy_id,
        owner_id=OWNER,
        attempt=1,
        run_id=job.run_id,
        outcome="reconciled",
        reason_code="TRADING_SETTLED_FLAT",
        evidence={"exposure_state": "flat"},
        actor_id=OWNER,
    )
    history = repo.list_reconciliations(job.id)
    assert [row.outcome for row in history] == ["reconciled", "blocked"]  # newest first
    assert {row.actor_id for row in history} == {OWNER}


def test_reconcile_with_audit_is_atomic_and_serialized(env):
    factory, _engine = env
    repo, job = _seed_job(factory)
    assert repo.mark_recovery_required(
        job.id, lease_owner="sup-A", expected_lease_epoch=1, expected_attempt=1
    )
    # Confirmed cleanup evidence on the job for the CAS.
    with factory() as session:
        session.execute(
            text("UPDATE strategy_jobs SET process_cleanup_state = 'confirmed' WHERE id = :id"),
            {"id": job.id},
        )
        session.commit()

    results = []
    errors = []
    barrier = threading.Barrier(3)

    def _reconcile():
        barrier.wait(timeout=10)
        try:
            results.append(
                repo.reconcile_with_audit(
                    job.id,
                    owner_id=OWNER,
                    expected_lease_epoch=1,
                    expected_attempt=1,
                    expected_process_cleanup_state="confirmed",
                    expected_run_id=job.run_id,
                    reason_code="TRADING_SETTLED_FLAT",
                    evidence={"exposure_state": "flat"},
                    actor_id=OWNER,
                )
            )
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    def _replace():
        barrier.wait(timeout=10)
        try:
            repo.create_job(
                strategy_id=job.strategy_id,
                version_id=job.version_id,
                owner_id=OWNER,
                job_kind="finite",
                execution_mode="paper",
                params={},
                attempt=2,
            )
        except StrategyFenceError:
            pass

    threads = [threading.Thread(target=_reconcile), threading.Thread(target=_reconcile), threading.Thread(target=_replace)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not errors
    winners = [row for row in results if row is not None]
    assert len(winners) == 1  # exactly one reconciliation clears the block
    # Atomic: the block is cleared AND exactly one audit row was written.
    assert repo.get_job(OWNER, job.id).status == "stopped"
    audit_rows = [row for row in repo.list_reconciliations(job.id) if row.outcome == "reconciled"]
    assert len(audit_rows) == 1


def test_reconcile_with_audit_rejects_changed_cleanup_evidence(env):
    factory, _engine = env
    repo, job = _seed_job(factory)
    assert repo.mark_recovery_required(
        job.id, lease_owner="sup-A", expected_lease_epoch=1, expected_attempt=1
    )
    with factory() as session:
        session.execute(
            text("UPDATE strategy_jobs SET process_cleanup_state = 'confirmed' WHERE id = :id"),
            {"id": job.id},
        )
        session.commit()
    # Assessment saw 'unresolved' but the durable row says 'confirmed' → refuse.
    result = repo.reconcile_with_audit(
        job.id,
        owner_id=OWNER,
        expected_lease_epoch=1,
        expected_attempt=1,
        expected_process_cleanup_state="unresolved",
        expected_run_id=job.run_id,
        reason_code="TRADING_SETTLED_FLAT",
        evidence={"process_cleanup_state": "unresolved"},
        actor_id=OWNER,
    )
    assert result is None
    assert repo.get_job(OWNER, job.id).status == "recovery_required"
    assert repo.list_reconciliations(job.id) == []


def test_concurrent_run_now_same_idempotency_key_creates_one_job(env):
    factory, _engine = env
    repo, claimed_job = _seed_job(factory)
    # _seed_job already created a queued+claimed job; use a fresh strategy.
    strategy = repo.create_strategy(
        owner_id=OWNER,
        name=f"rn-{uuid.uuid4().hex[:8]}",
        description=None,
        execution_mode="paper",
        job_kind="finite",
        account_scope="kite:paper",
        max_duration_s=21600,
        progress_deadline_s=600,
        stale_exit_policy="exit_on_worker_stale",
    )
    version = repo.create_version(
        strategy_id=strategy.id,
        source="x",
        source_sha256="a" * 64,
        parameters_schema={"type": "object"},
        capabilities_snapshot={"schema_version": 2, "capabilities": {"trade": True, "notify": False, "data": True}},
        created_by=OWNER,
    )
    occurrence = f"manual:{strategy.id}:race-key"
    errors = []
    created = []

    def _create():
        try:
            created.append(
                repo.create_job(
                    strategy_id=strategy.id,
                    version_id=version.id,
                    owner_id=OWNER,
                    job_kind="finite",
                    execution_mode="paper",
                    params={},
                    occurrence_key=occurrence,
                )
            )
        except StrategyConflict:
            errors.append("conflict")

    threads = [threading.Thread(target=_create) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    # Exactly one job exists; a retry returns the same job (no duplicate).
    assert not errors
    assert len({job.id for job in created}) == 1
    existing = repo.get_job_by_occurrence_key(occurrence)
    assert existing is not None and existing.id == created[0].id


def test_stop_request_retains_authority_for_cleanup(env):
    factory, _engine = env
    repo, job = _seed_job(factory)  # claimed -> starting
    assert repo.request_stop_active(job.id, owner_id=OWNER, expected_attempt=1, actor=OWNER) is True
    persisted = repo.get_job(OWNER, job.id)
    assert persisted.desired_state == "stopped" and persisted.status == "starting"
    assert persisted.lease_owner == "sup-A" and persisted.lease_until is not None
    # The supervisor can still complete its authorized terminal transition.
    assert (
        repo.mark_recovery_required(job.id, lease_owner="sup-A", expected_lease_epoch=1, expected_attempt=1)
        is True
    )


def test_stop_queued_job_without_launch(env):
    factory, _engine = env
    repo, claimed = _seed_job(factory)
    strategy = repo.create_strategy(
        owner_id=OWNER,
        name=f"q-{uuid.uuid4().hex[:8]}",
        description=None,
        execution_mode="paper",
        job_kind="finite",
        account_scope="kite:paper",
        max_duration_s=21600,
        progress_deadline_s=600,
        stale_exit_policy="none",
    )
    version = repo.create_version(
        strategy_id=strategy.id,
        source="x",
        source_sha256="a" * 64,
        parameters_schema={"type": "object"},
        capabilities_snapshot={"schema_version": 2, "capabilities": {"trade": True, "notify": False, "data": True}},
        created_by=OWNER,
    )
    job = repo.create_job(
        strategy_id=strategy.id, version_id=version.id, owner_id=OWNER, job_kind="finite",
        execution_mode="paper", params={},
    )
    assert repo.stop_queued_job(job.id, owner_id=OWNER, expected_attempt=1, actor=OWNER) is True
    persisted = repo.get_job(OWNER, job.id)
    assert persisted.status == "stopped" and persisted.desired_state == "stopped"


def _fresh_strategy_version(repo, *, prefix):
    strategy = repo.create_strategy(
        owner_id=OWNER,
        name=f"{prefix}-{uuid.uuid4().hex[:8]}",
        description=None,
        execution_mode="paper",
        job_kind="finite",
        account_scope="kite:paper",
        max_duration_s=21600,
        progress_deadline_s=600,
        stale_exit_policy="none",
    )
    version = repo.create_version(
        strategy_id=strategy.id,
        source="x",
        source_sha256="a" * 64,
        parameters_schema={"type": "object", "properties": {"lots": {"type": "integer"}}, "required": ["lots"]},
        capabilities_snapshot={"schema_version": 2, "capabilities": {"trade": True, "notify": False, "data": True}},
        created_by=OWNER,
    )
    return strategy, version


def test_create_job_same_key_different_request_conflicts(env):
    factory, _engine = env
    repo, _claimed = _seed_job(factory)
    strategy, version = _fresh_strategy_version(repo, prefix="idem")
    occurrence = f"manual:{strategy.id}:key-1"
    repo.create_job(
        strategy_id=strategy.id, version_id=version.id, owner_id=OWNER, job_kind="finite",
        execution_mode="paper", params={"lots": 1}, occurrence_key=occurrence,
    )
    with pytest.raises(StrategyIdempotencyConflict):
        repo.create_job(
            strategy_id=strategy.id, version_id=version.id, owner_id=OWNER, job_kind="finite",
            execution_mode="paper", params={"lots": 2}, occurrence_key=occurrence,
        )


def test_concurrent_log_ingestion_preserves_sequence_and_cap(env):
    factory, _engine = env
    repo, job = _seed_job(factory)  # starting
    chunk = "z" * (8 * 1024)
    errors = []

    def _ingest():
        try:
            for _ in range(10):  # 10 x 8 KiB = 80 KiB per thread
                repo.append_job_log(
                    job.id, attempt=1, chunks=[chunk], max_total_bytes=256 * 1024
                )
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=_ingest) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not errors
    logs = repo.list_job_logs(job.id, limit=500)
    seqs = [row.seq for row in logs]
    assert seqs == sorted(seqs) and len(seqs) == len(set(seqs))
    assert repo.job_log_byte_count(job.id) == 20 * 8 * 1024
    assert repo.job_log_byte_count(job.id) <= 256 * 1024


@pytest.mark.parametrize(("case", "expected"), [
    ("noop", "paper_session_restart_queued"),
    ("monthly:2026-12", "DECISION_PERIOD_ALREADY_COMPLETED"),
    ("weekly:2026-W51", "DECISION_PERIOD_ALREADY_COMPLETED"),
    ("pending-weekly:2026-W51", "DECISION_PERIOD_ALREADY_CLAIMED"),
    ("pending", "session_restart_work_pending"),
    ("autonomous", "paper_session_restart_queued"),
    ("revoked", "session_restart_authority_changed"),
    ("policy", "session_restart_authority_changed"),
    ("paused", "session_schedule_changed"),
    ("revoked_after_queue", "paper_session_restart_queued"),
    ("evidence_unavailable", "session_restart_evidence_unavailable"),
    ("unknown", "session_restart_death_unverified"),
    ("disabled", "session_restart_disabled"),
])
def test_session_restart(env, monkeypatch, case, expected):
    from fastapi import HTTPException
    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository
    from backend.strategies.models import HostedStrategySchedule, StrategyJob
    from backend.strategies.session_decisions import Begin, Commit, SessionDecisions

    factory, _ = env
    repo, seed = _seed_job(factory, autonomous=case in ("autonomous", "revoked", "policy", "revoked_after_queue"))
    worker = SqlAlchemyAlgoWorkerRepository(factory)
    app = FastAPI()
    app.state.strategies_session_factory = factory
    app.state.algo_worker_repository = worker
    app.state.journal_service = StubJournalService()
    request = make_request(app)
    alerts = []
    monkeypatch.setattr(hosted_lifecycle, "alert_owner_nowait", lambda **kw: alerts.append(kw["key"]))
    monkeypatch.setenv("HOSTED_PAPER_SESSION_RESTART", "0" if case == "disabled" else "1")
    now = datetime.now(timezone.utc)
    schedule_id = uuid.uuid4().hex
    occurrence = f"{schedule_id}:{now.date()}"
    with factory.begin() as db:
        job = db.get(StrategyJob, seed.id)
        job.job_kind = "continuous"
        job.occurrence_key = occurrence
        job.identity_json = dict(
            evaluation_kind="session_occurrence", evaluation_id=f"session:{occurrence}:0",
            occurrence_key=occurrence, schedule_id=schedule_id, session_date=now.date().isoformat(),
            schedule_updated_at=now.isoformat(), due_at=(now - timedelta(minutes=1)).isoformat(),
            stop_at=(now + timedelta(minutes=20)).isoformat(),
        )
        db.add(HostedStrategySchedule(
            id=schedule_id, strategy_id=job.strategy_id, owner_id=job.owner_id, version_id=job.version_id,
            job_kind=job.job_kind, account_scope=job.account_scope, execution_mode="paper",
            max_duration_s=job.max_duration_s, progress_deadline_s=job.progress_deadline_s,
            schedule_kind="market_session", at_time="09:15", start_offset_min=0, stop_offset_min=0,
            exchange="NSE", enabled=True, updated_at=now,
        ))
    auth = dict(strategy_repo=repo, worker_repo=worker, job_id=seed.id, lease_owner="sup-A",
                lease_epoch=1, attempt=1)
    launch = asyncio.run(hosted_lifecycle.prepare_launch(request, **auth))
    first = repo.get_job_by_id(seed.id)
    if case == "evidence_unavailable":
        def unavailable(*args, **kwargs):
            raise RuntimeError("evidence unavailable")

        monkeypatch.setattr("backend.strategies.attribution.SqlAttributionStore.recompute_publish", unavailable)
    if case == "paused":
        with factory.begin() as db:
            db.get(HostedStrategySchedule, schedule_id).manual_paused_at = now
    if case == "revoked":
        from backend.strategies.execution_authorization import ExecutionAuthorizationService

        ExecutionAuthorizationService(factory).revoke_grant(OWNER, first.strategy_id, actor=OWNER)
    if case == "policy":
        from backend.strategies.admission import AdmissionService

        AdmissionService(factory).upsert_policy(
            strategy_id=first.strategy_id, account_id="kite:paper", allocation_inr=9999, updated_by=OWNER,
        )
    decisions = SessionDecisions(factory, first, first.token_id, launch["session_nonce"])
    watermark = {"cursors": {"1": ["123", 7]}}
    key = case.removeprefix("pending-")
    periodic = key.startswith(("weekly:", "monthly:"))
    trigger = Begin(strategy_run_id=first.run_id, trigger_key=key if periodic else "tick:1",
                    snapshot={}, watermark=watermark)
    claim = decisions.begin(trigger)
    if not case.startswith("pending"):
        decisions.commit(Commit(
            strategy_run_id=first.run_id, evaluation_id=claim["evaluation_id"], revision=0, lease_epoch=1,
            trigger_key=trigger.trigger_key, next_state={"count": 1}, proposal=None,
        ))
    if periodic:
        # A changed schedule must not create another contribution in the same period.
        with factory.begin() as db:
            job = db.get(StrategyJob, seed.id)
            other = uuid.uuid4().hex
            job.occurrence_key = f"{other}:{now.date()}"
            job.identity_json = dict(job.identity_json, schedule_id=other, occurrence_key=job.occurrence_key,
                                     evaluation_id=f"session:{job.occurrence_key}:0")
        current = repo.get_job_by_id(seed.id)
        changed = SessionDecisions(factory, current, first.token_id, launch["session_nonce"])
        with pytest.raises(HTTPException) as refused:
            changed.begin(trigger)
        assert refused.value.detail["rejection_reason"] == expected
        return
    if case != "unknown":
        assert repo.report_process_cleanup(seed.id, state="confirmed", actor="sup-A", expected_attempt=1)
    result = asyncio.run(hosted_lifecycle.release(**auth, completion="exited", exit_code=1))
    assert result["reason"] == expected
    assert asyncio.run(worker.get_token_status(first.token_id)) == "revoked"
    with pytest.raises(HTTPException):
        decisions.checkpoint()
    if expected != "paper_session_restart_queued":
        assert repo.get_job_by_id(seed.id).last_error == expected
        assert len(alerts) == 1
        return
    assert not alerts
    assert repo.claim_job(seed.id, lease_owner="sup-B", expected_attempt=2, expected_lease_epoch=1,
                          lease_until=now + timedelta(minutes=10))
    second_auth = dict(auth, attempt=2, lease_epoch=2, lease_owner="sup-B")
    if case == "revoked_after_queue":
        from backend.strategies.execution_authorization import ExecutionAuthorizationService

        ExecutionAuthorizationService(factory).revoke_grant(OWNER, first.strategy_id, actor=OWNER)
        with pytest.raises(hosted_lifecycle.HostedLifecycleError):
            asyncio.run(hosted_lifecycle.prepare_launch(request, **second_auth))
        blocked = repo.get_job_by_id(seed.id)
        assert blocked.status == "recovery_required" and not blocked.handoff_at
        assert asyncio.run(worker.get_token_status(blocked.token_id)) == "revoked"
        assert len(alerts) == 1
        return
    retry = asyncio.run(hosted_lifecycle.prepare_launch(request, **second_auth))
    assert retry["run_id"] == first.run_id and retry["session_nonce"] != launch["session_nonce"]
    second = repo.get_job_by_id(seed.id)
    assert second.token_id != first.token_id and second.identity_json == first.identity_json
    resumed = SessionDecisions(factory, second, second.token_id, retry["session_nonce"])
    checkpoint = resumed.checkpoint()
    assert checkpoint["state"] == {"count": 1} and checkpoint["watermark"] == watermark
    with pytest.raises(HTTPException) as duplicate:
        resumed.begin(trigger)
    assert duplicate.value.detail["rejection_reason"] == "DECISION_PREDECESSOR_COMPLETED"
    with pytest.raises(hosted_lifecycle.HostedLifecycleError):
        asyncio.run(hosted_lifecycle.release(**auth, completion="exited", exit_code=1))
    assert resumed.begin(Begin(strategy_run_id=first.run_id, trigger_key="tick:2", snapshot={},
                               watermark={"cursors": {"1": ["123", 8]}}))["revision"] == 1
    assert repo.report_process_cleanup(seed.id, state="confirmed", actor="sup-B", expected_attempt=2)
    result = asyncio.run(hosted_lifecycle.release(**second_auth, completion="exited", exit_code=1))
    assert result["reason"] == "session_restart_budget_exhausted"
    assert len(alerts) == 1


@pytest.mark.parametrize("case", [
    "resume", "paused", "stale", "missing_grant", "unlisted", "inflight", "handoff_changed", "lost_receipt",
    "pending_delivery",
    "unisolated", "unsafe_launch", "late_fill", "backup_pending", "backup_at_handoff", "long_outage", "late_handoff",
])
def test_live_session_restart_only_after_verified_restoration(env, monkeypatch, case):
    from datetime import time
    from fastapi import HTTPException
    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository
    from backend.broker_api.session import token_recovery
    from backend.strategies import market_session, session_restart
    from backend.strategies.models import HostedStrategySchedule, StrategyJob, StrategyJobReconciliation
    from backend.strategies.session_decisions import Begin, Commit, SessionDecisions

    factory, _ = env
    account = f"kite:sim-{uuid.uuid4().hex}"
    monkeypatch.setenv("HOSTED_LIVE_ENABLED", "1")
    monkeypatch.setenv("HOSTED_LIVE_SESSION_RESTART", "1")
    monkeypatch.setattr(session_restart, "_BACKOFF", (0, 0, 0))
    monkeypatch.setattr(market_session, "verified_session_day", lambda *_: ((time.min, time.max), 7))
    ready = False

    async def prepare(scope):
        assert scope == account
        return ready

    monkeypatch.setattr(token_recovery, "prepare_session_restart", prepare)
    monkeypatch.setattr(token_recovery, "session_restart_ready", lambda scope, db: ready and scope == account)
    alerts = []
    monkeypatch.setattr(hosted_lifecycle, "alert_owner_nowait", lambda **kw: alerts.append(kw["message"]))
    repo, seed = _seed_job(factory, autonomous=case != "missing_grant", mode="live", account=account)
    monkeypatch.setenv("HOSTED_LIVE_SESSION_RESTART_STRATEGIES", "another" if case == "unlisted" else seed.strategy_id)
    worker = SqlAlchemyAlgoWorkerRepository(factory)
    app = FastAPI()
    app.state.strategies_session_factory = factory
    app.state.algo_worker_repository = worker
    app.state.journal_service = StubJournalService()
    request = make_request(app)
    now = datetime.now(market_session.IST)
    schedule_id = uuid.uuid4().hex
    occurrence = f"{schedule_id}:{now.date()}"
    opens = datetime.combine(now.date(), time.min, market_session.IST).isoformat()
    closes = datetime.combine(now.date(), time.max, market_session.IST).isoformat()
    with factory.begin() as db:
        job = db.get(StrategyJob, seed.id)
        job.job_kind = "continuous"
        job.occurrence_key = occurrence
        job.identity_json = dict(
            evaluation_kind="session_occurrence", evaluation_id=f"session:{occurrence}:0",
            occurrence_key=occurrence, schedule_id=schedule_id, session_date=now.date().isoformat(),
            schedule_updated_at=now.isoformat(), due_at=opens, stop_at=closes,
            opens_at=opens, closes_at=closes, calendar_version=7,
        )
        db.add(HostedStrategySchedule(
            id=schedule_id, strategy_id=job.strategy_id, owner_id=job.owner_id, version_id=job.version_id,
            job_kind=job.job_kind, account_scope=job.account_scope, execution_mode="live",
            max_duration_s=job.max_duration_s, progress_deadline_s=job.progress_deadline_s,
            schedule_kind="market_session", at_time="09:15", start_offset_min=0, stop_offset_min=0,
            exchange="NSE", enabled=True, updated_at=now,
        ))
    auth = dict(strategy_repo=repo, worker_repo=worker, job_id=seed.id, lease_owner="sup-A",
                lease_epoch=1, attempt=1)
    launch = asyncio.run(hosted_lifecycle.prepare_launch(request, **auth))
    first = repo.get_job_by_id(seed.id)

    def seed_finished_backup(db, stop, *, strategy_id=first.strategy_id):
        # Older finished runs can fall outside the bounded option run view.
        db.execute(text("""
            INSERT INTO public.option_run_states (strategy_run_id, strategy_name, product, status, metadata)
            VALUES (:id, 'prior spread', 'NRML', 'exited', CAST(:metadata AS jsonb))
        """), dict(id=f"opt_run_{uuid.uuid4().hex}", metadata=json.dumps(dict(
            strategy_id=strategy_id, account_id=account, execution_environment="live",
            backup_stops={"structure": stop},
        ))))

    ledger = SessionDecisions(factory, first, first.token_id, launch["session_nonce"])
    trigger = Begin(strategy_run_id=first.run_id, trigger_key="tick:1", snapshot={}, watermark={"slot": 1})
    claim = ledger.begin(trigger)
    if case != "inflight":
        from backend.api.schemas.proposals import ProposalSubmitResponse
        from backend.strategies.session_decisions import Proposal

        delivered = case in ("resume", "lost_receipt")
        ledger.commit(Commit(
            strategy_run_id=first.run_id, evaluation_id=claim["evaluation_id"], revision=0, lease_epoch=1,
            trigger_key=trigger.trigger_key, next_state={"count": 1},
            proposal=Proposal(target_kind="single_instrument", payload={}) if delivered or case == "pending_delivery" else None,
        ))
        if delivered:
            def refuse(frozen):
                proposal_id = str(uuid.uuid4())
                if case != "lost_receipt":
                    with factory.begin() as db:
                        db.execute(text("""
                            INSERT INTO public.strategy_plans (proposal_id,strategy_id,account_id,evaluation_id,
                                evaluation_kind,job_id,strategy_run_id,target_kind,payload,payload_sha256,proposal_status)
                            VALUES (:proposal,:strategy,:account,:evaluation,'session_occurrence',:job,:run,
                                    'single_instrument','{}',repeat('a',64),'refused')
                        """), dict(proposal=proposal_id, strategy=first.strategy_id, account=account,
                                   evaluation=frozen.evaluation_id, job=first.id, run=first.run_id))
                return ProposalSubmitResponse(proposal_id=proposal_id, status="refused")

            ledger.deliver(claim["evaluation_id"], refuse)
    assert repo.report_process_cleanup(seed.id, state="confirmed", actor="sup-A", expected_attempt=1)
    result = asyncio.run(hosted_lifecycle.release(
        **auth, completion="exited", exit_code=1, child_isolation=None if case == "unisolated" else "bwrap",
    ))
    assert asyncio.run(worker.get_token_status(first.token_id)) == "revoked"
    with pytest.raises(HTTPException):
        ledger.checkpoint()
    if case == "unisolated":
        assert result["reason"] == "session_restart_isolation_unverified"
        assert not asyncio.run(hosted_lifecycle.restore_sessions(repo))["examined"]
        return
    if case in ("missing_grant", "unlisted"):
        assert result["reason"] == ("session_restart_disabled" if case == "unlisted"
                                    else "session_restart_authority_changed")
        assert len(alerts) == 1
        return
    assert result["reason"] == session_restart.WAITING
    assert asyncio.run(hosted_lifecycle.restore_sessions(repo)) == {"examined": 1, "queued": 0}
    if case == "long_outage":
        # Simulate elapsed time without making the PostgreSQL clock or test sleep.
        with factory.begin() as db:
            job = db.get(StrategyJob, seed.id)
            job.recovery_required_at -= timedelta(seconds=75)
            audit = db.query(StrategyJobReconciliation).filter_by(
                job_id=seed.id, reason_code=session_restart.WAITING,
            ).one()
            audit.evidence_json = {
                **audit.evidence_json, "recovery_required_at": job.recovery_required_at.isoformat(),
            }
        for _ in range(2):
            assert asyncio.run(hosted_lifecycle.restore_sessions(repo)) == {"examined": 1, "queued": 0}
            assert repo.get_job_by_id(seed.id).last_error == session_restart.WAITING
        assert len(alerts) == 1
        assert "while broker or feed access is unavailable" in alerts[0]
        alerts.clear()
    ready = True
    # A cycle begun before the fence is insufficient even when it completed after.
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO public.account_ingest_state
                (account_id,ingest_generation,last_orders_fetch_at,last_complete_ingest_at)
            VALUES (:account,1,now()-interval '1 hour',now())
        """), {"account": account})
    wakeup = asyncio.Event()
    assert asyncio.run(hosted_lifecycle.restore_sessions(repo, ingest_wakeup=wakeup))["queued"] == 0
    assert wakeup.is_set()
    if case == "stale":
        monkeypatch.setattr(session_restart, "_RESTORE_LIMIT", timedelta(0))
    with factory.begin() as db:
        db.execute(text("""
            UPDATE public.account_ingest_state SET ingest_generation=2, last_orders_fetch_at=now(),
                last_complete_ingest_at=now() WHERE account_id=:account
        """), {"account": account})
        if case == "paused":
            db.get(HostedStrategySchedule, schedule_id).manual_paused_at = now
        if case == "backup_pending":
            seed_finished_backup(db, {"uuid": "pending"})
        if case == "resume":
            seed_finished_backup(db, {"uuid": "retired", "verified_retired_at": now.isoformat(),
                                      "triggered_at": now.isoformat(), "triggered": False})
            seed_finished_backup(db, {"uuid": "unrelated"}, strategy_id="another")
        if case == "late_fill":
            db.execute(text("""
                INSERT INTO worker_live_execution_links (strategy_run_id, account_id, broker_order_id)
                VALUES (:run, :account, :id)
            """), dict(run=first.run_id, account=account, id=first.id))
            db.execute(text("""
                INSERT INTO order_state_projection
                    (account_id, order_id, latest_status, latest_event_timestamp, terminal)
                VALUES (:account, :id, 'CANCELLED', now(), true)
            """), dict(account=account, id=first.id))
            db.execute(text("""
                INSERT INTO broker_trade_facts (account_id, trade_id, broker_order_id, instrument_token,
                    exchange, tradingsymbol, product, transaction_type, quantity, ingest_generation)
                VALUES (:account, :id, :id, 123, 'NSE', 'TEST', 'CNC', 'BUY', 1, 2)
            """), dict(account=account, id=first.id))
    if case == "resume":
        # A broker write still being reconciled takes priority over restart.
        with factory.begin() as db:
            db.execute(text("""
                INSERT INTO kite_write_claims (claim_id, account_id, exchange, tradingsymbol, product, side, quantity,
                                                purpose, client_order_ref, state, source)
                VALUES (:id, :account, 'NSE', 'TEST', 'CNC', 'BUY', 1, 'other', :id, 'pending', 'test')
            """), {"id": first.id, "account": account})
        assert not asyncio.run(hosted_lifecycle.restore_sessions(repo))["queued"]
        with factory.begin() as db:
            db.execute(text("UPDATE kite_write_claims SET state='not_sent' WHERE claim_id=:id"), {"id": first.id})
    result = asyncio.run(hosted_lifecycle.restore_sessions(repo))
    if case not in ("resume", "handoff_changed", "unsafe_launch", "backup_at_handoff", "long_outage", "late_handoff",
                    "pending_delivery"):
        assert not result["queued"]
        assert repo.get_job_by_id(seed.id).last_error == {
            "late_fill": "session_restart_unsettled_fill",
            "stale": "session_restart_restoration_timeout", "paused": "session_schedule_changed",
            "inflight": "session_restart_work_pending", "lost_receipt": "session_restart_work_pending",
            "backup_pending": "session_restart_backup_unresolved",
        }[case]
        assert len(alerts) == 1
        return
    assert result["queued"] == 1, repo.get_job_by_id(seed.id).last_error
    if case == "pending_delivery":
        with factory() as db:
            assert db.scalar(text("""
                SELECT proposal_result#>>'{refusal,rejection_reason}' FROM hosted_session_decisions
                WHERE job_id=:job AND status='delivered'
            """), {"job": seed.id}) == "SESSION_ATTEMPT_RETIRED"
            assert db.scalar(text("SELECT count(*) FROM hosted_execution_requests WHERE job_id=:job"),
                             {"job": seed.id}) == 0
    assert not alerts and not asyncio.run(hosted_lifecycle.restore_sessions(repo))["examined"]
    assert repo.claim_job(seed.id, lease_owner="sup-B", expected_attempt=2, expected_lease_epoch=1,
                          lease_until=now + timedelta(minutes=10))
    retry_auth = dict(auth, attempt=2, lease_epoch=2, lease_owner="sup-B")
    if case == "unsafe_launch":
        with pytest.raises(hosted_lifecycle.HostedLifecycleError):
            asyncio.run(hosted_lifecycle.prepare_launch(request, **retry_auth))
        assert not repo.get_job_by_id(seed.id).handoff_at
        return
    retry_auth["child_isolation"] = "bwrap"
    if case == "late_handoff":
        monkeypatch.setattr(session_restart, "_RESTORE_LIMIT", timedelta(0))
        with pytest.raises(hosted_lifecycle.HostedLifecycleError):
            asyncio.run(hosted_lifecycle.prepare_launch(request, **retry_auth))
        denied = repo.get_job_by_id(seed.id)
        assert denied.status == "recovery_required" and not denied.handoff_at
        assert asyncio.run(worker.get_token_status(denied.token_id)) == "revoked"
        return
    if case in ("handoff_changed", "backup_at_handoff"):
        original = worker.claim_run_session

        async def invalidate(*args, **kwargs):
            value = await original(*args, **kwargs)
            with factory.begin() as db:
                if case == "backup_at_handoff":
                    seed_finished_backup(db, {"uuid": "triggered", "verified_retired_at": now.isoformat(),
                                              "triggered": True})
                else:
                    db.execute(text("UPDATE account_ingest_state SET status='stale' WHERE account_id=:account"),
                               {"account": account})
            return value

        monkeypatch.setattr(worker, "claim_run_session", invalidate)
        with pytest.raises(hosted_lifecycle.HostedLifecycleError):
            asyncio.run(hosted_lifecycle.prepare_launch(request, **retry_auth))
        denied = repo.get_job_by_id(seed.id)
        assert denied.status == "recovery_required" and not denied.handoff_at
        assert asyncio.run(worker.get_token_status(denied.token_id)) == "revoked"
        return
    retry = asyncio.run(hosted_lifecycle.prepare_launch(request, **retry_auth))
    second = repo.get_job_by_id(seed.id)
    assert second.token_id != first.token_id and second.run_id == first.run_id
    assert retry["session_nonce"] != launch["session_nonce"]
    assert not repo.record_progress(first)
    assert repo.get_job_by_id(seed.id).last_progress_at is None
    assert repo.record_progress(second)
    from backend.strategies.execution_requests import ExecutionRequestService, ExecutionRequestConflict

    with pytest.raises(HTTPException):
        ledger.checkpoint()
    resumed = SessionDecisions(factory, second, second.token_id, retry["session_nonce"])
    assert resumed.checkpoint()["state"] == {"count": 1}
    with pytest.raises(HTTPException):
        resumed.begin(trigger)
    current = resumed.begin(Begin(strategy_run_id=first.run_id, trigger_key="tick:2", snapshot={},
                                  watermark={"slot": 2}))
    assert current["sequence"] == 1
    resumed.commit(Commit(strategy_run_id=second.run_id, evaluation_id=current["evaluation_id"],
                          revision=current["revision"], lease_epoch=second.lease_epoch, trigger_key="tick:2",
                          next_state={"count": 2}, proposal=Proposal(target_kind="single_instrument", payload={})))
    plan_id = str(uuid.uuid4())

    def validate(frozen):
        from backend.api.schemas.proposals import PlanResponse

        proposal_id, generation = str(uuid.uuid4()), str(uuid.uuid4())
        with factory.begin() as db:
            db.execute(text("""
                INSERT INTO instrument_catalog_generations (id,status,published_at) VALUES (:id,'published',now())
            """), {"id": generation})
            db.execute(text("""
                INSERT INTO strategy_plans (proposal_id,strategy_id,account_id,evaluation_id,evaluation_kind,
                    job_id,strategy_run_id,target_kind,payload,payload_sha256,proposal_status,plan_id,plan_kind,
                    plan_hash,logical_plan,resolved_plan,pinned_catalog_generation)
                VALUES (:proposal,:strategy,:account,:evaluation,'session_occurrence',:job,:run,'single_instrument',
                        '{}',repeat('a',64),'validated',:plan,'single_instrument',repeat('b',64),'{}','{}',:gen)
            """), dict(proposal=proposal_id, strategy=second.strategy_id, account=account,
                       evaluation=frozen.evaluation_id, job=second.id, run=second.run_id, plan=plan_id, gen=generation))
        return ProposalSubmitResponse(proposal_id=proposal_id, status="validated", plan=PlanResponse(
            proposal_id=proposal_id, plan_id=plan_id, strategy_id=second.strategy_id, account_id=account,
            plan_kind="single_instrument", plan_hash="b" * 64, pinned_catalog_generation=generation,
        ))

    resumed.deliver(current["evaluation_id"], validate)
    service = ExecutionRequestService(factory)
    created = service.create_for_job(job=second, plan_id=plan_id, idempotency_key="fresh")
    assert created["request"]["evaluation_id"] == current["evaluation_id"]
    assert created["request"]["status"] == "queued"
    assert service.create_for_job(job=second, plan_id=plan_id, idempotency_key="fresh")["idempotent"]
    with pytest.raises(ExecutionRequestConflict) as stale:
        service.create_for_job(job=first, plan_id=plan_id, idempotency_key="delayed")
    assert stale.value.detail["rejection_reason"] == "HOSTED_ATTEMPT_FENCED"

    # Same run, plan, version and receipt, but originating from the retired lease.
    with factory.begin() as db:
        db.execute(text("""
            UPDATE hosted_session_decisions SET attempt=1, lease_epoch=1
            WHERE strategy_id=:strategy AND evaluation_id=:evaluation
        """), dict(strategy=second.strategy_id, evaluation=current["evaluation_id"]))
    with pytest.raises(ExecutionRequestConflict) as stale:
        service.create_for_job(job=second, plan_id=plan_id, idempotency_key="another-key")
    assert stale.value.detail["rejection_reason"] == "PLAN_ATTEMPT_MISMATCH"
