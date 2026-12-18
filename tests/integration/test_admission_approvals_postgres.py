"""Admission, reservations and approvals on PostgreSQL.

Why PostgreSQL: SQLite cannot prove the advisory lock that makes a capacity claim
atomic, the partial unique index that allows one active approval per plan, the
composite FKs, or the insert-only trigger on the reservation event log. Every
test runs against a DISPOSABLE, uniquely named database created on the test
server, upgraded with ``alembic upgrade head`` and dropped afterwards. No
existing database is ever touched.

    ADMISSION_PG_URL='postgresql://postgres:testonly@127.0.0.1:15433/kite_test' \
        .venv/bin/pytest tests/integration/test_admission_approvals_postgres.py -q

Run this file in its own pytest invocation (other suites stub ``psycopg2``).
Skipped (not failed) when no database URL is configured.
"""

from __future__ import annotations

import json
import os
import threading
import unittest
import uuid

import psycopg2  # real psycopg2 must be imported BEFORE the stubs
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from tests.support.approval_holder import seed_approval_holder, seed_hold_holder
from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from backend.strategies.approvals import (  # noqa: E402
    ApprovalConflict,
    ApprovalRequest,
    ApprovalService,
)
from backend.strategies.reservations import (  # noqa: E402
    CapacityExceeded,
    ClaimRequest,
    ReleaseForbidden,
    OptionDirectionConflict,
    ReservationLedger,
)

PG_URL = os.environ.get("ADMISSION_PG_URL") or os.environ.get("ALERTS_TEST_DATABASE_URL", "")

if not getattr(psycopg2, "__file__", None):
    pytest.skip(
        "psycopg2 is stubbed in this process; run this suite in its own invocation",
        allow_module_level=True,
    )
if not PG_URL:
    pytest.skip(
        "ADMISSION_PG_URL / ALERTS_TEST_DATABASE_URL not set; disposable PostgreSQL unavailable",
        allow_module_level=True,
    )

from datetime import datetime, timedelta, timezone  # noqa: E402

NOW = datetime(2026, 9, 17, 12, 0, tzinfo=timezone.utc)
G1 = "11111111-1111-1111-1111-111111111111"
#: plan_id is a native UUID column, so plans need real uuids.
PLAN_A = "d0000000-0000-0000-0000-00000000000a"
PLAN_B = "d0000000-0000-0000-0000-00000000000b"
#: Two option-structure plans that would each take ONE run from generation 2.
OPT_1 = "d0000000-0000-0000-0000-00000000000c"
OPT_2 = "d0000000-0000-0000-0000-00000000000d"
OPT_RUN = "option-run-c12-s3"
OPT_GEN = 2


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
    """alembic/env.py overrides sqlalchemy.url with get_database_url(), so the
    disposable DSN must be exported for the duration of the upgrade."""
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


class _PgTestCase(unittest.TestCase):
    def setUp(self):
        self._created: list = []

    def tearDown(self):
        for dbname in self._created:
            _drop_database(dbname)
        self._created = []

    def make_db(self, revision: str = "head"):
        dbname = f"kite_adm_{uuid.uuid4().hex[:12]}"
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


def _exec(sf, sql, params=None):
    with sf() as session:
        session.execute(text(sql), params or {})
        session.commit()


def _scalar(sf, sql, params=None):
    with sf() as session:
        return session.execute(text(sql), params or {}).scalar()


def seed_world(sf, *, allocation=10000.0):
    """One strategy on one account, one published catalog generation."""
    _exec(
        sf,
        "INSERT INTO public.instrument_catalog_generations (id, status, published_at) "
        "VALUES (:id, 'published', '2026-09-01T00:00:00+00:00')",
        {"id": G1},
    )
    _exec(
        sf,
        "INSERT INTO public.instrument_catalog_records "
        "(instrument_id, identity_key, public_key, exchange, tradingsymbol, lifecycle_status, "
        " current_generation_id) VALUES "
        "('a0000000-0000-0000-0000-000000000001', 'identity-rel', 'NSE:RELIANCE', 'NSE', "
        " 'RELIANCE', 'active', :gen)",
        {"gen": G1},
    )
    _exec(
        sf,
        "INSERT INTO public.instrument_broker_mappings "
        "(instrument_id, broker, broker_exchange, broker_symbol, broker_token, "
        " valid_from_generation, is_current) "
        "VALUES ('a0000000-0000-0000-0000-000000000001', 'kite', 'NSE', 'RELIANCE', 100, :gen, TRUE)",
        {"gen": G1},
    )
    _exec(
        sf,
        "INSERT INTO public.strategies (id, owner_id, name, account_scope, status) "
        "VALUES ('stg-A', 'app:owner', 'A', 'kite:A', 'active')",
    )


def seed_plan(sf, plan_id, *, plan_hash="h" * 64, strategy_id="stg-A", product="CNC"):
    _exec(
        sf,
        "INSERT INTO public.strategy_plans "
        "(plan_id, proposal_id, strategy_id, account_id, evaluation_id, evaluation_kind, "
        " strategy_run_id, target_kind, payload, payload_sha256, proposal_status, "
        " plan_kind, plan_hash, logical_plan, resolved_plan, pinned_catalog_generation) "
        "VALUES (:pid, gen_random_uuid(), :sid, 'kite:A', :eid, 'run_now', 'run-1', "
        " 'single_instrument', '{}'::jsonb, 'sha', 'validated', "
        " 'single_instrument', :hash, '{}'::jsonb, :resolved, :gen)",
        {
            "pid": plan_id,
            "eid": f"eval-{plan_id}",
            "sid": strategy_id,
            "hash": plan_hash,
            "resolved": '{"legs": [{"instrument_id": "a0000000-0000-0000-0000-000000000001", '
                        f'"product": "{product}", "tradingsymbol": "RELIANCE", "broker_exchange": "NSE", '
                        '"broker_symbol": "RELIANCE", "signed_quantity": 10, '
                        '"reference_price": 100.0}]}',
            "gen": G1,
        },
    )


def seed_plan_before_merge(sf, plan_id, *, strategy_id="stg-A"):
    """The plan in its pre-000068 shape: a proposal row and a separate plan row."""
    _exec(
        sf,
        "INSERT INTO public.strategy_proposals "
        "(proposal_id, strategy_id, account_id, evaluation_id, evaluation_kind, strategy_run_id, "
        " target_kind, payload, payload_sha256, status) "
        "VALUES (gen_random_uuid(), :sid, 'kite:A', :eid, 'run_now', 'run-1', 'single_instrument', "
        " '{}'::jsonb, 'sha', 'validated')",
        {"sid": strategy_id, "eid": f"eval-{plan_id}"},
    )
    _exec(
        sf,
        "INSERT INTO public.strategy_plans "
        "(plan_id, proposal_id, strategy_id, account_id, plan_kind, plan_hash, logical_plan, "
        " resolved_plan, pinned_catalog_generation) "
        "VALUES (:pid, (SELECT proposal_id FROM public.strategy_proposals WHERE evaluation_id=:eid), "
        " :sid, 'kite:A', 'single_instrument', :hash, '{}'::jsonb, '{\"legs\": []}'::jsonb, :gen)",
        {"pid": plan_id, "eid": f"eval-{plan_id}", "sid": strategy_id, "hash": "h" * 64, "gen": G1},
    )


