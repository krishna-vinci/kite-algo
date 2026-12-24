"""Governed execution authorization on PostgreSQL (Phase 2).

SQLite proves the service logic; PostgreSQL proves the facts that only a real
server can enforce:

* the additive migration reaches head from ZERO and from the PRIOR head, and a
  pre-existing hosted strategy reads ``approval_based``;
* the partial unique index makes "one active grant per book" a database fact;
* the grant identity is immutable, a revoked grant can never be reactivated, and
  a grant is never deleted;
* the audit is append-only, and a refused grant issue leaves no audit row;
* revocation and the dispatch claim serialise on ONE row lock, so the ordering
  between them is decidable rather than racy, and a concurrent claim has exactly
  one winner.

Every test runs against a DISPOSABLE, uniquely named database created on the
test server and dropped afterwards. Nothing here touches an existing database.

    HOSTED_EXECUTION_PG_URL='postgresql://postgres:testonly@127.0.0.1:15433/kite_test' \\
        .venv/bin/pytest tests/integration/test_hosted_execution_authorization_postgres.py -q

Run in its own pytest invocation (other suites stub ``psycopg2``). Skipped (not
failed) when no database URL is configured.
"""

from __future__ import annotations

import os
import threading
import unittest
import uuid

import psycopg2  # real psycopg2 must be imported BEFORE the stubs
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from backend.strategies.admission import AdmissionService  # noqa: E402
from backend.strategies.execution_authorization import (  # noqa: E402
    AuthorizationKeyConflict,
    ExecutionAuthorizationService,
)
from backend.strategies.execution_requests import ExecutionRequestService  # noqa: E402
from backend.strategies.models import (  # noqa: E402
    HostedExecutionRequest,
    StrategyJob,
)

PG_URL = (
    os.environ.get("HOSTED_EXECUTION_PG_URL")
    or os.environ.get("ADMISSION_PG_URL")
    or os.environ.get("ALERTS_TEST_DATABASE_URL")
    or ""
)

if not getattr(psycopg2, "__file__", None):
    pytest.skip(
        "psycopg2 is stubbed in this process; run this suite in its own invocation",
        allow_module_level=True,
    )
if not PG_URL:
    pytest.skip(
        "HOSTED_EXECUTION_PG_URL / ADMISSION_PG_URL not set; disposable PostgreSQL unavailable",
        allow_module_level=True,
    )

from datetime import datetime, timedelta, timezone  # noqa: E402

OWNER = "app:owner"
ACCOUNT = "kite:A"
STRATEGY_ID = "stg-exec"
NOW = datetime(2026, 9, 23, 11, 0, tzinfo=timezone.utc)
PRIOR_HEAD = "20260922_000041"


def _url_for(dbname: str) -> str:
    from urllib.parse import urlsplit, urlunsplit

    return urlunsplit(urlsplit(PG_URL)._replace(path=f"/{dbname}"))


def _admin_engine():
    return create_engine(_url_for("postgres"), pool_pre_ping=True)


def _drop_database(dbname: str) -> None:
    admin = _admin_engine()
    try:
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :dbname AND pid <> pg_backend_pid()"
                ),
                {"dbname": dbname},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
    finally:
        admin.dispose()


def _upgrade(db_url: str, revision: str = "head") -> None:
    original = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = db_url
    cfg = Config("backend/alembic.ini")
    cfg.set_main_option("sqlalchemy.url", db_url)
    cfg.set_main_option("script_location", "backend/alembic")
    try:
        command.upgrade(cfg, revision)
    finally:
        if original is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = original


def _downgrade(db_url: str, revision: str) -> None:
    original = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = db_url
    cfg = Config("backend/alembic.ini")
    cfg.set_main_option("sqlalchemy.url", db_url)
    cfg.set_main_option("script_location", "backend/alembic")
    try:
        command.downgrade(cfg, revision)
    finally:
        if original is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = original


def _exec(sf, sql, params=None):
    with sf() as session:
        result = session.execute(text(sql), params or {})
        session.commit()
        return result


def _scalar(sf, sql, params=None):
    with sf() as session:
        return session.execute(text(sql), params or {}).scalar()


class _PgTestCase(unittest.TestCase):
    def setUp(self):
        self._created: list = []

    def tearDown(self):
        for dbname in self._created:
            _drop_database(dbname)
        self._created = []

    def make_db(self, revision: str = "head"):
        dbname = f"kite_exec_{uuid.uuid4().hex[:12]}"
        admin = _admin_engine()
        try:
            with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(text(f'CREATE DATABASE "{dbname}"'))
        finally:
            admin.dispose()
        self._created.append(dbname)
        db_url = _url_for(dbname)
        engine = create_engine(db_url, pool_pre_ping=True)
        _upgrade(db_url, revision)
        self.addCleanup(engine.dispose)
        return sessionmaker(bind=engine)


def seed_strategy(sf, *, strategy_id=STRATEGY_ID, account=ACCOUNT):
    """Canonical + hosted strategy + one immutable version + a recorded policy."""
    _exec(
        sf,
        "INSERT INTO public.strategies (id, owner_id, name, account_scope, status) "
        "VALUES (:sid, :owner, 'Exec', :account, 'active')",
        {"sid": strategy_id, "owner": OWNER, "account": account},
    )
    _exec(
        sf,
        "INSERT INTO public.hosted_strategies "
        "(id, owner_id, name, template_id, default_execution_mode, default_job_kind, "
        " default_account_scope, max_duration_s, progress_deadline_s, stale_exit_policy) "
        "VALUES (:sid, :owner, 'Exec', 'hosted:' || :sid, 'paper', 'finite', :account, "
        " 3600, 600, 'exit_on_worker_stale')",
        {"sid": strategy_id, "owner": OWNER, "account": account},
    )
    _exec(
        sf,
        "INSERT INTO public.hosted_strategy_versions "
        "(id, strategy_id, version, source, source_sha256, parameters_schema, "
        " capabilities_snapshot, created_by) "
        "VALUES (:vid, :sid, 1, 'print(1)', :sha, '{}'::jsonb, '{}'::jsonb, :owner)",
        {"vid": f"ver-{strategy_id}", "sid": strategy_id, "sha": "a" * 64, "owner": OWNER},
    )
    AdmissionService(session_factory=sf).upsert_policy(
        strategy_id=strategy_id,
        account_id=account,
        updated_by=OWNER,
        allocation_inr=100000.0,
    )


