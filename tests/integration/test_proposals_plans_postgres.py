"""Proposals and frozen plans on PostgreSQL: immutability, races, pinning.

Why PostgreSQL: SQLite cannot prove the insert-only triggers, the composite
account FK, the UNIQUE (strategy_id, evaluation_id) race, or the fact that a
pinned read genuinely diverges from the current-only view. Every test runs
against a DISPOSABLE, uniquely named database created on the test server,
upgraded with ``alembic upgrade head`` and dropped afterwards. No existing
database is ever touched.

    PROPOSALS_PG_URL='postgresql://postgres:testonly@127.0.0.1:15433/kite_test' \
        .venv/bin/pytest tests/integration/test_proposals_plans_postgres.py -q

Run this file in its own pytest invocation (other suites stub ``psycopg2``).
Skipped (not failed) when no database URL is configured.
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
from sqlalchemy import create_engine, event, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from backend.strategies.proposals import (  # noqa: E402
    ProposalConflict,
    ProposalStore,
    ProposalSubmission,
    plan_invalidation_state,
)

PG_URL = os.environ.get("PROPOSALS_PG_URL") or os.environ.get("ALERTS_TEST_DATABASE_URL", "")

if not getattr(psycopg2, "__file__", None):
    pytest.skip(
        "psycopg2 is stubbed in this process; run this suite in its own invocation",
        allow_module_level=True,
    )
if not PG_URL:
    pytest.skip(
        "PROPOSALS_PG_URL / ALERTS_TEST_DATABASE_URL not set; disposable PostgreSQL unavailable",
        allow_module_level=True,
    )


# ---------------------------------------------------------------------------
# disposable database
# ---------------------------------------------------------------------------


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
    """Per-test disposable database, dropped on the way out."""

    def setUp(self):
        self._created: list = []

    def tearDown(self):
        for dbname in self._created:
            _drop_database(dbname)
        self._created = []

    def make_db(self, revision: str = "head"):
        dbname = f"kite_prop_{uuid.uuid4().hex[:12]}"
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


def _rows(sf, sql, params=None):
    with sf() as session:
        return session.execute(text(sql), params or {}).fetchall()


# -- seeding -----------------------------------------------------------------

G1 = "11111111-1111-1111-1111-111111111111"
G2 = "22222222-2222-2222-2222-222222222222"
G3 = "33333333-3333-3333-3333-333333333333"
INST_OLD = "aaaaaaaa-0000-0000-0000-000000000001"
INST_NEW = "bbbbbbbb-0000-0000-0000-000000000002"
T1 = "2026-09-01T00:00:00+00:00"
T2 = "2026-09-10T00:00:00+00:00"
T3 = "2026-09-15T00:00:00+00:00"


def seed_generation(sf, gid, published_at):
    _exec(
        sf,
        "INSERT INTO public.instrument_catalog_generations (id, status, published_at) "
        "VALUES (:id, 'published', :published_at)",
        {"id": gid, "published_at": published_at},
    )


def seed_record(sf, instrument_id, *, symbol, lifecycle="active", generation=G1):
    _exec(
        sf,
        "INSERT INTO public.instrument_catalog_records "
        "(instrument_id, identity_key, public_key, exchange, tradingsymbol, lifecycle_status, "
        " current_generation_id) "
        "VALUES (:id, :identity, :public, 'NSE', :symbol, :lifecycle, :generation)",
        {
            "id": instrument_id,
            "identity": f"identity-{instrument_id}",
            "public": f"NSE:{symbol}",
            "symbol": symbol,
            "lifecycle": lifecycle,
            "generation": generation,
        },
    )


def seed_mapping(sf, instrument_id, *, token, symbol, valid_from, valid_to=None, is_current=True):
    _exec(
        sf,
        "INSERT INTO public.instrument_broker_mappings "
        "(instrument_id, broker, broker_exchange, broker_symbol, broker_token, "
        " valid_from_generation, valid_to_generation, is_current) "
        "VALUES (:iid, 'kite', 'NSE', :symbol, :token, :vf, :vt, :current)",
        {
            "iid": instrument_id,
            "symbol": symbol,
            "token": token,
            "vf": valid_from,
            "vt": valid_to,
            "current": is_current,
        },
    )


def seed_strategy(sf, *, sid="stg-A", owner="app:o", account="kite:A"):
    _exec(
        sf,
        "INSERT INTO public.strategies (id, owner_id, name, account_scope, status) "
        "VALUES (:sid, :owner, :name, :account, 'active')",
        {"sid": sid, "owner": owner, "name": f"Strategy {sid}", "account": account},
    )


def submission(**overrides) -> ProposalSubmission:
    values = {
        "strategy_id": "stg-A",
        "account_id": "kite:A",
        "evaluation_id": "eval-1",
        "evaluation_kind": "run_now",
        "job_id": None,
        "strategy_run_id": "run-1",
        "target_kind": "single_instrument",
        "payload": {
            "instrument_token": 100,
            "exchange": "NSE",
            "tradingsymbol": "RELIANCE",
            "product": "CNC",
            "target_quantity": 10,
        },
    }
    values.update(overrides)
    return ProposalSubmission(**values)


# ---------------------------------------------------------------------------
# 1. migration
# ---------------------------------------------------------------------------


class TestMigration(_PgTestCase):
    def test_migration_head_and_shape(self):
        sf = self.make_db()
        assert _scalar(sf, "SELECT version_num FROM alembic_version") >= "20261210_000068"
        tables = {
            row[0]
            for row in _rows(
                sf,
                "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename IN "
                "('strategy_proposals','strategy_plans','strategy_proposal_journal')",
            )
        }
        # Proposals and plans are one record: the old table is gone.
        assert tables == {"strategy_plans", "strategy_proposal_journal"}
        constraints = {
            row[0]
            for row in _rows(
                sf,
                "SELECT conname FROM pg_constraint WHERE conname IN "
                "('uq_plans_strategy_evaluation','uq_plans_plan_id','ck_plans_proposal_status',"
                "'ck_plans_scheduled_requires_job','ck_plans_target_weights_scope',"
                "'ck_plans_validated_shape','strategy_plans_pkey',"
                "'strategy_plans_pinned_catalog_generation_fkey')",
            )
        }
        assert len(constraints) == 8
        triggers = {
            row[0]
            for row in _rows(
                sf,
                "SELECT tgname FROM pg_trigger WHERE tgname IN "
                "('trg_strategy_proposals_immutable','trg_strategy_plans_immutable',"
                "'trg_strategy_proposal_journal_immutable')",
            )
        }
        assert triggers == {"trg_strategy_plans_immutable", "trg_strategy_proposal_journal_immutable"}

    def test_upgrade_from_prior_head_is_additive(self):
        sf = self.make_db("20260917_000026")
        db_url = _url_for(self._created[-1])
        _exec(
            sf,
            "INSERT INTO public.strategies (id, owner_id, name, account_scope) "
            "VALUES ('stg-g1', 'app:o', 'G1 strategy', 'kite:A')",
        )
        _upgrade(db_url, "head")
        assert _scalar(sf, "SELECT version_num FROM alembic_version") >= "20260917_000027"
        # Pre-existing data survives; the three new tables start empty.
        assert _scalar(sf, "SELECT name FROM public.strategies WHERE id='stg-g1'") == "G1 strategy"
        for table in ("strategy_plans", "strategy_proposal_journal"):
            assert _scalar(sf, f"SELECT COUNT(*) FROM public.{table}") == 0


# ---------------------------------------------------------------------------
# 2/3. immutability and the composite FK
# ---------------------------------------------------------------------------


class TestImmutability(_PgTestCase):
    def _seed_plan(self, sf):
        seed_generation(sf, G1, T1)
        seed_record(sf, INST_OLD, symbol="RELIANCE", generation=G1)
        seed_mapping(sf, INST_OLD, token=100, symbol="RELIANCE", valid_from=G1)
        seed_strategy(sf)
        ProposalStore(session_factory=sf).submit(submission())
        return ProposalStore(session_factory=sf).find_by_evaluation(
            strategy_id="stg-A", evaluation_id="eval-1"
        )

    def test_insert_only_triggers_on_both_tables(self):
        sf = self.make_db()
        self._seed_plan(sf)
        for statement in (
            "UPDATE public.strategy_plans SET proposal_status = 'refused'",
            "UPDATE public.strategy_plans SET plan_hash = 'x'",
            "DELETE FROM public.strategy_plans",
            "UPDATE public.strategy_proposal_journal SET event = 'conflict'",
            "DELETE FROM public.strategy_proposal_journal",
        ):
            with pytest.raises(Exception) as exc:
                _exec(sf, statement)
            assert "immutable" in str(exc.value).lower() or "append-only" in str(exc.value).lower()

    def test_proposal_composite_fk_refuses_account_disagreement(self):
        sf = self.make_db()
        seed_generation(sf, G1, T1)
        seed_record(sf, INST_OLD, symbol="RELIANCE", generation=G1)
        seed_mapping(sf, INST_OLD, token=100, symbol="RELIANCE", valid_from=G1)
        seed_strategy(sf, sid="stg-A", account="kite:A")

        # A proposal claiming an account its strategy does not hold is refused by
        # the DATABASE, not by application discipline — the store cannot write it.
        with pytest.raises(Exception):
            ProposalStore(session_factory=sf).submit(
                submission(strategy_id="stg-A", account_id="kite:OTHER")
            )
        assert _scalar(sf, "SELECT COUNT(*) FROM public.strategy_plans") == 0

        # The raw insert is refused the same way, so nothing can route around the
        # store and write a drifting envelope.
        with pytest.raises(Exception):
            _exec(
                sf,
                "INSERT INTO public.strategy_plans "
                "(proposal_id, strategy_id, account_id, evaluation_id, evaluation_kind, "
                " strategy_run_id, target_kind, payload, payload_sha256, proposal_status) "
                "VALUES (gen_random_uuid(), 'stg-A', 'kite:OTHER', 'eval-x', 'run_now', 'run-x', "
                " 'single_instrument', '{}'::jsonb, 'sha', 'received')",
            )

    def test_scheduled_occurrence_without_job_is_refused_by_check(self):
        sf = self.make_db()
        seed_generation(sf, G1, T1)
        seed_strategy(sf)
        with pytest.raises(Exception):
            _exec(
                sf,
                "INSERT INTO public.strategy_plans "
                "(proposal_id, strategy_id, account_id, evaluation_id, evaluation_kind, "
                " strategy_run_id, target_kind, payload, payload_sha256, proposal_status) "
                "VALUES (gen_random_uuid(), 'stg-A', 'kite:A', 'eval-s', 'scheduled_occurrence', "
                " 'run-1', 'single_instrument', '{}'::jsonb, 'sha', 'received')",
            )


# ---------------------------------------------------------------------------
# 4. the concurrent same-evaluation race
# ---------------------------------------------------------------------------


class TestConcurrency(_PgTestCase):
    def _seed(self, sf):
        seed_generation(sf, G1, T1)
        seed_record(sf, INST_OLD, symbol="RELIANCE", generation=G1)
        seed_mapping(sf, INST_OLD, token=100, symbol="RELIANCE", valid_from=G1)
        seed_strategy(sf)

    def test_monthly_contribution_cannot_repeat_under_another_evaluation(self):
        from concurrent.futures import ThreadPoolExecutor

        sf = self.make_db()
        self._seed(sf)
        store = ProposalStore(session_factory=sf)
        barrier = threading.Barrier(2)
        _exec(sf, """
            INSERT INTO public.algo_worker_tokens (token_id,name,token_hash,account_scope)
                VALUES ('test-token','test','fake-digest','kite:A');
            INSERT INTO public.algo_worker_runs
                (strategy_run_id,token_id,template_id,account_scope,execution_mode,worker_session_nonce)
                VALUES ('run-1','test-token','hosted:stg-A','kite:A','paper','n1'),
                       ('run-2','test-token','hosted:stg-A','kite:A','live','n2');
            INSERT INTO public.strategy_run_bindings
                (strategy_run_id,strategy_id,owner_id,account_id,execution_environment,bound_by,binding_source)
                VALUES ('run-1','stg-A','app:o','kite:A','paper','test','hosted_job'),
                       ('run-2','stg-A','app:o','kite:A','live','test','hosted_job');
        """)
        payload = {**submission().payload, "investment_period": "2026-10"}

        def propose(day):
            barrier.wait(timeout=10)
            return store.submit(submission(evaluation_id=day, payload=payload))

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(propose, ["2026-10-31", "2026-11-02"]))
        assert sorted(row["status"] for row in results) == ["refused", "validated"]
        winner = next(row for row in results if row["status"] == "validated")
        assert winner["plan"]["resolved_plan"]["investment_period"] == "2026-10"
        loser = next(row for row in results if row["status"] == "refused")
        assert loser["refusal"]["rejection_reason"] == "INVESTMENT_PERIOD_ALREADY_PLANNED"
        separate = store.submit(submission(evaluation_id="live", strategy_run_id="run-2", payload=payload))
        assert separate["plan"]["resolved_plan"]["investment_environment"] == "live"
        unbound = store.submit(submission(evaluation_id="unbound", strategy_run_id="other", payload=payload))
        assert unbound["refusal"]["rejection_reason"] == "INVESTMENT_BINDING_UNAVAILABLE"
        assert store.submit(submission(
            evaluation_id="November", payload={**payload, "investment_period": "2026-11"},
        ))["status"] == "validated"

    def test_concurrent_same_evaluation_yields_exactly_one_envelope(self):
        sf = self.make_db()
        self._seed(sf)
        store = ProposalStore(session_factory=sf)
        outcomes: list = []
        barrier = threading.Barrier(2)

        def attempt(sub):
            try:
                barrier.wait(timeout=30)
                outcomes.append(("ok", store.submit(sub)))
            except ProposalConflict as exc:
                outcomes.append(("conflict", exc.reason_code))
            except Exception as exc:  # noqa: BLE001
                outcomes.append(("error", repr(exc)))

        threads = [
            threading.Thread(target=attempt, args=(submission(),)) for _ in range(2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

        errors = [item for item in outcomes if item[0] == "error"]
        assert not errors, errors
        proposal_ids = {
            item[1]["proposal_id"] for item in outcomes if item[0] == "ok"
        }
        # Both callers converge on ONE envelope, and never a duplicate.
        assert len(proposal_ids) == 1, outcomes
        assert _scalar(sf, "SELECT COUNT(*) FROM public.strategy_plans") == 1
        idempotent_flags = sorted(
            item[1]["idempotent"] for item in outcomes if item[0] == "ok"
        )
        assert idempotent_flags == [False, True], outcomes

    def test_concurrent_different_payload_resolves_to_conflict(self):
        sf = self.make_db()
        self._seed(sf)
        store = ProposalStore(session_factory=sf)
        outcomes: list = []
        barrier = threading.Barrier(2)

        def attempt(sub):
            try:
                barrier.wait(timeout=30)
                outcomes.append(("ok", store.submit(sub)))
            except ProposalConflict as exc:
                outcomes.append(("conflict", exc.reason_code))
            except Exception as exc:  # noqa: BLE001
                outcomes.append(("error", repr(exc)))

        threads = [
            threading.Thread(target=attempt, args=(submission(),)),
            threading.Thread(
                target=attempt,
                args=(
                    submission(
                        payload={
                            "instrument_token": 100,
                            "exchange": "NSE",
                            "tradingsymbol": "RELIANCE",
                            "product": "CNC",
                            "target_quantity": 999,
                        }
                    ),
                ),
            ),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

        errors = [item for item in outcomes if item[0] == "error"]
        assert not errors, errors
        # One wins, the other is a conflict — never a second envelope.
        assert sorted(item[0] for item in outcomes) == ["conflict", "ok"], outcomes
        assert _scalar(sf, "SELECT COUNT(*) FROM public.strategy_plans") == 1
        assert _scalar(
            sf,
            "SELECT COUNT(*) FROM public.strategy_proposal_journal WHERE event='conflict'",
        ) == 1


# ---------------------------------------------------------------------------
# 5. pinning
# ---------------------------------------------------------------------------


class TestPinning(_PgTestCase):
    def _seed_remapped(self, sf):
        seed_generation(sf, G1, T1)
        seed_generation(sf, G2, T2)
        seed_record(sf, INST_OLD, symbol="RELIANCE", generation=G1)
        seed_record(sf, INST_NEW, symbol="RELIANCE", generation=G2)
        seed_mapping(sf, INST_OLD, token=100, symbol="RELIANCE", valid_from=G1, valid_to=G2,
                     is_current=False)
        seed_mapping(sf, INST_NEW, token=100, symbol="RELIANCE", valid_from=G2, is_current=True)
        seed_strategy(sf)

    def test_pinned_read_diverges_from_current_view(self):
        sf = self.make_db()
        self._seed_remapped(sf)

        # The current view knows only the newer mapping.
        current = _rows(
            sf,
            "SELECT instrument_id FROM public.instrument_catalog_published_v "
            "WHERE broker='kite' AND broker_token=100",
        )
        assert [str(row[0]) for row in current] == [INST_NEW]

        # A plan submitted with no catalog_generation pins what is published now.
        now = ProposalStore(session_factory=sf).submit(submission(evaluation_id="eval-now"))
        assert now["plan"]["pinned_catalog_generation"] == str(G2)
        assert now["plan"]["resolved_plan"]["legs"][0]["instrument_id"] == INST_NEW

        # A plan submitted against G1 resolves the OLD instrument, which the
        # current view no longer knows about at all.
        pinned = ProposalStore(session_factory=sf).submit(
            submission(
                evaluation_id="eval-pinned",
                payload={
                    "instrument_token": 100,
                    "exchange": "NSE",
                    "tradingsymbol": "RELIANCE",
                    "product": "CNC",
                    "target_quantity": 10,
                    "catalog_generation": G1,
                },
            )
        )
        assert pinned["plan"]["pinned_catalog_generation"] == str(G1)
        assert pinned["plan"]["resolved_plan"]["legs"][0]["instrument_id"] == INST_OLD
        # Two submissions, two genuinely different frozen plans.
        assert pinned["plan"]["plan_hash"] != now["plan"]["plan_hash"]

    def test_unpublished_generation_refused(self):
        sf = self.make_db()
        self._seed_remapped(sf)
        staging = "99999999-9999-9999-9999-999999999999"
        _exec(
            sf,
            "INSERT INTO public.instrument_catalog_generations (id, status, published_at) "
            "VALUES (:id, 'staging', NULL)",
            {"id": staging},
        )
        result = ProposalStore(session_factory=sf).submit(
            submission(
                evaluation_id="eval-staging",
                payload={
                    "instrument_token": 100,
                    "exchange": "NSE",
                    "tradingsymbol": "RELIANCE",
                    "product": "CNC",
                    "target_quantity": 1,
                    "catalog_generation": staging,
                },
            )
        )
        assert result["status"] == "refused"
        assert _scalar(
            sf, "SELECT reason_code FROM public.strategy_proposal_journal WHERE event='validation_refused'"
        ) == "CATALOG_GENERATION_NOT_PUBLISHED"


# ---------------------------------------------------------------------------
# 6. derived invalidation
# ---------------------------------------------------------------------------


class TestInvalidation(_PgTestCase):
    def _plan(self, sf, *, generation=G1, token=100, symbol="RELIANCE"):
        seed_strategy(sf)
        result = ProposalStore(session_factory=sf).submit(
            submission(
                payload={
                    "instrument_token": token,
                    "exchange": "NSE",
                    "tradingsymbol": symbol,
                    "product": "CNC",
                    "target_quantity": 10,
                    "catalog_generation": generation,
                }
            )
        )
        assert result["status"] == "validated", result
        return result["plan"]

    def test_unrelated_newer_generation_leaves_the_plan_valid(self):
        sf = self.make_db()
        seed_generation(sf, G1, T1)
        seed_record(sf, INST_OLD, symbol="RELIANCE", generation=G1)
        seed_mapping(sf, INST_OLD, token=100, symbol="RELIANCE", valid_from=G1)
        plan = self._plan(sf, generation=G1)

        # A newer generation that touches an entirely different instrument.
        seed_generation(sf, G2, T2)
        seed_record(sf, INST_NEW, symbol="INFY", generation=G2)
        seed_mapping(sf, INST_NEW, token=200, symbol="INFY", valid_from=G2)

        state = plan_invalidation_state(plan, session_factory=sf)
        assert state["state"] == "valid"
        assert state["reason"] == "CATALOG_GENERATION_UNRELATED"
        assert state["pinned_catalog_generation"] == str(G1)
        assert state["current_catalog_generation"] == str(G2)

    def test_remapped_pinned_instrument_invalidates(self):
        sf = self.make_db()
        seed_generation(sf, G1, T1)
        seed_record(sf, INST_OLD, symbol="RELIANCE", generation=G1)
        seed_mapping(sf, INST_OLD, token=100, symbol="RELIANCE", valid_from=G1)
        plan = self._plan(sf, generation=G1)

        # A newer generation re-maps the SAME coordinate to a different instrument.
        # The publisher closes the old mapping first: only one current mapping may
        # exist per (broker, broker_token).
        seed_generation(sf, G2, T2)
        seed_record(sf, INST_NEW, symbol="RELIANCE", generation=G2)
        _exec(
            sf,
            "UPDATE public.instrument_broker_mappings SET is_current = FALSE, valid_to_generation = :g2 "
            "WHERE instrument_id = :old",
            {"g2": G2, "old": INST_OLD},
        )
        seed_mapping(sf, INST_NEW, token=100, symbol="RELIANCE", valid_from=G2)

        state = plan_invalidation_state(plan, session_factory=sf)
        assert state["state"] == "invalidated"
        assert state["reason"] == "PINNED_INSTRUMENT_CHANGED"
        assert [change["reason"] for change in state["changes"]] == ["COORDINATE_REMAPPED"]
        assert state["changes"][0]["current_instrument_id"] == str(INST_NEW)

    def test_lifecycle_retired_pinned_instrument_invalidates(self):
        sf = self.make_db()
        seed_generation(sf, G1, T1)
        seed_record(sf, INST_OLD, symbol="RELIANCE", generation=G1)
        seed_mapping(sf, INST_OLD, token=100, symbol="RELIANCE", valid_from=G1)
        plan = self._plan(sf, generation=G1)

        # A newer generation publishes; the pinned listing is retired and its
        # mapping closed, which is how a retired contract actually leaves the book.
        seed_generation(sf, G2, T2)
        seed_record(sf, INST_NEW, symbol="INFY", generation=G2)
        seed_mapping(sf, INST_NEW, token=200, symbol="INFY", valid_from=G2)
        _exec(
            sf,
            "UPDATE public.instrument_catalog_records SET lifecycle_status = 'retired' "
            "WHERE instrument_id = :old",
            {"old": INST_OLD},
        )
        _exec(
            sf,
            "UPDATE public.instrument_broker_mappings SET is_current = FALSE, valid_to_generation = :g2 "
            "WHERE instrument_id = :old",
            {"g2": G2, "old": INST_OLD},
        )

        state = plan_invalidation_state(plan, session_factory=sf)
        assert state["state"] == "invalidated"
        assert [change["reason"] for change in state["changes"]] == ["COORDINATE_UNMAPPED"]

        # A record that is retired but still mapped (the publisher has not closed
        # the mapping yet) is invalidated for the lifecycle reason instead — either
        # way the plan no longer means what it meant.
        _exec(
            sf,
            "UPDATE public.instrument_broker_mappings SET is_current = TRUE, valid_to_generation = NULL "
            "WHERE instrument_id = :old",
            {"old": INST_OLD},
        )
        _exec(
            sf,
            "UPDATE public.instrument_broker_mappings SET is_current = FALSE, valid_to_generation = :g2 "
            "WHERE instrument_id = :new",
            {"g2": G2, "new": INST_NEW},
        )
        lifecycle_state = plan_invalidation_state(plan, session_factory=sf)
        assert lifecycle_state["state"] == "invalidated"
        assert [change["reason"] for change in lifecycle_state["changes"]] == ["INSTRUMENT_NOT_ACTIVE"]

    def test_plan_is_never_mutated_by_invalidation(self):
        sf = self.make_db()
        seed_generation(sf, G1, T1)
        seed_record(sf, INST_OLD, symbol="RELIANCE", generation=G1)
        seed_mapping(sf, INST_OLD, token=100, symbol="RELIANCE", valid_from=G1)
        plan = self._plan(sf, generation=G1)
        seed_generation(sf, G2, T2)
        seed_record(sf, INST_NEW, symbol="RELIANCE", generation=G2)
        _exec(
            sf,
            "UPDATE public.instrument_broker_mappings SET is_current = FALSE, valid_to_generation = :g2 "
            "WHERE instrument_id = :old",
            {"g2": G2, "old": INST_OLD},
        )
        seed_mapping(sf, INST_NEW, token=100, symbol="RELIANCE", valid_from=G2)

        assert plan_invalidation_state(plan, session_factory=sf)["state"] == "invalidated"
        # The artifact is untouched: same hash, same resolution, still queryable.
        stored = ProposalStore(session_factory=sf).plan_for_proposal(plan["proposal_id"])
        assert stored["plan_hash"] == plan["plan_hash"]
        assert stored["resolved_plan"] == plan["resolved_plan"]
        assert _scalar(sf, "SELECT COUNT(*) FROM public.strategy_plans") == 1


class TestTargetWeightsPlan(_PgTestCase):
    """D-6 end to end on real PostgreSQL: the scope persists and stays valid."""

    REV = "eeeeeeee-0000-0000-0000-0000000000cc"
    #: ``instrument_id`` is a native UUID column, so members need real uuids.
    INSTRUMENTS = {
        "RELIANCE": "d0000000-0000-0000-0000-000000000001",
        "INFY": "d0000000-0000-0000-0000-000000000002",
        "TCS": "d0000000-0000-0000-0000-000000000003",
    }
    TCS_NEW = "d0000000-0000-0000-0000-0000000000ff"

    def _seed(self, sf):
        seed_generation(sf, G1, T1)
        for index, member in enumerate(self.INSTRUMENTS):
            instrument_id = self.INSTRUMENTS[member]
            seed_record(sf, instrument_id, symbol=member, generation=G1)
            seed_mapping(sf, instrument_id, token=100 + index, symbol=member, valid_from=G1)
        universe_id = str(uuid.uuid4())
        _exec(
            sf,
            "INSERT INTO public.universes (id, owner_id, name, kind) "
            "VALUES (:uid, 'app:o', 'momentum', 'explicit')",
            {"uid": universe_id},
        )
        _exec(
            sf,
            "INSERT INTO public.universe_revisions "
            "(id, universe_id, revision, expression, members, member_count, "
            " source_generation, coverage) "
            "VALUES (:id, :uid, 1, '{}'::jsonb, :members, :size, :gen, '{}'::jsonb)",
            {
                "id": self.REV,
                "uid": universe_id,
                "members": list(self.INSTRUMENTS),
                "size": len(self.INSTRUMENTS),
                "gen": G1,
            },
        )
        seed_strategy(sf, sid="stg-W")
        from backend.strategies.admission import AdmissionService

        AdmissionService(session_factory=sf).upsert_policy(
            strategy_id="stg-W", account_id="kite:A", allocation_inr=100_000, updated_by="app:o",
        )

    def _submit(self, sf, *, generation=G1):
        return ProposalStore(session_factory=sf).submit(
            submission(
                strategy_id="stg-W",
                evaluation_id="eval-w",
                target_kind="target_weights",
                payload={
                    "universe_revision_id": self.REV,
                    "target_weights": {"RELIANCE": 0.5, "INFY": 0.25},
                    "catalog_generation": generation,
                },
            )
        )

    def test_weights_plan_persists_scope_and_survives_unrelated_generation(self):
        sf = self.make_db()
        self._seed(sf)
        result = self._submit(sf)
        assert result["status"] == "validated", result
        plan = result["plan"]

        # The CHECK constraint requires both scope columns for this kind, so a
        # validated plan on real PostgreSQL proves they were written.
        assert plan["pinned_universe_revision_id"] == self.REV
        assert plan["pinned_member_hash"]
        assert _scalar(
            sf,
            "SELECT pinned_universe_revision_id FROM public.strategy_plans",
        ) == self.REV
        weights = {leg["tradingsymbol"]: leg["target_weight"] for leg in plan["resolved_plan"]["legs"]}
        assert weights == {"RELIANCE": 0.5, "INFY": 0.25, "TCS": 0.0}

        # An unrelated newer generation must NOT invalidate a weights plan: the
        # legs carry the full broker coordinate invalidation compares against.
        seed_generation(sf, G2, T2)
        seed_record(sf, INST_NEW, symbol="WIPRO", generation=G2)
        seed_mapping(sf, INST_NEW, token=900, symbol="WIPRO", valid_from=G2)
        # The owner can open a 500-member plan while protection is running.
        # A new catalog must cost one lookup per exchange, not two per member.
        statements = []
        engine = sf.kw["bind"]

        def capture(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", capture)
        try:
            state = plan_invalidation_state(plan, session_factory=sf)
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        assert len(statements) <= 3  # Latest generation, pin and joined mappings.
        assert state["state"] == "valid", state
        assert state["reason"] == "CATALOG_GENERATION_UNRELATED"

        # ...while re-mapping one of ITS members does invalidate it.
        seed_generation(sf, G3, T3)
        seed_record(sf, self.TCS_NEW, symbol="TCS", generation=G3)
        _exec(
            sf,
            "UPDATE public.instrument_broker_mappings SET is_current = FALSE, valid_to_generation = :g3 "
            "WHERE instrument_id = :old",
            {"g3": G3, "old": self.INSTRUMENTS["TCS"]},
        )
        seed_mapping(sf, self.TCS_NEW, token=102, symbol="TCS", valid_from=G3)
        invalidated = plan_invalidation_state(plan, session_factory=sf)
        assert invalidated["state"] == "invalidated", invalidated
        assert [change["reason"] for change in invalidated["changes"]] == ["COORDINATE_REMAPPED"]


# ---------------------------------------------------------------------------
# 7. journal completeness
# ---------------------------------------------------------------------------


class TestJournal(_PgTestCase):
    def _seed(self, sf):
        seed_generation(sf, G1, T1)
        seed_record(sf, INST_OLD, symbol="RELIANCE", generation=G1)
        seed_mapping(sf, INST_OLD, token=100, symbol="RELIANCE", valid_from=G1)
        seed_strategy(sf)

    def _events(self, sf):
        return [
            (str(row[0]), str(row[1] or ""))
            for row in _rows(
                sf,
                "SELECT event, reason_code FROM public.strategy_proposal_journal "
                "ORDER BY created_at, event",
            )
        ]

    def test_trails_for_every_outcome(self):
        sf = self.make_db()
        self._seed(sf)
        store = ProposalStore(session_factory=sf)
        store.submit(submission(evaluation_id="eval-ok"))
        store.submit(submission(evaluation_id="eval-ok"))  # idempotent retry
        with pytest.raises(ProposalConflict):
            store.submit(
                submission(
                    evaluation_id="eval-ok",
                    payload={
                        "instrument_token": 100,
                        "exchange": "NSE",
                        "tradingsymbol": "RELIANCE",
                        "product": "CNC",
                        "target_quantity": 42,
                    },
                )
            )
        store.submit(
            submission(
                evaluation_id="eval-bad",
                payload={
                    "instrument_token": 424242,
                    "exchange": "NSE",
                    "tradingsymbol": "MISSING",
                    "product": "CNC",
                    "target_quantity": 1,
                },
            )
        )

        events = self._events(sf)
        names = [event for event, _ in events]
        assert names == [
            "received",
            "plan_created",
            "idempotent_retry",
            "conflict",
            "received",
            "validation_refused",
        ], events
        assert ("conflict", "PROPOSAL_EVALUATION_CONFLICT") in events
        assert ("validation_refused", "INSTRUMENT_UNRESOLVED") in events

    def test_every_evaluation_has_its_own_trail(self):
        sf = self.make_db()
        self._seed(sf)
        store = ProposalStore(session_factory=sf)
        for index in range(3):
            store.submit(
                submission(
                    evaluation_id=f"eval-{index}",
                    evaluation_kind="scheduled_occurrence",
                    job_id="job-continuous",
                )
            )
        # One continuous job, three evaluations, three envelopes — and nothing in
        # the contract caps evaluations per job.
        assert _scalar(sf, "SELECT COUNT(*) FROM public.strategy_plans") == 3
        assert _scalar(
            sf, "SELECT COUNT(DISTINCT proposal_id) FROM public.strategy_proposal_journal"
        ) == 3


# ---------------------------------------------------------------------------
# 7. proposals and plans are one record (migration 20261210_000068)
# ---------------------------------------------------------------------------


class TestProposalsMergedIntoPlans(_PgTestCase):
    VALIDATED = "c0000000-0000-0000-0000-000000000001"
    REFUSED = "c0000000-0000-0000-0000-000000000002"
    PLAN = "d0000000-0000-0000-0000-000000000001"

    def _fk_count(self, sf):
        return _scalar(
            sf,
            "SELECT COUNT(*) FROM pg_constraint "
            "WHERE contype = 'f' AND confrelid = 'public.strategy_plans'::regclass",
        )

    def _seed_old_shape(self, sf):
        seed_generation(sf, G1, T1)
        seed_strategy(sf)
        for proposal_id, evaluation_id, status in (
            (self.VALIDATED, "eval-ok", "validated"),
            (self.REFUSED, "eval-no", "refused"),
        ):
            _exec(
                sf,
                "INSERT INTO public.strategy_proposals "
                "(proposal_id, strategy_id, account_id, evaluation_id, evaluation_kind, "
                " strategy_run_id, target_kind, payload, payload_sha256, status) "
                "VALUES (:pid, 'stg-A', 'kite:A', :eid, 'run_now', 'run-1', "
                " 'single_instrument', '{\"a\": 1}'::jsonb, 'sha', :status)",
                {"pid": proposal_id, "eid": evaluation_id, "status": status},
            )
        _exec(
            sf,
            "INSERT INTO public.strategy_plans "
            "(plan_id, proposal_id, strategy_id, account_id, plan_kind, plan_hash, "
            " logical_plan, resolved_plan, pinned_catalog_generation) "
            "VALUES (:plan, :pid, 'stg-A', 'kite:A', 'single_instrument', 'hash', "
            " '{}'::jsonb, '{\"legs\": []}'::jsonb, :gen)",
            {"plan": self.PLAN, "pid": self.VALIDATED, "gen": G1},
        )

    def test_round_trip_keeps_the_plan_and_the_refused_proposal(self):
        sf = self.make_db("20261210_000067")
        db_url = _url_for(self._created[-1])
        self._seed_old_shape(sf)
        old_fks = self._fk_count(sf)
        assert old_fks >= 1

        # Upgrade to this step's own revision: later steps drop tables that also link here.
        _upgrade(db_url, "20261210_000068")
        assert _scalar(sf, "SELECT to_regclass('public.strategy_proposals')") is None
        assert self._fk_count(sf) == old_fks
        rows = {
            str(row[0]): row[1:]
            for row in _rows(
                sf,
                "SELECT proposal_id, plan_id::text, proposal_status, plan_hash, evaluation_id "
                "FROM public.strategy_plans",
            )
        }
        assert rows[self.VALIDATED] == (self.PLAN, "validated", "hash", "eval-ok")
        assert rows[self.REFUSED] == (None, "refused", None, "eval-no")
        # The plan id stays the foreign-key handle; a refusal can never be referenced.
        with pytest.raises(Exception):
            _exec(sf, "UPDATE public.strategy_plans SET plan_hash = 'x'")
        # A validated record without a complete plan is refused by the database.
        with pytest.raises(Exception):
            _exec(
                sf,
                "INSERT INTO public.strategy_plans "
                "(proposal_id, strategy_id, account_id, evaluation_id, evaluation_kind, "
                " strategy_run_id, target_kind, payload, payload_sha256, proposal_status) "
                "VALUES (gen_random_uuid(), 'stg-A', 'kite:A', 'eval-bad', 'run_now', 'run-1', "
                " 'single_instrument', '{}'::jsonb, 'sha', 'validated')",
            )

        _downgrade(db_url, "20261210_000067")
        assert self._fk_count(sf) == old_fks
        statuses = {
            str(row[0]): row[1]
            for row in _rows(sf, "SELECT proposal_id, status FROM public.strategy_proposals")
        }
        assert statuses == {self.VALIDATED: "validated", self.REFUSED: "refused"}
        assert [str(row[0]) for row in _rows(sf, "SELECT plan_id FROM public.strategy_plans")] == [
            self.PLAN
        ]
        with pytest.raises(Exception):
            _exec(sf, "DELETE FROM public.strategy_proposals")

        _upgrade(db_url, "head")
        assert _scalar(sf, "SELECT COUNT(*) FROM public.strategy_plans") == 2
        assert _scalar(
            sf, "SELECT COUNT(*) FROM public.strategy_plans WHERE plan_id IS NULL"
        ) == 1

    def test_store_keeps_a_refusal_as_a_row_without_a_plan(self):
        sf = self.make_db()
        seed_generation(sf, G1, T1)
        seed_strategy(sf)
        result = ProposalStore(session_factory=sf).submit(submission())
        assert result["status"] == "refused" and result["plan"] is None
        assert _scalar(
            sf,
            "SELECT proposal_status || ':' || COALESCE(plan_id::text, 'none') "
            "FROM public.strategy_plans",
        ) == "refused:none"
        store = ProposalStore(session_factory=sf)
        assert store.plan_for_proposal(result["proposal_id"]) is None
        assert store.get_proposal(result["proposal_id"])["status"] == "refused"