def holder(sf, plan_id):
    """A fresh execution-request row that will hold the approval written for the plan."""
    return seed_approval_holder(
        sf, plan_id=plan_id, strategy_id="stg-A", account_id="kite:A"
    )


def plan_dict(plan_id, *, plan_hash="h" * 64):
    return {
        "plan_id": plan_id,
        "proposal_id": "prop",
        "strategy_id": "stg-A",
        "account_id": "kite:A",
        "plan_hash": plan_hash,
        "pinned_catalog_generation": G1,
        "resolved_plan": {
            "legs": [
                {
                    "instrument_id": "a0000000-0000-0000-0000-000000000001",
                    "product": "CNC",
                    "tradingsymbol": "RELIANCE",
                    "broker_exchange": "NSE",
                    "broker_symbol": "RELIANCE",
                    "signed_quantity": 10,
                    "reference_price": 100.0,
                }
            ]
        },
    }


def seed_option_plan(
    sf,
    plan_id,
    *,
    strategy_id="stg-A",
    entry_legs=None,
    job_id=None,
    option_run_id=OPT_RUN,
    generation=OPT_GEN,
    plan_hash="o" * 64,
):
    """One frozen option-structure ADJUST plan claiming a run generation.

    The generation reservation is read from the IMMUTABLE frozen block, so the
    constraint is proved at the approval boundary without needing the run row.
    """
    resolved = (
        '{"target_kind": "option_structure", "option_run": {"phase": "adjust", '
        f'"option_run_id": "{option_run_id}", "based_on_generation": {int(generation)}'
        '}, "legs": []}'
    )
    if entry_legs:
        resolved = json.dumps({"target_kind": "option_structure", "option_run": {"phase": "entry"},
                               "legs": entry_legs})
    _exec(
        sf,
        "INSERT INTO public.strategy_plans "
        "(plan_id, proposal_id, strategy_id, account_id, evaluation_id, evaluation_kind, "
        " job_id, strategy_run_id, target_kind, payload, payload_sha256, proposal_status, "
        " plan_kind, plan_hash, logical_plan, resolved_plan, pinned_catalog_generation) "
        "VALUES (:pid, gen_random_uuid(), :sid, 'kite:A', :eid, 'run_now', :job, :run, "
        " 'option_structure', '{}'::jsonb, 'sha', 'validated', "
        " 'option_structure', :hash, '{}'::jsonb, :resolved, :gen)",
        {
            "pid": plan_id,
            "sid": strategy_id,
            "job": job_id,
            "run": f"run-{strategy_id}" if job_id else "run-1",
            "eid": f"eval-{plan_id}",
            "hash": plan_hash,
            "resolved": resolved,
            "gen": G1,
        },
    )


def option_plan_dict(plan_id, *, option_run_id=OPT_RUN, generation=OPT_GEN, plan_hash="o" * 64):
    return {
        "plan_id": plan_id,
        "proposal_id": "prop",
        "strategy_id": "stg-A",
        "account_id": "kite:A",
        "plan_hash": plan_hash,
        "pinned_catalog_generation": G1,
        "resolved_plan": {
            "target_kind": "option_structure",
            "option_run": {
                "phase": "adjust",
                "option_run_id": option_run_id,
                "based_on_generation": generation,
            },
            "legs": [],
        },
    }


def claim(ledger, plan_id, *, requirement=1000.0, allocation=10000.0, actor="app:owner", strategy_id="stg-A"):
    # The plan's money is held by one of its execution requests.
    seed_hold_holder(
        ledger.session_factory, plan_id=plan_id, strategy_id=strategy_id, account_id="kite:A"
    )
    return ledger.claim(
        ClaimRequest(
            plan_id=plan_id, strategy_id=strategy_id, account_id="kite:A",
            evaluation_id=f"eval-{plan_id}", execution_environment="live",
            requirement_inr=requirement, valid_until=NOW + timedelta(hours=1),
            allocation_inr=allocation, actor_id=actor,
        ),
        now=NOW,
    )


# ---------------------------------------------------------------------------
# 1. migration
# ---------------------------------------------------------------------------