def seed_job(sf, *, strategy_id=STRATEGY_ID, run_id="run-exec"):
    with sf() as session:
        session.add(
            StrategyJob(
                id=f"job-{strategy_id}",
                strategy_id=strategy_id,
                version_id=f"ver-{strategy_id}",
                owner_id=OWNER,
                account_scope=ACCOUNT,
                job_kind="finite",
                execution_mode="paper",
                desired_state="started",
                run_id=run_id,
                token_id="tok-1",
                lease_owner="sup-A",
                lease_epoch=1,
                lease_until=NOW + timedelta(hours=1),
                attempt=1,
                status="running",
                max_duration_s=3600,
                progress_deadline_s=600,
            )
        )
        session.commit()


def seed_request(sf, *, grant, strategy_id=STRATEGY_ID, run_id="run-exec", status="queued",
                 environment="paper", plan_kind="single_instrument"):
    """A durable execution request in the state a decision left it."""
    plan_id = str(uuid.uuid4())
    _exec(
        sf,
        "INSERT INTO public.strategy_plans "
        "(plan_id, proposal_id, strategy_id, account_id, evaluation_id, evaluation_kind, "
        " strategy_run_id, target_kind, payload, payload_sha256, proposal_status, "
        " plan_kind, plan_hash, logical_plan, resolved_plan, pinned_catalog_generation, "
        " pinned_universe_revision_id, pinned_member_hash) "
        "VALUES (:pid, gen_random_uuid(), :sid, :account, :eid, 'run_now', :run, "
        " :kind, '{}'::jsonb, 'sha', 'validated', :kind, :hash, '{}'::jsonb, '{}'::jsonb, "
        " (SELECT id FROM public.instrument_catalog_generations LIMIT 1), :universe, :members)",
        {"pid": plan_id, "eid": f"eval-{plan_id}", "sid": strategy_id, "account": ACCOUNT,
         "run": run_id, "hash": "h" * 64, "kind": plan_kind,
         "universe": "revision" if plan_kind == "target_weights" else None,
         "members": "members" if plan_kind == "target_weights" else None},
    )
    request_id = str(uuid.uuid4())
    with sf() as session:
        session.add(
            HostedExecutionRequest(
                request_id=request_id,
                owner_id=OWNER,
                strategy_id=strategy_id,
                canonical_strategy_id=strategy_id,
                account_id=ACCOUNT,
                execution_environment=environment,
                strategy_run_id=run_id,
                job_id=f"job-{strategy_id}",
                attempt=1,
                lease_epoch=1,
                version_id=str(grant["version_id"]),
                version_number=int(grant["version_number"]),
                source_sha256=str(grant["source_sha256"]),
                policy_hash=str(grant["policy_hash"]),
                plan_id=plan_id,
                plan_hash="h" * 64,
                authorization_mode="autonomous",
                grant_id=str(grant["grant_id"]),
                status=status,
                decision_kind="automatic",
                decision_actor=OWNER,
                decision_at=NOW,
                idempotency_key=f"key-{request_id}",
                request_hash="r" * 64,
            )
        )
        session.commit()
    return request_id, plan_id


def _autonomous_grant(sf, *, key="grant-key-pg"):
    service = ExecutionAuthorizationService(sf)
    service.set_mode(OWNER, STRATEGY_ID, "autonomous", actor=OWNER)
    issued = service.issue_grant(
        OWNER,
        STRATEGY_ID,
        actor=OWNER,
        idempotency_key=key,
        version_id=f"ver-{STRATEGY_ID}",
        execution_environment="paper",
    )
    return issued["grant"]


def _seed_world(sf):
    """A published generation, one strategy, one running attempt, one grant."""
    _exec(
        sf,
        "INSERT INTO public.instrument_catalog_generations (id, status, published_at) "
        "VALUES ('11111111-1111-1111-1111-111111111111', 'published', NOW())",
    )
    seed_strategy(sf)
    seed_job(sf)
    return _autonomous_grant(sf)


# ---------------------------------------------------------------------------
# migration
# ---------------------------------------------------------------------------


class MigrationTests(_PgTestCase):
    def _assert_governed_objects(self, sf):
        tables = {
            str(row[0])
            for row in _exec(
                sf,
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public'",
            ).fetchall()
        }
        self.assertTrue(
            {"hosted_execution_grants", "hosted_execution_requests", "hosted_execution_audit"}
            <= tables
        )
        columns = {
            str(row[0])
            for row in _exec(
                sf,
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'hosted_strategies'",
            ).fetchall()
        }
        self.assertIn("authorization_mode", columns)
        approval_columns = {
            str(row[0])
            for row in _exec(
                sf,
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'hosted_execution_requests'",
            ).fetchall()
        }
        self.assertTrue(
            {"approval_pins", "approval_status", "approval_actor_kind", "approval_evidence"}
            <= approval_columns
        )
        indexes = {
            str(row[0])
            for row in _exec(
                sf, "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
            ).fetchall()
        }
        self.assertIn("uq_hosted_execution_grant_active", indexes)
        triggers = {
            str(row[0])
            for row in _exec(
                sf,
                "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal",
            ).fetchall()
        }
        self.assertTrue(
            {
                "trg_hosted_execution_grant_identity",
                "trg_hosted_execution_grant_no_delete",
                "trg_hosted_execution_audit_immutable",
            }
            <= triggers
        )

    def test_migration_from_zero_reaches_head_with_the_governed_objects(self):
        sf = self.make_db("head")
        self._assert_governed_objects(sf)

    def test_the_migration_is_the_single_head_and_is_reversible(self):
        from alembic.script import ScriptDirectory

        cfg = Config("backend/alembic.ini")
        cfg.set_main_option("script_location", "backend/alembic")
        heads = ScriptDirectory.from_config(cfg).get_heads()
        # The chain must resolve to exactly ONE head - a second, divergent head
        # would make "upgrade head" ambiguous. The revision itself is the
        # chain's own value: hardcoding it here only rots when a later
        # migration lands.
        self.assertEqual(len(heads), 1, f"alembic has more than one head: {list(heads)}")

        sf = self.make_db("head")
        self._assert_governed_objects(sf)
        _downgrade(_url_for(self._created[-1]), PRIOR_HEAD)
        tables = {
            str(row[0])
            for row in _exec(
                sf,
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public'",
            ).fetchall()
        }
        self.assertFalse(
            {"hosted_execution_grants", "hosted_execution_requests", "hosted_execution_audit"}
            & tables
        )
        columns = {
            str(row[0])
            for row in _exec(
                sf,
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'hosted_strategies'",
            ).fetchall()
        }
        self.assertNotIn("authorization_mode", columns)
        _upgrade(_url_for(self._created[-1]), "head")
        self._assert_governed_objects(sf)

    def test_migration_from_the_prior_head_adds_them_and_defaults_existing_rows(self):
        sf = self.make_db(PRIOR_HEAD)
        # An existing deployment has hosted strategies before this migration.
        _exec(
            sf,
            "INSERT INTO public.strategies (id, owner_id, name, account_scope, status) "
            "VALUES ('legacy-1', :owner, 'Legacy', :account, 'active')",
            {"owner": OWNER, "account": ACCOUNT},
        )
        _exec(
            sf,
            "INSERT INTO public.hosted_strategies "
            "(id, owner_id, name, template_id, default_execution_mode, default_job_kind, "
            " default_account_scope, max_duration_s, progress_deadline_s, stale_exit_policy) "
            "VALUES ('legacy-1', :owner, 'Legacy', 'hosted:legacy-1', 'paper', 'finite', "
            " :account, 3600, 600, 'none')",
            {"owner": OWNER, "account": ACCOUNT},
        )
        _upgrade(_url_for(self._created[-1]), "head")
        self._assert_governed_objects(sf)
        self.assertEqual(
            _scalar(
                sf,
                "SELECT authorization_mode FROM public.hosted_strategies WHERE id = 'legacy-1'",
            ),
            "approval_based",
        )


