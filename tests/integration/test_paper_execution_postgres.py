"""Paper plan execution on PostgreSQL (Project 6): the end-to-end proof.

Why PostgreSQL: this suite proves what SQLite structurally cannot — the
insert-only trigger on ``strategy_plan_execution_events``, the plan's advisory
lock serializing two concurrent executes into exactly ONE submission, the G1
paper fold attributing real ``paper_trades`` rows (written by the REAL paper
runtime repository) to the strategy's paper book, the consumed reservation's
capacity arithmetic, and a settled assessment going detectably stale when new
work appears.

The acceptance test is the D-1 chain exercised end to end, on paper only:
hosted proposal → validated frozen plan → paper admission + reservation →
owner-triggered execution through the existing paper runtime → attributed paper
fills → G1 projection shows the strategy's book → reservation consumed →
settlement assessment recorded.

Every test runs against a DISPOSABLE, uniquely named database created on the
test server, upgraded with ``alembic upgrade head`` and dropped afterwards. No
existing database is ever touched, and no real order is ever placed (the paper
runtime is a simulator).

    PAPER_EXEC_PG_URL='postgresql://postgres:testonly@127.0.0.1:15433/kite_test' \
        .venv/bin/pytest tests/integration/test_paper_execution_postgres.py -q

Run this file in its own pytest invocation (other suites stub ``psycopg2``).
Skipped (not failed) when no database URL is configured.
"""

from __future__ import annotations

import asyncio
import os
import threading
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch
import uuid

import psycopg2  # real psycopg2 must be imported BEFORE the stubs
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from tests.support.approval_holder import seed_hold_holder
from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from backend.strategies.admission import AdmissionService  # noqa: E402
from backend.strategies.attribution import (  # noqa: E402
    SqlAttributionStore,
    StrategyAttributionService,
)
from backend.strategies.execution import ExecutionRefusal, PaperPlanExecutor  # noqa: E402
from backend.strategies.compiler.base import PinnedCatalogRead  # noqa: E402
from backend.strategies.proposals import ProposalStore, ProposalSubmission  # noqa: E402
from backend.strategies.reservations import (  # noqa: E402
    CapacityExceeded,
    ClaimRequest,
    ReservationLedger,
)
from backend.strategies.settlement import ExecutionBarrier, SettlementService  # noqa: E402

PG_URL = os.environ.get("PAPER_EXEC_PG_URL") or os.environ.get("ALERTS_TEST_DATABASE_URL", "")

if not getattr(psycopg2, "__file__", None):
    pytest.skip(
        "psycopg2 is stubbed in this process; run this suite in its own invocation",
        allow_module_level=True,
    )
if not PG_URL:
    pytest.skip(
        "PAPER_EXEC_PG_URL / ALERTS_TEST_DATABASE_URL not set; disposable PostgreSQL unavailable",
        allow_module_level=True,
    )

HEAD = "20260917_000030"
PRIOR_HEAD = "20260917_000029"

ACCOUNT = "kite:paper-a"
STRATEGY = "stg-1"
OWNER = "app:o"
RUN_ID = "run-1"
TOKEN = 738561
PRICE = 1500.0


# ---------------------------------------------------------------------------
# disposable database
# ---------------------------------------------------------------------------


def _parts():
    from urllib.parse import urlsplit

    return urlsplit(PG_URL)


def _url_for(dbname: str) -> str:
    from urllib.parse import urlunsplit

    return urlunsplit(_parts()._replace(path=f"/{dbname}"))


def _admin_engine():
    return create_engine(_url_for("postgres"), pool_pre_ping=True)


def _create_database(dbname: str) -> None:
    admin = _admin_engine()
    try:
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f'CREATE DATABASE "{dbname}"'))
    finally:
        admin.dispose()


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
    """Run alembic against the disposable DSN.

    ``backend/alembic/env.py`` unconditionally overrides ``sqlalchemy.url`` with
    ``get_database_url()``, so the disposable DSN must be exported for the
    duration of the upgrade — otherwise the migration would target the ambient
    database.
    """
    original_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = db_url
    cfg = Config("backend/alembic.ini")
    cfg.set_main_option("sqlalchemy.url", db_url)
    cfg.set_main_option("script_location", "backend/alembic")
    try:
        command.upgrade(cfg, revision)
    finally:
        if original_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = original_url


@pytest.fixture()
def disposable_db():
    dbname = f"kite_pexec_{uuid.uuid4().hex[:12]}"
    _create_database(dbname)
    db_url = _url_for(dbname)
    engine = create_engine(db_url, pool_pre_ping=True)
    _upgrade(db_url, "head")
    try:
        yield sessionmaker(bind=engine)
    finally:
        engine.dispose()
        _drop_database(dbname)


@pytest.fixture()
def prior_head_db():
    """A disposable database upgraded only to the pre-execution head."""
    dbname = f"kite_pexec_pre_{uuid.uuid4().hex[:10]}"
    _create_database(dbname)
    db_url = _url_for(dbname)
    engine = create_engine(db_url, pool_pre_ping=True)
    _upgrade(db_url, PRIOR_HEAD)
    try:
        yield db_url
    finally:
        engine.dispose()
        _drop_database(dbname)


@pytest.fixture()
def paper_env():
    """The paper runtime isolated from the outside world: no Redis events.

    The ORDER repository is the REAL PostgreSQL one, so every fill lands in the
    durable ``paper_orders``/``paper_trades`` tables the G1 paper fold reads.
    """
    with patch("backend.paper_runtime.service.publish_event", autospec=True) as publish:
        yield publish


def _paper_service(sf, *, catalog=None, price=PRICE, starting_balance="100000"):
    from backend.paper_runtime.repository import SqlAlchemyPaperRepository
    from backend.paper_runtime.service import PaperTradingService

    return PaperTradingService(
        repository=SqlAlchemyPaperRepository(session_factory=sf),
        instruments_repository=catalog or _CatalogInstrument(),
        market_data_runtime=_TickRuntime(price),
        default_starting_balance=Decimal(starting_balance),
    )


class _CatalogInstrument:
    """Enough catalog truth for the paper runtime to price the pinned leg."""

    def get_instrument_by_exchange_symbol(self, exchange, tradingsymbol):
        if tradingsymbol != "RELIANCE":
            return None
        return {
            "instrument_token": TOKEN,
            "exchange": exchange,
            "tradingsymbol": tradingsymbol,
            "lot_size": 1,
            "instrument_type": "EQ",
            "last_price": PRICE,
        }


class _TickRuntime:
    def __init__(self, last_price: float) -> None:
        self.last_price = last_price

    async def get_tick(self, token):
        return {"instrument_token": token, "last_price": self.last_price}

    async def get_last_price(self, token):
        return self.last_price


# ---------------------------------------------------------------------------
# seed helpers
# ---------------------------------------------------------------------------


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


def seed_strategy(sf, *, sid=STRATEGY, owner=OWNER, account=ACCOUNT):
    _exec(
        sf,
        "INSERT INTO public.strategies (id, owner_id, name, account_scope, status) "
        "VALUES (:sid, :owner, 'Paper exec', :account, 'active')",
        {"sid": sid, "owner": owner, "account": account},
    )
    return sid


def seed_run_binding(sf, *, run_id=RUN_ID, sid=STRATEGY, owner=OWNER, account=ACCOUNT, env="paper"):
    _exec(
        sf,
        "INSERT INTO public.algo_worker_tokens (token_id, name, token_hash, account_scope, status) "
        "VALUES ('tok-1', 't', 'hash', :account, 'active') ON CONFLICT DO NOTHING",
        {"account": account},
    )
    _exec(
        sf,
        "INSERT INTO public.algo_worker_runs "
        "(strategy_run_id, token_id, template_id, account_scope, execution_mode, status) "
        "VALUES (:run_id, 'tok-1', 'tmpl', :account, :env, 'open')",
        {"run_id": run_id, "account": account, "env": env},
    )
    SqlAttributionStore(session_factory=sf).bind_run(
        strategy_run_id=run_id,
        strategy_id=sid,
        owner_id=owner,
        account_id=account,
        execution_environment=env,
        bound_by="test",
        binding_source="hosted_job",
    )


def seed_catalog(sf, *, token=TOKEN, instrument_type="EQ"):
    """One published generation, one active record, one mapping."""
    gen = str(uuid.uuid4())
    instrument = str(uuid.uuid4())
    _exec(
        sf,
        "INSERT INTO public.instrument_catalog_generations (id, status, published_at) "
        "VALUES (:gen, 'published', '2024-01-01T00:00:00+00:00')",
        {"gen": gen},
    )
    _exec(
        sf,
        "INSERT INTO public.instrument_catalog_records "
        "(instrument_id, identity_key, public_key, exchange, tradingsymbol, instrument_type, "
        " lot_size, lifecycle_status, current_generation_id) "
        "VALUES (:iid, :ikey, :pkey, 'NSE', 'RELIANCE', :kind, 1, 'active', :gen)",
        {"iid": instrument, "ikey": f"NSE:RELIANCE:{instrument[:8]}", "pkey": "NSE:RELIANCE", "kind": instrument_type, "gen": gen},
    )
    _exec(
        sf,
        "INSERT INTO public.instrument_broker_mappings "
        "(instrument_id, broker, broker_exchange, broker_symbol, broker_token, "
        " valid_from_generation, is_current) "
        "VALUES (:iid, 'kite', 'NSE', 'RELIANCE', :token, :gen, true)",
        {"iid": instrument, "token": token, "gen": gen},
    )
    return gen, instrument


def submit_plan(sf, *, target_quantity=10, sid=STRATEGY, account=ACCOUNT, run_id=RUN_ID,
                evaluation_id="eval-1", target_kind="single_instrument", legs=None):
    """The real P3 flow: a hosted submission validated into a frozen plan."""
    store = ProposalStore(session_factory=sf)
    payload = {
        "catalog_generation": PinnedCatalogRead(sf).pin(),
        "instrument_token": TOKEN,
        "exchange": "NSE",
        "tradingsymbol": "RELIANCE",
        "product": "CNC",
        "target_quantity": target_quantity,
        "reference_price": PRICE,
    }
    if legs is not None:
        payload = {"catalog_generation": payload["catalog_generation"], "legs": legs}
    return store, store.submit(
        ProposalSubmission(
            strategy_id=sid,
            account_id=account,
            evaluation_id=evaluation_id,
            evaluation_kind="run_now",
            strategy_run_id=run_id,
            target_kind=target_kind,
            payload=payload,
        )
    )


def admit_and_reserve(sf, plan, *, environment="paper", valid_seconds=3600, allocation=None,
                      evaluation_id="eval-1"):
    """Paper admission (P4) and the durable capacity claim it produces."""
    service = AdmissionService(
        session_factory=sf, market_session_provider=lambda _exchange, _now: {"open": True},
    )
    if allocation is not None:
        service.upsert_policy(
            strategy_id=str(plan["strategy_id"]),
            account_id=str(plan["account_id"]),
            allocation_inr=float(allocation),
            updated_by=OWNER,
        )
    margin = None
    if environment == "live":
        # Authoritative live margin evidence, fresh (the owner route fetches
        # this from the broker; the verdict must not depend on the network).
        margin = {"usable": 10_000_000.0, "as_of": datetime.now(timezone.utc)}
    verdict = service.evaluate(plan, execution_environment=environment, margin_evidence=margin)
    assert verdict.admitted, verdict.as_dict()
    policy = service.policy_for(str(plan["strategy_id"])) or {}
    ledger = ReservationLedger(session_factory=sf)
    seed_hold_holder(
        sf, plan_id=str(plan["plan_id"]), strategy_id=str(plan["strategy_id"]),
        account_id=str(plan["account_id"]), execution_environment=environment, owner_id=OWNER,
    )
    return ledger, ledger.claim(
        ClaimRequest(
            plan_id=str(plan["plan_id"]),
            strategy_id=str(plan["strategy_id"]),
            account_id=str(plan["account_id"]),
            evaluation_id=str(evaluation_id),
            execution_environment=environment,
            requirement_inr=float(verdict.detail.get("plan_requirement_inr") or 0.0),
            valid_until=datetime.now(timezone.utc) + timedelta(seconds=valid_seconds),
            allocation_inr=policy.get("allocation_inr"),
            margin_evidence=margin,
            margin_as_of=(margin or {}).get("as_of"),
            actor_id=OWNER,
        )
    )


def build_executor(sf, paper_service):
    return PaperPlanExecutor(session_factory=sf, paper_service=paper_service)