class TestMigration(_PgTestCase):
    def test_head_and_shape(self):
        sf = self.make_db()
        assert _scalar(sf, "SELECT version_num FROM alembic_version") >= "20261210_000067"
        tables = {
            row[0]
            for row in sf().execute(
                text(
                    "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename IN "
                    "('strategy_admission_policies','strategy_reservations',"
                    "'strategy_reservation_events','hosted_execution_request_hold_events',"
                    "'strategy_approvals',"
                    "'account_reconciliation_versions')"
                )
            ).fetchall()
        }
        assert tables == {
            "strategy_admission_policies",
            "hosted_execution_request_hold_events",
            "account_reconciliation_versions",
        }
        triggers = {
            row[0]
            for row in sf().execute(
                text("SELECT tgname FROM pg_trigger WHERE tgname='trg_hosted_hold_events_immutable'")
            ).fetchall()
        }
        assert triggers == {"trg_hosted_hold_events_immutable"}
        assert _scalar(
            sf,
            "SELECT COUNT(*) FROM pg_indexes WHERE indexname IN "
            "('uq_hosted_execution_request_approval_plan_active',"
            " 'uq_hosted_execution_request_approval_option_generation',"
            " 'idx_hosted_execution_request_approval_scope',"
            " 'idx_hosted_execution_request_approval_id')",
        ) == 4
        assert {
            "approval_pins",
            "approval_status",
            "approval_actor_kind",
            "approval_evidence",
            "approval_valid_from",
            "approval_valid_until",
            "hold_status",
            "hold_notional_inr",
            "hold_advanced_at",
            "hold_consumed_at",
            "hold_staged_increases",
        } <= _request_columns(sf)
        assert _scalar(
            sf,
            "SELECT COUNT(*) FROM pg_indexes WHERE indexname IN "
            "('uq_hosted_execution_request_hold_plan',"
            " 'idx_hosted_execution_request_hold_account',"
            " 'idx_hosted_execution_request_hold_strategy',"
            " 'idx_hosted_execution_request_hold_validity')",
        ) == 4

    def test_upgrade_from_prior_head_is_additive(self):
        sf = self.make_db("20260917_000027")
        db_url = _url_for(self._created[-1])
        _exec(
            sf,
            "INSERT INTO public.strategies (id, owner_id, name, account_scope) "
            "VALUES ('stg-prior', 'app:o', 'prior', 'kite:A')",
        )
        _upgrade(db_url, "head")
        assert _scalar(sf, "SELECT version_num FROM alembic_version") >= "20261210_000067"
        assert _scalar(sf, "SELECT name FROM public.strategies WHERE id='stg-prior'") == "prior"
        for table in (
            "strategy_admission_policies",
            "hosted_execution_request_hold_events",
            "account_reconciliation_versions",
        ):
            assert _scalar(sf, f"SELECT COUNT(*) FROM public.{table}") == 0

    def test_request_approvals_migration_round_trips_an_active_approval(self):
        """000067 moves an active approval onto its request and drops the table.

        The downgrade restores the 000051 shape (the table with its binding
        columns and indexes) and the active approval, and a re-upgrade carries it
        back onto the request with the same pins.
        """
        sf = self.make_db()
        seed_world(sf)
        seed_plan(sf, PLAN_A)
        reservation = claim(ReservationLedger(session_factory=sf), PLAN_A)
        request_id = holder(sf, PLAN_A)
        approval = ApprovalService(session_factory=sf).approve(
            ApprovalRequest(
                plan=plan_dict(PLAN_A),
                execution_request_id=request_id,
                actor_id="app:owner",
                reservation_id=reservation["reservation_id"],
                session_product_snapshot={"products": ["CNC"]},
            ),
            now=NOW,
            actor_kind="automatic",
            evidence={"grant_id": "g-1"},
        )
        pins_before = _scalar(
            sf, "SELECT approval_pins FROM public.hosted_execution_requests WHERE request_id=:r",
            {"r": request_id},
        )

        db_url = _url_for(self._created[-1])
        _downgrade(db_url, "20261209_000066")
        assert _scalar(
            sf,
            "SELECT COUNT(*) FROM pg_tables "
            "WHERE schemaname='public' AND tablename='strategy_approvals'",
        ) == 1
        assert not ({"approval_pins", "approval_status"} & _request_columns(sf))
        row = sf().execute(
            text(
                "SELECT approval_id::text, plan_id::text, status, actor_kind, plan_hash, "
                "strategy_version_id, reservation_id::text, authorization_evidence "
                "FROM public.strategy_approvals"
            )
        ).one()
        assert row[0] == approval["approval_id"]
        assert (row[1], row[2], row[3]) == (PLAN_A, "active", "automatic")
        assert row[6] == reservation["reservation_id"]
        assert row[7] == {"grant_id": "g-1"}
        assert _scalar(
            sf,
            "SELECT COUNT(*) FROM pg_indexes WHERE indexname IN "
            "('uq_approvals_plan_active','uq_approvals_option_generation_active',"
            " 'idx_approvals_option_run')",
        ) == 3

        _upgrade(db_url, "head")
        assert _scalar(
            sf,
            "SELECT COUNT(*) FROM pg_tables "
            "WHERE schemaname='public' AND tablename='strategy_approvals'",
        ) == 0
        assert _scalar(
            sf,
            "SELECT approval_pins FROM public.hosted_execution_requests WHERE request_id=:r",
            {"r": request_id},
        ) == pins_before
        assert ApprovalService(session_factory=sf).active_for_plan(PLAN_A) == approval

    def test_upgrade_from_000066_drops_non_active_history(self):
        sf = self.make_db("20261209_000066")
        db_url = _url_for(self._created[-1])
        seed_world(sf)
        seed_plan_before_merge(sf, PLAN_A)
        # The ledger reads the merged plan shape, so the pre-merge database gets
        # its reservation by direct insert. It is a released one: a hold that still
        # matters needs a request to hold it (see the 000069 abort test).
        reservation = {"reservation_id": "f0000000-0000-0000-0000-000000000001"}
        _exec(
            sf,
            "INSERT INTO public.strategy_reservations "
            "(reservation_id, plan_id, strategy_id, account_id, evaluation_id, "
            " execution_environment, status, reserved_notional_inr, valid_until) "
            "VALUES (:rid, :plan, 'stg-A', 'kite:A', :eid, 'live', 'released', 1000, "
            " NOW() + INTERVAL '1 hour')",
            {"rid": reservation["reservation_id"], "plan": PLAN_A, "eid": f"eval-{PLAN_A}"},
        )
        for approval_id, status in (
            ("e0000000-0000-0000-0000-000000000001", "superseded"),
            ("e0000000-0000-0000-0000-000000000002", "active"),
        ):
            _exec(
                sf,
                "INSERT INTO public.strategy_approvals "
                "(approval_id, plan_id, strategy_id, account_id, reservation_id, plan_hash, "
                " exposure_snapshot_version, reconciliation_version, catalog_generation, "
                " actor_id, status, valid_from, valid_until) "
                "VALUES (:aid, :plan, 'stg-A', 'kite:A', :rid, 'x', 0, 0, :gen, "
                " 'app:owner', :status, NOW(), NOW() + INTERVAL '1 hour')",
                {
                    "aid": approval_id, "plan": PLAN_A, "rid": reservation["reservation_id"],
                    "gen": G1, "status": status,
                },
            )
        _upgrade(db_url, "head")
        assert _scalar(sf, "SELECT COUNT(*) FROM public.hosted_execution_requests") == 0


def _raw_request(sf, plan_id, reservation_id):
    """A request row written in the pre-000069 shape (the ORM already has hold columns)."""
    request_id = str(uuid.uuid4())
    _exec(
        sf,
        "INSERT INTO public.hosted_strategies (id, owner_id, name, template_id, "
        " default_account_scope, max_duration_s, progress_deadline_s, stale_exit_policy) "
        "SELECT 'stg-A', 'app:owner', 'A', 'hosted:stg-A', 'kite:A', 3600, 600, 'none' "
        "WHERE NOT EXISTS (SELECT 1 FROM public.hosted_strategies WHERE id='stg-A')",
    )
    _exec(
        sf,
        "INSERT INTO public.hosted_execution_requests (request_id, owner_id, strategy_id, "
        " canonical_strategy_id, account_id, execution_environment, strategy_run_id, "
        " version_id, source_sha256, policy_hash, plan_id, plan_hash, authorization_mode, "
        " status, idempotency_key, request_hash, reservation_id) "
        "VALUES (:rid, 'app:owner', 'stg-A', 'stg-A', 'kite:A', 'live', 'run', 'v', 's', 'p', "
        " :plan, 'h', 'approval_based', 'executed', :key, 'r', :res)",
        {"rid": request_id, "plan": plan_id, "key": f"key-{request_id}", "res": reservation_id},
    )
    return request_id


