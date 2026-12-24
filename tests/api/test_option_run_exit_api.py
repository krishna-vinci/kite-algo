"""B2.6b S2: the owner exit API for ONE option run.

Bounded ``httpx`` ASGI transport over a minimal app that mounts the strategies
router and the owner-actions router (no lifespan, no background tasks), in the
style of ``tests/api/test_strategy_owner_actions_api.py``. The run side is the
REAL durable option-run store (its compare-and-set, its durable stage claims and
``StagedStructureExit``), against ``public.`` tables created under the
established ATTACH fixture, so the SQL the production path runs is the SQL these
tests exercise. Only the broker boundary is fake: no test places a real order.

Pinned properties:

- a clean ``entered`` run admits ONE stage of the derived structure exit - the
  shorts only, the hedge withheld until its short is PROVEN closed - and the run
  is left ``exiting``, never ``exited`` on acceptance;
- each gate refuses by its own name before anything moves: an unresolved stage
  (``OPTION_PROTECTIVE_EXIT_UNRESOLVED``), an adjust that is not provably
  finished (``OPTION_RUN_ADJUST_IN_FLIGHT``), unexplained fills
  (``OPTION_RUN_EVIDENCE_AMBIGUOUS``), a stale digest
  (``OPTION_RUN_EXIT_EVIDENCE_CHANGED``) and a missing live boundary
  (``OPTION_OWNER_EXIT_LIVE_UNAVAILABLE``);
- an unknown / released protection owner does NOT block a risk-reducing exit,
  and an ACTIVE owner row names the run the stage is attributed to (B2.4);
- a flat run completes as ``exited``, and the exit stays owner-scoped.

The multi-stage continuation (a working stage is WAITING, and a proven short
closure admits the hedge release) needs the ordinary fill reads, so it lives in
``tests/integration/test_option_run_owner_exit_postgres.py`` with the race.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from sqlalchemy import create_engine, event, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.api.routers import strategies as strategies_router  # noqa: E402
from backend.api.routers import (  # noqa: E402
    strategy_owner_actions as owner_actions_router,
)
from backend.app.auth import AppUser  # noqa: E402
from backend.options.execution.durable_store import DurableOptionRunStore  # noqa: E402
from backend.options.execution.models import OptionRunCreateRequest  # noqa: E402
from backend.strategies import models  # noqa: F401,E402  (table registration)
from backend.workflows.repository import Base  # noqa: E402

BASE = "/api/strategies"
ACCOUNT = "kite:paper"
SHORT = "NIFTY26NOV22500CE"
HEDGE = "NIFTY26NOV21500PE"
WORKER_RUN = "worker-exit-1"
SUCCESSOR_RUN = "worker-exit-2"


@pytest.fixture()
def session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    yield from _owner_exit_store(engine, ":memory:")


@pytest.fixture()
def recovery_session_factory(tmp_path):
    # Recovery commits in a worker thread while the API polls. Sharing a
    # StaticPool connection lets a reader see and roll back that pending write.
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'owner-exit.db'}")
    yield from _owner_exit_store(engine, str(tmp_path / "public.db"))


def _owner_exit_store(engine, public_path):
    @event.listens_for(engine, "connect")
    def _attach_public(dbapi_connection, connection_record):
        _ = connection_record
        dbapi_connection.execute("ATTACH DATABASE ? AS public", (public_path,))

    with engine.begin() as connection:
        cursor = connection.connection.cursor()
        # The durable run/edge/owner rows and the ordinary ingestion read are
        # ``public.``-qualified in production code, so the ATTACH is where they
        # must resolve here.
        cursor.execute(
            """
            CREATE TABLE public.option_run_states (
                strategy_run_id TEXT PRIMARY KEY,
                strategy_name TEXT,
                product TEXT,
                status TEXT NOT NULL,
                legs TEXT,
                protection TEXT,
                metadata TEXT,
                orders TEXT,
                trades TEXT,
                completed_legs TEXT,
                failed_legs TEXT,
                pending_legs TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE public.strategy_plan_option_runs (
                plan_id TEXT PRIMARY KEY,
                option_run_id TEXT NOT NULL,
                worker_run_id TEXT,
                strategy_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                execution_environment TEXT NOT NULL,
                phase TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE public.option_protection_owners (
                option_run_id TEXT PRIMARY KEY,
                strategy_id TEXT,
                account_id TEXT,
                execution_environment TEXT,
                owner_run_id TEXT,
                owner_epoch INTEGER,
                policy_version TEXT,
                policy TEXT,
                action_state TEXT,
                stage_digest TEXT,
                state TEXT,
                released_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE public.order_trade_fills (
                account_id TEXT NOT NULL,
                order_id TEXT NOT NULL,
                trade_id TEXT NOT NULL,
                quantity INTEGER,
                price REAL,
                transaction_type TEXT,
                tradingsymbol TEXT,
                instrument_token INTEGER,
                product TEXT,
                fill_timestamp TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (account_id, order_id, trade_id)
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE public.order_state_projection (
                account_id TEXT NOT NULL,
                order_id TEXT NOT NULL,
                latest_status TEXT NOT NULL,
                terminal BOOLEAN NOT NULL,
                PRIMARY KEY (account_id, order_id)
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE public.paper_orders (
                account_scope TEXT NOT NULL,
                order_id TEXT NOT NULL,
                instrument_token BIGINT,
                exchange TEXT,
                tradingsymbol TEXT,
                product TEXT,
                transaction_type TEXT,
                quantity INTEGER NOT NULL DEFAULT 0,
                filled_quantity INTEGER NOT NULL DEFAULT 0,
                pending_quantity INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                placed_at TEXT DEFAULT CURRENT_TIMESTAMP,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY (account_scope, order_id)
            )
            """
        )
        cursor.close()

    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture(autouse=True)
def account_policy(monkeypatch):
    """Authorize exactly the account these fixtures use (default-deny)."""
    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", ACCOUNT)
    yield


class _FakePaperBoundary:
    """The paper runtime surface the exit's staged boundary calls, in memory."""

    def __init__(self) -> None:
        self.calls: list = []

    async def place_order(self, *, account_scope, order_payload, attribution):
        self.calls.append(
            {
                "account_id": str(account_scope),
                "order": dict(order_payload or {}),
                "attribution": dict(attribution or {}),
            }
        )
        return {"order": {"order_id": f"PAPER-EXIT-{len(self.calls)}"}}


def _app(session_factory, monkeypatch, user, *, run_store, paper=None):
    from backend.app import auth as auth_module

    monkeypatch.setattr(auth_module, "get_optional_app_user", lambda _request: user)
    app = FastAPI()
    app.include_router(strategies_router.router, prefix="/api")
    app.include_router(owner_actions_router.router, prefix="/api")
    app.dependency_overrides[strategies_router._strategies_db] = lambda: session_factory
    app.dependency_overrides[owner_actions_router._owner_actions_db] = lambda: (
        session_factory
    )
    app.state.strategies_session_factory = session_factory
    app.state.option_run_store = run_store
    if paper is not None:
        app.state.paper_runtime_service = paper
    return app


def _client(session_factory, monkeypatch, run_store, paper=None, username="admin"):
    user = AppUser(username=username, role="admin") if username else None
    app = _app(session_factory, monkeypatch, user, run_store=run_store, paper=paper)
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


def _legs() -> list:
    return [
        {
            "leg_id": "leg_short",
            "tradingsymbol": SHORT,
            "transaction_type": "SELL",
            "quantity": 75,
            "exchange": "NFO",
            "product": "NRML",
        },
        {
            "leg_id": "leg_hedge",
            "tradingsymbol": HEDGE,
            "transaction_type": "BUY",
            "quantity": 75,
            "exchange": "NFO",
            "product": "NRML",
        },
    ]


def _trade(leg_id: str, side: str, quantity: int = 75, order_id: str | None = None) -> dict:
    return {
        "leg_id": leg_id,
        "transaction_type": side,
        "quantity": quantity,
        "tradingsymbol": SHORT if leg_id == "leg_short" else HEDGE,
        **({"order_id": order_id} if order_id else {}),
    }


async def _strategy(client, name="option-exit") -> str:
    response = await client.post(
        BASE,
        json={
            "name": name,
            "execution_mode": "paper",
            "job_kind": "finite",
            "account_scope": ACCOUNT,
            "max_duration_s": 21600,
            "progress_deadline_s": 600,
            "stale_exit_policy": "exit_on_worker_stale",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["strategy_id"]


def _seed_run(
    session_factory,
    *,
    strategy_id: str,
    option_run_id: str = "opt_run_exit_1",
    plan_id: str | None = None,
    status: str = "entered",
    trades: list | None = None,
    orders: list | None = None,
    environment: str = "paper",
    worker_run_id: str = WORKER_RUN,
    legs: list | None = None,
    metadata: dict | None = None,
) -> str:
    store = DurableOptionRunStore(session_factory=session_factory)
    plan_id = str(plan_id or f"plan-{option_run_id}")
    store.create_run(
        OptionRunCreateRequest(
            strategy_run_id=option_run_id,
            strategy_name=strategy_id,
            product="NRML",
            legs=list(legs) if legs is not None else _legs(),
            protection={"structure_digest": "digest-exit"},
            metadata={
                "strategy_id": strategy_id,
                "account_id": ACCOUNT,
                "execution_environment": environment,
                "worker_run_id": worker_run_id,
                "plan_id": plan_id,
                "source": "hosted_plan_execution",
                **dict(metadata or {}),
            },
        )
    )
    run = store.get_run(option_run_id)
    run.status = status
    run.trades = list(trades or [])
    run.orders = list(orders or [])
    store.save_run(run)
    with session_factory() as session:
        session.execute(
            text(
                "INSERT INTO public.strategy_plan_option_runs "
                "(plan_id, option_run_id, worker_run_id, strategy_id, account_id, "
                " execution_environment, phase) VALUES (:plan, :run, :worker, "
                " :strategy, :account, :environment, 'entry')"
            ),
            {
                "plan": plan_id,
                "run": option_run_id,
                "worker": worker_run_id,
                "strategy": strategy_id,
                "account": ACCOUNT,
                "environment": environment,
            },
        )
        session.commit()
    return option_run_id


def _seed_adjust_edge(
    session_factory, *, strategy_id: str, option_run_id: str, finished: bool
) -> None:
    """One adjust edge on the run, plus that plan's own trail and paper outcome."""
    from backend.strategies.attribution_models import StrategyPlanExecutionEvent

    with session_factory() as session:
        session.execute(
            text(
                "INSERT OR REPLACE INTO public.strategy_plan_option_runs "
                "(plan_id, option_run_id, worker_run_id, strategy_id, account_id, "
                " execution_environment, phase) VALUES ('plan-adjust', :run, :worker, "
                " :strategy, :account, :environment, 'adjust')"
            ),
            {
                "run": option_run_id,
                "worker": WORKER_RUN,
                "strategy": strategy_id,
                "account": ACCOUNT,
                "environment": "paper",
            },
        )
        session.execute(
            text(
                "INSERT OR REPLACE INTO public.paper_orders (account_scope, order_id, "
                " status, quantity, filled_quantity, pending_quantity) VALUES "
                "(:account, 'PAPER-ADJUST-1', :status, 75, :filled, :pending)"
            ),
            {
                "account": ACCOUNT,
                "status": "filled" if finished else "pending",
                "filled": 75 if finished else 0,
                "pending": 0 if finished else 75,
            },
        )
        session.add(
            StrategyPlanExecutionEvent(
                id="plan-adjust-1-0",
                plan_id="plan-adjust",
                step_no=1,
                event="submitted",
                actor_id="admin",
                detail={"side": "SELL"},
            )
        )
        if finished:
            session.add(
                StrategyPlanExecutionEvent(
                    id="plan-adjust-1-1",
                    plan_id="plan-adjust",
                    step_no=1,
                    event="filled",
                    paper_order_id="PAPER-ADJUST-1",
                    filled_quantity=75,
                    actor_id="admin",
                    detail={"tradingsymbol": SHORT},
                )
            )
        session.commit()


def _seed_owner_row(
    session_factory,
    *,
    option_run_id: str,
    owner_run_id: str,
    state: str = "active",
    action_state: str = "none",
) -> None:
    with session_factory() as session:
        session.execute(
            text(
                "INSERT OR REPLACE INTO public.option_protection_owners "
                "(option_run_id, strategy_id, account_id, execution_environment, "
                " owner_run_id, owner_epoch, policy_version, policy, action_state, "
                " state) VALUES (:run, 'strategy', :account, 'paper', :owner, 1, "
                " 'v1', '{}', :action_state, :state)"
            ),
            {
                "run": option_run_id,
                "account": ACCOUNT,
                "owner": owner_run_id,
                "action_state": action_state,
                "state": state,
            },
        )
        session.commit()


def _seed_plan_trail(session_factory, *, plan_id: str, order_id: str) -> None:
    """One committed entry submission whose fill the run's trades do NOT carry."""
    from backend.strategies.attribution_models import StrategyPlanExecutionEvent

    with session_factory() as session:
        session.add(
            StrategyPlanExecutionEvent(
                id=f"{plan_id}-1-0",
                plan_id=plan_id,
                step_no=1,
                event="submitted",
                actor_id="admin",
                detail={"side": "SELL"},
            )
        )
        session.add(
            StrategyPlanExecutionEvent(
                id=f"{plan_id}-1-1",
                plan_id=plan_id,
                step_no=1,
                event="filled",
                paper_order_id=order_id,
                filled_quantity=75,
                actor_id="admin",
                detail={"tradingsymbol": SHORT},
            )
        )
        session.commit()


def _run_status(session_factory, option_run_id: str) -> str:
    store = DurableOptionRunStore(session_factory=session_factory)
    return str(store.get_run(option_run_id).status)


def _stage_claims(session_factory, option_run_id: str) -> list:
    """Distinct stage claims: one entry per ``(stage_digest, attempt)``.

    A stage is two records (the pre-send claim and its resolution), so counting
    rows would count one send twice.
    """
    store = DurableOptionRunStore(session_factory=session_factory)
    latest: dict = {}
    for row in store.get_run(option_run_id).orders:
        if not isinstance(row, dict) or not row.get("stage_digest"):
            continue
        latest[(str(row["stage_digest"]), int(row.get("attempt") or 1))] = dict(row)
    return list(latest.values())


def _exit_url(strategy_id: str, option_run_id: str) -> str:
    return f"{BASE}/{strategy_id}/option-runs/{option_run_id}/exit"


@pytest.mark.asyncio
async def test_a_clean_entered_run_admits_one_short_stage_with_the_hedge_withheld(
    session_factory, monkeypatch
):
    store = DurableOptionRunStore(session_factory=session_factory)
    paper = _FakePaperBoundary()
    async with _client(session_factory, monkeypatch, store, paper) as client:
        strategy_id = await _strategy(client)
        run_id = _seed_run(
            session_factory,
            strategy_id=strategy_id,
            trades=[_trade("leg_short", "SELL"), _trade("leg_hedge", "BUY")],
        )

        inspection = await client.get(_exit_url(strategy_id, run_id))
        assert inspection.status_code == 200, inspection.text
        body = inspection.json()
        assert body["status"] == "entered"
        assert body["state"] == "residual"
        assert body["adjust_owner_state"] == "finished"
        assert body["protective_stage_state"] == "resolved"
        assert body["shorts_proven_closed"] is False
        assert body["waiting_reason"] is None
        assert [
            (row["tradingsymbol"], row["transaction_type"], row["quantity"])
            for row in body["close_plan"]
        ] == [(SHORT, "BUY", 75)]
        assert [row["reason"] for row in body["withheld_hedges"]] == [
            "short_not_proven_closed"
        ]

        accepted = await client.post(
            _exit_url(strategy_id, run_id),
            json={"evidence_digest": body["evidence_digest"], "reason": "owner_exit"},
        )
        assert accepted.status_code == 200, accepted.text
        payload = accepted.json()
        assert payload["status"] == "accepted", payload
        assert payload["state"] == "residual"
        assert payload["run_status"] == "exiting"
        assert payload["refusal"] is None
        assert payload["audit_id"]
        assert [
            (row["tradingsymbol"], row["transaction_type"], row["quantity"], row["state"])
            for row in payload["items"]
        ] == [(SHORT, "BUY", 75, "submitted")]

    # Exactly one order, a short-covering BUY, stamped as the owner's own action.
    assert len(paper.calls) == 1
    order = paper.calls[0]["order"]
    assert order["tradingsymbol"] == SHORT
    assert order["transaction_type"] == "BUY"
    assert paper.calls[0]["attribution"]["entry_surface"] == "hosted_option_owner_exit"
    assert paper.calls[0]["attribution"]["source"] == "owner_discretionary_exit"

    # The run is EXITING, not exited, and carries the durable stage claim.
    assert _run_status(session_factory, run_id) == "exiting"
    claims = _stage_claims(session_factory, run_id)
    assert len(claims) == 1
    assert claims[0]["state"] == "submitted"
    assert [leg["tradingsymbol"] for leg in claims[0]["legs"]] == [SHORT]


@pytest.mark.asyncio
async def test_a_rolled_run_admits_the_owner_exit_against_its_released_generation(
    session_factory, monkeypatch
):
    """After a completed roll the owner exit still sees the run's OWN book.

    The roll re-keys the run's HELD legs to the new generation; the released
    generation is recorded in the run's own metadata history, and its fills keep
    the OLD leg ids. Those ids are this run's own evidence, so the GET must not
    read them as foreign (ambiguous), and the POST must submit the short-first
    stage for the HELD short.
    """
    old_short, old_hedge = SHORT, HEDGE
    new_short, new_hedge = "NIFTY26DEC22500CE", "NIFTY26DEC21500PE"
    held = [
        {
            "leg_id": "roll:1",
            "tradingsymbol": new_short,
            "transaction_type": "SELL",
            "quantity": 75,
            "exchange": "NFO",
            "product": "NRML",
        },
        {
            "leg_id": "roll:2",
            "tradingsymbol": new_hedge,
            "transaction_type": "BUY",
            "quantity": 75,
            "exchange": "NFO",
            "product": "NRML",
        },
    ]
    released = [
        {
            "leg_id": "old:1",
            "tradingsymbol": old_short,
            "transaction_type": "SELL",
            "quantity": 75,
            "exchange": "NFO",
            "product": "NRML",
        },
        {
            "leg_id": "old:2",
            "tradingsymbol": old_hedge,
            "transaction_type": "BUY",
            "quantity": 75,
            "exchange": "NFO",
            "product": "NRML",
        },
    ]
    trades = [
        # The released generation, proved empty by the roll, under its OLD ids.
        {"leg_id": "old:1", "tradingsymbol": old_short, "transaction_type": "SELL", "quantity": 75},
        {"leg_id": "old:1", "tradingsymbol": old_short, "transaction_type": "BUY", "quantity": 75},
        {"leg_id": "old:2", "tradingsymbol": old_hedge, "transaction_type": "BUY", "quantity": 75},
        {"leg_id": "old:2", "tradingsymbol": old_hedge, "transaction_type": "SELL", "quantity": 75},
        # The held generation, filled by the roll's acquire half.
        {"leg_id": "roll:1", "tradingsymbol": new_short, "transaction_type": "SELL", "quantity": 75},
        {"leg_id": "roll:2", "tradingsymbol": new_hedge, "transaction_type": "BUY", "quantity": 75},
    ]

    store = DurableOptionRunStore(session_factory=session_factory)
    paper = _FakePaperBoundary()
    async with _client(session_factory, monkeypatch, store, paper) as client:
        strategy_id = await _strategy(client)
        run_id = _seed_run(
            session_factory,
            strategy_id=strategy_id,
            legs=held,
            trades=trades,
            metadata={
                "structure_generation": 2,
                "structure_digest": "digest-new",
                "structure_generation_history": [
                    {
                        "generation": 1,
                        "structure_digest": "digest-old",
                        "legs": released,
                    }
                ],
            },
        )

        inspection = await client.get(_exit_url(strategy_id, run_id))
        assert inspection.status_code == 200, inspection.text
        body = inspection.json()
        # NOT ambiguous: the released generation's fills belong to THIS run.
        assert body["state"] == "residual", body
        assert [
            (row["tradingsymbol"], row["transaction_type"], row["quantity"])
            for row in body["close_plan"]
        ] == [(new_short, "BUY", 75)]

        accepted = await client.post(
            _exit_url(strategy_id, run_id),
            json={"evidence_digest": body["evidence_digest"], "reason": "owner_exit"},
        )
        assert accepted.status_code == 200, accepted.text
        payload = accepted.json()
        assert payload["status"] == "accepted", payload
        assert payload["run_status"] == "exiting"
        assert [
            (row["tradingsymbol"], row["transaction_type"], row["quantity"], row["state"])
            for row in payload["items"]
        ] == [(new_short, "BUY", 75, "submitted")]

    # The stage attributes its cover to the HELD leg, not to nothing.
    assert len(paper.calls) == 1
    order = paper.calls[0]["order"]
    assert order["tradingsymbol"] == new_short
    assert order["transaction_type"] == "BUY"
    claims = _stage_claims(session_factory, run_id)
    assert len(claims) == 1
    assert [leg["leg_id"] for leg in claims[0]["legs"]] == ["roll:1"]


@pytest.mark.asyncio
async def test_a_flat_entered_run_completes_the_exit_as_exited(session_factory, monkeypatch):
    store = DurableOptionRunStore(session_factory=session_factory)
    paper = _FakePaperBoundary()
    async with _client(session_factory, monkeypatch, store, paper) as client:
        strategy_id = await _strategy(client)
        run_id = _seed_run(
            session_factory,
            strategy_id=strategy_id,
            trades=[
                _trade("leg_short", "SELL"),
                _trade("leg_short", "BUY"),
                _trade("leg_hedge", "BUY"),
                _trade("leg_hedge", "SELL"),
            ],
        )
        inspection = await client.get(_exit_url(strategy_id, run_id))
        assert inspection.json()["state"] == "flat"

        completed = await client.post(
            _exit_url(strategy_id, run_id),
            json={
                "evidence_digest": inspection.json()["evidence_digest"],
                "reason": "owner_exit",
            },
        )
        assert completed.status_code == 200, completed.text
        payload = completed.json()
        assert payload["status"] == "complete"
        assert payload["run_status"] == "exited"
        assert payload["items"] == []

        # Idempotent: the terminal run reads complete, and a POST pinned to THAT
        # read is a no-op (the run's own status is part of the digest, so the
        # pre-completion digest is correctly stale).
        exhausted = await client.post(
            _exit_url(strategy_id, run_id),
            json={"evidence_digest": payload["evidence_digest"], "reason": "owner_exit"},
        )
        assert exhausted.status_code == 409, exhausted.text
        assert (
            exhausted.json()["detail"]["rejection_reason"]
            == "OPTION_RUN_EXIT_EVIDENCE_CHANGED"
        )
        terminal = await client.get(_exit_url(strategy_id, run_id))
        assert terminal.json()["state"] == "flat"
        assert terminal.json()["status"] == "exited"
        again = await client.post(
            _exit_url(strategy_id, run_id),
            json={
                "evidence_digest": terminal.json()["evidence_digest"],
                "reason": "owner_exit",
            },
        )
        assert again.status_code == 200, again.text
        assert again.json()["status"] == "complete"

    assert paper.calls == []
    assert _run_status(session_factory, run_id) == "exited"


@pytest.mark.asyncio
async def test_each_gate_refuses_by_its_own_name(session_factory, monkeypatch):
    store = DurableOptionRunStore(session_factory=session_factory)
    paper = _FakePaperBoundary()
    async with _client(session_factory, monkeypatch, store, paper) as client:
        strategy_id = await _strategy(client)

        # 1. An unresolved protective stage owns the run.
        unresolved_run = _seed_run(
            session_factory,
            strategy_id=strategy_id,
            option_run_id="opt_run_unresolved",
            trades=[_trade("leg_short", "SELL")],
            orders=[
                {
                    "stage_digest": "abcdef1234567890",
                    "attempt": 1,
                    "state": "sending",
                    "account_id": ACCOUNT,
                    "legs": [],
                }
            ],
        )
        body = (await client.get(_exit_url(strategy_id, unresolved_run))).json()
        assert body["state"] == "ambiguous"
        assert body["protective_stage_state"] == "sending"
        refused = await client.post(
            _exit_url(strategy_id, unresolved_run),
            json={"evidence_digest": body["evidence_digest"], "reason": "owner_exit"},
        )
        assert refused.status_code == 409, refused.text
        assert (
            refused.json()["detail"]["rejection_reason"]
            == "OPTION_PROTECTIVE_EXIT_UNRESOLVED"
        )
        assert _run_status(session_factory, unresolved_run) == "entered"

        # 2. An adjust that cannot be proven finished.
        adjusting_run = _seed_run(
            session_factory,
            strategy_id=strategy_id,
            option_run_id="opt_run_adjusting",
            status="adjusting",
            trades=[_trade("leg_short", "SELL"), _trade("leg_hedge", "BUY")],
        )
        _seed_adjust_edge(
            session_factory,
            strategy_id=strategy_id,
            option_run_id=adjusting_run,
            finished=False,
        )
        body = (await client.get(_exit_url(strategy_id, adjusting_run))).json()
        assert body["adjust_owner_state"] == "in_flight"
        refused = await client.post(
            _exit_url(strategy_id, adjusting_run),
            json={"evidence_digest": body["evidence_digest"], "reason": "owner_exit"},
        )
        assert refused.status_code == 409, refused.text
        assert (
            refused.json()["detail"]["rejection_reason"] == "OPTION_RUN_ADJUST_IN_FLIGHT"
        )
        assert _run_status(session_factory, adjusting_run) == "adjusting"

        # 3. Fills the run cannot attribute to its own legs.
        ambiguous_run = _seed_run(
            session_factory,
            strategy_id=strategy_id,
            option_run_id="opt_run_ambiguous",
            trades=[{"leg_id": "leg_ghost", "transaction_type": "BUY", "quantity": 75}],
        )
        body = (await client.get(_exit_url(strategy_id, ambiguous_run))).json()
        assert body["state"] == "ambiguous"
        refused = await client.post(
            _exit_url(strategy_id, ambiguous_run),
            json={"evidence_digest": body["evidence_digest"], "reason": "owner_exit"},
        )
        assert refused.status_code == 409, refused.text
        assert (
            refused.json()["detail"]["rejection_reason"] == "OPTION_RUN_EVIDENCE_AMBIGUOUS"
        )
        assert _run_status(session_factory, ambiguous_run) == "entered"

        # 3b. A trail fill the run's own trades do not account for.
        ledger_run = _seed_run(
            session_factory,
            strategy_id=strategy_id,
            option_run_id="opt_run_ledger",
            trades=[_trade("leg_short", "SELL"), _trade("leg_hedge", "BUY")],
        )
        _seed_plan_trail(
            session_factory,
            plan_id=f"plan-{ledger_run}",
            order_id="PAPER-UNTRACKED-1",
        )
        body = (await client.get(_exit_url(strategy_id, ledger_run))).json()
        assert body["state"] == "ambiguous", body
        assert "ledger_incomplete" in body["reasons"]
        refused = await client.post(
            _exit_url(strategy_id, ledger_run),
            json={"evidence_digest": body["evidence_digest"], "reason": "owner_exit"},
        )
        assert refused.status_code == 409, refused.text
        assert (
            refused.json()["detail"]["rejection_reason"] == "OPTION_RUN_EVIDENCE_AMBIGUOUS"
        )
        assert _run_status(session_factory, ledger_run) == "entered"

        # 4. A digest that no longer describes the run.
        stale_run = _seed_run(
            session_factory,
            strategy_id=strategy_id,
            option_run_id="opt_run_stale",
            trades=[_trade("leg_short", "SELL"), _trade("leg_hedge", "BUY")],
        )
        stale = (await client.get(_exit_url(strategy_id, stale_run))).json()[
            "evidence_digest"
        ]
        store.record_trades(stale_run, [_trade("leg_short", "BUY")])
        refused = await client.post(
            _exit_url(strategy_id, stale_run),
            json={"evidence_digest": stale, "reason": "owner_exit"},
        )
        assert refused.status_code == 409, refused.text
        assert (
            refused.json()["detail"]["rejection_reason"]
            == "OPTION_RUN_EXIT_EVIDENCE_CHANGED"
        )
        assert _run_status(session_factory, stale_run) == "entered"

    assert paper.calls == []


@pytest.mark.asyncio
async def test_a_finished_adjust_owner_admits_the_exit(session_factory, monkeypatch):
    """The admit twin of the adjust gate: only an UNFINISHED owner blocks."""
    store = DurableOptionRunStore(session_factory=session_factory)
    paper = _FakePaperBoundary()
    async with _client(session_factory, monkeypatch, store, paper) as client:
        strategy_id = await _strategy(client)
        run_id = _seed_run(
            session_factory,
            strategy_id=strategy_id,
            status="adjusting",
            trades=[
                _trade("leg_short", "SELL", order_id="PAPER-ADJUST-1"),
                _trade("leg_hedge", "BUY"),
            ],
        )
        _seed_adjust_edge(
            session_factory, strategy_id=strategy_id, option_run_id=run_id, finished=True
        )
        body = (await client.get(_exit_url(strategy_id, run_id))).json()
        assert body["adjust_owner_state"] == "finished"
        accepted = await client.post(
            _exit_url(strategy_id, run_id),
            json={"evidence_digest": body["evidence_digest"], "reason": "owner_exit"},
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["status"] == "accepted"
        assert accepted.json()["run_status"] == "exiting"

    assert len(paper.calls) == 1
    assert paper.calls[0]["order"]["tradingsymbol"] == SHORT


@pytest.mark.asyncio
async def test_a_live_run_without_a_boundary_refuses_before_mutation(
    session_factory, monkeypatch
):
    store = DurableOptionRunStore(session_factory=session_factory)
    async with _client(
        session_factory, monkeypatch, store, _FakePaperBoundary()
    ) as client:
        strategy_id = await _strategy(client)
        run_id = _seed_run(
            session_factory,
            strategy_id=strategy_id,
            option_run_id="opt_run_live",
            environment="live",
            trades=[_trade("leg_short", "SELL"), _trade("leg_hedge", "BUY")],
        )
        body = (await client.get(_exit_url(strategy_id, run_id))).json()
        assert body["state"] == "residual"
        refused = await client.post(
            _exit_url(strategy_id, run_id),
            json={"evidence_digest": body["evidence_digest"], "reason": "owner_exit"},
        )
        assert refused.status_code == 409, refused.text
        assert (
            refused.json()["detail"]["rejection_reason"]
            == "OPTION_OWNER_EXIT_LIVE_UNAVAILABLE"
        )

    # Nothing moved and nothing was claimed: the refusal precedes the mutation.
    assert _run_status(session_factory, run_id) == "entered"
    assert _stage_claims(session_factory, run_id) == []


@pytest.mark.asyncio
async def test_an_unknown_or_released_owner_does_not_block_the_exit(
    session_factory, monkeypatch
):
    """A risk-reducing exit stays admissible when the owner row says nothing."""
    store = DurableOptionRunStore(session_factory=session_factory)
    paper = _FakePaperBoundary()
    async with _client(session_factory, monkeypatch, store, paper) as client:
        strategy_id = await _strategy(client)
        run_id = _seed_run(
            session_factory,
            strategy_id=strategy_id,
            option_run_id="opt_run_released",
            trades=[_trade("leg_short", "SELL"), _trade("leg_hedge", "BUY")],
        )
        _seed_owner_row(
            session_factory,
            option_run_id=run_id,
            owner_run_id=WORKER_RUN,
            state="released",
        )
        body = (await client.get(_exit_url(strategy_id, run_id))).json()
        accepted = await client.post(
            _exit_url(strategy_id, run_id),
            json={"evidence_digest": body["evidence_digest"], "reason": "owner_exit"},
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["status"] == "accepted"

    # With no ACTIVE owner row, the stage follows the run's own creation binding
    # (B2.4's reduce-only split).
    claims = _stage_claims(session_factory, run_id)
    assert claims and claims[0]["worker_run_id"] == WORKER_RUN


@pytest.mark.asyncio
async def test_the_exit_is_attributed_to_the_current_protection_owner(
    session_factory, monkeypatch
):
    """B2.4: after a handover the stage follows the owner ROW, not the snapshot."""
    store = DurableOptionRunStore(session_factory=session_factory)
    paper = _FakePaperBoundary()
    async with _client(session_factory, monkeypatch, store, paper) as client:
        strategy_id = await _strategy(client)
        run_id = _seed_run(
            session_factory,
            strategy_id=strategy_id,
            option_run_id="opt_run_handover",
            trades=[_trade("leg_short", "SELL"), _trade("leg_hedge", "BUY")],
        )
        _seed_owner_row(
            session_factory, option_run_id=run_id, owner_run_id=SUCCESSOR_RUN
        )
        body = (await client.get(_exit_url(strategy_id, run_id))).json()
        accepted = await client.post(
            _exit_url(strategy_id, run_id),
            json={"evidence_digest": body["evidence_digest"], "reason": "owner_exit"},
        )
        assert accepted.status_code == 200, accepted.text

    claims = _stage_claims(session_factory, run_id)
    assert claims and claims[0]["worker_run_id"] == SUCCESSOR_RUN


@pytest.mark.asyncio
async def test_a_foreign_strategy_is_never_reachable(session_factory, monkeypatch):
    store = DurableOptionRunStore(session_factory=session_factory)
    async with _client(
        session_factory, monkeypatch, store, _FakePaperBoundary()
    ) as client:
        strategy_id = await _strategy(client)
        run_id = _seed_run(
            session_factory,
            strategy_id=strategy_id,
            option_run_id="opt_run_foreign",
            trades=[_trade("leg_short", "SELL"), _trade("leg_hedge", "BUY")],
        )
        for url in (
            f"{BASE}/strategy-somebody-else/option-runs/{run_id}/exit",
            f"{BASE}/{strategy_id}/option-runs/opt_run_somebody_else/exit",
        ):
            response = await client.get(url)
            assert response.status_code == 404, response.text


class _CondorBroker:
    """Reduction receipts with independently controlled trade ingestion."""

    owner_reduction = True

    def __init__(self, session_factory, failure=None):
        self.session_factory = session_factory
        self.failure = failure
        self.calls = []
        self.hedges_sent = asyncio.Event()

    async def __call__(self, *, legs, **_):
        self.calls.extend(legs)
        outcomes = []
        for index, leg in enumerate(legs):
            if self.failure and index == 1:
                outcomes.append({"index": index, "state": self.failure, "error": (
                    "BROKER_REJECTED" if self.failure == "not_sent" else "BROKER_OUTCOME_UNKNOWN"
                )})
                continue
            receipt = {"order_id": leg["leg_id"], "quantity": 75, "filled_quantity": 75}
            outcomes.append({"index": index, "state": "accepted", "order_id": leg["leg_id"],
                             "physical_orders": [receipt]})
        if legs[0]["transaction_type"] == "SELL":
            self.hedges_sent.set()
        return {"legs": outcomes}

    def ingest_fill(self, leg):
        with self.session_factory.begin() as session:
            session.execute(text("""
                INSERT INTO public.order_trade_fills
                    (account_id, order_id, trade_id, quantity, price, transaction_type, tradingsymbol, product)
                VALUES (:account, :leg_id, :leg_id, 75, 100, :transaction_type, :tradingsymbol, 'NRML')
            """), {**leg, "account": ACCOUNT})
            session.execute(text("""
                INSERT INTO public.order_state_projection (account_id, order_id, latest_status, terminal)
                VALUES (:account, :leg_id, 'COMPLETE', TRUE)
            """), {**leg, "account": ACCOUNT})


async def _start_condor_exit(client, session_factory):
    strategy_id = await _strategy(client)
    short, hedge = _legs()
    legs = [
        short, hedge,
        {**short, "leg_id": "leg_short_put", "tradingsymbol": "NIFTY26NOV22000PE"},
        {**hedge, "leg_id": "leg_hedge_call", "tradingsymbol": "NIFTY26NOV23000CE"},
    ]
    legs = [{**leg, "lot_size": 75} for leg in legs]
    run_id = _seed_run(session_factory, strategy_id=strategy_id, environment="live",
                       legs=legs, trades=[dict(leg) for leg in legs])
    url = _exit_url(strategy_id, run_id)
    preview = (await client.get(url)).json()
    assert preview["stage"] == "closing shorts"
    response = await client.post(url, json={"evidence_digest": preview["evidence_digest"], "reason": "exit condor"})
    assert response.status_code == 200, response.text
    return url, run_id, response.json()


@pytest.mark.asyncio
async def test_one_owner_post_closes_condor_after_restart(recovery_session_factory, monkeypatch):
    from sqlalchemy import select

    from backend.api.services.option_run_repair import OwnerExitRecovery
    from backend.execution.reduction.recovery import recovery_loop
    from backend.options.execution.durable_store import OWNER_EXIT_ACTION
    from backend.options.protection.staged_exit import StagedStructureExit
    from backend.strategies.attribution_models import StrategyProposalJournal

    session_factory = recovery_session_factory
    store = DurableOptionRunStore(session_factory=session_factory)
    broker = _CondorBroker(session_factory)
    app = _app(session_factory, monkeypatch, AppUser(username="admin", role="admin"), run_store=store)
    app.state.option_owner_exit_live_boundary = broker
    app.state.owner_exit_recovery = OwnerExitRecovery(SimpleNamespace(app=app), session_factory)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        url, run_id, action = await _start_condor_exit(client, session_factory)
    assert action["status"] == "accepted", action
    assert "automatically" in action["message"]
    assert [leg["transaction_type"] for leg in broker.calls] == ["BUY", "BUY"]
    broker.ingest_fill(broker.calls[0])

    # Startup has only the durable action and the ingested broker evidence.
    restarted = _app(session_factory, monkeypatch, AppUser(username="admin", role="admin"),
                     run_store=DurableOptionRunStore(session_factory=session_factory))
    restarted.state.option_owner_exit_live_boundary = broker
    recovery = OwnerExitRecovery(SimpleNamespace(app=restarted), session_factory)
    worker = asyncio.create_task(recovery_loop(SimpleNamespace(recover=AsyncMock(return_value={})),
                                               owner_exit=recovery))

    async def wait_for_run(predicate):
        async with asyncio.timeout(3):
            while not predicate(store.get_run(run_id)):
                await asyncio.sleep(0.01)

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restarted), base_url="http://test") as resumed:
            await wait_for_run(lambda run: len(run.trades) == 5)
            assert (await resumed.get(url)).json()["stage"] == "closing shorts"
            assert len(broker.calls) == 2

            broker.ingest_fill(broker.calls[1])
            await asyncio.wait_for(broker.hedges_sent.wait(), timeout=3)
            assert [leg["transaction_type"] for leg in broker.calls] == ["BUY", "BUY", "SELL", "SELL"]
            selling = (await resumed.get(url)).json()
            assert selling["stage"] == "selling hedges"
            assert selling["action_id"] == action["action_id"]

            for leg in broker.calls[2:]:
                broker.ingest_fill(leg)
            await wait_for_run(lambda run: run.status == "exited")
            done = (await resumed.get(url)).json()
            assert done["stage"] == "done"
            assert done["needs_action"] is None
            assert done["action_id"] == action["action_id"]
            finished = store.get_run(run_id).metadata[OWNER_EXIT_ACTION]
            assert finished["state"] == "done"
            assert datetime.fromisoformat(finished["finished_at"]) >= datetime.fromisoformat(finished["started_at"])
            positions = AsyncMock(return_value={})
            protection = StagedStructureExit(session_factory=session_factory, run_store=store,
                                             load_broker_positions=positions, place_orders=broker)
            closed = await protection.submit(worker_run={"strategy_run_id": WORKER_RUN, "account_scope": ACCOUNT},
                                             trigger={"status": "triggered"})
            assert closed["complete"] and closed["reason"] == "run_flat"
            positions.assert_not_awaited()
            stages = _stage_claims(session_factory, run_id)
            assert len(stages) == 2
            assert {stage["action_id"] for stage in stages} == {action["action_id"]}
            assert len(broker.calls) == 4
            with session_factory() as session:
                journal = session.scalars(select(StrategyProposalJournal).where(
                    StrategyProposalJournal.reason_code == "owner_exit",
                )).one()
                assert journal.detail["evidence"]["action_id"] == action["action_id"]
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(("side", "failure", "reason"), [
    ("BUY", "not_sent", "BROKER_REJECTED"),
    ("BUY", "unknown", "stage_send_unknown"),
    ("SELL", "not_sent", "BROKER_REJECTED"),
])
async def test_owner_exit_surfaces_a_stalled_stage_without_resending(
    session_factory, monkeypatch, side, failure, reason
):
    from backend.api.services.option_run_repair import OwnerExitRecovery
    from backend.options.execution.durable_store import OWNER_EXIT_ACTION

    alert = Mock()
    monkeypatch.setattr("backend.platform.owner_alerts.alert_owner_nowait", alert)
    store = DurableOptionRunStore(session_factory=session_factory)
    broker = _CondorBroker(session_factory, failure if side == "BUY" else None)
    app = _app(session_factory, monkeypatch, AppUser(username="admin", role="admin"), run_store=store)
    app.state.option_owner_exit_live_boundary = broker
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        url, run_id, action = await _start_condor_exit(client, session_factory)
        broker.ingest_fill(broker.calls[0])
        now = datetime.now(timezone.utc)
        recovery = OwnerExitRecovery(SimpleNamespace(app=app), session_factory, clock=lambda: now)

        async def advance():
            await recovery.poll()
            await asyncio.gather(*tuple(recovery.tasks.values()))

        if side == "SELL":
            broker.ingest_fill(broker.calls[1])
            broker.failure = failure
            await advance()
            broker.ingest_fill(broker.calls[2])
            now = datetime.now(timezone.utc)
        await advance()
        assert (await client.get(url)).json()["needs_action"] is None
        now += timedelta(seconds=31)
        await advance()
        await advance()
        status = (await client.get(url)).json()
        assert status["stage"] == ("closing shorts" if side == "BUY" else "selling hedges")
        assert status["action_id"] == action["action_id"]
        assert status["needs_action"] == reason
        stalled = store.get_run(run_id)
        assert stalled.status == "exiting"
        assert stalled.metadata[OWNER_EXIT_ACTION]["state"] == "stalled"
        assert stalled.metadata[OWNER_EXIT_ACTION]["finished_at"] == now.isoformat()
        assert store.pending_owner_exits() == []
        expected_sides = ["BUY", "BUY"] if side == "BUY" else ["BUY", "BUY", "SELL", "SELL"]
        assert [leg["transaction_type"] for leg in broker.calls] == expected_sides
        assert alert.call_count == 1
        if failure == "unknown":
            from backend.options.protection.staged_exit import StagedStructureExit

            protection = StagedStructureExit(session_factory=session_factory, run_store=store, place_orders=broker)
            result = await protection.submit(
                worker_run={"strategy_run_id": WORKER_RUN, "account_scope": ACCOUNT}, trigger={"status": "triggered"},
            )
            assert result["reason"] == "stage_send_unknown"
            assert len(broker.calls) == 2


@pytest.mark.asyncio
async def test_premium_stop_takes_over_stalled_owner_hedge_after_fill_proof(session_factory, monkeypatch):
    from backend.api.services import protection_runtime
    from backend.api.services.option_run_repair import OwnerExitRecovery
    from backend.execution.reduction.models import BrokerPosition
    from backend.options.execution.durable_store import OWNER_EXIT_ACTION
    from backend.options.protection.staged_exit import StagedStructureExit

    monkeypatch.setattr("backend.platform.owner_alerts.alert_owner_nowait", Mock())
    store = DurableOptionRunStore(session_factory=session_factory)
    broker = _CondorBroker(session_factory)
    app = _app(session_factory, monkeypatch, AppUser(username="admin", role="admin"), run_store=store)
    app.state.option_owner_exit_live_boundary = broker
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        _, run_id, _ = await _start_condor_exit(client, session_factory)

    for leg in broker.calls:
        broker.ingest_fill(leg)
    broker.failure = "not_sent"
    now = datetime.now(timezone.utc)
    recovery = OwnerExitRecovery(SimpleNamespace(app=app), session_factory, clock=lambda: now)
    await recovery.schedule(run_id)
    accepted, refused = broker.calls[2:]

    book = {
        ("NFO", leg["tradingsymbol"], "NRML"): BrokerPosition("NFO", leg["tradingsymbol"], 1, "NRML", 75, 75, 0)
        for leg in (accepted, refused)
    }
    positions = AsyncMock(side_effect=lambda _: dict(book))
    engine = StagedStructureExit(session_factory=session_factory, run_store=store, load_broker_positions=positions,
                                 place_orders=broker)
    worker = {"strategy_run_id": WORKER_RUN, "account_scope": ACCOUNT, "execution_mode": "live"}
    assert (await engine.submit(worker_run=worker, trigger={"status": "triggered"}))["reason"] == "owner_exit_in_progress"
    positions.assert_not_awaited()
    now = datetime.now(timezone.utc) + timedelta(seconds=31)
    await recovery.schedule(run_id)
    assert store.get_run(run_id).metadata[OWNER_EXIT_ACTION]["state"] == "stalled"
    broker.failure = None

    monkeypatch.setattr(protection_runtime, "derive_live_option_protection_metrics",
                        AsyncMock(return_value=({"open_quantity": 75, "premium_change_pct": -55}, {})))
    runtime = protection_runtime.WorkerProtectionRuntime(
        repo=SimpleNamespace(session_factory=session_factory), pnl_loader=AsyncMock(), exit_submitter=AsyncMock(),
        option_run_store=store, owner_store=Mock(), structure_exit_submitter=lambda run, trigger: engine.submit(
            worker_run=run, trigger=trigger,
        ),
    )
    persist = AsyncMock(return_value={})
    monkeypatch.setattr(runtime, "_persist_state", persist)
    owner = {"option_run_id": run_id, "owner_epoch": 1, "policy": {"rules": [
        {"key": "premium_stop", "role": "hard_stop", "metric": "premium_change_pct",
         "operator": "lte", "threshold": -50},
    ]}}

    assert not await runtime._evaluate_option_owner_run(worker, {}, {}, owner, now=now)
    state = persist.await_args.args[3]
    assert state["triggered_rule"] == "option:premium_stop"
    assert state["structure_exit"]["reason"] == "stage_fills_pending"
    assert len(broker.calls) == 4

    broker.ingest_fill(accepted)
    book.pop(("NFO", accepted["tradingsymbol"], "NRML"))
    assert await runtime._evaluate_option_owner_run(worker, {}, state, owner, now=now)
    assert len(broker.calls) == 5
    assert broker.calls[-1]["leg_id"] == refused["leg_id"]
    broker.ingest_fill(broker.calls[-1])
    book.clear()
    state = persist.await_args.args[3]
    assert await runtime._evaluate_option_owner_run(worker, {}, state, owner, now=now)
    assert store.get_run(run_id).status == "exited"
    assert len(broker.calls) == 5


def _manual_run(factory, strategy_id):
    return _seed_run(
        factory, strategy_id=strategy_id, environment="live",
        legs=[dict(leg, instrument_token=i + 1, lot_size=25) for i, leg in enumerate(_legs())],
        trades=[_trade("leg_short", "SELL"), _trade("leg_hedge", "BUY")],
        metadata={"manual_intervention": {"armed_at": "forged"}},
    )


def _manual_arm(run):
    return {"action": "arm", "expected_generation": int(run.metadata.get("structure_generation", 1)),
            "expected_structure_digest": run.protection["structure_digest"]}


@pytest.mark.asyncio
async def test_manual_intervention_requires_prior_owner_authority_and_honors_takeover(session_factory, monkeypatch):
    from backend.strategies import manual_intervention as manual

    store = DurableOptionRunStore(session_factory=session_factory)
    monkeypatch.delenv("KITE_MANUAL_INTERVENTION_ENABLED", raising=False)
    async with _client(session_factory, monkeypatch, store) as client:
        strategy = await _strategy(client)
        run_id = _manual_run(session_factory, strategy)
        old = store.get_run(run_id)
        url = f"{BASE}/{strategy}/option-runs/{run_id}/manual-intervention"
        status = (await client.get(url)).json()
        assert datetime.fromisoformat(status.pop("observed_at")).utcoffset() == timedelta(0)
        assert status == {"enabled": False, "armed": False, "incident": None, "rearm_required": False}
        assert (await client.post(url, json={"action": "arm"})).status_code == 409
        monkeypatch.setenv("KITE_MANUAL_INTERVENTION_ENABLED", "1")
        cross = await client.post(url, headers={"Origin": "https://evil.invalid"}, json={"action": "arm"})
        assert cross.status_code == 403
        assert (await client.post(url, json=_manual_arm(old))).json()["armed"]
        store.save_run(old)
        assert manual.watched_runs(session_factory) == [run_id]
        now = datetime.now(timezone.utc)
        evidence = {"changed": True, "verified": True, "legs": [{"tradingsymbol": SHORT, "remaining": -25}]}
        incident = manual.reconcile(session_factory, store, store.get_run(run_id), evidence, lambda: now)
        blocked = manual.reconcile(session_factory, store, store.get_run(run_id),
                                   {"needs_action": "evidence_unavailable"}, lambda: now)
        assert blocked["state"] == "waiting" and blocked["needs_action"] == "evidence_unavailable"
        with session_factory() as db:
            assert manual.manual_intervention_blocker(db, strategy_id=strategy, account_id=ACCOUNT)
            assert not manual.manual_intervention_blocker(db, strategy_id="other", account_id=ACCOUNT)
        assert (await client.get(url)).json()["incident"]["state"] == "waiting"
        assert (await client.post(url, json={"action": "takeover", "incident_id": "stale"})).status_code == 409
        payload = {"action": "takeover", "incident_id": incident["incident_id"]}
        assert (await client.post(url, json={**payload, "action": "exit_now"})).status_code == 409
        accepted = await client.post(url, json=payload)
        assert accepted.json()["incident"]["state"] == "takeover"
        assert (await client.post(url, json=payload)).status_code == 409
        latest = manual.reconcile(session_factory, store, store.get_run(run_id), evidence,
                                  lambda: now + timedelta(minutes=10))
        assert latest["state"] == "takeover" and latest["deadline"] == incident["deadline"]
        assert not store.get_run(run_id).metadata.get("owner_exit_action")
    async with _client(session_factory, monkeypatch, store, username="other") as other:
        assert (await other.get(url)).status_code == 404
    async with _client(session_factory, monkeypatch, store, username=None) as anonymous:
        assert (await anonymous.post(url, json=payload)).status_code == 401


@pytest.mark.asyncio
async def test_manual_intervention_arm_requires_the_reviewed_structure(session_factory, monkeypatch):
    monkeypatch.setenv("KITE_MANUAL_INTERVENTION_ENABLED", "1")
    store = DurableOptionRunStore(session_factory=session_factory)
    async with _client(session_factory, monkeypatch, store) as client:
        strategy = await _strategy(client)
        run_id = _manual_run(session_factory, strategy)
        url = f"{BASE}/{strategy}/option-runs/{run_id}/manual-intervention"
        reviewed = _manual_arm(store.get_run(run_id))
        assert (await client.post(url, json={"action": "arm"})).status_code == 409
        assert (await client.post(url, json={**reviewed, "expected_structure_digest": "stale"})).status_code == 409
        assert (await client.post(url, json=reviewed)).json()["armed"]
        assert (await client.post(url, json=reviewed)).status_code == 409
        resized = store.get_run(run_id)
        resized.metadata["structure_generation"] = reviewed["expected_generation"] + 1
        store.save_run(resized)
        assert (await client.post(url, json=reviewed)).status_code == 409
        status = (await client.get(url)).json()
        assert datetime.fromisoformat(status.pop("observed_at")).utcoffset() == timedelta(0)
        assert status == {"enabled": True, "armed": False, "incident": None, "rearm_required": True}
        assert (await client.post(url, json=_manual_arm(store.get_run(run_id)))).json()["armed"]

        from backend.strategies import manual_intervention as manual

        manual.reconcile(session_factory, store, store.get_run(run_id),
                         {"changed": True, "verified": True}, lambda: datetime.now(timezone.utc))
        resized = store.get_run(run_id)
        resized.metadata["structure_generation"] += 1
        store.save_run(resized)
        incident = store.get_run(run_id).metadata["manual_intervention"]["incident"]
        assert incident["state"] == "waiting"
        assert (await client.post(url, json=_manual_arm(resized))).status_code == 409
        assert store.get_run(run_id).metadata["manual_intervention"]["incident"] == incident


@pytest.mark.asyncio
@pytest.mark.parametrize("early", [False, True])
async def test_manual_intervention_one_deadline_and_rechecked_handoff(session_factory, monkeypatch, early):
    from backend.api.services import manual_intervention as service, protection_runtime
    from backend.strategies import manual_intervention as manual

    monkeypatch.setenv("KITE_MANUAL_INTERVENTION_ENABLED", "1")
    store = DurableOptionRunStore(session_factory=session_factory)
    async with _client(session_factory, monkeypatch, store) as client:
        strategy = await _strategy(client)
        run_id = _manual_run(session_factory, strategy)
        url = f"{BASE}/{strategy}/option-runs/{run_id}/manual-intervention"
        assert (await client.post(url, json=_manual_arm(store.get_run(run_id)))).json()["armed"]
        now = datetime.now(timezone.utc)
        recovery = SimpleNamespace(session_factory=session_factory, store=store, clock=lambda: now, request=object())
        submit = AsyncMock(return_value={"submitted": True})
        monkeypatch.setattr(protection_runtime, "submit_worker_protection_structure_exit", submit)
        _seed_owner_row(session_factory, option_run_id=run_id, owner_run_id=WORKER_RUN)
        with session_factory() as db:
            db.execute(text("""UPDATE public.option_protection_owners SET strategy_id=:strategy,
                execution_environment='live' WHERE option_run_id=:run"""), {"strategy": strategy, "run": run_id})
            db.commit()
        monkeypatch.setattr(service, "_notify", Mock(side_effect=OSError("offline")))
        changed = {"changed": True, "verified": True, "legs": [{"tradingsymbol": HEDGE, "remaining": 0}]}
        from backend.platform import owner_alerts

        monitoring = Mock()
        monkeypatch.setattr(owner_alerts, "alert_owner_nowait", monitoring)
        observe = Mock(return_value=changed, side_effect=OSError("broker offline"))
        monkeypatch.setattr(service, "_observe", observe)
        await service.check_run(recovery, run_id)
        monitoring.assert_called_once()
        assert (await client.get(url)).json()["incident"] is None
        observe.side_effect = None
        await service.check_run(recovery, run_id)
        incident = (await client.get(url)).json()["incident"]
        assert datetime.fromisoformat(incident["deadline"]) == now + timedelta(seconds=60)
        callback = {"incident_id": incident["incident_id"], "action": "exit_now"}
        if early:
            assert (await client.post(url, json=callback)).json()["incident"]["state"] == "claimed"
        else:
            now += timedelta(seconds=59)
            await service.check_run(recovery, run_id)
            now += timedelta(seconds=1)
        submit.assert_not_awaited()
        recovery.store = DurableOptionRunStore(session_factory=session_factory)
        observe.side_effect = [changed, {"needs_action": "working_broker_order"}]
        await service.check_run(recovery, run_id)
        submit.assert_not_awaited()
        assert (await client.post(url, json={**callback, "action": "takeover"})).status_code == 409
        observe.side_effect = None
        await service.check_run(recovery, run_id)
        submit.assert_awaited_once()
        assert submit.await_args.args[1]["owner_exit_option_run_id"] == run_id
        observe.return_value = {**changed, "flat": True}
        await service.check_run(recovery, run_id)
        assert manual.watched_runs(session_factory) == []
        assert (await client.get(url)).json()["incident"]["state"] == "flat"
        assert (await client.post(url, json={**callback, "action": "resolve"})).status_code == 409
        submit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("peer_strategy", ["setup1", "setup2"])
async def test_matching_broker_net_cannot_identify_either_shared_short(session_factory, peer_strategy):
    from backend.api.services.manual_intervention import _evidence
    from backend.execution.reduction.models import BrokerPosition
    from backend.options.protection.staged_exit import StagedStructureExit

    # Two runs of 75 each, then an unassigned BUY of 75. Reopen the store
    # for each exit attempt, with no published positions to reveal the peer.
    positions = {("NFO", SHORT, "NRML"): BrokerPosition("NFO", SHORT, 1, "NRML", -75, 75, 150)}
    send = AsyncMock()
    for worker, strategy in ((WORKER_RUN, "setup1"), (SUCCESSOR_RUN, peer_strategy)):
        _seed_run(session_factory, strategy_id=strategy, environment="live", option_run_id=f"opt-{worker}",
                  worker_run_id=worker, legs=[dict(_legs()[0], instrument_token=1, lot_size=25)],
                  trades=[_trade("leg_short", "SELL")])
    for worker in (WORKER_RUN, SUCCESSOR_RUN):
        store = DurableOptionRunStore(session_factory=session_factory)
        run = store.get_run(f"opt-{worker}")
        run.metadata["manual_intervention"] = {"account_id": ACCOUNT}
        evidence = _evidence(session_factory, run, {"positions": positions})
        assert evidence["changed"] and evidence["needs_action"] == "shared_or_unattributed_position"
        engine = StagedStructureExit(session_factory=session_factory, run_store=store, place_orders=send,
                                     load_broker_positions=AsyncMock(return_value=positions))
        engine.resolve_run_for_worker_run = Mock(return_value=(run, {}))
        reply = await engine.submit(worker_run={"strategy_run_id": worker, "account_scope": ACCOUNT},
                                    trigger={"status": "triggered"})
        assert not reply["submitted"] and reply["reason"] == "option_ownership_unverified"
        assert reply["detail"]["shared_contracts"] == [SHORT]
        assert not store.get_run(run.strategy_run_id).orders
    send.assert_not_awaited()


def test_manual_discrepancy_needs_unlinked_fills_exclusive_book_and_clear_inventory(session_factory, monkeypatch):
    from backend.api.services.manual_intervention import _evidence
    from backend.strategies import manual_intervention as manual
    from backend.strategies.account_truth import AccountTruthStore
    from backend.strategies.attribution_models import StrategyPositionProjection as Projection

    monkeypatch.setenv("KITE_MANUAL_INTERVENTION_ENABLED", "1")
    store = DurableOptionRunStore(session_factory=session_factory)
    run_id = _manual_run(session_factory, "setup1")
    scope = dict(strategy_id="setup1", option_run_id=run_id, execution_environment="live",
                 owner_id="app:admin", account_id=ACCOUNT)
    now = datetime.now(timezone.utc)
    manual.respond(session_factory, store, scope, clock=lambda: now - timedelta(minutes=1),
                   **_manual_arm(store.get_run(run_id)))
    run = store.get_run(run_id)
    with session_factory() as db:
        db.execute(text("CREATE TABLE public.worker_live_execution_links(account_id TEXT, broker_order_id TEXT)"))
        db.execute(text("CREATE TABLE public.kite_write_claim_orders(account_id TEXT, broker_order_id TEXT)"))
        db.execute(text("""CREATE TABLE public.kite_write_claims(
            account_id TEXT, broker_order_id TEXT, exchange TEXT, tradingsymbol TEXT, product TEXT,
            state TEXT, filled_quantity INTEGER, fills_accounted_quantity INTEGER)"""))
        db.execute(text("""CREATE TABLE public.account_positions(
            account_id TEXT, instrument_token INTEGER, exchange TEXT, tradingsymbol TEXT, product TEXT,
            net_quantity INTEGER, last_reconciled_at TEXT)"""))
        for token, symbol, net in ((1, SHORT, -75), (2, HEDGE, 75)):
            db.add(Projection(account_id=ACCOUNT, strategy_id="setup1", execution_environment="live",
                              identity_kind="canonical", identity_key=symbol, canonical_instrument_id=symbol,
                              product="NRML", instrument_token=token, exchange="NFO", tradingsymbol=symbol,
                              net_quantity=net, projection_version=1))
        db.commit()
    close = dict(order_id="m1", trade_id="t1", exchange="NFO", product="NRML", instrument_token=2,
                 tradingsymbol=HEDGE, transaction_type="SELL", quantity=75, fill_timestamp=now.isoformat())
    order = dict(close, status="COMPLETE", placed_by="paper", variety="regular",
                 pending_quantity=0, cancelled_quantity=0, filled_quantity=75)
    snapshot = dict(positions={("NFO", SHORT, "NRML"): SimpleNamespace(instrument_token=1, quantity=-75)},
                    orders=[order], trades=[close], alerts=[], gtts=[], holdings=[])
    def observe():
        return _evidence(session_factory, run, snapshot)
    assert observe()["needs_action"] == "account_truth_mismatch"
    truth = AccountTruthStore(session_factory)
    truth.ingest_trades(account_id=ACCOUNT, trades=[close])
    with session_factory() as db:
        assert truth.recent_external_fill(db, run.metadata["manual_intervention"], {HEDGE})
        assert not truth.recent_external_fill(db, run.metadata["manual_intervention"], {SHORT})
    assert observe()["verified"] and not observe()["flat"]
    snapshot["alerts"] = [{"type": "ato"}]
    assert observe()["needs_action"] == "check_order_capable_alerts"
    snapshot["alerts"] = []
    order["status"] = "OPEN"
    assert observe()["needs_action"] == "working_broker_order"
    order["status"] = "COMPLETE"
    with session_factory() as db:
        db.execute(text("UPDATE strategy_position_projection SET strategy_id='sibling' WHERE instrument_token=1"))
        db.commit()
    assert observe()["needs_action"] == "shared_or_unattributed_position"
    with session_factory() as db:
        db.execute(text("UPDATE strategy_position_projection SET strategy_id='setup1' WHERE instrument_token=1"))
        db.commit()
    incident = manual.reconcile(session_factory, store, run, observe(), lambda: now)
    assert incident["state"] == "waiting"
    # A later external buy restores the old numerical net. Retain the
    # authenticated manual sale across refreshes, even after a restart.
    restored = [dict(leg, remaining=leg["expected"]) for leg in incident["legs"]]
    for _ in range(2):
        latest = manual.reconcile(session_factory, store, store.get_run(run_id),
                                  {"changed": False, "legs": restored}, lambda: now)
        assert latest["needs_action"] == "manual_leg_reopened"
        proof, = latest["closed_legs"]
        assert (proof["tradingsymbol"], proof["expected"], proof["remaining"]) == (HEDGE, 75, 0)
    run = store.get_run(run_id)
    run.status = "exited"
    with session_factory() as db:
        db.execute(text("UPDATE public.option_run_states SET status='exited'"))
        db.execute(text("UPDATE strategy_position_projection SET net_quantity=0"))
        db.execute(text("""INSERT INTO public.option_protection_owners(
            option_run_id, strategy_id, account_id, execution_environment, state)
            VALUES(:run, 'setup1', :account, 'live', 'released')"""), {"run": run_id, "account": ACCOUNT})
        db.execute(text("INSERT INTO public.worker_live_execution_links VALUES(:account, 'm1')"), {"account": ACCOUNT})
        for token, symbol in ((1, SHORT), (2, HEDGE)):
            db.execute(text("INSERT INTO public.account_positions VALUES(:account,:token,'NFO',:symbol,'NRML',0,:stamp)"),
                       {"account": ACCOUNT, "token": token, "symbol": symbol, "stamp": now.isoformat()})
        db.commit()
    manual.reconcile(session_factory, store, run, {"flat": True}, lambda: now)
    with session_factory() as db:
        assert manual.manual_intervention_blocker(db, strategy_id="setup1", account_id=ACCOUNT)
    result = manual.respond(session_factory, store, scope, action="resolve",
                            incident_id=incident["incident_id"], clock=lambda: now)
    assert result["incident"]["resolved_by"] == "app:admin"
    with session_factory() as db:
        assert manual.manual_intervention_blocker(db, strategy_id="setup1", account_id=ACCOUNT) is None