def trail(sf, plan_id, *, step_no=None):
    clause = "AND step_no = :step" if step_no is not None else ""
    params = {"plan_id": plan_id, "step": step_no}
    return _rows(
        sf,
        f"SELECT step_no, event, paper_order_id, filled_quantity, refusal_reason "
        f"FROM public.strategy_plan_execution_events WHERE plan_id = :plan_id {clause} "
        f"ORDER BY created_at, step_no, id",
        params,
    )


def run(coro):
    return asyncio.run(coro)


def test_waiting_tick_cannot_undo_a_partial_or_full_close(disposable_db, paper_env):
    paper = _paper_service(disposable_db)
    repo = paper.repository
    tick = {"instrument_token": TOKEN, "last_price": PRICE + 1}

    def position():
        return repo.get_position(ACCOUNT, TOKEN, "MIS")

    def fill(side, quantity):
        result = run(paper.place_order(
            account_scope=ACCOUNT, attribution={},
            order_payload={"exchange": "NSE", "tradingsymbol": "RELIANCE", "product": "MIS",
                           "transaction_type": side, "quantity": quantity, "order_type": "MARKET", "variety": "regular"},
        ))
        assert result["status"] == "filled"

    fill("BUY", 2)
    for remaining in (1, 0):
        # The tick listed the old position just before a fill took the account lock.
        listed = position()
        fill("SELL", 1)
        settled = position()
        assert settled.net_quantity == remaining
        paper_env.reset_mock()
        with patch.object(repo, "list_open_positions_for_instrument", return_value=[listed]):
            run(paper.process_tick(tick))
            paper_env.assert_not_called()
        assert position() == settled

    fill("SELL", 2)
    run(paper.process_tick(tick))
    assert position().unrealized_pnl == Decimal("-2")


# ---------------------------------------------------------------------------
# 1. schema: head, prior-head upgrade, insert-only trigger
# ---------------------------------------------------------------------------


def test_head_and_plan_execution_schema_shape(disposable_db):
    version = _scalar(disposable_db, "SELECT version_num FROM public.alembic_version")
    assert version >= HEAD  # monotonic: never an exact pin

    columns = {row[0] for row in _rows(disposable_db, "SELECT column_name FROM information_schema.columns WHERE table_name = 'strategy_plan_execution_events'")}
    assert {
        "id", "plan_id", "step_no", "event", "paper_order_id", "filled_quantity",
        "refusal_reason", "actor_id", "detail", "created_at",
    } <= columns

    triggers = {
        row[0]
        for row in _rows(
            disposable_db,
            "SELECT tgname FROM pg_trigger WHERE tgname = 'trg_strategy_plan_execution_events_immutable'",
        )
    }
    assert triggers == {"trg_strategy_plan_execution_events_immutable"}


def test_upgrade_from_prior_head_creates_the_trail_and_widens_the_vocabulary(prior_head_db):
    _upgrade(prior_head_db, "head")
    engine = create_engine(prior_head_db, pool_pre_ping=True)
    try:
        sf = sessionmaker(bind=engine)

        def _constraint(name):
            return _scalar(
                sf,
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = :name",
                {"name": name},
            )

        assert "intent_bundle" in (_constraint("ck_plans_plan_kind") or "")
        assert "intent_bundle" in (_constraint("ck_plans_target_kind") or "")
        assert (
            _scalar(sf, "SELECT COUNT(*) FROM public.strategy_plan_execution_events") == 0
        )
        assert _scalar(sf, "SELECT version_num FROM public.alembic_version") >= HEAD
    finally:
        engine.dispose()


def test_execution_event_trail_is_insert_only(disposable_db):
    seed_strategy(disposable_db)
    gen, _ = seed_catalog(disposable_db)
    store, result = submit_plan(disposable_db)
    plan_id = result["plan"]["plan_id"]
    _exec(
        disposable_db,
        "INSERT INTO public.strategy_plan_execution_events "
        "(plan_id, step_no, event, actor_id) VALUES (:plan_id, 1, 'no_op', :owner)",
        {"plan_id": plan_id, "owner": OWNER},
    )
    assert trail(disposable_db, plan_id)[0][1] == "no_op"

    with pytest.raises(Exception) as update_exc:
        _exec(
            disposable_db,
            "UPDATE public.strategy_plan_execution_events SET event = 'filled' WHERE plan_id = :plan_id",
            {"plan_id": plan_id},
        )
    assert "append-only" in str(update_exc.value)
    with pytest.raises(Exception) as delete_exc:
        _exec(
            disposable_db,
            "DELETE FROM public.strategy_plan_execution_events WHERE plan_id = :plan_id",
            {"plan_id": plan_id},
        )
    assert "append-only" in str(delete_exc.value)


# ---------------------------------------------------------------------------
# 2. refusals, by name
# ---------------------------------------------------------------------------


def _prepared(sf, *, target_quantity=10, environment="paper"):
    seed_strategy(sf)
    seed_catalog(sf)
    seed_run_binding(sf, env=environment)
    _, result = submit_plan(sf, target_quantity=target_quantity)
    return result["plan"]


def test_refusal_without_a_reservation_is_named(disposable_db, paper_env):
    plan = _prepared(disposable_db)
    executor = build_executor(disposable_db, _paper_service(disposable_db))
    with pytest.raises(ExecutionRefusal) as ctx:
        run(executor.execute(plan, actor=OWNER))
    assert ctx.value.reason_code == "RESERVATION_REQUIRED"
    rows = trail(disposable_db, plan["plan_id"])
    assert [row[1] for row in rows] == ["rejected"]
    assert rows[0][4] == "RESERVATION_REQUIRED"


def test_refusal_of_an_expired_reservation_is_named(disposable_db, paper_env):
    plan = _prepared(disposable_db)
    ledger, reservation = admit_and_reserve(disposable_db, plan, valid_seconds=-1)
    executor = build_executor(disposable_db, _paper_service(disposable_db))
    with pytest.raises(ExecutionRefusal) as ctx:
        run(executor.execute(plan, actor=OWNER))
    assert ctx.value.reason_code == "RESERVATION_EXPIRED"


def test_paper_executor_refuses_a_live_run_binding(disposable_db, paper_env):
    plan = _prepared(disposable_db, environment="live")
    _, reservation = admit_and_reserve(
        disposable_db, plan, environment="live", allocation=100000.0
    )
    assert reservation["status"] == "active"
    executor = build_executor(disposable_db, _paper_service(disposable_db))
    with pytest.raises(ExecutionRefusal) as ctx:
        run(executor.execute(plan, actor=OWNER))
    assert ctx.value.reason_code == "ACCOUNT_SCOPE_MISMATCH"
    assert ctx.value.detail["binding_environment"] == "live"
    assert _scalar(disposable_db, "SELECT count(*) FROM public.paper_orders") == 0


def test_refusal_of_a_futures_leg_is_named_at_validation(disposable_db):
    """Unknown leg kinds never freeze into a plan: LEG_KIND_UNSUPPORTED is
    terminal at validation, so no executor can ever misread one."""
    seed_strategy(disposable_db)
    seed_catalog(disposable_db, instrument_type="FUT")
    seed_run_binding(disposable_db)
    store, result = submit_plan(
        disposable_db,
        target_kind="intent_bundle",
        legs=[
            {
                "instrument_token": TOKEN, "exchange": "NSE", "tradingsymbol": "RELIANCE",
                "product": "CNC", "target_quantity": 10, "reference_price": PRICE,
            }
        ],
    )
    assert result["status"] == "refused"
    assert result["plan"] is None
    assert result["refusal"]["rejection_reason"] == "LEG_KIND_UNSUPPORTED"


def test_refusal_of_a_second_execution_is_named(disposable_db, paper_env):
    plan = _prepared(disposable_db)
    ledger, reservation = admit_and_reserve(disposable_db, plan, allocation=100000.0)
    executor = build_executor(disposable_db, _paper_service(disposable_db))
    first = run(executor.execute(plan, actor=OWNER))
    assert first["status"] == "filled"
    with pytest.raises(ExecutionRefusal) as ctx:
        run(executor.execute(plan, actor=OWNER))
    assert ctx.value.reason_code == "PLAN_ALREADY_EXECUTED"


# ---------------------------------------------------------------------------
# 3. the acceptance test and its proofs
# ---------------------------------------------------------------------------


def test_end_to_end_proposal_to_attributed_settlement_evidence(disposable_db, paper_env):
    """THE acceptance (D-1): proposal → plan → admission/reservation → execute →
    paper fills → G1 projection shows the strategy's paper book → reservation
    consumed → settlement assessment recorded."""
    plan = _prepared(disposable_db)
    ledger, reservation = admit_and_reserve(disposable_db, plan, allocation=100000.0)

    executor = build_executor(disposable_db, _paper_service(disposable_db))
    result = run(executor.execute(plan, actor=OWNER))
    assert result["status"] == "filled"
    (step,) = result["steps"]
    assert step["event"] == "filled"
    assert step["filled_quantity"] == 10

    # The paper runtime produced durable facts carrying the BOUND run's
    # attribution and the plan/reservation/step refs.
    order = _rows(
        disposable_db,
        "SELECT order_id, status, quantity, metadata_json ->> 'strategy_run_id', "
        "metadata_json ->> 'plan_id', metadata_json ->> 'reservation_id' "
        "FROM public.paper_orders WHERE account_scope = :account",
        {"account": ACCOUNT},
    )
    assert len(order) == 1
    order_id, status, quantity, meta_run, meta_plan, meta_reservation = order[0]
    assert str(status) == "filled"
    assert int(quantity) == 10
    assert meta_run == RUN_ID
    assert meta_plan == plan["plan_id"]
    assert meta_reservation == reservation["reservation_id"]
    trade_count = _scalar(
        disposable_db,
        "SELECT COUNT(*) FROM public.paper_trades WHERE account_scope = :account AND order_id = :oid",
        {"account": ACCOUNT, "oid": order_id},
    )
    assert trade_count == 1

    # The trail: submitted → filled (append-only facts).
    rows = trail(disposable_db, plan["plan_id"])
    assert [(row[0], row[1]) for row in rows] == [(1, "submitted"), (1, "filled")]
    assert rows[1][2] == order_id
    assert rows[1][3] == 10

    # The fill CONSUMED the reservation with the plan/order refs (D-4).
    consumed = ledger.get(reservation["reservation_id"])
    assert consumed["status"] == "consumed"
    events = [row["event"] for row in ledger.events(reservation["reservation_id"])]
    assert events == ["created", "consumed"]

    # The barrier observed the work (D-5).
    barrier_rows = _rows(
        disposable_db,
        "SELECT event, ref FROM public.strategy_execution_barrier_events "
        "WHERE account_id = :account AND strategy_id = :sid AND execution_environment = 'paper' "
        "ORDER BY version",
        {"account": ACCOUNT, "sid": STRATEGY},
    )
    assert [row[0] for row in barrier_rows] == ["work_created", "work_resolved"]
    assert barrier_rows[0][1] == f"plan:{plan['plan_id']}:step:1"

    # The book is published before the first owner read, without a manual fold.
    service = StrategyAttributionService(SqlAttributionStore(session_factory=disposable_db))
    positions = run(service.open_positions(
        account_id=ACCOUNT, strategy_id=STRATEGY, execution_environment="paper"
    ))
    assert [(p["execution_environment"], p["net_quantity"]) for p in positions] == [("paper", 10)]
    for _ in range(2):
        report = run(service.publish(
            account_id=ACCOUNT, strategy_id=STRATEGY, execution_environment="paper"
        ))
        assert report["folded_facts"] == 1
        assert report["projection_version"] == positions[0]["projection_version"]
    positions = run(service.open_positions(
        account_id=ACCOUNT, strategy_id=STRATEGY, execution_environment="paper"
    ))
    assert [(p["execution_environment"], p["net_quantity"]) for p in positions] == [("paper", 10)]

    # A settlement assessment is recordable against the executed book.
    assessment = SettlementService(session_factory=disposable_db).assess(
        account_id=ACCOUNT, strategy_id=STRATEGY, execution_environment="paper"
    )
    assert assessment["account_id"] == ACCOUNT
    assert assessment["barrier_version"] == 2
    latest = SettlementService(session_factory=disposable_db).latest_assessment(
        account_id=ACCOUNT, strategy_id=STRATEGY, execution_environment="paper"
    )
    assert latest["assessment_id"] == assessment["assessment_id"]
    assert latest["stale"] is False