class TestRequestHoldsMigration(_PgTestCase):
    """000069: the hold moves onto one holder request per plan, and back."""

    def _seed(self, sf):
        seed_world(sf)
        for plan_id in (PLAN_A, PLAN_B, OPT_1, OPT_2):
            seed_plan(sf, plan_id)
        ids = {}
        for plan_id, status in ((PLAN_A, "active"), (PLAN_B, "consumed"), (OPT_1, "released")):
            rid = str(uuid.uuid4())
            ids[plan_id] = rid
            _exec(
                sf,
                "INSERT INTO public.strategy_reservations "
                "(reservation_id, plan_id, strategy_id, account_id, evaluation_id, "
                " execution_environment, status, reserved_notional_inr, valid_until) "
                "VALUES (:rid, :plan, 'stg-A', 'kite:A', :eid, 'live', :status, 1000, "
                " NOW() + INTERVAL '1 hour')",
                {"rid": rid, "plan": plan_id, "eid": f"eval-{plan_id}", "status": status},
            )
            _exec(
                sf,
                "INSERT INTO public.strategy_reservation_events (reservation_id, event, actor_id) "
                "VALUES (:rid, 'created', 'app:owner')",
                {"rid": rid},
            )
        for event in ("advanced", "consumed"):
            _exec(
                sf,
                "INSERT INTO public.strategy_reservation_events (reservation_id, event, actor_id) "
                "VALUES (:rid, :event, 'app:owner')",
                {"rid": ids[PLAN_B], "event": event},
            )
        # the released hold of OPT_2 has no request at all and is dropped
        orphan = str(uuid.uuid4())
        _exec(
            sf,
            "INSERT INTO public.strategy_reservations "
            "(reservation_id, plan_id, strategy_id, account_id, evaluation_id, "
            " execution_environment, status, reserved_notional_inr, valid_until) "
            "VALUES (:rid, :plan, 'stg-A', 'kite:A', 'e', 'live', 'released', 5, NOW())",
            {"rid": orphan, "plan": OPT_2},
        )
        requests = {
            plan_id: _raw_request(sf, plan_id, ids[plan_id]) for plan_id in (PLAN_A, PLAN_B, OPT_1)
        }
        # A second request of PLAN_A that reused the hold.
        reuser = _raw_request(sf, PLAN_A, ids[PLAN_A])
        return ids, requests, reuser

    def test_upgrade_moves_holds_onto_one_holder_per_plan_and_round_trips(self):
        sf = self.make_db("20261210_000068")
        db_url = _url_for(self._created[-1])
        ids, requests, reuser = self._seed(sf)

        _upgrade(db_url, "head")
        rows = {
            row[0]: row[1:]
            for row in sf().execute(
                text(
                    "SELECT request_id, hold_status, hold_notional_inr, reservation_id, "
                    "hold_advanced_at IS NOT NULL, hold_consumed_at IS NOT NULL "
                    "FROM public.hosted_execution_requests WHERE hold_status <> 'none'"
                )
            )
        }
        assert set(rows) == set(requests.values())
        assert rows[requests[PLAN_A]][:3] == ("active", 1000.0, requests[PLAN_A])
        assert rows[requests[PLAN_B]] == ("consumed", 1000.0, requests[PLAN_B], True, True)
        assert rows[requests[OPT_1]][0] == "released"
        # The reusing request points at the holder and holds nothing itself.
        assert _scalar(
            sf,
            "SELECT reservation_id || ':' || hold_status FROM public.hosted_execution_requests "
            "WHERE request_id=:r",
            {"r": reuser},
        ) == f"{requests[PLAN_A]}:none"
        assert _scalar(
            sf, "SELECT COUNT(*) FROM public.hosted_execution_request_hold_events"
        ) == 5  # the orphan's event went with its dropped hold
        assert _scalar(sf, "SELECT to_regclass('public.strategy_reservations')") is None

        _downgrade(db_url, "20261210_000068")
        restored = {
            row[0]: row[1]
            for row in sf().execute(
                text("SELECT reservation_id::text, status FROM public.strategy_reservations")
            )
        }
        assert restored == {
            requests[PLAN_A]: "active",
            requests[PLAN_B]: "consumed",
            requests[OPT_1]: "released",
        }
        _upgrade(db_url, "head")
        assert _scalar(
            sf, "SELECT COUNT(*) FROM public.hosted_execution_requests WHERE hold_status <> 'none'"
        ) == 3

    def test_upgrade_aborts_when_a_live_hold_has_no_request(self):
        sf = self.make_db("20261210_000068")
        db_url = _url_for(self._created[-1])
        seed_world(sf)
        seed_plan(sf, PLAN_A)
        _exec(
            sf,
            "INSERT INTO public.strategy_reservations "
            "(reservation_id, plan_id, strategy_id, account_id, evaluation_id, "
            " execution_environment, status, reserved_notional_inr, valid_until) "
            "VALUES (gen_random_uuid(), :plan, 'stg-A', 'kite:A', 'e', 'live', 'active', 5, "
            " NOW() + INTERVAL '1 hour')",
            {"plan": PLAN_A},
        )
        with pytest.raises(Exception) as exc:
            _upgrade(db_url, "head")
        assert "no execution request exists to hold them" in str(exc.value)


def _request_columns(sf) -> set:
    with sf() as session:
        rows = session.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name='hosted_execution_requests'"
            )
        ).fetchall()
    return {row[0] for row in rows}


# ---------------------------------------------------------------------------
# 2. the capacity race
# ---------------------------------------------------------------------------