# ---------------------------------------------------------------------------
# database-enforced grant facts
# ---------------------------------------------------------------------------


class GrantInvariantTests(_PgTestCase):
    def test_one_active_grant_per_book_is_a_database_fact(self):
        sf = self.make_db()
        grant = _seed_world(sf)
        with self.assertRaises(IntegrityError):
            _exec(
                sf,
                "INSERT INTO public.hosted_execution_grants "
                "(grant_id, owner_id, strategy_id, canonical_strategy_id, version_id, "
                " version_number, source_sha256, account_id, execution_environment, "
                " policy_hash, issued_by, request_key, content_sha256) "
                "VALUES (gen_random_uuid()::text, :owner, :sid, :sid, :vid, 1, :sha, "
                " :account, 'paper', :policy, :owner, 'bypassed-key', 'x')",
                {
                    "owner": OWNER,
                    "sid": STRATEGY_ID,
                    "vid": grant["version_id"],
                    "sha": grant["source_sha256"],
                    "account": ACCOUNT,
                    "policy": grant["policy_hash"],
                },
            )

    def test_grant_identity_is_immutable_and_a_revoked_grant_never_reactivates(self):
        sf = self.make_db()
        grant = _seed_world(sf)
        with self.assertRaises(Exception) as info:
            _exec(
                sf,
                "UPDATE public.hosted_execution_grants SET version_id = 'other' "
                "WHERE grant_id = :id",
                {"id": grant["grant_id"]},
            )
        self.assertIn("identity is immutable", str(info.exception))

        _exec(
            sf,
            "UPDATE public.hosted_execution_grants "
            "SET status = 'revoked', revoked_by = :owner, revoked_at = NOW() "
            "WHERE grant_id = :id",
            {"owner": OWNER, "id": grant["grant_id"]},
        )
        with self.assertRaises(Exception) as info:
            _exec(
                sf,
                "UPDATE public.hosted_execution_grants SET status = 'active', "
                "revoked_by = NULL, revoked_at = NULL WHERE grant_id = :id",
                {"id": grant["grant_id"]},
            )
        self.assertIn("cannot be reactivated", str(info.exception))

        with self.assertRaises(Exception) as info:
            _exec(
                sf,
                "DELETE FROM public.hosted_execution_grants WHERE grant_id = :id",
                {"id": grant["grant_id"]},
            )
        self.assertIn("never deleted", str(info.exception))

    def test_audit_is_append_only_and_a_refused_issue_writes_nothing(self):
        sf = self.make_db()
        grant = _seed_world(sf)
        audit_count = _scalar(sf, "SELECT COUNT(*) FROM public.hosted_execution_audit")
        self.assertGreaterEqual(int(audit_count), 2)  # mode_changed + granted

        service = ExecutionAuthorizationService(sf)
        with self.assertRaises(AuthorizationKeyConflict):
            service.issue_grant(
                OWNER,
                STRATEGY_ID,
                actor=OWNER,
                idempotency_key="grant-key-pg",  # reused with different content
                version_id=f"ver-{STRATEGY_ID}",
                execution_environment="dry_run",
            )
        self.assertEqual(
            _scalar(sf, "SELECT COUNT(*) FROM public.hosted_execution_audit"), audit_count
        )

        with self.assertRaises(Exception):
            _exec(
                sf,
                "UPDATE public.hosted_execution_audit SET event = 'rewritten' "
                "WHERE audit_id = (SELECT MIN(audit_id) FROM public.hosted_execution_audit)",
            )
        with self.assertRaises(Exception):
            _exec(
                sf,
                "DELETE FROM public.hosted_execution_audit "
                "WHERE audit_id = (SELECT MIN(audit_id) FROM public.hosted_execution_audit)",
            )
        self.assertEqual(
            _scalar(sf, "SELECT COUNT(*) FROM public.hosted_execution_audit"), audit_count
        )
        self.assertEqual(grant["status"], "active")


# ---------------------------------------------------------------------------
# revocation vs the dispatch claim, under the one row lock
# ---------------------------------------------------------------------------