def test_publication_failure_and_delayed_fill_recovered_without_resubmission(disposable_db, paper_env, monkeypatch):
    from backend.strategies.attribution import PaperProjectionPending
    from backend.strategies.execution_dispatcher import HostedExecutionDispatcher

    sf = disposable_db
    monkeypatch.setenv("PAPER_PARTIAL_FILL_RATIO", "0.5")
    plan = _prepared(sf)
    admit_and_reserve(sf, plan, allocation=100000.0)
    book = StrategyAttributionService(SqlAttributionStore(session_factory=sf))
    scope = dict(account_id=ACCOUNT, strategy_id=STRATEGY, execution_environment="paper")
    with patch("backend.strategies.attribution.publish_book_now", side_effect=RuntimeError("interrupted")):
        result = run(build_executor(sf, _paper_service(sf)).execute(plan, actor=OWNER))
    assert result["steps"][0]["event"] == "partially_filled"
    with pytest.raises(PaperProjectionPending):
        run(book.open_positions(**scope))
    assert run(book.open_positions(**{**scope, "execution_environment": "live"})) == []
    _, second = submit_plan(sf, evaluation_id="eval-2")
    with pytest.raises(ExecutionRefusal, match="PAPER_HOLDINGS_UPDATING"):
        run(build_executor(sf, _paper_service(sf)).execute(second["plan"], actor=OWNER))

    dispatcher = HostedExecutionDispatcher(sf, enabled=lambda: True)
    assert run(dispatcher.poll_once())["paper_books_rebuilt"] == 1
    assert [p["net_quantity"] for p in run(book.open_positions(**scope))] == [5]
    # A fresh runtime receives the remaining fill after a restart.
    monkeypatch.setenv("PAPER_PARTIAL_FILL_RATIO", "1")
    paper = _paper_service(sf)
    for _ in range(2):
        run(paper.process_tick({"instrument_token": TOKEN, "last_price": PRICE}))
    assert run(dispatcher.poll_once())["paper_books_rebuilt"] == 1
    assert run(dispatcher.poll_once())["paper_books_rebuilt"] == 0
    assert [p["net_quantity"] for p in run(book.open_positions(**scope))] == [10]
    assert _rows(sf, "SELECT quantity, filled_quantity, pending_quantity FROM paper_orders") == [(10, 10, 0)]
    assert _rows(sf, "SELECT quantity FROM paper_trades") == [(5,), (5,)]
    cost = _scalar(sf, "SELECT (metadata_json->>'estimated_charges')::numeric FROM paper_orders")
    assert cost > 0
    assert _scalar(sf, "SELECT sum((metadata_json->>'estimated_charges')::numeric) FROM paper_trades") == cost


def test_rejected_paper_order_does_not_mark_a_book_for_publication(disposable_db, paper_env):
    sf = disposable_db
    plan = _prepared(sf)
    admit_and_reserve(sf, plan, allocation=100000.0)
    result = run(build_executor(sf, _paper_service(sf, starting_balance="1")).execute(plan, actor=OWNER))
    assert result["status"] == "rejected"
    assert _scalar(sf, "SELECT count(*) FROM paper_trades") == 0
    assert _scalar(sf, "SELECT count(*) FROM strategy_projection_state") == 0


def test_settled_assessment_goes_stale_when_new_work_appears(disposable_db, paper_env):
    plan = _prepared(disposable_db)
    ledger, reservation = admit_and_reserve(disposable_db, plan, allocation=100000.0)
    run(build_executor(disposable_db, _paper_service(disposable_db)).execute(plan, actor=OWNER))

    settlement = SettlementService(session_factory=disposable_db)
    assessment = settlement.assess(
        account_id=ACCOUNT, strategy_id=STRATEGY, execution_environment="paper"
    )
    assert assessment["stale"] is False

    # New work (a late-arriving order event on the same book) invalidates the
    # settled snapshot by version arithmetic — it is never rewritten fresh.
    ExecutionBarrier(session_factory=disposable_db).record_work_event(
        account_id=ACCOUNT, strategy_id=STRATEGY, execution_environment="paper",
        event="work_created", ref="fill:late-1",
    )
    latest = settlement.latest_assessment(
        account_id=ACCOUNT, strategy_id=STRATEGY, execution_environment="paper"
    )
    assert latest["overall"] == assessment["overall"]  # snapshot, not state
    assert latest["stale"] is True


@pytest.mark.parametrize("product", ["CNC", "MIS"])
@pytest.mark.parametrize("first_fill", [10, 5], ids=["settled", "partial"])
def test_invested_cnc_intent_bundle_can_rebalance(disposable_db, paper_env, monkeypatch, first_fill, product):
    from backend.strategies.plan_pipeline import PlanExecutionPipeline

    sf = disposable_db
    monkeypatch.setenv("PAPER_PARTIAL_FILL_RATIO", str(first_fill / 10))
    seed_strategy(sf)
    seed_catalog(sf)
    seed_run_binding(sf)
    service = AdmissionService(session_factory=sf)
    service.upsert_policy(
        strategy_id=STRATEGY, account_id=ACCOUNT, allocation_inr=15 * PRICE, updated_by=OWNER
    )

    def target(quantity):
        _, result = submit_plan(
            sf, evaluation_id=str(uuid.uuid4()), target_kind="intent_bundle",
            legs=[{
                "instrument_token": TOKEN, "exchange": "NSE", "tradingsymbol": "RELIANCE",
                "product": product, "target_quantity": quantity, "reference_price": PRICE,
            }],
        )
        return result["plan"]

    entry = target(10)
    ledger, reservation = admit_and_reserve(sf, entry)
    executor = build_executor(sf, _paper_service(sf))
    run(executor.execute(entry, actor=OWNER))
    status = ledger.get(reservation["reservation_id"])["status"]
    assert status == ("consumed" if first_fill == 10 else "renewed")
    attribution = StrategyAttributionService(SqlAttributionStore(session_factory=sf))
    positions = run(attribution.open_positions(account_id=ACCOUNT, strategy_id=STRATEGY, execution_environment="paper"))
    assert [p["net_quantity"] for p in positions] == [first_fill]

    second = target(first_fill + 5)
    verdict = service.evaluate(second, execution_environment="paper")
    assert verdict.detail["current_exposure_inr"] == first_fill * PRICE
    assert verdict.admitted, verdict.as_dict()
    assert verdict.detail["plan_requirement_inr"] == 5 * PRICE
    assert verdict.detail["projected_inr"] == 15 * PRICE
    above = service.evaluate(target(first_fill + 6), execution_environment="paper")
    assert above.refusal_reason == "ALLOCATION_EXCEEDED", above.as_dict()
    seed_hold_holder(
        sf, plan_id=str(second["plan_id"]), strategy_id=str(second["strategy_id"]),
        account_id=str(second["account_id"]), execution_environment="paper", owner_id=OWNER,
    )
    held = PlanExecutionPipeline(session_factory=sf).reserve(second, environment="paper", actor=OWNER)
    assert held["reserved_notional_inr"] == 5 * PRICE


def test_capacity_after_consumption_cannot_double_spend(disposable_db, paper_env):
    plan = _prepared(disposable_db)
    ledger, reservation = admit_and_reserve(disposable_db, plan, allocation=15000.0)
    # Before publication, even a direct ledger claim must count the full
    # consumption. After publication the book itself carries the exposure.
    with patch("backend.strategies.attribution.publish_book_now", side_effect=RuntimeError("offline")):
        run(build_executor(disposable_db, _paper_service(disposable_db)).execute(plan, actor=OWNER))
    assert ledger.for_plan(plan["plan_id"])["status"] == "consumed"
    assert ledger.held_notional(account_id=ACCOUNT) == 15000.0
    _, second = submit_plan(disposable_db, evaluation_id="eval-2", target_quantity=20)
    with pytest.raises(CapacityExceeded):
        ReservationLedger(session_factory=disposable_db).claim(
            ClaimRequest(
                plan_id=str(second["plan"]["plan_id"]),
                strategy_id=STRATEGY,
                account_id=ACCOUNT,
                evaluation_id="eval-2",
                execution_environment="paper",
                requirement_inr=15000.0,
                valid_until=datetime.now(timezone.utc) + timedelta(seconds=600),
                allocation_inr=15000.0,
                actor_id=OWNER,
            )
        )
    from backend.strategies.execution_dispatcher import HostedExecutionDispatcher

    assert run(HostedExecutionDispatcher(disposable_db, enabled=lambda: True).poll_once())["paper_books_rebuilt"] == 1
    admission = AdmissionService(disposable_db, market_session_provider=lambda *_: {"open": True})
    verdict = admission.evaluate(second["plan"], execution_environment="paper")
    assert verdict.refusal_reason == "ALLOCATION_EXCEEDED", verdict.as_dict()
    assert (
        _scalar(
            disposable_db,
            "SELECT COUNT(*) FROM public.hosted_execution_requests "
            "WHERE account_id = :account AND hold_status <> 'none'",
            {"account": ACCOUNT},
        )
        == 1
    )