class TestCapacityRace(_PgTestCase):
    def _race(self, ledger, plan_ids, *, strategies=None):
        outcomes: list = []
        barrier = threading.Barrier(len(plan_ids))

        def attempt(plan_id):
            try:
                barrier.wait(timeout=30)
                outcomes.append(("ok", claim(ledger, plan_id, requirement=6000.0, allocation=10000.0,
                                             strategy_id=(strategies or {}).get(plan_id, "stg-A"))))
            except OptionDirectionConflict as exc:
                outcomes.append(("conflict", exc.detail))
            except CapacityExceeded as exc:
                outcomes.append(("refused", exc.reason_code))
            except Exception as exc:  # noqa: BLE001
                outcomes.append(("error", repr(exc)))

        threads = [threading.Thread(target=attempt, args=(pid,)) for pid in plan_ids]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        return outcomes

    def test_opposing_last_leg_reserves_one_whole_option_structure(self):
        self._assert_last_leg_conflict(-75)

    def test_same_direction_last_leg_reserves_one_whole_live_option_structure(self):
        self._assert_last_leg_conflict(75)

    def _assert_last_leg_conflict(self, peer_quantity):
        sf = self.make_db()
        seed_world(sf)
        _exec(sf, "INSERT INTO public.strategies (id, owner_id, name, account_scope, status) "
                  "VALUES ('stg-B', 'app:owner', 'B', 'kite:A', 'active')")
        strategies = {OPT_1: "stg-A", OPT_2: "stg-B"}
        for pid, owner in strategies.items():
            legs = [{"instrument_id": symbol, "tradingsymbol": symbol, "broker_exchange": "NFO",
                     "product": "NRML", "signed_quantity": qty, "reference_price": 40}
                    for symbol, qty in [(f"hedge-{owner}", 75), ("COMMON", 75 if pid == OPT_1 else peer_quantity)]]
            seed_option_plan(sf, pid, strategy_id=owner, entry_legs=legs)
        outcomes = dict(self._race(ReservationLedger(session_factory=sf), list(strategies), strategies=strategies))
        assert set(outcomes) == {"ok", "conflict"}, outcomes
        assert outcomes["conflict"]["conflicting_plan_id"] == outcomes["ok"]["plan_id"]
        assert outcomes["conflict"]["conflicting_strategy_id"] == outcomes["ok"]["strategy_id"]
        assert outcomes["conflict"]["tradingsymbol"] == "COMMON"
        assert _scalar(sf, "SELECT COUNT(*) FROM public.hosted_execution_requests WHERE hold_status='active'") == 1
        assert _scalar(sf, "SELECT COUNT(*) FROM public.order_request_steps") == 0

    def test_two_code_grants_compete_for_one_trading_budget(self):
        self._assert_trading_budget_race(allocated=False)

    def test_individual_grants_opt_into_one_trading_budget_without_losing_allocations(self):
        self._assert_trading_budget_race(allocated=True)

    def _assert_trading_budget_race(self, *, allocated):
        from concurrent.futures import ThreadPoolExecutor
        from dataclasses import replace
        from backend.strategies.execution_authorization import ExecutionAuthorizationService
        from backend.strategies.models import HostedExecutionRequest, StrategyJob
        from backend.strategies.repository import SqlAlchemyStrategyRepository

        sf = self.make_db()
        seed_world(sf)
        _exec(sf, "INSERT INTO public.paper_accounts (account_scope, available_funds) VALUES ('kite:A', 50000)")
        repo = SqlAlchemyStrategyRepository(sf)
        auth = ExecutionAuthorizationService(sf)
        pool = {"policy_version": 1, "trading_budget_inr": 10000,
                "investing_reserve_inr": 2000, "cash_buffer_inr": 500}
        claims = []
        for pid in [OPT_1, OPT_2]:
            setup = repo.create_strategy(
                owner_id="app:owner", name=pid, description=None, execution_mode="paper", job_kind="finite",
                account_scope="kite:A", max_duration_s=3600, progress_deadline_s=600, stale_exit_policy="none",
            )
            sid = setup.id
            version = repo.create_version(
                strategy_id=sid, source="print(1)", source_sha256="b" * 64,
                parameters_schema={"type": "object"}, capabilities_snapshot={"schema_version": 1},
                created_by="app:owner", risk_policy={"allowed_structure_families": ["vertical_spread"]},
            )
            if allocated:
                _exec(sf, "INSERT INTO public.strategy_admission_policies "
                      "(strategy_id, account_id, allocation_inr, updated_by) "
                      "VALUES (:sid, 'kite:A', 7000, 'app:owner')", {"sid": sid})
            auth.set_mode("app:owner", sid, "autonomous", actor="app:owner")
            grant = auth.issue_grant(
                "app:owner", sid, actor="app:owner", idempotency_key=f"key-{pid}", version_id=version.id,
                execution_environment="paper", shared_options_funding=None if allocated else pool,
                account_funding=pool if allocated else None, now=NOW,
            )["grant"]
            with sf.begin() as session:
                session.add(StrategyJob(
                    id=f"job-{sid}", strategy_id=sid, version_id=version.id, owner_id="app:owner",
                    account_scope="kite:A", job_kind="finite", execution_mode="paper", desired_state="started",
                    run_id=f"run-{sid}", attempt=1, status="running", max_duration_s=3600, progress_deadline_s=600,
                ))
            legs = [{"instrument_id": sym, "tradingsymbol": sym, "broker_exchange": "NFO",
                     "product": "NRML", "signed_quantity": qty, "reference_price": 40}
                    for sym, qty in [("LONG", 75), ("SHORT", -75)]]
            seed_option_plan(sf, pid, strategy_id=sid, job_id=f"job-{sid}", entry_legs=legs)
            with sf.begin() as session:
                session.add(HostedExecutionRequest(
                    request_id=str(uuid.uuid4()), owner_id="app:owner", strategy_id=sid, canonical_strategy_id=sid,
                    account_id="kite:A", execution_environment="paper", strategy_run_id=f"run-{sid}",
                    job_id=f"job-{sid}", version_id=version.id, source_sha256=version.source_sha256,
                    policy_hash=grant["policy_hash"], plan_id=pid, plan_hash="o" * 64, authorization_mode="autonomous",
                    grant_id=grant["grant_id"], status="queued", idempotency_key=pid, request_hash="r" * 64,
                ))
            claims.append(ClaimRequest(
                plan_id=pid, strategy_id=sid, account_id="kite:A", evaluation_id=f"eval-{pid}",
                execution_environment="paper", requirement_inr=6000, valid_until=NOW + timedelta(hours=1),
                account_capacity_inr=50000, margin_evidence=None if allocated else grant["policy_snapshot"],
                allocation_inr=7000 if allocated else None,
            ))

        barrier = threading.Barrier(2)
        ledger = ReservationLedger(session_factory=sf)

        if allocated:
            with pytest.raises(CapacityExceeded) as refused:
                ledger.claim(replace(claims[0], allocation_inr=None), now=NOW)
            assert refused.value.detail["reason"] == "allocation_changed"

        def race(request):
            barrier.wait(timeout=30)
            try:
                return "ok", ledger.claim(request, now=NOW)
            except CapacityExceeded as exc:
                return "refused", exc.detail

        with ThreadPoolExecutor(max_workers=2) as workers:
            result = dict(workers.map(race, claims))
        assert set(result) == {"ok", "refused"}, result
        assert result["refused"]["scope"] == ("account_funds" if allocated else "shared_trading_budget")
        key = "account_funding" if allocated else "shared_options_funding"
        assert result["refused"][key]["available_inr"] == 4000
        winner = next(c for c in claims if c.plan_id == result["ok"]["plan_id"])
        assert ledger.claim(winner, now=NOW)["reservation_id"] == result["ok"]["reservation_id"]
        assert _scalar(sf, "SELECT COUNT(*) FROM public.hosted_execution_requests WHERE hold_status='active'") == 1

        return sf, ledger

    def test_legacy_allocations_keep_cash_buffer_and_investing_reserve_outside_shared_cap(self):
        sf, ledger = self._assert_trading_budget_race(allocated=False)
        for pid, product in [(PLAN_A, "MIS"), (PLAN_B, "CNC")]:
            seed_plan(sf, pid, product=product)
            seed_hold_holder(sf, plan_id=pid, strategy_id="stg-A", account_id="kite:A", execution_environment="paper")

        def reserve(pid, amount, usable):
            return ledger.claim(ClaimRequest(
                plan_id=pid, strategy_id="stg-A", account_id="kite:A", evaluation_id=f"eval-{pid}",
                execution_environment="paper", requirement_inr=amount, valid_until=NOW + timedelta(hours=1),
                account_capacity_inr=usable, allocation_inr=10000,
            ), now=NOW)

        # 6000 already pending, 500 buffered, 2000 reserved for delivery.
        with pytest.raises(CapacityExceeded) as refused:
            reserve(PLAN_A, 6000, 14499)
        assert refused.value.detail["account_funding"]["available_inr"] == 5999
        assert reserve(PLAN_A, 6000, 14500)["reserved_notional_inr"] == 6000
        assert reserve(PLAN_B, 1000, 14500)["reserved_notional_inr"] == 1000

    def test_two_plans_one_capacity_yields_exactly_one_reservation(self):
        sf = self.make_db()
        seed_world(sf)
        seed_plan(sf, PLAN_A)
        seed_plan(sf, PLAN_B)
        ledger = ReservationLedger(session_factory=sf)

        outcomes = self._race(ledger, [PLAN_A, PLAN_B])

        errors = [item for item in outcomes if item[0] == "error"]
        assert not errors, errors
        assert sorted(item[0] for item in outcomes) == ["ok", "refused"], outcomes
        assert _scalar(
            sf, "SELECT COUNT(*) FROM public.hosted_execution_requests WHERE hold_status <> 'none'"
        ) == 1
        assert _scalar(sf, "SELECT COUNT(*) FROM public.hosted_execution_request_hold_events") == 1

    def test_the_race_is_only_safe_because_of_the_lock(self):
        """Remove the lock and the same race produces TWO reservations.

        This is the proof that the advisory lock is load-bearing rather than
        decorative: without it the check-then-insert is a read-modify-write that
        two transactions interleave.
        """
        sf = self.make_db()
        seed_world(sf)
        seed_plan(sf, PLAN_A)
        seed_plan(sf, PLAN_B)
        ledger = ReservationLedger(session_factory=sf)
        # ``_lock_account`` is a staticmethod, so both the patch and the restore
        # must go through the descriptor or it silently becomes an instance method.
        original = ReservationLedger.__dict__["_lock_account"]
        ReservationLedger._lock_account = staticmethod(lambda session, account_id: None)
        # Make the interleaving DETERMINISTIC rather than timing-dependent: both
        # workers must finish reading capacity before either inserts. Without the
        # lock that is the shape the race actually has; with the lock this barrier
        # would deadlock, which is why it is only installed in this variant.
        from backend.strategies import financing as financing_module

        real_capacity_held = financing_module.capacity_held
        both_read = threading.Barrier(2)

        def _synchronized_capacity_held(db, **kwargs):
            snapshot = real_capacity_held(db, **kwargs)
            both_read.wait(timeout=30)
            return snapshot

        financing_module.capacity_held = _synchronized_capacity_held
        try:
            outcomes = self._race(ledger, [PLAN_A, PLAN_B])
        finally:
            financing_module.capacity_held = real_capacity_held
            ReservationLedger._lock_account = original

        assert not [item for item in outcomes if item[0] == "error"], outcomes
        # Both claimed: the capacity was oversubscribed, which is exactly what the
        # lock exists to prevent.
        assert _scalar(
            sf, "SELECT COUNT(*) FROM public.hosted_execution_requests WHERE hold_status <> 'none'"
        ) == 2, outcomes