class ClaimOrderingTests(_PgTestCase):
    def test_legacy_allocation_preserves_the_grant_until_the_effective_limit_changes(self):
        from unittest.mock import patch
        from backend.strategies import execution_authorization

        sf = self.make_db()
        admission_evidence = ExecutionAuthorizationService._admission_evidence

        def legacy_evidence(row):
            return {
                **admission_evidence(row),
                "gross_notional_inr": 2500.0,
                "per_instrument_notional_inr": 1000.0,
                "max_open_instruments": 1,
                "admissions_per_window": 1,
                "admission_window_seconds": 60,
            }

        with patch.object(ExecutionAuthorizationService, "_admission_evidence", staticmethod(legacy_evidence)), patch.object(
            ExecutionAuthorizationService, "policy_hash_for", staticmethod(execution_authorization.sha256_json),
        ):
            grant = _seed_world(sf)
        request_id, _ = seed_request(sf, grant=grant)
        _exec(sf, """UPDATE public.strategy_admission_policies SET gross_notional_inr = 2500,
                  per_instrument_notional_inr = 1000, max_open_instruments = 1,
                  admissions_per_window = 1, admission_window_seconds = 60""")

        self.assertEqual(AdmissionService(sf).policy_for(STRATEGY_ID)["allocation_inr"], 2500)
        row = _exec(sf, """SELECT allocation_inr, gross_notional_inr, per_instrument_notional_inr,
                     max_open_instruments, admissions_per_window, admission_window_seconds
                     FROM public.strategy_admission_policies""").one()
        self.assertEqual(tuple(row), (100000.0, 2500.0, 1000.0, 1, 1, 60))
        requests = ExecutionRequestService(sf)
        self.assertEqual([row["request_id"] for row in requests.claim_next(now=NOW)], [request_id])
        self.assertEqual(ExecutionAuthorizationService(sf).get_grant(grant["grant_id"])["policy_hash"], grant["policy_hash"])

        raised, _ = seed_request(sf, grant=grant)
        AdmissionService(sf).upsert_policy(strategy_id=STRATEGY_ID, account_id=ACCOUNT,
                                          updated_by=OWNER, allocation_inr=2501)
        self.assertEqual(requests.claim_next(now=NOW), [])
        self.assertEqual(requests.get(raised)["refusal_code"], "GRANT_POLICY_CHANGED")
        row = _exec(sf, """SELECT allocation_inr, gross_notional_inr, per_instrument_notional_inr,
                     max_open_instruments, admissions_per_window, admission_window_seconds
                     FROM public.strategy_admission_policies""").one()
        self.assertEqual(tuple(row), (2501.0, None, None, None, None, None))

    def test_revocation_that_commits_first_denies_the_claim(self):
        sf = self.make_db()
        grant = _seed_world(sf)
        request_id, _plan_id = seed_request(sf, grant=grant)

        ExecutionAuthorizationService(sf).revoke_grant(
            OWNER, STRATEGY_ID, actor=OWNER, reason="operator stop", grant_id=grant["grant_id"]
        )
        claimed = ExecutionRequestService(sf).claim_next(limit=5, now=NOW)
        self.assertEqual(claimed, [])
        self.assertEqual(
            _scalar(
                sf,
                "SELECT status FROM public.hosted_execution_requests WHERE request_id = :id",
                {"id": request_id},
            ),
            "refused",
        )
        self.assertEqual(
            _scalar(
                sf,
                "SELECT refusal_code FROM public.hosted_execution_requests WHERE request_id = :id",
                {"id": request_id},
            ),
            "GRANT_REVOKED",
        )

    def test_claim_that_commits_first_is_not_retroactively_denied(self):
        sf = self.make_db()
        grant = _seed_world(sf)
        request_id, _plan_id = seed_request(sf, grant=grant)

        claimed = ExecutionRequestService(sf).claim_next(limit=5, now=NOW)
        self.assertEqual([row["request_id"] for row in claimed], [request_id])
        self.assertTrue(claimed[0]["dispatch_claim_id"])

        # The revocation is still recorded, and it is recorded honestly as a
        # revocation - it does not claim to have cancelled anything.
        ExecutionAuthorizationService(sf).revoke_grant(
            OWNER, STRATEGY_ID, actor=OWNER, reason="late stop", grant_id=grant["grant_id"]
        )
        self.assertEqual(
            _scalar(
                sf,
                "SELECT status FROM public.hosted_execution_requests WHERE request_id = :id",
                {"id": request_id},
            ),
            "dispatching",
        )
        self.assertEqual(
            _scalar(
                sf,
                "SELECT COUNT(*) FROM public.hosted_execution_audit "
                "WHERE subject_kind = 'grant' AND event = 'revoked'",
            ),
            1,
        )
        # A second pass cannot "re-claim" the already claimed work.
        self.assertEqual(ExecutionRequestService(sf).claim_next(limit=5, now=NOW), [])

    def test_concurrent_claims_have_exactly_one_winner(self):
        sf = self.make_db()
        grant = _seed_world(sf)
        request_id, _plan_id = seed_request(sf, grant=grant)

        results: list = []
        errors: list = []
        barrier = threading.Barrier(2)

        def _claim():
            try:
                barrier.wait(timeout=10)
                results.append(ExecutionRequestService(sf).claim_next(limit=5, now=NOW))
            except Exception as exc:  # noqa: BLE001 - reported by the assertion below
                errors.append(repr(exc))

        threads = [threading.Thread(target=_claim) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        self.assertEqual(errors, [])
        winners = [row for batch in results for row in batch]
        self.assertEqual(len(winners), 1)
        self.assertEqual(winners[0]["request_id"], request_id)
        self.assertEqual(
            _scalar(
                sf,
                "SELECT COUNT(*) FROM public.hosted_execution_audit "
                "WHERE subject_kind = 'request' AND event = 'claimed'",
            ),
            1,
        )


# ---------------------------------------------------------------------------
# concurrent idempotent create, and stale-finish fencing
# ---------------------------------------------------------------------------


def seed_run_binding(sf, *, run_id="run-exec", strategy_id=STRATEGY_ID, account=ACCOUNT):
    """The persisted run + binding the request identity is derived from."""
    _exec(
        sf,
        "INSERT INTO public.algo_worker_tokens "
        "(token_id, name, token_hash, account_scope, allowed_modes, allowed_actions, status) "
        "VALUES ('tok-1', 'child', 'hash-tok-1', :account, '[\"paper\"]'::jsonb, "
        " '[\"proposals:submit\"]'::jsonb, 'active')",
        {"account": account},
    )
    _exec(
        sf,
        "INSERT INTO public.algo_worker_runs "
        "(strategy_run_id, token_id, template_id, account_scope, execution_mode, status) "
        "VALUES (:run, 'tok-1', :template, :account, 'paper', 'open')",
        {"run": run_id, "template": f"hosted:{strategy_id}", "account": account},
    )
    _exec(
        sf,
        "INSERT INTO public.strategy_run_bindings "
        "(strategy_run_id, strategy_id, owner_id, account_id, execution_environment, "
        " bound_by, binding_source) "
        "VALUES (:run, :sid, :owner, :account, 'paper', 'test', 'hosted_job')",
        {"run": run_id, "sid": strategy_id, "owner": OWNER, "account": account},
    )


def seed_frozen_plan(sf, *, run_id="run-exec", strategy_id=STRATEGY_ID, account=ACCOUNT):
    """One validated proposal + frozen plan, bound to the job's run."""
    plan_id = str(uuid.uuid4())
    _exec(
        sf,
        "INSERT INTO public.strategy_plans "
        "(plan_id, proposal_id, strategy_id, account_id, evaluation_id, evaluation_kind, "
        " strategy_run_id, target_kind, payload, payload_sha256, proposal_status, "
        " plan_kind, plan_hash, logical_plan, resolved_plan, pinned_catalog_generation) "
        "VALUES (:pid, gen_random_uuid(), :sid, :account, :eid, 'run_now', :run, "
        " 'single_instrument', '{}'::jsonb, 'sha', 'validated', 'single_instrument', :hash, "
        " '{}'::jsonb, '{}'::jsonb, "
        " (SELECT id FROM public.instrument_catalog_generations LIMIT 1))",
        {"pid": plan_id, "eid": f"eval-{plan_id}", "sid": strategy_id,
         "account": account, "hash": "h" * 64, "run": run_id},
    )
    return plan_id


def _job(sf, job_id="job-stg-exec"):
    with sf() as session:
        return session.get(StrategyJob, job_id)


class ConcurrentCreateTests(_PgTestCase):
    def test_concurrent_identical_creates_replay_one_request(self):
        """Same key + same content is a REPLAY even under a real race."""
        sf = self.make_db()
        _seed_world(sf)
        seed_run_binding(sf)
        plan_id = seed_frozen_plan(sf)

        results: list = []
        errors: list = []
        barrier = threading.Barrier(4)

        def _create():
            try:
                barrier.wait(timeout=10)
                results.append(
                    ExecutionRequestService(sf).create_for_job(
                        job=_job(sf), plan_id=plan_id, idempotency_key="same-key", now=NOW
                    )
                )
            except Exception as exc:  # noqa: BLE001 - asserted below
                errors.append(repr(exc))

        threads = [threading.Thread(target=_create) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        self.assertEqual(errors, [])
        request_ids = {row["request"]["request_id"] for row in results}
        self.assertEqual(len(request_ids), 1, results)
        self.assertEqual(
            _scalar(
                sf,
                "SELECT COUNT(*) FROM public.hosted_execution_requests "
                "WHERE plan_id = :pid AND idempotency_key = 'same-key'",
                {"pid": plan_id},
            ),
            1,
        )
        # Every caller got the same durable row; one of them created it.
        self.assertEqual(sorted(bool(row["idempotent"]) for row in results), [False, True, True, True])

    def test_a_reused_key_with_changed_content_conflicts(self):
        sf = self.make_db()
        _seed_world(sf)
        seed_run_binding(sf)
        plan_id = seed_frozen_plan(sf)
        service = ExecutionRequestService(sf)
        service.create_for_job(job=_job(sf), plan_id=plan_id, idempotency_key="dup-key", now=NOW)

        # The strategy's mode changes, so the same key now describes different
        # content (the request's authorization mode is part of its hash): a
        # conflict, never a silent reuse or a resurrected decision.
        ExecutionAuthorizationService(sf).set_mode(
            OWNER, STRATEGY_ID, "approval_based", actor=OWNER, reason="changed decision"
        )
        with self.assertRaises(Exception) as ctx:
            service.create_for_job(
                job=_job(sf), plan_id=plan_id, idempotency_key="dup-key", now=NOW
            )
        self.assertIn("ExecutionRequestConflict", type(ctx.exception).__name__)


class StaleFinishTests(_PgTestCase):
    def test_portfolio_recovery_adopts_an_order_and_settles_a_zero_fill_rejection(self):
        import asyncio

        from backend.broker_api.orders import admission
        from backend.strategies.live_adapter import LiveSubmissionStore
        from backend.strategies.live_ingestion import LiveOutcomeConsumer
        from backend.strategies.live_recovery import restore_hosted_steps

        sf = self.make_db()
        grant = _seed_world(sf)
        service = ExecutionRequestService(sf)
        submissions = LiveSubmissionStore(session_factory=sf)
        for broker_status in ("OPEN", "REJECTED"):
            request_id, plan_id = seed_request(
                sf, grant=grant, environment="live", plan_kind="target_weights", status="dispatch_unresolved",
            )
            submissions.claim(
                plan_id=plan_id, step_no=1, step_ref=broker_status, strategy_id=STRATEGY_ID,
                account_id=ACCOUNT, execution_environment="live", delta_snapshot={"quantity": 1}, state="uncertain",
                detail={"kite_write_claim_id": f"claim-{broker_status}"},
            )
            _exec(sf, """
                INSERT INTO kite_write_claims (claim_id, account_id, exchange, tradingsymbol, product, side,
                    quantity, purpose, client_order_ref, state, source)
                VALUES (:claim, :account, 'NSE', 'RELIANCE', 'CNC', 'SELL', 1, 'other', :tag, 'unknown', 'hosted_adapter')
            """, {"claim": f"claim-{broker_status}", "account": ACCOUNT, "tag": broker_status})
            service.recover_single_orders(now=NOW)
            self.assertEqual(service.get(request_id)["status"], "dispatch_unresolved")
            with sf.begin() as db:
                claim_id = f"claim-{broker_status}"
                admission.record_accepted(db, claim_id, f"order-{broker_status}")
                if broker_status == "REJECTED":
                    admission.mark_claim(db, claim_id, state="terminal", broker_status="REJECTED", filled_quantity=0)
                restore_hosted_steps(db)
            service.recover_single_orders(now=NOW)
            request = service.get(request_id)
            if broker_status == "OPEN":
                self.assertEqual(request["status"], "executed")
                self.assertEqual(submissions.get(plan_id=plan_id, step_no=1)["broker_order_ids"], ["order-OPEN"])
            else:
                self.assertEqual((request["status"], request["refusal_code"]), ("refused", "ORDER_REJECTED"))
                consumer = LiveOutcomeConsumer(sf, submissions=submissions)
                asyncio.run(consumer.poll_once())
                self.assertEqual(submissions.get(plan_id=plan_id, step_no=1)["state"], "rejected")

    def test_recovery_unblocks_a_proven_unsent_portfolio_occurrence(self):
        import asyncio

        from backend.broker_api.orders import admission
        from backend.strategies.live_adapter import LiveSubmissionStore
        from backend.strategies.live_ingestion import LiveOutcomeConsumer
        from backend.strategies.live_recovery import portfolio_send_fenced, restore_hosted_steps
        from backend.strategies.scheduling import ScheduleScheduler

        sf = self.make_db()
        grant = _seed_world(sf)
        request_id, plan_id = seed_request(
            sf, grant=grant, environment="live", plan_kind="target_weights", status="dispatch_unresolved",
        )
        _exec(sf, """
            INSERT INTO public.hosted_strategy_schedules
                (id, strategy_id, version_id, owner_id, account_scope, execution_mode,
                job_kind, max_duration_s, progress_deadline_s, schedule_kind, at_time, timezone)
            VALUES ('schedule', :strategy, :version, :owner, :account, 'live',
                'finite', 3600, 600, 'daily', '09:30', 'Asia/Kolkata')
        """, {"strategy": STRATEGY_ID, "version": grant["version_id"], "owner": OWNER, "account": ACCOUNT})
        _exec(sf, """
            INSERT INTO public.strategy_schedule_occurrences
                (id, occurrence_key, schedule_id, strategy_id, evaluation_id, due_at, status)
            VALUES (gen_random_uuid(), 'prior', 'schedule', :strategy, :evaluation, :due, 'fired')
        """, {"strategy": STRATEGY_ID, "evaluation": f"eval-{plan_id}", "due": NOW})
        submissions = LiveSubmissionStore(session_factory=sf)
        submissions.claim(
            plan_id=plan_id, step_no=0, step_ref="portfolio-step", strategy_id=STRATEGY_ID,
            account_id=ACCOUNT, execution_environment="live", delta_snapshot={"quantity": 1}, state="releasing",
        )
        with sf.begin() as db:
            claim_id = admission.claim_write(
                db, account_id=ACCOUNT, exchange="NSE", tradingsymbol="RELIANCE", product="CNC",
                side="SELL", quantity=1, purpose="other", client_order_ref="portfolio-claim",
                source="hosted_adapter",
            )
            submissions.fence_placement(db, plan_id=plan_id, step_no=0, step_ref="portfolio-step", claim_id=claim_id)
            admission.mark_claim(db, claim_id, state="unknown")

        service = ExecutionRequestService(sf)
        scheduler = ScheduleScheduler(sf)
        next_day = NOW + timedelta(days=1)
        scope = dict(schedule_id="schedule", strategy_id=STRATEGY_ID, account_scope=ACCOUNT, before_due_at=next_day)
        service.recover_single_orders(now=next_day)
        self.assertEqual(service.get(request_id)["status"], "dispatch_unresolved")
        self.assertTrue(scheduler.previous_work_unresolved(**scope))

        with sf.begin() as db:
            self.assertTrue(portfolio_send_fenced(db, plan_id))
            admission.mark_claim(db, claim_id, state="not_sent")
        service.recover_single_orders(now=next_day)
        self.assertEqual(service.get(request_id)["refusal_code"], "KITE_WRITE_NOT_SENT")
        with sf.begin() as db:
            self.assertTrue(portfolio_send_fenced(db, plan_id))
            restore_hosted_steps(db)
        self.assertEqual(submissions.get(plan_id=plan_id, step_no=0)["state"], "rejecting")
        consumer = LiveOutcomeConsumer(sf, submissions=submissions)
        counts = asyncio.run(consumer.poll_once())
        self.assertEqual(counts["rejected"], 1, consumer.health())
        self.assertFalse(scheduler.previous_work_unresolved(**scope))

    def test_a_stale_worker_cannot_overwrite_a_recovered_claim(self):
        """finish() is CAS-fenced on the claim it belongs to."""
        from backend.strategies.execution_requests import ExecutionRequestStateError

        sf = self.make_db()
        grant = _seed_world(sf)
        request_id, _plan_id = seed_request(sf, grant=grant)
        service = ExecutionRequestService(sf)

        claimed = service.claim_next(limit=5, now=NOW)
        self.assertEqual(len(claimed), 1)
        claim_id = claimed[0]["dispatch_claim_id"]

        # Recovery resolves the abandoned claim (the empty paper order book proves
        # nothing was sent) and moves the row on; the original worker is now STALE.
        recovered = service.recover_abandoned_claims(
            timeout_seconds=0, limit=5, now=NOW + timedelta(hours=1)
        )
        self.assertEqual(recovered["proved_no_order"], 1, recovered)

        with self.assertRaises(ExecutionRequestStateError):
            service.finish(
                request_id,
                status="executed",
                refusal_code=None,
                detail={"late": True},
                claim_id=claim_id,
                expected_status="dispatching",
                now=NOW + timedelta(hours=2),
            )
        # The recovery decision stands, and no second audit row was written.
        self.assertEqual(
            _scalar(
                sf,
                "SELECT status FROM public.hosted_execution_requests WHERE request_id = :id",
                {"id": request_id},
            ),
            "refused",
        )
        self.assertEqual(
            _scalar(
                sf,
                "SELECT refusal_code FROM public.hosted_execution_requests WHERE request_id = :id",
                {"id": request_id},
            ),
            "DISPATCH_ABANDONED_NO_ORDER",
        )

    def test_a_finish_from_a_superseded_claim_is_refused(self):
        from backend.strategies.execution_requests import ExecutionRequestStateError

        sf = self.make_db()
        grant = _seed_world(sf)
        request_id, _plan_id = seed_request(sf, grant=grant)
        service = ExecutionRequestService(sf)

        claimed = service.claim_next(limit=5, now=NOW)
        claim_id = claimed[0]["dispatch_claim_id"]
        with self.assertRaises(ExecutionRequestStateError):
            service.finish(
                request_id,
                status="executed",
                refusal_code=None,
                detail={},
                claim_id="not-this-claim",
                expected_status="dispatching",
                now=NOW,
            )
        self.assertEqual(
            _scalar(
                sf,
                "SELECT status FROM public.hosted_execution_requests WHERE request_id = :id",
                {"id": request_id},
            ),
            "dispatching",
        )
        self.assertTrue(claim_id)


class SetupDayStopTests(_PgTestCase):
    def _mixed_book(self):

        sf = self.make_db()
        seed_strategy(sf)
        moment = {"account": ACCOUNT, "strategy": STRATEGY_ID, "owner": OWNER,
                  "now": NOW, "past": NOW - timedelta(days=1)}
        _exec(sf, """
            INSERT INTO public.algo_worker_tokens (token_id, name, token_hash, account_scope, allowed_modes)
            VALUES ('setup-stop', 'synthetic setup fixture', 'testhash', :account, '["live"]'::jsonb);
            INSERT INTO public.algo_worker_runs (strategy_run_id, token_id, template_id, account_scope, execution_mode)
            VALUES ('setup-run', 'setup-stop', 'hosted:' || :strategy, :account, 'live');
            INSERT INTO public.strategy_run_bindings
                (strategy_run_id, strategy_id, owner_id, account_id, execution_environment, bound_by, binding_source)
            VALUES ('setup-run', :strategy, :owner, :account, 'live', 'test', 'hosted_job');
            INSERT INTO public.order_trade_fills
                (account_id, trade_id, order_id, instrument_token, exchange, tradingsymbol, product,
                 transaction_type, quantity, price, fill_timestamp, applied_to_position)
            VALUES
                (:account, 'fill-a', 'intraday-entry', 1, 'NSE', 'INTRADAY', 'MIS', 'BUY', 5, 100, :now, true),
                (:account, 'fill-b', 'intraday-entry', 1, 'NSE', 'INTRADAY', 'MIS', 'BUY', 5, 100, :now, true),
                (:account, 'manual', 'manual-order', 1, 'NSE', 'INTRADAY', 'MIS', 'BUY', 3, 100, :now, true),
                (:account, 'carry', 'delivery', 2, 'NSE', 'HOLDING', 'CNC', 'BUY', 10, 90, :past, true),
                (:account, 'old-buy', 'closed-entry', 3, 'NSE', 'CLOSED', 'MIS', 'BUY', 10, 100, :past, true),
                (:account, 'old-sell', 'closed-exit', 3, 'NSE', 'CLOSED', 'MIS', 'SELL', 10, 101, :past, true);
            INSERT INTO public.worker_live_execution_links (account_id, broker_order_id, strategy_run_id)
            SELECT DISTINCT account_id, order_id, 'setup-run' FROM public.order_trade_fills
            WHERE account_id = :account AND order_id <> 'manual-order';
            INSERT INTO public.live_order_intents
                (intent_id, client_order_ref, account_id, strategy_run_id, strategy_family, strategy_name,
                 entry_surface, broker_order_id, cost_contract_json)
            VALUES ('entry', 'entry-ref', :account, 'setup-run', 'single', 'test', 'test', 'intraday-entry',
                    '{"total_charges":"25"}'::jsonb);
            INSERT INTO public.account_positions
                (account_id, instrument_token, product, exchange, tradingsymbol, net_quantity, buy_quantity,
                 last_price, close_price, m2m, last_reconciled_at)
            VALUES
                (:account, 1, 'MIS', 'NSE', 'INTRADAY', 13, 13, 70, NULL, NULL, :now),
                (:account, 2, 'CNC', 'NSE', 'HOLDING', 12, 0, 80, 100, -240, :now),
                (:account, 3, 'MIS', 'NSE', 'CLOSED', 0, 0, 101, NULL, NULL, :past);
            INSERT INTO public.strategy_reconciliation_state
                (account_id, instrument_token, exchange, tradingsymbol, product, divergence_class,
                 broker_quantity, attributed_quantity, manual_quantity, residual_quantity, last_checked_at)
            VALUES
                (:account, 1, 'NSE', 'INTRADAY', 'MIS', 'aligned', 13, 10, 3, 0, :now),
                (:account, 2, 'NSE', 'HOLDING', 'CNC', 'aligned', 12, 10, 2, 0, :now);
            INSERT INTO public.strategy_position_projection
                (account_id, strategy_id, execution_environment, identity_kind, identity_key, canonical_instrument_id,
                 product, instrument_token, exchange, tradingsymbol, net_quantity, projection_version)
            SELECT :account, :strategy, 'live', 'canonical', i.id::text, i.id,
                   a.product, a.instrument_token, a.exchange, a.tradingsymbol, 10, 1
            FROM public.account_positions a CROSS JOIN LATERAL (SELECT gen_random_uuid() AS id) i
            WHERE a.account_id = :account AND a.instrument_token IN (1, 2)
        """, moment)
        return sf

    def test_stop_keeps_only_original_mis_reductions_after_authority_changes(self):
        for replace in (True, False):
            with self.subTest(replace=replace):
                self._verify_stop(replace)

    def _verify_stop(self, replace):
        import asyncio
        from datetime import time
        from unittest.mock import AsyncMock, patch
        from backend.strategies.setup_loss import admission_check, observe
        from backend.strategies.setup_loss_monitor import _scopes, _targets, reconcile_stop

        sf = self._mixed_book()
        seed_job(sf, run_id="setup-run")
        _exec(sf, """
            INSERT INTO instrument_catalog_generations (id,status,published_at) VALUES (gen_random_uuid(),'published',now());
            INSERT INTO instrument_catalog_records (instrument_id,identity_key,public_key,exchange,tradingsymbol,instrument_type)
            SELECT canonical_instrument_id, identity_key, tradingsymbol, exchange, tradingsymbol, 'EQ'
            FROM strategy_position_projection;
            UPDATE strategy_admission_policies SET daily_loss_budget_inr=500;
            INSERT INTO account_ingest_state(account_id,last_complete_ingest_at) VALUES (:account,:at)
        """, {"account": ACCOUNT, "at": NOW})
        auth = ExecutionAuthorizationService(sf)
        auth.set_mode(OWNER, STRATEGY_ID, "autonomous", actor=OWNER)
        with patch.dict(os.environ, HOSTED_LIVE_ENABLED="true"), patch(
            "backend.strategies.market_session.verified_session_window", return_value=(time(9), time(17))
        ):
            grant = auth.issue_grant(
                OWNER, STRATEGY_ID, actor=OWNER, idempotency_key="original-loss-policy",
                version_id=f"ver-{STRATEGY_ID}", execution_environment="live", setup_loss_stop=True,
                now=NOW - timedelta(minutes=1), expires_at=NOW + timedelta(seconds=1),
            )["grant"]
            _, plan = seed_request(sf, grant=grant, run_id="setup-run", status="executed", environment="live")
            _exec(sf, """UPDATE live_order_intents SET attribution_json=jsonb_build_object('plan_id', CAST(:plan AS text))
                         WHERE broker_order_id='intraday-entry'""", {"plan": plan})
            expired = NOW + timedelta(seconds=2)
            self.assertIn((ACCOUNT, STRATEGY_ID), _scopes(sf))
            _exec(sf, "UPDATE strategy_admission_policies SET daily_loss_budget_inr=5000")
            if replace:
                auth.issue_grant(
                    OWNER, STRATEGY_ID, actor=OWNER, idempotency_key="replacement-loss-policy",
                    version_id=f"ver-{STRATEGY_ID}", execution_environment="live", now=expired,
                )
            self.assertIn((ACCOUNT, STRATEGY_ID), _scopes(sf))
            _exec(sf, "UPDATE account_positions SET last_price=90 WHERE instrument_token=1")
            self.assertEqual(admission_check(sf, ACCOUNT, STRATEGY_ID, expired).refusal,
                             "SETUP_DAILY_LOSS_UNAVAILABLE")
            _exec(sf, "UPDATE account_positions SET last_price=70 WHERE instrument_token=1")
            stop = observe(sf, ACCOUNT, STRATEGY_ID, expired)
            self.assertEqual(stop.grant_id, grant["grant_id"])
            self.assertEqual(_scalar(sf, "SELECT threshold_inr FROM setup_loss_breaches"), 500)
            auth.revoke_grant(OWNER, STRATEGY_ID, actor=OWNER, now=expired)
            executor = AsyncMock()
            self.assertFalse(asyncio.run(reconcile_stop(sf, executor, ACCOUNT, STRATEGY_ID, stop, lambda: expired)))
            executor.reduce.assert_not_awaited()
            _exec(sf, """
                INSERT INTO order_state_projection (account_id,order_id,latest_status,latest_event_timestamp,terminal)
                SELECT account_id, broker_order_id, 'COMPLETE', :at, true FROM worker_live_execution_links
            """, {"at": NOW})
            self.assertFalse(asyncio.run(reconcile_stop(sf, executor, ACCOUNT, STRATEGY_ID, stop, lambda: expired)))
            executor.reduce.assert_awaited_once()
            target, authority = executor.reduce.await_args.args
            self.assertEqual(authority.operation_id, stop.operation)
            self.assertEqual((target.run_id, target.close_side, target.product), ("setup-run", "SELL", "MIS"))
            _exec(sf, "UPDATE live_order_intents SET attribution_json='{}'::jsonb")
            with self.assertRaisesRegex(ValueError, "MIS grant ownership"):
                _targets(sf, ACCOUNT, STRATEGY_ID, stop, expired)

    def test_setup_stop_uses_attributed_mixed_book_and_one_order_cost(self):
        from backend.strategies.setup_loss import read_book

        sf = self._mixed_book()
        with sf() as db:
            self.assertEqual(read_book(db, sf, ACCOUNT, STRATEGY_ID, NOW), (-525, {(1, "MIS"): 10, (2, "CNC"): 10}))
            db.execute(text("UPDATE public.account_positions SET last_price=NULL WHERE instrument_token=1"))
            with self.assertRaisesRegex(ValueError, "Invalid loss evidence"):
                read_book(db, sf, ACCOUNT, STRATEGY_ID, NOW)
            db.execute(text("UPDATE public.account_positions SET last_price=70 WHERE instrument_token=1"))
            db.execute(text("UPDATE public.strategy_reconciliation_state SET residual_quantity=1 WHERE instrument_token=1"))
            with self.assertRaisesRegex(ValueError, "Unreconciled position"):
                read_book(db, sf, ACCOUNT, STRATEGY_ID, NOW)

    def test_concurrent_setup_stop_survives_policy_edit_and_restart(self):
        from concurrent.futures import ThreadPoolExecutor
        from datetime import time
        from unittest.mock import patch

        from backend.strategies.setup_loss import admission_check, observe

        sf = self.make_db()
        seed_strategy(sf)
        now = NOW - timedelta(hours=4)
        _exec(sf, "INSERT INTO account_ingest_state(account_id,last_complete_ingest_at) VALUES (:a,:t)",
              {"a": ACCOUNT, "t": now})
        auth = ExecutionAuthorizationService(sf)
        auth.set_mode(OWNER, STRATEGY_ID, "autonomous", actor=OWNER)
        _exec(sf, "UPDATE strategy_admission_policies SET daily_loss_budget_inr=0")
        with patch.dict(os.environ, HOSTED_LIVE_ENABLED="true"):
            auth.issue_grant(
                OWNER, STRATEGY_ID, actor=OWNER, idempotency_key="stop-test-key",
                version_id=f"ver-{STRATEGY_ID}", execution_environment="live", now=now, setup_loss_stop=True,
            )
        with patch("backend.strategies.market_session.verified_session_window", return_value=(time(9), time(16))):
            with ThreadPoolExecutor(max_workers=2) as pool:
                checks = list(pool.map(lambda _: observe(sf, ACCOUNT, STRATEGY_ID, now), range(2)))
            self.assertTrue(checks[0].operation)
            self.assertEqual(checks[0], checks[1])
            self.assertEqual(_scalar(sf, "SELECT count(*) FROM setup_loss_breaches"), 1)
            _exec(sf, "UPDATE strategy_admission_policies SET daily_loss_budget_inr=NULL")
            self.assertEqual(observe(sf, ACCOUNT, STRATEGY_ID, now), checks[0])
            _exec(sf, "UPDATE setup_loss_breaches SET resolved_at=:at", {"at": now})
            self.assertEqual(observe(sf, ACCOUNT, STRATEGY_ID, now).operation, checks[0].operation)
            tomorrow = now + timedelta(days=1)
            self.assertEqual(admission_check(sf, ACCOUNT, STRATEGY_ID, tomorrow).refusal,
                             "SETUP_DAILY_LOSS_UNAVAILABLE")
            _exec(sf, "UPDATE account_ingest_state SET last_complete_ingest_at=:at", {"at": tomorrow})
            auth.set_mode(OWNER, STRATEGY_ID, "approval_based", actor=OWNER)
            self.assertFalse(observe(sf, ACCOUNT, STRATEGY_ID, tomorrow).active)