def test_concurrent_execute_yields_exactly_one_submission(disposable_db, paper_env):
    plan = _prepared(disposable_db)
    ledger, reservation = admit_and_reserve(disposable_db, plan, allocation=100000.0)
    executor = build_executor(disposable_db, _paper_service(disposable_db))

    start = threading.Barrier(2)
    results = {}
    errors = []

    def attempt(tag):
        try:
            start.wait(timeout=20)
            results[tag] = run(executor.execute(plan, actor=OWNER))
        except Exception as exc:  # noqa: BLE001 - the loser's refusal IS the proof
            errors.append(exc)

    threads = [threading.Thread(target=attempt, args=(tag,)) for tag in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not [e for e in errors if not isinstance(e, ExecutionRefusal)], errors

    refusals = [e for e in errors if isinstance(e, ExecutionRefusal)]
    assert len(refusals) == 1
    assert refusals[0].reason_code == "PLAN_ALREADY_EXECUTED"
    filled = [r for r in results.values() if r.get("status") == "filled"]
    assert len(filled) == 1

    # Exactly ONE submission event, exactly ONE filled outcome, ONE order.
    submissions = _scalar(
        disposable_db,
        "SELECT COUNT(*) FROM public.strategy_plan_execution_events "
        "WHERE plan_id = :plan_id AND event = 'submitted'",
        {"plan_id": plan["plan_id"]},
    )
    assert submissions == 1
    assert _scalar(
        disposable_db,
        "SELECT COUNT(*) FROM public.paper_orders WHERE account_scope = :account",
        {"account": ACCOUNT},
    ) == 1
    assert _scalar(
        disposable_db,
        "SELECT COUNT(*) FROM public.hosted_execution_request_hold_events WHERE request_id = :rid AND event = 'consumed'",
        {"rid": reservation["reservation_id"]},
    ) == 1


# ---------------------------------------------------------------------------
# 4. MCX commodity futures: a selector entry, then the existing roll flow
# ---------------------------------------------------------------------------

#: A fake MCX GOLD complex: two listed months, one lot each.
GOLD_LOT = 100
GOLD_PRICE = 7250.0
GOLD_NEAR_TOKEN = 640001
GOLD_NEXT_TOKEN = 640002
GOLD_NEAR_SYMBOL = "GOLD26OCTFUT"
GOLD_NEXT_SYMBOL = "GOLD26NOVFUT"


class _GoldCatalog:
    """The paper runtime's instrument lookup for the two fake MCX contracts."""

    SYMBOLS = {
        GOLD_NEAR_SYMBOL: GOLD_NEAR_TOKEN,
        GOLD_NEXT_SYMBOL: GOLD_NEXT_TOKEN,
    }

    def get_instrument_by_exchange_symbol(self, exchange, tradingsymbol):
        token = self.SYMBOLS.get(str(tradingsymbol or "").upper())
        if token is None:
            return None
        return {
            "instrument_token": token,
            "exchange": exchange,
            "tradingsymbol": tradingsymbol,
            "lot_size": GOLD_LOT,
            "instrument_type": "FUT",
            "last_price": GOLD_PRICE,
        }


def seed_gold_catalog(sf):
    """One published generation with two active MCX GOLD futures months.

    The fake equivalent of what the instrument catalog publishes for MCX, so the
    selector resolves through the same pinned read a real deployment would use.
    Returns ``{tradingsymbol: instrument_id}`` (ids are real UUIDs).
    """
    gen = str(uuid.uuid4())
    instruments = {}
    _exec(
        sf,
        "INSERT INTO public.instrument_catalog_generations (id, status, published_at) "
        "VALUES (:gen, 'published', '2024-01-01T00:00:00+00:00')",
        {"gen": gen},
    )
    for symbol, token, expiry in (
        (GOLD_NEAR_SYMBOL, GOLD_NEAR_TOKEN, "2026-10-05"),
        (GOLD_NEXT_SYMBOL, GOLD_NEXT_TOKEN, "2026-11-05"),
    ):
        instrument = str(uuid.uuid4())
        instruments[symbol] = instrument
        _exec(
            sf,
            "INSERT INTO public.instrument_catalog_records "
            "(instrument_id, identity_key, public_key, exchange, tradingsymbol, instrument_type, "
            " underlying, expiry, lot_size, lifecycle_status, current_generation_id) "
            "VALUES (:iid, :ikey, :pkey, 'MCX', :symbol, 'FUT', 'GOLD', :expiry, :lot, "
            " 'active', :gen)",
            {
                "iid": instrument,
                "ikey": f"MCX:{symbol}:{instrument}",
                "pkey": f"MCX:{symbol}",
                "symbol": symbol,
                "expiry": expiry,
                "lot": GOLD_LOT,
                "gen": gen,
            },
        )
        _exec(
            sf,
            "INSERT INTO public.instrument_broker_mappings "
            "(instrument_id, broker, broker_exchange, broker_symbol, broker_token, "
            " valid_from_generation, is_current) "
            "VALUES (:iid, 'kite', 'MCX', :symbol, :token, :gen, true)",
            {"iid": instrument, "symbol": symbol, "token": token, "gen": gen},
        )
    return instruments


def submit_gold_futures(
    sf,
    *,
    evaluation_id,
    selector=None,
    instrument_token=None,
    tradingsymbol=None,
    lots=1,
    side="BUY",
    roll=None,
    reference_price=GOLD_PRICE,
):
    """One real hosted submission for a GOLD futures plan, by selector or token."""
    payload = {
        "catalog_generation": PinnedCatalogRead(sf).pin(),
        "product": "NRML",
        "lots": lots,
        "side": side,
        "reference_price": reference_price,
        "exchange": "MCX",
    }
    if selector is not None:
        payload.update({"underlying": "GOLD", "expiry": selector})
    else:
        payload.update({"instrument_token": instrument_token, "tradingsymbol": tradingsymbol})
    if roll is not None:
        payload["roll"] = roll
    store = ProposalStore(session_factory=sf)
    return store, store.submit(
        ProposalSubmission(
            strategy_id=STRATEGY,
            account_id=ACCOUNT,
            evaluation_id=evaluation_id,
            evaluation_kind="run_now",
            strategy_run_id=RUN_ID,
            target_kind="target_futures",
            payload=payload,
        )
    )


def test_gold_mcx_selector_entry_then_the_roll_flow_moves_to_the_next_month(
    disposable_db, paper_env
):
    """The commodity end to end: selector entry, then the existing roll flow.

    Nothing here is MCX-specific beyond the fake catalog rows and the selector:
    the entry freezes the near month, the roll acquires the next month before it
    releases the old contract's close, and completion is proven flat rather than
    assumed.
    """
    from backend.strategies.attribution import (
        SqlAttributionStore,
        StrategyAttributionService,
    )
    from backend.strategies.rolls import RollStateMachine

    seed_strategy(disposable_db)
    instruments = seed_gold_catalog(disposable_db)
    near_id = instruments[GOLD_NEAR_SYMBOL]
    next_id = instruments[GOLD_NEXT_SYMBOL]
    seed_run_binding(disposable_db)
    machine = RollStateMachine(session_factory=disposable_db)

    def attributed(instrument_id):
        return machine.attributed_quantity(
            strategy_id=STRATEGY, account_id=ACCOUNT, instrument_id=instrument_id
        )

    def fold():
        run(
            StrategyAttributionService(
                SqlAttributionStore(session_factory=disposable_db)
            ).publish(
                account_id=ACCOUNT, strategy_id=STRATEGY, execution_environment="paper"
            )
        )

    store, submitted = submit_gold_futures(
        disposable_db, evaluation_id="eval-gold-entry", selector="near"
    )
    assert submitted["status"] == "validated", submitted
    entry = store.get_plan(submitted["plan"]["plan_id"])
    entry_leg = entry["resolved_plan"]["legs"][0]
    assert entry_leg["instrument_id"] == near_id
    assert entry_leg["tradingsymbol"] == GOLD_NEAR_SYMBOL
    assert entry_leg["expiry"] == "2026-10-05"
    assert entry_leg["lot_size"] == GOLD_LOT
    assert entry_leg["quantity"] == GOLD_LOT
    assert entry["resolved_plan"]["contract_selector"]["expiry"] == "near"

    executor = build_executor(
        disposable_db,
        _paper_service(
            disposable_db,
            catalog=_GoldCatalog(),
            price=GOLD_PRICE,
            starting_balance="5000000",
        ),
    )
    admit_and_reserve(
        disposable_db, entry, allocation=5_000_000.0, evaluation_id="eval-gold-entry"
    )
    assert run(executor.execute(entry, actor=OWNER))["status"] == "filled"
    fold()
    assert attributed(near_id) == GOLD_LOT
    assert attributed(next_id) == 0

    # 2. The replacement is ACQUIRED first, and its plan names the held peer.
    store, submitted = submit_gold_futures(
        disposable_db,
        evaluation_id="eval-gold-roll-open",
        selector="next",
        roll={
            "role": "open_new",
            "peer": {
                "instrument_token": GOLD_NEAR_TOKEN,
                "exchange": "MCX",
                "tradingsymbol": GOLD_NEAR_SYMBOL,
                "lots": 1,
                "side": "BUY",
                "reference_price": GOLD_PRICE,
            },
        },
    )
    assert submitted["status"] == "validated", submitted
    acquisition = store.get_plan(submitted["plan"]["plan_id"])
    assert acquisition["resolved_plan"]["legs"][0]["instrument_id"] == next_id
    assert acquisition["resolved_plan"]["old_legs"][0]["instrument_id"] == near_id

    roll = machine.create(
        strategy_id=STRATEGY,
        account_id=ACCOUNT,
        old_instrument_id=near_id,
        new_instrument_id=next_id,
        required_replacement_quantity=GOLD_LOT,
        old_coordinate={"product": "NRML"},
        new_coordinate={"product": "NRML"},
        plan_id=acquisition["plan_id"],
    )
    roll_id = roll["roll_id"]
    admit_and_reserve(
        disposable_db, acquisition, allocation=5_000_000.0,
        evaluation_id="eval-gold-roll-open",
    )
    assert run(executor.execute(acquisition, actor=OWNER))["status"] == "filled"

    # The executor recorded the roll's own replacement fill from the real paper
    # order, so the proof is this roll's evidence rather than a caller's number.
    assert machine.replacement_filled_quantity(roll_id) == GOLD_LOT
    assert machine.prove_filled(roll_id)["state"] == "releasing_old"

    # 3. Only now may the old contract's close be released - and executed.
    assert machine.release_close(roll_id)["state"] == "releasing_old"
    store, submitted = submit_gold_futures(
        disposable_db,
        evaluation_id="eval-gold-roll-close",
        instrument_token=GOLD_NEAR_TOKEN,
        tradingsymbol=GOLD_NEAR_SYMBOL,
        side="SELL",
        # A close is an ABSOLUTE FLAT: the flat target is what sizes the close
        # from the attributed book, so it names no lot count of its own.
        lots=0,
        roll={
            "role": "close_old",
            "roll_id": roll_id,
            "peer": {
                "instrument_token": GOLD_NEXT_TOKEN,
                "exchange": "MCX",
                "tradingsymbol": GOLD_NEXT_SYMBOL,
                "lots": 1,
                "side": "BUY",
                "reference_price": GOLD_PRICE,
            },
        },
    )
    assert submitted["status"] == "validated", submitted
    close = store.get_plan(submitted["plan"]["plan_id"])
    close_leg = close["resolved_plan"]["legs"][0]
    assert (close_leg["instrument_id"], close_leg["signed_quantity"]) == (
        near_id,
        0,
    )

    admit_and_reserve(
        disposable_db, close, allocation=5_000_000.0, evaluation_id="eval-gold-roll-close"
    )
    assert run(executor.execute(close, actor=OWNER))["status"] == "filled"
    fold()

    # The strategy now holds the NEXT month and nothing on the old one, which is
    # what lets the roll complete on proven flatness.
    assert attributed(near_id) == 0
    assert attributed(next_id) == GOLD_LOT
    assert machine.mark_old_flat(roll_id)["state"] == "completed"
    # The ordered trail: the close is released only after the replacement fill is
    # proven, and the roll completes only on a proven-flat old book.
    events = [row["event"] for row in machine.events(roll_id)]
    for expected in (
        "created",
        "replacement_filled",
        "fill_proven",
        "close_released",
        "old_flat",
        "completed",
    ):
        assert expected in events, events
    assert events.index("replacement_filled") < events.index("fill_proven")
    assert events.index("fill_proven") < events.index("close_released")
    assert events.index("close_released") < events.index("old_flat")
    assert events[-1] == "completed"
    # Two paper orders on the old month (entry, close), one on the new one.
    assert (
        _scalar(
            disposable_db,
            "SELECT COUNT(*) FROM public.paper_orders WHERE account_scope = :account",
            {"account": ACCOUNT},
        )
        == 3
    )


@pytest.fixture()
def interval_schedule(disposable_db, monkeypatch):
    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository
    from backend.api.services import hosted_lifecycle
    from backend.broker_api.market.exchange_calendar import CSV_SCHEMA_VERSION, import_calendar_csv
    from backend.journaling.repository import JournalRepository
    from backend.journaling.service import JournalService
    from backend.strategies import market_session, repository, scheduling, service
    from fastapi import FastAPI
    from tests.support.hosted_fakes import make_request

    sf = disposable_db
    opening = datetime(2026, 12, 9, 9, 20, tzinfo=market_session.IST)
    clock = [opening - timedelta(minutes=1)]
    from backend.api.routers import worker_shared
    from backend.api.services import hosted_attempt

    for module in (repository, scheduling, hosted_lifecycle, worker_shared):
        monkeypatch.setattr(module, "_utcnow", lambda: clock[0].astimezone(timezone.utc))
    monkeypatch.setattr(hosted_attempt, "_now", lambda: clock[0].astimezone(timezone.utc))
    monkeypatch.setattr(market_session, "_CALENDAR_DAYS", {})
    monkeypatch.setattr("backend.app.database.get_db_connection", sf.kw["bind"].raw_connection)
    alerts = []
    monkeypatch.setattr(scheduling, "alert_owner_nowait", lambda **kwargs: alerts.append(kwargs["key"]))
    conn = sf.kw["bind"].raw_connection()
    try:
        import_calendar_csv(
            conn, "session_date,session_type,opens_at,closes_at,verified\n"
            "2026-12-09,REGULAR,09:15,15:30,true\n2026-12-10,HOLIDAY,,,true\n"
            "2026-12-11,SPECIAL,09:25,09:40,true\n2026-12-12,SPECIAL,09:20,09:31,true\n",
            exchange="NSE", segment="CM", source_reference="controlled test sessions",
            official_source_document_sha256="a" * 64, parser_version=CSV_SCHEMA_VERSION, actor=OWNER,
            reason="interval test", apply=True,
        )
    finally:
        conn.close()
    repo = repository.SqlAlchemyStrategyRepository(sf)
    strategy = repo.create_strategy(
        owner_id=OWNER, name="Interval", description=None, execution_mode="paper", job_kind="finite",
        account_scope=ACCOUNT, max_duration_s=3600, progress_deadline_s=60, stale_exit_policy="none",
    )
    version = repo.create_version(
        strategy_id=strategy.id, source="def main(ctx):\n    pass\n", source_sha256="a" * 64,
        parameters_schema={}, capabilities_snapshot=service.build_capabilities_snapshot(trade=True),
        created_by=OWNER,
    )
    schedule = repo.save_schedule(
        strategy_id=strategy.id, version_id=version.id, owner_id=OWNER, job_kind="finite",
        execution_mode="paper", schedule_kind="interval", at_time="09:20", window_end="15:10",
        interval_minutes=5,
    )
    app = FastAPI()
    worker = SqlAlchemyAlgoWorkerRepository(session_factory=sf)
    app.state.algo_worker_repository = worker
    app.state.strategies_session_factory = sf
    app.state.journal_service = JournalService(JournalRepository(session_factory=sf))
    request = make_request(app)
    scheduler = scheduling.ScheduleScheduler(sf, job_submitter=scheduling.HostedJobSubmitter(sf))

    def tick(moment, *, restart=False):
        nonlocal scheduler
        clock[0] = moment
        if restart:
            scheduler = scheduling.ScheduleScheduler(sf, job_submitter=scheduling.HostedJobSubmitter(sf))
        outcome = scheduler.tick(now=moment)
        assert outcome["errors"] == []
        return outcome

    def claim(job):
        return repo.claim_job(job.id, lease_owner="test-supervisor", expected_lease_epoch=0,
                              expected_attempt=1, lease_until=clock[0] + timedelta(hours=1))

    def prepare(job):
        assert claim(job) is not None
        return run(hosted_lifecycle.prepare_launch(
            request, strategy_repo=repo, worker_repo=worker, job_id=job.id,
            lease_owner="test-supervisor", lease_epoch=1, attempt=1,
        ))

    def release(job, exit_code=0):
        assert repo.report_process_cleanup(job.id, state="confirmed", actor="test-supervisor", expected_attempt=1)
        return run(hosted_lifecycle.release(
            strategy_repo=repo, worker_repo=worker, job_id=job.id, lease_owner="test-supervisor",
            lease_epoch=1, attempt=1, completion="exited", exit_code=exit_code, session_factory=sf,
        ))

    return opening, tick, claim, prepare, release, repo.get_job_by_occurrence_key, repo, schedule, alerts


def test_interval_full_day_and_duplicate_tick(interval_schedule, disposable_db):
    opening, tick, _, prepare, release, job, repo, schedule, _ = interval_schedule
    keys = []
    for number in range(71):
        moment = opening + timedelta(minutes=5 * number)
        (key,) = tick(moment)["fired"]
        keys.append(key)
        assert tick(moment + timedelta(seconds=5))["fired"] == []
        queued = job(key)
        prepare(queued)
        closed = release(queued)
        assert closed["replacement_blocked"] is False, closed
    assert len(set(keys)) == 71
    assert job(keys[0]).identity_json["evaluation_id"] == f"sched:{schedule.id}:2026-12-09T09:20"
    assert job(keys[-1]).identity_json["evaluation_id"] == f"sched:{schedule.id}:2026-12-09T15:10"
    assert tick(opening.replace(hour=15, minute=11))["fired"] == []
    assert _scalar(disposable_db, "SELECT COUNT(*) FROM public.strategy_jobs") == 71
    assert len(repo.list_schedule_occurrences(schedule.id, limit=100)) == 71


def test_interval_overlap_restart_failure_and_missed_alert(interval_schedule):
    opening, tick, claim, prepare, release, job, repo, schedule, alerts = interval_schedule
    (first,) = tick(opening)["fired"]
    queued = job(first)
    prepare(queued)
    for number in (1, 2, 3):
        assert len(tick(opening + timedelta(minutes=number * 5))["skipped"]) == 1
    assert [row["skip_reason"] for row in repo.list_schedule_occurrences(schedule.id, limit=3)] == ["overlap_skipped"] * 3
    assert len(alerts) == 1
    assert not release(queued, exit_code=7)["replacement_blocked"]
    resumed = tick(opening + timedelta(minutes=35), restart=True)
    assert len(resumed["fired"]) == 1 and len(resumed["skipped"]) == 3
    assert len(alerts) == 2
    old = job(resumed["fired"][0])
    after_expiry = tick(opening + timedelta(minutes=40))
    assert len(after_expiry["fired"]) == 1
    assert claim(old) is None
    successor = job(after_expiry["fired"][0])
    prepare(successor)
    assert not release(successor)["replacement_blocked"]
    assert len(alerts) == 2


def test_interval_verified_calendar_and_daily_identity(interval_schedule):
    from backend.api.routers.strategies import _schedule_mapping
    from backend.strategies.scheduling import ScheduleScheduler, next_occurrence

    start, tick, _, _, _, job, repo, schedule, _ = interval_schedule
    holiday = start + timedelta(days=1)
    assert tick(holiday)["fired"] == []
    following = next_occurrence(_schedule_mapping(schedule), now=holiday)
    assert following.due_at == start + timedelta(days=2, minutes=5)
    early_close = start + timedelta(days=2, minutes=20)
    result = tick(early_close)
    assert result["fired"] == [] and len(result["skipped"]) == 3
    assert next_occurrence(_schedule_mapping(schedule), now=early_close).due_at == start + timedelta(days=3)
    (key,) = tick(start + timedelta(days=3))["fired"]
    assert repo.stop_queued_job(job(key).id, owner_id=OWNER, expected_attempt=1, actor=OWNER)

    repo.save_schedule(
        strategy_id=schedule.strategy_id, version_id=schedule.version_id, owner_id=OWNER,
        job_kind="finite", execution_mode="paper", schedule_kind="daily", at_time="09:30",
    )
    due = ScheduleScheduler.due_occurrences(_schedule_mapping(repo.get_schedule(schedule.strategy_id)), now=start + timedelta(minutes=10))
    assert due[-1].evaluation_id == f"sched:{schedule.id}:2026-12-09"
    assert tick(start + timedelta(minutes=10))["fired"] == [due[-1].occurrence_key]
    assert job(due[-1].occurrence_key).identity_json["evaluation_id"] == due[-1].evaluation_id


def test_portfolio_worker_exits_before_approval_and_first_overview_has_all_fills(
    interval_schedule, disposable_db, paper_env,
):
    from backend.journaling.repositories.strategy_trades import load_strategy_evidence
    from backend.platform.owner_views import practice_holdings
    from backend.strategies.execution_requests import ExecutionRequestService
    from backend.strategies.plan_pipeline import PlanExecutionPipeline

    sf = disposable_db
    start, tick, _, prepare, release, job, repo, schedule, _ = interval_schedule
    (key,) = tick(start)["fired"]
    queued = job(key)
    launch = prepare(queued)
    current = repo.get_job_by_id(queued.id)
    gen, revision = str(uuid.uuid4()), str(uuid.uuid4())
    symbols = {f"STOCK{i}": TOKEN + i for i in range(15)}
    _exec(sf, """
        INSERT INTO instrument_catalog_generations (id, status, published_at) VALUES (:gen, 'published', now());
        WITH stocks AS (
            INSERT INTO instrument_catalog_records (instrument_id, identity_key, public_key, exchange,
                   tradingsymbol, instrument_type, lot_size, lifecycle_status, current_generation_id)
            SELECT gen_random_uuid(), 'NSE:' || symbol, 'NSE:' || symbol, 'NSE',
                   symbol, 'EQ', 1, 'active', :gen FROM unnest(:symbols) AS symbol
            RETURNING instrument_id, tradingsymbol
        )
        INSERT INTO instrument_broker_mappings (instrument_id, broker, broker_exchange, broker_symbol,
            broker_token, valid_from_generation, is_current)
        SELECT instrument_id, 'kite', 'NSE', tradingsymbol,
               :token + CAST(substr(tradingsymbol, 6) AS int), :gen, true FROM stocks;
        INSERT INTO universes (id, owner_id, name, kind) VALUES (:uid, :owner, 'Portfolio', 'explicit');
        INSERT INTO universe_revisions (id, universe_id, revision, members, member_count, source_generation)
        VALUES (:rid, :uid, 1, :symbols, 15, :gen)
    """, dict(gen=gen, uid=str(uuid.uuid4()), owner=OWNER, rid=revision, symbols=list(symbols), token=TOKEN))

    class Catalog:
        def get_instrument_by_exchange_symbol(self, exchange, tradingsymbol):
            return dict(instrument_token=symbols[tradingsymbol], exchange=exchange, tradingsymbol=tradingsymbol,
                        lot_size=1, instrument_type="EQ", last_price=PRICE)

    admission = AdmissionService(sf, market_session_provider=lambda *_: {"open": True})
    admission.upsert_policy(strategy_id=schedule.strategy_id, account_id=ACCOUNT, allocation_inr=100000, updated_by=OWNER)
    requests = ExecutionRequestService(sf, pipeline=PlanExecutionPipeline(
        sf, admission_service=admission,
        paper_executor_factory=lambda: build_executor(sf, _paper_service(sf, catalog=Catalog())),
    ))
    proposed = ProposalStore(session_factory=sf).submit(ProposalSubmission(
        strategy_id=current.strategy_id, account_id=ACCOUNT, evaluation_id=current.identity_json["evaluation_id"],
        evaluation_kind="scheduled_occurrence", job_id=current.id, strategy_run_id=launch["run_id"],
        target_kind="target_weights", payload=dict(
            universe_revision_id=revision, target_weights=dict.fromkeys(symbols, 0.05),
            reference_prices=dict.fromkeys(symbols, PRICE),
        ),
    ))
    assert proposed["status"] == "validated", proposed
    # The worker produced the plan. A request still pending at release
    # prevents a clean exit, so delivery here follows a proven clean exit.
    released = release(current)
    assert not released["replacement_blocked"], released
    current = repo.get_job_by_id(queued.id)
    initial_version = _scalar(sf, "SELECT max(projection_version) FROM strategy_projection_state") or 0
    requested = requests.create_for_job(
        job=current, plan_id=proposed["plan"]["plan_id"], idempotency_key="portfolio", now=start,
    )["request"]
    approval = requests.approve(
        requested["request_id"], owner_id=OWNER, strategy_id=schedule.strategy_id, actor=OWNER, now=start,
    )
    assert approval["approved"], (released, approval["request"]["refusal_code"])
    (claimed,) = requests.claim_next(now=start, paper_only=True)
    result = run(requests.dispatch(claimed["request_id"], claim_id=claimed["dispatch_claim_id"], now=start))
    assert result["status"] == "executed", (result["refusal_code"], result["refusal_detail"])
    with sf() as db:
        strategy = repo.get_strategy(OWNER, schedule.strategy_id)
        overview = practice_holdings(db, strategy)
        read_at = db.scalar(text("SELECT clock_timestamp()"))
        (evidence,) = load_strategy_evidence(db, environment="paper", cutoff=read_at,
                                             owner=OWNER, strategy_id=schedule.strategy_id)
    assert set(overview["marks"]) == {f"NSE:{s}" for s in symbols}
    assert sorted((f["symbol"], f["quantity"], f["price"]) for f in evidence[4]) == [
        (s, 3, PRICE) for s in sorted(symbols)
    ]
    rows = _rows(sf, """
        SELECT p.tradingsymbol, p.net_quantity, a.average_price, o.placed_at, t.trade_timestamp,
               state.last_rebuild_at, state.projection_version
        FROM strategy_position_projection p
        JOIN strategy_projection_state state USING (account_id, strategy_id, execution_environment)
        JOIN paper_positions a ON a.account_scope=p.account_id AND a.instrument_token=p.instrument_token
        JOIN paper_trades t ON t.account_scope=p.account_id AND t.instrument_token=p.instrument_token
        JOIN paper_orders o ON o.account_scope=t.account_scope AND o.order_id=t.order_id
        ORDER BY p.tradingsymbol
    """)
    assert [tuple(r[:3]) for r in rows] == [(s, 3, PRICE) for s in sorted(symbols)]
    assert all(placed <= filled <= published <= read_at and version == initial_version + 1
               for _, _, _, placed, filled, published, version in rows)


@pytest.mark.parametrize("partial", [False, True], ids=["settled", "pending-fill"])
def test_interval_buys_and_sells_through_paper_requests(interval_schedule, disposable_db, paper_env, monkeypatch, partial):
    from backend.api.routers.worker_proposals import _require_bound_evaluation
    from backend.api.schemas.proposals import ProposalSubmitRequest
    from backend.strategies.execution_requests import ExecutionRequestService
    from backend.strategies.plan_pipeline import PlanExecutionPipeline
    from fastapi import HTTPException

    start, tick, _, prepare, release, job, repo, schedule, _ = interval_schedule
    sf = disposable_db
    generation, _ = seed_catalog(sf)
    admission = AdmissionService(sf, market_session_provider=lambda *_: {"open": True})
    admission.upsert_policy(strategy_id=schedule.strategy_id, account_id=ACCOUNT, allocation_inr=10000, updated_by=OWNER)
    pipeline = PlanExecutionPipeline(
        sf, admission_service=admission,
        paper_executor_factory=lambda: build_executor(sf, _paper_service(sf)),
    )
    requests = ExecutionRequestService(sf, pipeline=pipeline)
    store = ProposalStore(session_factory=sf)
    attribution = StrategyAttributionService(SqlAttributionStore(session_factory=sf))
    if partial:
        monkeypatch.setenv("PAPER_PARTIAL_FILL_RATIO", "0.5")
    for index, target in enumerate((2,) if partial else (1, 0, 1)):
        moment = start + timedelta(minutes=index * 5)
        (key,) = tick(moment)["fired"]
        queued = job(key)
        launch = prepare(queued)
        current = repo.get_job_by_id(queued.id)
        payload = ProposalSubmitRequest(
            evaluation_id=current.identity_json["evaluation_id"], evaluation_kind="scheduled_occurrence",
            strategy_run_id=launch["run_id"], strategy_id=current.strategy_id, account_scope=ACCOUNT,
            target_kind="single_instrument",
            payload=dict(catalog_generation=generation, instrument_token=TOKEN, exchange="NSE",
                         tradingsymbol="RELIANCE", product="MIS", target_quantity=target, reference_price=PRICE),
        )
        _require_bound_evaluation(payload, current)
        with pytest.raises(HTTPException, match="EVALUATION_IDENTITY_MISMATCH"):
            _require_bound_evaluation(payload.model_copy(update={"evaluation_id": f"sched:{schedule.id}:2026-12-09"}), current)
        submission = ProposalSubmission(
            strategy_id=current.strategy_id, account_id=ACCOUNT, evaluation_id=payload.evaluation_id,
            evaluation_kind=payload.evaluation_kind, job_id=current.id, strategy_run_id=launch["run_id"],
            target_kind=payload.target_kind, payload=payload.payload,
        )
        proposed = store.submit(submission)
        assert proposed["status"] == "validated", proposed
        assert store.submit(submission)["idempotent"]
        plan_id = proposed["plan"]["plan_id"]
        requested = requests.create_for_job(job=current, plan_id=plan_id, idempotency_key="one-decision", now=moment)["request"]
        if index == 2:
            assert release(current)["replacement_blocked"]
            assert len(tick(moment + timedelta(minutes=5))["fired"]) == 1
            assert requests.get(requested["request_id"])["refusal_code"] == "HOSTED_INTERVAL_SLOT_EXPIRED"
            break
        assert requests.approve(
            requested["request_id"], owner_id=OWNER, strategy_id=schedule.strategy_id, actor=OWNER, now=moment,
        )["approved"]
        (claimed,) = requests.claim_next(now=moment, paper_only=True)
        result = run(requests.dispatch(claimed["request_id"], claim_id=claimed["dispatch_claim_id"], now=moment))
        if partial:
            assert [step["event"] for step in result["execution_detail"]["result"]["steps"]] == ["partially_filled"]
        else:
            assert result["status"] == "executed", (result["refusal_code"], result["refusal_detail"])
        positions = run(attribution.open_positions(
            account_id=ACCOUNT, strategy_id=schedule.strategy_id, execution_environment="paper",
        ))
        assert sum(position["net_quantity"] for position in positions) == (1 if partial else target)
        closed = release(current)
        if partial:
            assert closed["replacement_blocked"]
            assert len(tick(moment + timedelta(minutes=5))["skipped"]) == 1
            return
        assert not closed["replacement_blocked"], closed

    assert sorted(_rows(sf, "SELECT transaction_type, quantity FROM public.paper_trades")) == [("buy", 1), ("sell", 1)]


def test_clean_interval_completion_does_not_look_like_a_stale_worker(interval_schedule, disposable_db):
    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository
    from backend.api.services.protection_runtime import _heartbeat_age

    start, tick, _, prepare, release, job, _, schedule, _ = interval_schedule
    sf = disposable_db
    _exec(sf, "UPDATE hosted_strategies SET stale_exit_policy='exit_on_worker_stale' WHERE id=:id",
          {"id": schedule.strategy_id})
    (key,) = tick(start)["fired"]
    queued = job(key)
    launch = prepare(queued)
    worker = SqlAlchemyAlgoWorkerRepository(session_factory=sf)
    params = {"run": launch["run_id"], "at": start - timedelta(minutes=5)}
    _exec(sf, "UPDATE algo_worker_tokens SET last_heartbeat_at=:at WHERE token_id="
              "(SELECT token_id FROM algo_worker_runs WHERE strategy_run_id=:run)", params)
    _exec(sf, "UPDATE algo_worker_runs SET last_heartbeat_at=:at WHERE strategy_run_id=:run", params)
    assert _heartbeat_age(run(worker.get_run(launch["run_id"]))["last_heartbeat_at"], start) == 300

    # A held generic book keeps the predecessor protecting it, without
    # reusing the child's token clock.
    _, instrument = seed_catalog(sf)
    attribution = StrategyAttributionService(SqlAttributionStore(session_factory=sf))
    attribution.publish_now(account_id=ACCOUNT, strategy_id=schedule.strategy_id, execution_environment="paper")
    _exec(sf, """
        INSERT INTO strategy_position_projection
          (account_id, strategy_id, execution_environment, identity_kind, identity_key,
           canonical_instrument_id, instrument_token, exchange, tradingsymbol, product, net_quantity, projection_version)
        VALUES (:account, :strategy, 'paper', 'canonical', :instrument,
                CAST(:instrument AS uuid), :token, 'NSE', 'RELIANCE', 'MIS', 1, 1)
    """, {"account": ACCOUNT, "strategy": schedule.strategy_id, "instrument": instrument, "token": TOKEN})
    released = release(queued)
    assert not released["replacement_blocked"], released
    (protected,) = run(worker.list_protection_enabled_runs())
    assert protected["strategy_run_id"] == launch["run_id"]
    assert _heartbeat_age(protected["last_heartbeat_at"], start + timedelta(minutes=5)) is None


def test_interval_downgrade_preserves_history_and_disables_schedule(interval_schedule, disposable_db, monkeypatch):
    start, tick, _, _, _, _, _, schedule, _ = interval_schedule
    assert len(tick(start)["fired"]) == 1
    url = disposable_db.kw["bind"].url.render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", url)
    command.downgrade(Config("backend/alembic.ini"), "20261209_000064")
    assert _rows(
        disposable_db, "SELECT schedule_kind, enabled FROM hosted_strategy_schedules WHERE id=:id",
        {"id": schedule.id},
    ) == [("daily", False)]
    assert _scalar(disposable_db, "SELECT status FROM strategy_jobs") == "stopped"
    assert _scalar(disposable_db, "SELECT COUNT(*) FROM strategy_schedule_occurrences") == 1


def _seed_paper_chain(sf, chain):
    generation = str(uuid.uuid4())
    _exec(sf, "INSERT INTO public.instrument_catalog_generations (id, status, published_at) "
              "VALUES (:gen, 'published', NOW())", {"gen": generation})
    for symbol, (token, strike, kind) in chain.symbols.items():
        params = {
            "iid": str(uuid.uuid4()), "symbol": symbol, "key": f"NFO:{symbol}",
            "gen": generation, "kind": kind, "strike": strike, "token": token,
            "expiry": chain.expiry_by_symbol[symbol],
        }
        _exec(sf, """
            INSERT INTO public.instrument_catalog_records
                (instrument_id, identity_key, public_key, exchange, tradingsymbol, instrument_type,
                 underlying, option_type, strike, expiry, lot_size, lifecycle_status, current_generation_id)
            VALUES (:iid, :key, :key, 'NFO', :symbol, :kind, 'NIFTY', :kind, :strike, :expiry, 10, 'active', :gen)
        """, params)
        _exec(sf, """
            INSERT INTO public.instrument_broker_mappings
                (instrument_id, broker, broker_exchange, broker_symbol, broker_token, valid_from_generation, is_current)
            VALUES (:iid, 'kite', 'NFO', :symbol, :token, :gen, true)
        """, params)


@pytest.mark.parametrize(("structure", "mark_move", "trigger", "exits"), [
    ("bull_call_spread", 1, "premium_stop", {"premium_stop_pct": 20, "time_exit": None}),
    ("iron_condor", 1, "stop_loss", None),
    ("short_straddle", 9, "stop_loss", None),
    ("iron_condor", -1, "profit_target", None),
    ("iron_condor", 1, "max_loss_inr", {"max_loss_inr": 40, "time_exit": None}),
])
def test_ready_made_protection_closes_paper_shorts_first(
    disposable_db, paper_env, monkeypatch, structure, mark_move, trigger, exits,
):
    from types import SimpleNamespace

    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository
    from backend.api.services.protection_runtime import WorkerProtectionRuntime, submit_worker_protection_structure_exit
    from backend.options.execution.durable_store import DurableOptionRunStore
    from backend.options.market.service import OptionsMarketService
    from backend.options.strategy.ready_made import ReadyMadeRequest, build_ready_made
    from backend.strategies.models import HostedStrategy, HostedStrategyVersion, StrategyJob
    from tests.support.ready_made_chain import ReadyMadeChain

    sf = disposable_db
    chain = ReadyMadeChain()
    market = OptionsMarketService(chain)
    seed_strategy(sf)
    seed_run_binding(sf)
    _seed_paper_chain(sf, chain)

    preview = build_ready_made(market, ReadyMadeRequest(
        structure=structure, wing_width=1, lots=2, target_inr=35 if trigger == "profit_target" else None, exits=exits,
    ))
    with sf.begin() as session:
        session.add(HostedStrategy(
            id=STRATEGY, owner_id=OWNER, name="Ready-made options", template_id=f"hosted:{STRATEGY}",
            default_account_scope=ACCOUNT, max_duration_s=180, progress_deadline_s=60, stale_exit_policy="none",
        ))
        session.flush()
        session.add(HostedStrategyVersion(
            id="options-version", strategy_id=STRATEGY, version=1, source="def main(ctx): pass",
            source_sha256="options-source", risk_policy=preview["risk_policy"], created_by=OWNER,
        ))
        session.flush()
        session.add(StrategyJob(
            id="options-job", strategy_id=STRATEGY, version_id="options-version", owner_id=OWNER,
            account_scope=ACCOUNT, job_kind="finite", execution_mode="paper", status="running",
            run_id=RUN_ID, max_duration_s=180, progress_deadline_s=60,
        ))
    store = ProposalStore(session_factory=sf, option_market_reader=lambda: market)
    proposed = store.submit(ProposalSubmission(
        strategy_id=STRATEGY, account_id=ACCOUNT, evaluation_id="eval-1", evaluation_kind="run_now",
        strategy_run_id=RUN_ID, target_kind="option_structure", payload=preview["payload"],
    ))
    assert proposed["plan"], proposed
    plan = proposed["plan"]
    preview_policy = preview["payload"]["protection_policy"]
    resolved_policy = plan["resolved_plan"]["protection_policy"]
    assert resolved_policy["rules"] == preview_policy["rules"]
    if exits is None:
        assert preview["rules"] == [
            {**rule, "unit": "inr", "distance_now": abs(rule["threshold"]), "inr_at_trigger": rule["threshold"]}
            for rule in preview_policy["rules"]
        ]
    else:
        assert resolved_policy["exits"] == preview_policy["exits"] == preview["exits"]
        assert {key: resolved_policy["exits"][key] for key in exits} == exits
    assert [(leg["tradingsymbol"], leg["quantity"]) for leg in plan["resolved_plan"]["legs"]] == [
        (leg["symbol"], leg["quantity"]) for leg in preview["legs"]
    ]
    admit_and_reserve(sf, plan, allocation=1_000_000)

    for leg in preview["legs"]:
        if leg["side"] == "SELL":
            chain.prices[chain.symbols[leg["symbol"]][0]] += 0.5
    paper = _paper_service(sf, catalog=chain, starting_balance="1000000")
    paper.market_data_runtime = chain
    result = run(build_executor(sf, paper).execute(plan, actor=OWNER))
    assert result["status"] == "filled", result
    _exec(sf, "UPDATE public.algo_worker_runs SET status = 'closed' WHERE strategy_run_id = :run",
          {"run": RUN_ID})

    if structure == "short_straddle":
        place_paper = paper.place_order

        async def lose_receipt(**kwargs):
            await place_paper(**kwargs)
            raise TimeoutError("Paper receipt lost after fill")

        monkeypatch.setattr(paper, "place_order", lose_receipt)

    option_run_id = _scalar(sf, "SELECT option_run_id FROM public.strategy_plan_option_runs")
    option_runs = DurableOptionRunStore(session_factory=sf)
    entered = option_runs.get_run(option_run_id)
    assert entered.status == "entered"
    assert entered.protection["protection_policy"] == resolved_policy
    repo = SqlAlchemyAlgoWorkerRepository(session_factory=sf)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        algo_worker_repository=repo, paper_runtime_service=paper,
    )))

    async def token_for_leg(_exchange, symbol):
        return chain.symbols[symbol][0]

    async def spot_token(_underlying, _exchange):
        return 1

    async def unexpected(*args, **kwargs):
        pytest.fail("Protection must use the paper structure exit and never the broker or whole-book exit")

    async def ignore_event(*args):
        pass

    def no_broker(*args):
        pytest.fail("Paper protection must never obtain a live broker session")

    monkeypatch.setattr("backend.api.routers.worker_shared._load_live_kite_for_account", no_broker)
    monkeypatch.setattr("backend.api.services.protection_runtime.publish_event", ignore_event)
    monkeypatch.setattr("backend.api.services.protection_runtime.alert_owner_nowait", lambda **_: None)

    def runtime_for_book():
        return WorkerProtectionRuntime(
            repo=repo, pnl_loader=unexpected, exit_submitter=unexpected,
            structure_exit_submitter=lambda worker, state: submit_worker_protection_structure_exit(request, worker, state),
            option_run_store=option_runs, index_tick_loader=chain.get_tick, option_tick_loader=chain.get_tick,
            index_token_resolver=spot_token, option_token_resolver=token_for_leg, now_fn=lambda: chain.now,
        )

    runtime = runtime_for_book()

    def exit_orders():
        return _rows(sf, """
            SELECT tradingsymbol, transaction_type, quantity, status
              FROM public.paper_orders
             WHERE account_scope = :account AND metadata_json->>'source' = 'backend_protection'
             ORDER BY placed_at, order_id
        """, {"account": ACCOUNT})

    assert run(runtime.evaluate_once()) == {"evaluated": 1, "triggered": 0, "errors": 0}
    assert not exit_orders()
    for leg in preview["legs"]:
        if leg["side"] == "SELL":
            token = chain.symbols[leg["symbol"]][0]
            chain.prices[token] += mark_move
    chain.now += timedelta(seconds=3)
    output = run(runtime.evaluate_once())
    assert output == {"evaluated": 1, "triggered": 1, "errors": 0}, run(repo.get_run(RUN_ID))["runtime_state"]
    worker = run(repo.get_run(RUN_ID))
    protection = worker["runtime_state"]["backend_protection_state"]
    assert protection["triggered_rule"] == f"option:{trigger}"
    expected_shorts = 1 if structure == "bull_call_spread" else 2
    assert protection["details"]["option_metrics"]["strategy_mtm"] == -20 * expected_shorts * mark_move
    if structure == "short_straddle":
        assert len(protection["structure_exit"]["order_ids"]) == 2
    shorts = [leg["symbol"] for leg in preview["legs"] if leg["side"] == "SELL"]
    hedges = [leg["symbol"] for leg in preview["legs"] if leg["side"] == "BUY"]
    assert len(shorts) == expected_shorts
    assert sorted(exit_orders()) == sorted((symbol, "buy", 20, "filled") for symbol in shorts)

    if structure == "bull_call_spread":
        # The strategy process is closed. Rebuild protection between the two stages.
        assert len(hedges) == 1
        runtime = runtime_for_book()
    for _ in range(4):
        chain.now += timedelta(seconds=3)
        assert run(runtime.evaluate_once())["errors"] == 0
    orders = exit_orders()
    assert {row[0] for row in orders[:len(shorts)]} == set(shorts)
    assert sorted(orders[len(shorts):]) == sorted((symbol, "sell", 20, "filled") for symbol in hedges)
    assert len(orders) == len(preview["legs"])
    assert option_runs.get_run(option_run_id).status == "exited"
    assert run(paper.list_positions(ACCOUNT, only_open=True)) == []

    attribution = StrategyAttributionService(SqlAttributionStore(session_factory=sf))
    run(attribution.publish(account_id=ACCOUNT, strategy_id=STRATEGY, execution_environment="paper"))
    assert run(attribution.open_positions(account_id=ACCOUNT, strategy_id=STRATEGY, execution_environment="paper")) == []
    assert run(runtime.evaluate_once()) == {"evaluated": 0, "triggered": 0, "errors": 0}
    assert exit_orders() == orders