# ---------------------------------------------------------------------------
# 3. schema enforcement
# ---------------------------------------------------------------------------


class TestSchemaEnforcement(_PgTestCase):
    def test_reservation_event_log_is_append_only(self):
        sf = self.make_db()
        seed_world(sf)
        seed_plan(sf, PLAN_A)
        claim(ReservationLedger(session_factory=sf), PLAN_A)
        for statement in (
            "UPDATE public.hosted_execution_request_hold_events SET event='released'",
            "DELETE FROM public.hosted_execution_request_hold_events",
        ):
            with pytest.raises(Exception) as exc:
                _exec(sf, statement)
            assert "append-only" in str(exc.value).lower()

    def test_composite_fk_refuses_account_disagreement(self):
        sf = self.make_db()
        seed_world(sf)
        seed_plan(sf, PLAN_A)
        with pytest.raises(Exception) as exc:
            seed_approval_holder(
                sf, plan_id=PLAN_A, strategy_id="stg-A", account_id="kite:OTHER"
            )
        assert "ForeignKeyViolation" in str(exc.value)

    def test_one_reservation_per_plan(self):
        sf = self.make_db()
        seed_world(sf)
        seed_plan(sf, PLAN_A)
        claim(ReservationLedger(session_factory=sf), PLAN_A)
        # A second request of the same plan can never also carry a hold.
        second = holder(sf, PLAN_A)
        with pytest.raises(Exception):
            _exec(
                sf,
                "UPDATE public.hosted_execution_requests SET hold_status='active', "
                "hold_valid_until=NOW() + INTERVAL '1 hour', hold_created_at=NOW() "
                "WHERE request_id=:rid",
                {"rid": second},
            )

    def test_unknown_reservation_status_is_refused(self):
        sf = self.make_db()
        seed_world(sf)
        seed_plan(sf, PLAN_A)
        request_id = holder(sf, PLAN_A)
        with pytest.raises(Exception):
            _exec(
                sf,
                "UPDATE public.hosted_execution_requests SET hold_status='invented', "
                "hold_valid_until=NOW() + INTERVAL '1 hour', hold_created_at=NOW() "
                "WHERE request_id=:rid",
                {"rid": request_id},
            )


# ---------------------------------------------------------------------------
# 4. lifecycle under real PostgreSQL
# ---------------------------------------------------------------------------


class TestLifecycle(_PgTestCase):
    def _ledger(self):
        sf = self.make_db()
        seed_world(sf)
        for plan_id in (PLAN_A, PLAN_B):
            seed_plan(sf, plan_id)
        return sf, ReservationLedger(session_factory=sf)

    def test_transitions_round_trip(self):
        sf, ledger = self._ledger()
        reservation = claim(ledger, PLAN_A)
        rid = reservation["reservation_id"]

        renewed = ledger.renew(rid, actor_id="worker:1", extend_seconds=900, now=NOW)
        assert renewed["status"] == "renewed"
        advanced = ledger.advance(rid, actor_id="worker:1", now=NOW)
        assert advanced["status"] == "renewed"

        # Capacity backing active execution is unreleasable, under real PG too.
        with pytest.raises(ReleaseForbidden):
            ledger.release(rid, actor_id="app:owner")

        consumed = ledger.consume(rid, actor_id="worker:1", now=NOW)
        assert consumed["status"] == "consumed"
        assert [
            row["event"] for row in ledger.events(rid)
        ] == ["created", "renewed", "advanced", "consumed"]
        # Consumed capacity survives its evaluation's expiry.
        assert ledger.held_notional(account_id="kite:A") == 1000.0

    def test_expiry_and_release_free_capacity(self):
        sf, ledger = self._ledger()
        first = claim(ledger, PLAN_A)
        ledger.expire(first["reservation_id"], now=NOW + timedelta(hours=2))
        assert ledger.held_notional(account_id="kite:A") == 0.0
        second = claim(ledger, PLAN_B)
        ledger.release(second["reservation_id"], reason="terminal_unfilled", actor_id="app:owner")
        assert ledger.held_notional(account_id="kite:A") == 0.0

    def test_lapsed_never_started_reservation_expires_under_postgres(self):
        sf, ledger = self._ledger()
        reservation = claim(ledger, PLAN_A)
        _exec(
            sf,
            "UPDATE public.hosted_execution_requests SET hold_valid_until=:valid "
            "WHERE request_id=:rid",
            {
                "valid": NOW - timedelta(seconds=1),
                "rid": reservation["reservation_id"],
            },
        )

        expired = ledger.expire_lapsed(
            account_id="kite:A",
            strategy_id="stg-A",
            execution_environment="live",
            now=NOW,
        )

        assert expired == [reservation["reservation_id"]]
        assert _scalar(
            sf,
            "SELECT hold_status FROM public.hosted_execution_requests "
            "WHERE request_id=:rid",
            {"rid": reservation["reservation_id"]},
        ) == "expired"
        assert [
            row["event"] for row in ledger.events(reservation["reservation_id"])
        ] == ["created", "expired"]
        assert ledger.held_notional(account_id="kite:A") == 0.0


# ---------------------------------------------------------------------------
# 5/6. approvals: the partial index and the pin matrix
# ---------------------------------------------------------------------------


class TestApprovals(_PgTestCase):
    def _world(self):
        sf = self.make_db()
        seed_world(sf)
        seed_plan(sf, PLAN_A)
        ledger = ReservationLedger(session_factory=sf)
        reservation = claim(ledger, PLAN_A)
        return sf, ledger, reservation

    def test_one_active_approval_wins_a_concurrent_double_approval(self):
        sf, ledger, reservation = self._world()
        service = ApprovalService(session_factory=sf)
        outcomes: list = []
        barrier = threading.Barrier(2)

        def attempt():
            try:
                barrier.wait(timeout=30)
                outcomes.append(
                    (
                        "ok",
                        service.approve(
                            ApprovalRequest(
                                execution_request_id=holder(sf, PLAN_A),
                                plan=plan_dict(PLAN_A),
                                actor_id="app:owner",
                                reservation_id=reservation["reservation_id"],
                                session_product_snapshot={"products": ["CNC"]},
                            ),
                            now=NOW,
                        ),
                    )
                )
            except ApprovalConflict as exc:
                outcomes.append(("conflict", exc.reason_code))
            except Exception as exc:  # noqa: BLE001
                outcomes.append(("error", repr(exc)))

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

        errors = [item for item in outcomes if item[0] == "error"]
        assert not errors, errors
        assert _scalar(
            sf, "SELECT COUNT(*) FROM public.hosted_execution_requests WHERE approval_status='active'"
        ) == 1, outcomes
        assert len([item for item in outcomes if item[0] == "ok"]) >= 1

    def test_partial_unique_index_refuses_a_second_active_row(self):
        sf, ledger, reservation = self._world()
        service = ApprovalService(session_factory=sf)
        service.approve(
            ApprovalRequest(
                execution_request_id=holder(sf, PLAN_A),
                plan=plan_dict(PLAN_A), actor_id="app:owner",
                reservation_id=reservation["reservation_id"],
                session_product_snapshot={"products": ["CNC"]},
            ),
            now=NOW,
        )
        with pytest.raises(Exception):
            seed_approval_holder(
                sf,
                plan_id=PLAN_A,
                strategy_id="stg-A",
                account_id="kite:A",
                approval={"reservation_id": reservation["reservation_id"]},
            )

    def test_pin_mismatch_matrix_and_unrelated_catalog_change(self):
        sf, ledger, reservation = self._world()
        service = ApprovalService(session_factory=sf)
        approval = service.approve(
            ApprovalRequest(
                execution_request_id=holder(sf, PLAN_A),
                plan=plan_dict(PLAN_A), actor_id="app:owner",
                reservation_id=reservation["reservation_id"],
                session_product_snapshot={"products": ["CNC"]},
            ),
            now=NOW,
        )
        assert service.structural_validity(plan_dict(PLAN_A), approval, now=NOW)["valid"]

        # An unrelated newer generation must NOT invalidate the approval.
        _exec(
            sf,
            "INSERT INTO public.instrument_catalog_generations (id, status, published_at) "
            "VALUES ('22222222-2222-2222-2222-222222222222', 'published', '2026-09-10T00:00:00+00:00')",
        )
        _exec(
            sf,
            "INSERT INTO public.instrument_catalog_records "
            "(instrument_id, identity_key, public_key, exchange, tradingsymbol, lifecycle_status, "
            " current_generation_id) VALUES "
            "('b0000000-0000-0000-0000-000000000002', 'identity-infy', 'NSE:INFY', 'NSE', 'INFY', "
            " 'active', '22222222-2222-2222-2222-222222222222')",
        )
        _exec(
            sf,
            "INSERT INTO public.instrument_broker_mappings "
            "(instrument_id, broker, broker_exchange, broker_symbol, broker_token, "
            " valid_from_generation, is_current) VALUES "
            "('b0000000-0000-0000-0000-000000000002', 'kite', 'NSE', 'INFY', 200, "
            " '22222222-2222-2222-2222-222222222222', TRUE)",
        )
        state = service.structural_validity(plan_dict(PLAN_A), approval, now=NOW)
        assert state["valid"], state

        # Re-mapping the PINNED instrument does invalidate it.
        _exec(
            sf,
            "UPDATE public.instrument_broker_mappings SET is_current = FALSE, "
            "valid_to_generation = '22222222-2222-2222-2222-222222222222' "
            "WHERE instrument_id = 'a0000000-0000-0000-0000-000000000001'",
        )
        _exec(
            sf,
            "INSERT INTO public.instrument_catalog_records "
            "(instrument_id, identity_key, public_key, exchange, tradingsymbol, lifecycle_status, "
            " current_generation_id) VALUES "
            "('c0000000-0000-0000-0000-000000000003', 'identity-rel2', 'NSE:RELIANCE', 'NSE', "
            " 'RELIANCE', 'active', '22222222-2222-2222-2222-222222222222')",
        )
        _exec(
            sf,
            "INSERT INTO public.instrument_broker_mappings "
            "(instrument_id, broker, broker_exchange, broker_symbol, broker_token, "
            " valid_from_generation, is_current) VALUES "
            "('c0000000-0000-0000-0000-000000000003', 'kite', 'NSE', 'RELIANCE', 100, "
            " '22222222-2222-2222-2222-222222222222', TRUE)",
        )
        invalidated = service.structural_validity(plan_dict(PLAN_A), approval, now=NOW)
        assert "CATALOG_RELEVANT_CHANGE" in invalidated["mismatched_pins"], invalidated

        # The other pins report together, never one at a time.
        everything = service.structural_validity(
            plan_dict(PLAN_A, plan_hash="x" * 64),
            approval,
            current={
                "plan_hash": "x" * 64,
                "exposure_snapshot_version": 5,
                "exposure_snapshot_hash": "changed",
                "reconciliation_version": 3,
                "catalog_state": {"state": "invalidated"},
                "reservation_status": "released",
                "products": ["MIS"],
            },
            now=NOW + timedelta(hours=1),
        )
        assert everything["mismatched_pins"] == [
            "PLAN_HASH_MISMATCH",
            "EXPOSURE_SNAPSHOT_CHANGED",
            "RECONCILIATION_VERSION_CHANGED",
            "CATALOG_RELEVANT_CHANGE",
            "RESERVATION_NOT_ACTIVE",
            "SESSION_PRODUCT_INVALID",
            "APPROVAL_EXPIRED",
        ], everything