@pytest.mark.parametrize("scenario", [
    "hold-through-three", "later-sell", "partial-sell", "trailing", "race", "stop-before-dispatch",
    "squareoff", "failed-squareoff", "early-close", "worker-died", "add-and-replace",
])
def test_interval_mis_standing_protection(interval_schedule, disposable_db, paper_env, monkeypatch, scenario):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository
    from backend.api.routers import worker_protection
    from backend.api.schemas.worker import WorkerProtectionPatchRequest
    from backend.api.services import protection_runtime
    from backend.strategies.execution_requests import ExecutionRequestService
    from backend.strategies.plan_pipeline import PlanExecutionPipeline
    from fastapi import FastAPI
    from starlette.requests import Request

    start, tick, _, prepare, release, job, repo, schedule, _ = interval_schedule
    sf = disposable_db
    generation, _ = seed_catalog(sf)
    paper = _paper_service(sf)
    worker = SqlAlchemyAlgoWorkerRepository(session_factory=sf)
    app = FastAPI()
    app.state.algo_worker_repository = worker
    app.state.strategies_session_factory = sf
    app.state.paper_runtime_service = paper
    runtime_request = SimpleNamespace(app=app, headers={})
    monkeypatch.setattr(worker_protection, "publish_event", AsyncMock())
    monkeypatch.setattr(protection_runtime, "publish_event", AsyncMock())
    monkeypatch.setattr(protection_runtime, "alert_owner_nowait", lambda **_: None)
    if scenario in ("worker-died", "hold-through-three"):
        _exec(sf, "UPDATE hosted_strategies SET stale_exit_policy='exit_on_worker_stale' WHERE id=:id",
              {"id": schedule.strategy_id})
    if scenario == "early-close":
        start += timedelta(days=2, minutes=5)

    admission = AdmissionService(sf, market_session_provider=lambda *_: {"open": True})
    admission.upsert_policy(strategy_id=schedule.strategy_id, account_id=ACCOUNT, allocation_inr=15000, updated_by=OWNER)
    pipeline = PlanExecutionPipeline(sf, admission_service=admission, paper_executor_factory=lambda: build_executor(sf, paper))
    requests = ExecutionRequestService(sf, pipeline=pipeline)
    store = ProposalStore(session_factory=sf)
    clock = [start]

    def runtime():
        return protection_runtime.WorkerProtectionRuntime(
            worker,
            lambda row: protection_runtime.load_worker_run_pnl_for_protection(runtime_request, row),
            lambda row, state: protection_runtime.submit_worker_protection_exit(runtime_request, row, state),
            now_fn=lambda: clock[0], squareoff_schedule={"NSE:MIS": "15:20"},
        )

    def launch(offset):
        clock[0] = start + timedelta(minutes=offset)
        (key,) = tick(clock[0])["fired"]
        queued = job(key)
        config = prepare(queued)
        active = repo.get_job_by_id(queued.id)
        _exec(sf, "UPDATE algo_worker_runs SET last_heartbeat_at=:at WHERE strategy_run_id=:run",
              {"at": clock[0], "run": active.run_id})
        return active, config

    def set_stop(config, **rules):
        request = Request({"type": "http", "app": app, "headers": [
            (b"authorization", ("Bearer " + config["worker_token"]).encode()),
            (b"x-worker-session-nonce", config["session_nonce"].encode()),
        ]})
        payload = WorkerProtectionPatchRequest(backend_protection={
            "enabled": True,
            "positions": [{"instrument_token": TOKEN, "product": "MIS", "side": "BUY",
                           "entry_price": PRICE, "quantity": 1, **rules}],
        })
        return run(worker_protection.patch_worker_run_protection(request, config["run_id"], payload))

    def claim_trade(current, target, *, claim=True):
        plan = store.submit(ProposalSubmission(
            strategy_id=schedule.strategy_id, account_id=ACCOUNT, strategy_run_id=current.run_id,
            evaluation_id=current.identity_json["evaluation_id"], evaluation_kind="scheduled_occurrence",
            job_id=current.id, target_kind="single_instrument",
            payload={"catalog_generation": generation, "instrument_token": TOKEN, "exchange": "NSE",
                     "tradingsymbol": "RELIANCE", "product": "MIS", "target_quantity": target, "reference_price": PRICE},
        ))
        assert plan["status"] == "validated", plan
        created = requests.create_for_job(job=current, plan_id=plan["plan"]["plan_id"],
                                          idempotency_key="mis-decision", now=clock[0])["request"]
        assert requests.approve(created["request_id"], owner_id=OWNER, strategy_id=schedule.strategy_id,
                                actor=OWNER, now=clock[0])["approved"]
        if claim:
            (claimed,) = requests.claim_next(now=clock[0], paper_only=True)
            return claimed
        return created

    async def dispatch(claimed):
        return await requests.dispatch(claimed["request_id"], claim_id=claimed["dispatch_claim_id"], now=clock[0])

    first, config = launch(0)
    set_stop(config, **({"trailing_stoploss_pct": 5} if scenario == "trailing" else {"stoploss_pct": 5}))
    quantity = 2 if scenario == "partial-sell" else 1
    assert run(dispatch(claim_trade(first, quantity)))["status"] == "executed"
    evaluator = runtime()
    if scenario == "trailing":
        paper.market_data_runtime.last_price = PRICE * 1.1
    assert run(evaluator.evaluate_once()) == {"evaluated": 1, "triggered": 0, "errors": 0}
    if scenario == "worker-died":
        clock[0] += timedelta(minutes=1)
        _exec(sf, "UPDATE algo_worker_runs SET last_heartbeat_at=:at WHERE strategy_run_id=:run",
              {"at": clock[0] - timedelta(minutes=3), "run": first.run_id})
    else:
        assert not release(first)["replacement_blocked"]

    if scenario in ("hold-through-three", "trailing"):
        for offset in (5, 10):
            current, config = launch(offset)
            current_run = run(worker.get_run(current.run_id))
            assert current_run["runtime_state"]["backend_protection"]["positions"][0]["instrument_token"] == TOKEN
            if scenario == "trailing":
                state = current_run["runtime_state"]["backend_protection_state"]
                assert state["position_states"][f"token:{TOKEN}:MIS"]["best_price"] == pytest.approx(PRICE * 1.1)
                set_stop(config, trailing_stoploss_pct=5)
            assert not release(current)["replacement_blocked"]
        evaluator = runtime()
        clock[0] += timedelta(minutes=2)
        assert run(evaluator.evaluate_once())["triggered"] == 0
        clock[0] += timedelta(minutes=1)
    elif scenario == "add-and-replace":
        current, config = launch(5)
        set_stop(config, stoploss_pct=8)
        assert run(dispatch(claim_trade(current, 2)))["status"] == "executed"
        assert not release(current)["replacement_blocked"]
        current, _ = launch(10)
        current_run = run(worker.get_run(current.run_id))
        assert current_run["runtime_state"]["backend_protection"]["positions"][0]["stoploss_pct"] == 8
        paper.market_data_runtime.last_price = PRICE * 0.94
        assert run(evaluator.evaluate_once())["triggered"] == 0
        assert not release(current)["replacement_blocked"]
    elif scenario in ("later-sell", "partial-sell", "race"):
        current, _ = launch(5)
        claimed = claim_trade(current, 1 if scenario == "partial-sell" else 0)
        if scenario == "race":
            import asyncio

            async def compete():
                original = paper.place_order
                sending, proceed = asyncio.Event(), asyncio.Event()

                async def pause_sell(**kwargs):
                    sending.set()
                    await proceed.wait()
                    return await original(**kwargs)

                monkeypatch.setattr(paper, "place_order", pause_sell)
                selling = asyncio.create_task(dispatch(claimed))
                await asyncio.wait_for(sending.wait(), 3)
                paper.market_data_runtime.last_price = PRICE * 0.9
                try:
                    outcome = await evaluator.evaluate_once()
                    assert (outcome["triggered"], outcome["errors"]) == (0, 0)
                finally:
                    proceed.set()
                    assert (await selling)["status"] == "executed"
                assert (await evaluator.evaluate_once())["triggered"] == 1

            run(compete())
        else:
            assert run(dispatch(claimed))["status"] == "executed"
        assert not release(current)["replacement_blocked"]
        if scenario == "later-sell":
            assert run(worker.get_run(current.run_id))["status"] == "closed"
            current, _ = launch(10)
            assert not run(worker.get_run(current.run_id))["runtime_state"].get("backend_protection")
            assert not release(current)["replacement_blocked"]
    elif scenario == "stop-before-dispatch":
        current, _ = launch(5)
        created = claim_trade(current, 0, claim=False)
        paper.market_data_runtime.last_price = PRICE * 0.9
        assert run(evaluator.evaluate_once())["triggered"] == 1
        assert requests.claim_next(now=clock[0], paper_only=True) == []
        assert _scalar(sf, "SELECT status FROM hosted_execution_requests WHERE request_id=:id",
                       {"id": created["request_id"]}) == "refused"
    elif scenario == "failed-squareoff":
        current, _ = launch(5)
        assert not release(current, exit_code=7)["replacement_blocked"]
    elif scenario == "squareoff":
        current, _ = launch(350)
        assert not release(current)["replacement_blocked"]

    if scenario in ("squareoff", "failed-squareoff"):
        clock[0] = start.replace(hour=15, minute=20)
        evaluator = runtime()
    elif scenario == "early-close":
        clock[0] = start.replace(hour=9, minute=30)
    elif scenario == "trailing":
        paper.market_data_runtime.last_price = PRICE * 1.04
    elif scenario != "worker-died":
        paper.market_data_runtime.last_price = PRICE * 0.9
    outcome = run(evaluator.evaluate_once())
    assert outcome["errors"] == 0, outcome
    assert outcome["triggered"] == (0 if scenario in ("later-sell", "race", "stop-before-dispatch") else 1), outcome
    assert run(evaluator.evaluate_once())["triggered"] == 0
    assert not run(paper.list_positions(ACCOUNT, only_open=True))
    trades = _rows(sf, "SELECT transaction_type, quantity FROM paper_trades")
    assert sum(qty if side == "buy" else -qty for side, qty in trades) == 0
    assert len(trades) == (3 if scenario in ("partial-sell", "add-and-replace") else 2)