# ---------------------------------------------------------------------------
# 7. one option run generation, one owning approval
# ---------------------------------------------------------------------------


class TestOptionGenerationOwnership(_PgTestCase):
    """C1.2 S3: a run is moved from one generation by exactly ONE approval.

    Two plans can each want to take the same run from generation N; the partial
    unique index over ``(option_run_id, reserved_option_generation)`` is what
    makes that a database fact rather than a read-then-write race.
    """

    def _world(self):
        sf = self.make_db()
        seed_world(sf)
        seed_option_plan(sf, OPT_1)
        seed_option_plan(sf, OPT_2)
        ledger = ReservationLedger(session_factory=sf)
        return sf, ledger, claim(ledger, OPT_1), claim(ledger, OPT_2)

    def test_concurrent_adjust_approvals_cannot_own_one_generation(self):
        from backend.strategies.approvals import OptionGenerationOwned

        sf, _ledger, res_1, res_2 = self._world()
        service = ApprovalService(session_factory=sf)
        outcomes: list = []
        barrier = threading.Barrier(2)

        def attempt(plan_id, reservation_id):
            try:
                barrier.wait(timeout=30)
                service.approve(
                    ApprovalRequest(
                        execution_request_id=holder(sf, plan_id),
                        plan=option_plan_dict(plan_id),
                        actor_id="app:owner",
                        reservation_id=reservation_id,
                        session_product_snapshot={"products": ["NRML"]},
                    ),
                    now=NOW,
                )
                outcomes.append(("ok", plan_id))
            except OptionGenerationOwned as exc:
                outcomes.append(("owned", exc.reason_code))
            except Exception as exc:  # noqa: BLE001
                outcomes.append(("error", repr(exc)))

        threads = [
            threading.Thread(target=attempt, args=(OPT_1, res_1["reservation_id"])),
            threading.Thread(target=attempt, args=(OPT_2, res_2["reservation_id"])),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

        errors = [item for item in outcomes if item[0] == "error"]
        assert not errors, errors
        assert len([item for item in outcomes if item[0] == "ok"]) == 1, outcomes
        assert _scalar(
            sf,
            "SELECT COUNT(*) FROM public.hosted_execution_requests "
            "WHERE approval_status='active' AND approval_pins->>'option_run_id'=:run "
            "AND (approval_pins->>'reserved_option_generation')::int=:gen",
            {"run": OPT_RUN, "gen": OPT_GEN},
        ) == 1

    def test_a_second_generation_row_is_refused_by_the_index(self):
        sf, _ledger, res_1, res_2 = self._world()
        service = ApprovalService(session_factory=sf)
        service.approve(
            ApprovalRequest(
                execution_request_id=holder(sf, OPT_1),
                plan=option_plan_dict(OPT_1), actor_id="app:owner",
                reservation_id=res_1["reservation_id"],
                session_product_snapshot={"products": ["NRML"]},
            ),
            now=NOW,
        )
        # A second plan of the SAME run and generation is refused, and the row
        # that owns the generation is untouched.
        with pytest.raises(Exception) as ctx:
            service.approve(
                ApprovalRequest(
                    execution_request_id=holder(sf, OPT_2),
                    plan=option_plan_dict(OPT_2), actor_id="app:owner",
                    reservation_id=res_2["reservation_id"],
                    session_product_snapshot={"products": ["NRML"]},
                ),
                now=NOW,
            )
        assert getattr(ctx.value, "reason_code", "") == "APPROVAL_OPTION_GENERATION_OWNED"
        assert _scalar(
            sf,
            "SELECT plan_id::text FROM public.hosted_execution_requests "
            "WHERE approval_status='active'",
        ) == OPT_1
        # A LATER generation is a different artifact and stays admissible.
        seed_option_plan(sf, PLAN_B, generation=OPT_GEN + 1)
        res_later = claim(ReservationLedger(session_factory=sf), PLAN_B)
        later = service.approve(
            ApprovalRequest(
                execution_request_id=holder(sf, PLAN_B),
                plan=option_plan_dict(PLAN_B, generation=OPT_GEN + 1),
                actor_id="app:owner",
                reservation_id=res_later["reservation_id"],
                session_product_snapshot={"products": ["NRML"]},
            ),
            now=NOW,
        )
        assert later["reserved_option_generation"] == OPT_GEN + 1


# ---------------------------------------------------------------------------
# 8. reconciliation version under concurrency
# ---------------------------------------------------------------------------


if __name__ == "__main__":
    unittest.main()