@pytest.mark.parametrize("exit_race", [False, True], ids=["reentry-roll", "exit-before-dispatch"])
def test_scale_out_reentry_uses_filled_paper_book_and_persisted_session(disposable_db, paper_env, monkeypatch, exit_race):
    """Distinct paper workers, one strategy checkpoint and a real attributed book."""
    from types import SimpleNamespace

    from backend.api.routers.worker_proposals import _decision_result, _submit_envelope
    from backend.api.routers.worker_protection import _paper_worker_run_pnl_snapshot
    from backend.options.market.service import OptionsMarketService
    from backend.options.strategy.ready_made import ReadyMadeRequest, build_ready_made
    from backend.strategies.execution_requests import ExecutionRequestService
    from backend.strategies.plan_pipeline import PlanExecutionPipeline
    from backend.strategies.execution_snapshot import OwnedWorkSnapshotService
    from backend.strategies.models import HostedStrategy, HostedStrategyVersion, StrategyJob
    from backend.strategies.session_decisions import Begin, Commit, SessionDecisions
    from examples.hosted_platform import options_scale_out as recipe
    from kite_algo_worker.hosted import ChildContext
    from tests.support.ready_made_chain import ReadyMadeChain

    sf = disposable_db
    chain = ReadyMadeChain()
    next_expiry = chain.add_next_expiry()
    seed_strategy(sf)
    _seed_paper_chain(sf, chain)
    market = OptionsMarketService(chain)
    store = ProposalStore(session_factory=sf, option_market_reader=lambda: market)
    paper = _paper_service(sf, catalog=chain, starting_balance="1000000")
    paper.market_data_runtime = chain
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(paper_runtime_service=paper)))
    book = OwnedWorkSnapshotService(sf)
    admission = AdmissionService(sf, market_session_provider=lambda *_: {"open": True})
    admission.upsert_policy(strategy_id=STRATEGY, account_id=ACCOUNT, allocation_inr=1_000_000, updated_by=OWNER)
    requests = ExecutionRequestService(sf, pipeline=PlanExecutionPipeline(
        sf, admission_service=admission, paper_executor_factory=lambda: build_executor(sf, paper),
    ))
    scope = dict(strategy_id=STRATEGY, account_id=ACCOUNT, execution_environment="paper")
    clock = [chain.now.astimezone(recipe.IST).replace(hour=10, minute=0, second=0)]
    monkeypatch.setattr(recipe, "datetime", SimpleNamespace(now=lambda tz: clock[0].astimezone(tz)))

    def preview(data):
        return build_ready_made(market, ReadyMadeRequest.model_validate(data), now=chain.now)

    with sf.begin() as session:
        session.add(HostedStrategy(
            id=STRATEGY, owner_id=OWNER, name="Scale out", template_id=f"hosted:{STRATEGY}",
            default_account_scope=ACCOUNT, max_duration_s=3600, progress_deadline_s=60, stale_exit_policy="none",
        ))
        session.flush()
        session.add(HostedStrategyVersion(
            id="version", strategy_id=STRATEGY, version=1, source="def main(ctx): pass",
            source_sha256="scale-out", risk_policy=preview({"structure": "bull_call_spread"})["risk_policy"],
            created_by=OWNER,
        ))

    def worker(run_id):
        seed_run_binding(sf, run_id=run_id)
        day = clock[0].date().isoformat()
        occurrence = f"schedule:{day}"
        identity = dict(schedule_id="schedule", session_date=day, occurrence_key=occurrence,
                        evaluation_kind="session_occurrence", evaluation_id=f"session:{occurrence}:0",
                        due_at=(chain.now - timedelta(minutes=10)).isoformat(),
                        stop_at=(chain.now + timedelta(hours=1)).isoformat())
        identity.update(opens_at=identity["due_at"], closes_at=identity["stop_at"])
        job = StrategyJob(id=f"job-{run_id}", strategy_id=STRATEGY, version_id="version", owner_id=OWNER,
                          account_scope=ACCOUNT, job_kind="continuous", execution_mode="paper", status="running",
                          occurrence_key=occurrence, identity_json=identity, token_id="tok-1", lease_owner="test",
                          lease_epoch=1, attempt=1, lease_until=chain.now + timedelta(hours=1),
                          run_id=run_id, max_duration_s=3600, progress_deadline_s=60)
        with sf.begin() as db:
            db.execute(text("""UPDATE algo_worker_tokens SET allowed_actions='["proposals:submit"]'
                               WHERE token_id='tok-1'"""))
            db.execute(text("""UPDATE algo_worker_runs SET worker_session_nonce='test', template_id=:template
                               WHERE strategy_run_id=:run_id"""), dict(template=f"hosted:{STRATEGY}", run_id=run_id))
            db.add(job)
            db.flush()
            db.expunge(job)

        def pnl(key):
            return run(_paper_worker_run_pnl_snapshot(request, dict(strategy_run_id=key, account_scope=ACCOUNT,
                                                                    execution_mode="paper")))

        ledger = SessionDecisions(sf, job, "tok-1", "test")
        client = SimpleNamespace(options=SimpleNamespace(preview_strategy=preview), get_run_pnl=pnl,
                                 decision_checkpoint=lambda *_args, **kw: ledger.checkpoint())
        def request_execution(plan_id, *, idempotency_key):
            return requests.create_for_job(job=job, plan_id=plan_id, idempotency_key=idempotency_key)["request"]

        managed = SimpleNamespace(session_nonce="test", request_execution=request_execution,
                                  config=SimpleNamespace(account_scope=ACCOUNT, hosted_occurrence=identity),
                                  owned_work=lambda: book.snapshot(**scope, strategy_run_id=run_id, refresh_book=True))
        ctx = ChildContext(dict(enter_above=99, step_inr=10, max_entries=2, cooldown_seconds=86400 + 120,
                                expiry=chain.expiry), client, managed, None, f"hosted:{STRATEGY}", "paper", run_id)
        return ctx, ledger

    def evaluate(*, race=False):
        obs = recipe._observe(ctx, step=10, exit_at=clock[0].replace(hour=15, minute=10))
        assert obs is not None, (ctx.owned_work(), ledger.checkpoint())
        slot = obs["revision"]
        key = f"session:{ctx.session.date}:{slot}"
        claim = ledger.begin(Begin(strategy_run_id=ctx.run_id, trigger_key=key,
                                   snapshot={"input": obs}, watermark={"slot": slot}))
        result = recipe._decide(claim)
        row = ledger.commit(Commit(strategy_run_id=ctx.run_id, trigger_key=key, evaluation_id=claim.evaluation_id,
                                   revision=claim.revision, lease_epoch=claim.lease_epoch, **result))
        if row.status == "noop":
            return None
        delivered = ledger.deliver(row.evaluation_id, lambda body: _submit_envelope(store, body, scope, row.job_id))
        plan = delivered.proposal_result["plan"]
        assert plan, delivered.proposal_result
        decision = run(_decision_result(request, ledger, ctx.run, delivered))
        requested = ctx.request_decision_execution(decision)
        assert ctx.request_decision_execution(decision)["request_id"] == requested["request_id"]
        assert ctx.ready_book() is None
        approved = requests.approve(requested["request_id"], owner_id=OWNER, strategy_id=STRATEGY, actor=OWNER)
        assert approved["approved"], approved
        (claimed,) = requests.claim_next(paper_only=True)
        if race:
            from backend.options.execution.durable_store import DurableOptionRunStore
            from backend.options.execution.lifecycle import mark_exit_previewed, mark_exiting

            runs = DurableOptionRunStore(session_factory=sf)
            held = runs.get_run(row.proposal["payload"]["option_run_id"])
            assert runs.save_run_if_status(mark_exiting(mark_exit_previewed(held)), allowed_from=("entered",))
        receipt = run(requests.dispatch(claimed["request_id"], claim_id=claimed["dispatch_claim_id"]))
        if race:
            assert receipt["status"] == "refused" and receipt["refusal_code"] == "OPTION_RUN_STATE_CHANGED", receipt
            return None
        assert receipt["status"] == "executed", (receipt["refusal_code"], receipt["refusal_detail"])
        return row.proposal["payload"]

    ctx, ledger = worker(RUN_ID)
    entry = evaluate()
    assert entry["structure_units"] == 3
    if exit_race:
        ctx.params["roll_to_expiry"] = next_expiry
        assert evaluate(race=True) is None
        assert _scalar(sf, "SELECT count(*) FROM paper_orders") == 2
        assert ctx.owned_work()["option_runs"][0]["status"] == "exiting"
        return
    hedge = next(row["ce"] for row in chain.rows if row["strike"] == entry["legs"][0]["selection"]["strike"])
    hedge["ltp"] += 1
    chain.prices[hedge["token"]] = hedge["ltp"]
    for remaining in (2, 1):
        reduced = evaluate()
        assert reduced["structure_units"] == remaining and reduced["based_on_generation"] == 3 - remaining
    assert evaluate()["phase"] == "exit"
    assert evaluate() is None
    assert ledger.checkpoint()["state"]["completed"] == 3
    assert ctx.client.get_run_pnl(ctx.run_id)["totals"]["realized_pnl"] == 30

    def next_session(run_id):
        _exec(sf, "UPDATE strategy_jobs SET status='stopped' WHERE run_id=:run", {"run": ctx.run_id})
        _exec(sf, "UPDATE algo_worker_runs SET status='closed' WHERE strategy_run_id=:run", {"run": ctx.run_id})
        clock[0] += timedelta(days=1)
        return worker(run_id)

    ctx, ledger = next_session("second")
    assert ledger.checkpoint()["state"]["count"] == 1
    assert evaluate() is None
    chain.prices[1] = 98
    assert evaluate() is None
    chain.prices[1] = 100
    assert evaluate() is None  # a crossing during cooldown is consumed
    clock[0] += timedelta(minutes=2)
    assert evaluate() is None
    chain.prices[1] = 98
    assert evaluate() is None
    chain.prices[1] = 100
    assert evaluate()["structure_units"] == 3
    assert ledger.checkpoint()["state"]["count"] == 2
    assert sorted(row["status"] for row in ctx.owned_work()["option_runs"]) == ["entered", "exited"]
    ctx.params["roll_to_expiry"] = next_expiry
    roll = evaluate()
    assert roll["based_on_generation"] == 1 and roll["expiry"] == next_expiry
    held, = (r for r in ctx.owned_work()["option_runs"] if r["status"] == "entered")
    assert held["structure_generation"] == 2 and held["expiry"] == next_expiry
    assert {leg["expiry_key"] for leg in held["legs"]} == {next_expiry}
    assert evaluate() is None

    new_hedge = next(row["ce"] for row in chain.per_expiry[next_expiry]["rows"]
                     if row["strike"] == roll["legs"][0]["selection"]["strike"])
    new_hedge["ltp"] += 2
    chain.prices[new_hedge["token"]] = new_hedge["ltp"]
    assert evaluate()["phase"] == "exit"
    assert evaluate() is None
    assert not ctx.owned_work()["positions"]
    ctx, ledger = next_session("third")
    chain.prices[1] = 98
    assert evaluate() is None
    chain.prices[1] = 100
    assert evaluate() is None
    assert ledger.checkpoint()["state"]["count"] == 2
