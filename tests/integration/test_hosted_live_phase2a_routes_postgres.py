"""Hosted LIVE Phase 2A acceptance: durable multi-step engine, CNC and MIS.

This is the Phase 2A evidence the Phase 1 suites could not give: every scenario
below is driven through the PUBLIC PRODUCTION ROUTES with a credential the
supervisor lifecycle actually minted, and reaches only the FAKE BROKER boundary.

Nothing here hand-inserts the credential, the job, the run binding, the proposal
or the plan. The order is always:

1. the operator logs in through ``/api/auth/login`` and creates the strategy,
   immutable version, admission policy and job through the owner routes;
2. ``POST /api/hosted-supervisor/jobs/{id}/claim`` then ``/prepare`` mints the
   child credential and creates the worker run + run binding;
3. the child submits a ``target_weights`` (CNC) or ``single_instrument`` (MIS)
   proposal over ``/api/algo-workers/worker/proposals`` with that token;
4. the operator reserves, approves and EXECUTES the frozen plan, which
   materializes the durable parent + every step claim atomically and dispatches
   only the steps with no unmet prerequisite;
5. the platform's ordinary ingestion artifacts drive the real
   ``LiveOutcomeConsumer``, whose shared sequence release pass is the production
   ``LivePlanExecutor.release_sequence``.

Only the broker intent handler, the market quote and the margin/funds reading are
faked. Operator auth, the supervisor credential, the hosted-attempt authority,
the proposal/compiler, the readers, the parent protocol, the per-leg claims, the
reservation ledger and the barrier are all production code.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

# The suite drives its own clock in a disposable database with no imported NSE
# calendar, so the market session is supplied as EVIDENCE through the production
# seam rather than guessed (see tests/support/market_session_stub.py).
from tests.support.kite_writer import fake_kite_writer  # noqa: F401
from tests.support.market_session_stub import open_market_session  # noqa: F401

PG_ADMIN = os.environ.get("RECONCILIATION_PG_ADMIN") or os.environ.get(
    "ACCEPTANCE_ADMIN_DSN", "postgresql://postgres:testonly@127.0.0.1:15433/postgres"
)

SUPERVISOR_CREDENTIAL = "phase2a-supervisor-credential"
APP_JWT_SECRET = "phase2a-jwt-secret"
APP_ADMIN_PASSWORD = "phase2a-operator-password"
RELIANCE = "RELIANCE"
INFY = "INFY"
RELIANCE_TOKEN = 738561
INFY_TOKEN = 408065
IST = timezone(timedelta(hours=5, minutes=30))


def _create_db() -> tuple[str, str]:
    import psycopg2

    name = f"kite_live_phase2a_{uuid.uuid4().hex[:10]}"
    conn = psycopg2.connect(PG_ADMIN)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{name}"')
    conn.close()
    return name, f"{PG_ADMIN.rpartition('/')[0]}/{name}"


def _drop_db(name: str) -> None:
    import psycopg2

    conn = psycopg2.connect(PG_ADMIN)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    conn.close()


@pytest.fixture
def pg():
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import NullPool

    # A FRESH disposable database per test. The live outcome consumer and the
    # sequence release pass are DELIBERATELY global (they scan every unresolved
    # live step), so sharing one database across scenarios would let one
    # scenario's withheld leg be released by another scenario's pass - and the
    # evidence would stop being about the plan under test.
    _CATALOG.clear()
    name, dsn = _create_db()
    try:
        os.environ["DATABASE_URL"] = dsn
        cfg = Config("backend/alembic.ini")
        cfg.set_main_option("sqlalchemy.url", dsn)
        cfg.set_main_option("script_location", "backend/alembic")
        command.upgrade(cfg, "head")
        engine = create_engine(dsn, poolclass=NullPool)
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        try:
            yield {"dsn": dsn, "factory": factory, "engine": engine}
        finally:
            engine.dispose()
    finally:
        _drop_db(name)


@pytest.fixture
def live_env(pg):
    broker_user_id = f"phase2a{uuid.uuid4().hex[:6]}"
    account_scope = f"kite:{broker_user_id}"
    saved = {}
    for key in (
        "APP_ADMIN_PASSWORD_HASH",
        "APP_ADMIN_PASSWORD_HASH_B64",
        "APP_ADMIN_PASSWORD_HASH_FILE",
    ):
        saved[key] = os.environ.pop(key, None)
    os.environ.update(
        {
            "DATABASE_URL": pg["dsn"],
            "APP_ENV": "development",
            "APP_ALLOW_INSECURE_DEV_AUTH": "true",
            "APP_ADMIN_USERNAME": "admin",
            "APP_ADMIN_PASSWORD": APP_ADMIN_PASSWORD,
            "APP_JWT_SECRET": APP_JWT_SECRET,
            "JWT_SECRET": APP_JWT_SECRET,
            "HOSTED_SUPERVISOR_CREDENTIAL": SUPERVISOR_CREDENTIAL,
            "HOSTED_STRATEGY_ACCOUNT_SCOPES": account_scope,
            "HOSTED_LIVE_ENABLED": "true",
            "HOSTED_LIVE_LANES": "cnc,mis,futures,options",
        }
    )
    # The live session reader resolves the account's broker session from the
    # platform's own store; this is that row, not a bypass of the reader.
    from sqlalchemy import text

    with pg["factory"]() as session:
        session.execute(
            text(
                "INSERT INTO public.kite_sessions "
                "(session_id, access_token, broker_user_id, created_at) "
                "VALUES ('system', 'phase2a-access-token', :uid, NOW())"
            ),
            {"uid": broker_user_id},
        )
        session.commit()
    try:
        yield {"account_scope": account_scope, "broker_user_id": broker_user_id}
    finally:
        for key in (
            "APP_ADMIN_PASSWORD",
            "APP_JWT_SECRET",
            "JWT_SECRET",
            "HOSTED_STRATEGY_ACCOUNT_SCOPES",
            "HOSTED_LIVE_ENABLED",
            "HOSTED_LIVE_LANES",
            "HOSTED_SUPERVISOR_CREDENTIAL",
        ):
            os.environ.pop(key, None)
        for key, value in saved.items():
            if value is not None:
                os.environ[key] = value


@pytest.fixture(autouse=True)
def _funds_boundary(monkeypatch):
    """The second fake: the broker margin/funds READ, exactly as Phase 1 does.

    The route's own margin reader would try to load a live broker session; the
    deployment under test has no broker, so the stated amount stands in for it.
    Every other route reader (session, authority, attribution, ledger) stays real.
    """
    from backend.api.routers import strategies as strategies_module

    monkeypatch.setattr(
        strategies_module,
        "_live_margin_evidence",
        lambda _scope, _plan: {
            "usable": 5_000_000.0,
            "as_of": datetime.now(timezone.utc).isoformat(),
        },
    )


#: The pinned catalog is seeded ONCE per disposable database: the identity keys
#: are globally unique, so a second insert would (correctly) violate the schema.
_CATALOG: dict = {}


def _seed_catalog(factory) -> dict:
    """A two-member pinned catalog: the portfolio scope this suite trades."""
    if _CATALOG:
        return _CATALOG
    from sqlalchemy import text

    generation = str(uuid.uuid4())
    universe_id = str(uuid.uuid4())
    revision_id = str(uuid.uuid4())
    instruments = {}
    with factory() as session:
        session.execute(
            text(
                "INSERT INTO public.instrument_catalog_generations (id, status, published_at) "
                "VALUES (:gen, 'published', NOW())"
            ),
            {"gen": generation},
        )
        for symbol, token in ((RELIANCE, RELIANCE_TOKEN), (INFY, INFY_TOKEN)):
            instrument_id = str(uuid.uuid4())
            instruments[symbol] = instrument_id
            session.execute(
                text(
                    "INSERT INTO public.instrument_catalog_records "
                    "(instrument_id, identity_key, public_key, exchange, tradingsymbol, "
                    " lifecycle_status, instrument_type, lot_size, tick_size, "
                    " current_generation_id) "
                    "VALUES (:iid, :key, :key, 'NSE', :symbol, 'active', 'EQ', 1, 0.05, :gen)"
                ),
                {
                    "iid": instrument_id,
                    "key": f"NSE:{symbol}",
                    "symbol": symbol,
                    "gen": generation,
                },
            )
            session.execute(
                text(
                    "INSERT INTO public.instrument_broker_mappings "
                    "(mapping_id, instrument_id, broker, broker_exchange, broker_symbol, "
                    " broker_token, valid_from_generation, is_current) "
                    "VALUES (:mid, :iid, 'kite', 'NSE', :symbol, :token, :gen, TRUE)"
                ),
                {
                    "mid": str(uuid.uuid4()),
                    "iid": instrument_id,
                    "symbol": symbol,
                    "token": token,
                    "gen": generation,
                },
            )
        session.execute(
            text(
                "INSERT INTO public.universes (id, owner_id, name, kind) "
                "VALUES (:uid, 'app:admin', :name, 'explicit')"
            ),
            {"uid": universe_id, "name": f"phase2a-{uuid.uuid4().hex[:6]}"},
        )
        session.execute(
            text(
                "INSERT INTO public.universe_revisions "
                "(id, universe_id, revision, members, member_count, source_generation) "
                "VALUES (:rid, :uid, 1, :members, :count, :gen)"
            ),
            {
                "rid": revision_id,
                "uid": universe_id,
                "members": [RELIANCE, INFY],
                "count": 2,
                "gen": generation,
            },
        )
        session.commit()
    _CATALOG.update(
        {
            "universe_revision_id": revision_id,
            "instruments": instruments,
            "generation": generation,
        }
    )
    return _CATALOG


class _FakeBroker:
    """The ONLY broker boundary. It accepts (or raises) and never fills."""

    def __init__(self, *, order_ids=(), fail_on=None):
        self.calls = []
        self._order_ids = list(order_ids)
        self._fail_on = int(fail_on) if fail_on is not None else None

    async def handle(self, intent, *, context=None):
        self.calls.append((intent, dict(context or {})))
        if self._fail_on is not None and len(self.calls) == self._fail_on:
            raise TimeoutError("socket closed mid-submit")
        index = min(len(self.calls) - 1, max(len(self._order_ids) - 1, 0))
        return {"result": {"order_id": self._order_ids[index] if self._order_ids else "OID-X"}}


class _Clock:
    """A movable clock: authority, quotes and the MIS square-off all read it."""

    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _build_app(factory, broker, clock, *, mis_clock=None, fail_margin=False):
    from fastapi import FastAPI

    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository
    from backend.api.routers import auth as auth_module
    from backend.api.routers import hosted_lifecycle, strategies, worker_auth, worker_execution, worker_executions
    from backend.api.routers import worker_proposals
    from backend.strategies.attribution import SqlAttributionStore
    from backend.strategies.execution import PaperPlanExecutor
    from backend.strategies.live_service import LivePlanExecutor
    from backend.strategies.settlement import ExecutionBarrier

    app = FastAPI(title="hosted live phase2a acceptance")
    for router in (
        auth_module.router,
        worker_auth.router,
        worker_execution.router,
        worker_executions.router,
        worker_proposals.router,
        strategies.router,
        hosted_lifecycle.router,
    ):
        app.include_router(router, prefix="/api")

    app.state.strategies_session_factory = factory
    app.state.attribution_store = SqlAttributionStore(session_factory=factory)
    app.state.algo_worker_repository = SqlAlchemyAlgoWorkerRepository(factory)
    app.state.settlement_barrier = ExecutionBarrier(session_factory=factory)
    app.state.proposal_store = None
    app.state.paper_runtime_service = None
    app.state.paper_plan_executor = PaperPlanExecutor(session_factory=factory)
    executor = LivePlanExecutor(
        session_factory=factory,
        intent_handler=broker,
        clock=clock,
        mis_clock=mis_clock or clock,
        quote_reader=lambda leg: {
            "instrument_id": str(leg.get("instrument_id") or ""),
            "ltp": 1500.0,
            "as_of": clock().isoformat(),
        },
        margin_reader=lambda account, plan: (
            None
            if fail_margin
            else {"usable": 5_000_000.0, "as_of": clock().isoformat()}
        ),
    )
    app.state.live_plan_executor = executor
    return app, executor


def _asgi_client(app):
    import httpx

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://phase2a"
    )


async def _operator_client(app):
    for stale in (
        "APP_ADMIN_PASSWORD_HASH",
        "APP_ADMIN_PASSWORD_HASH_B64",
        "APP_ADMIN_PASSWORD_HASH_FILE",
    ):
        os.environ.pop(stale, None)
    os.environ["APP_ADMIN_USERNAME"] = "admin"
    os.environ["APP_ADMIN_PASSWORD"] = APP_ADMIN_PASSWORD
    os.environ["APP_JWT_SECRET"] = APP_JWT_SECRET
    os.environ.setdefault("JWT_SECRET", APP_JWT_SECRET)
    client = _asgi_client(app)
    response = await client.post(
        "/api/auth/login", json={"username": "admin", "password": APP_ADMIN_PASSWORD}
    )
    assert response.status_code < 400, response.text
    return client


def _supervisor_headers():
    from backend.strategies import supervisor_auth

    return {supervisor_auth.HEADER_NAME: SUPERVISOR_CREDENTIAL}


async def _prepare_live_attempt(client, *, account_scope: str, lease_until: datetime):
    """A live strategy + version + policy + job + claim + REAL child credential."""
    created = await client.post(
        "/api/strategies",
        json={
            "name": f"Phase2A {uuid.uuid4().hex[:8]}",
            "description": None,
            "execution_mode": "live",
            "job_kind": "finite",
            "account_scope": account_scope,
            "max_duration_s": 172_800,
            "progress_deadline_s": 900,
            "stale_exit_policy": "none",
        },
    )
    assert created.status_code < 400, created.text
    strategy_id = str(created.json()["strategy_id"])

    version = await client.post(
        f"/api/strategies/{strategy_id}/versions",
        json={
            "source": "print('phase2a')",
            "parameters_schema": {"type": "object", "properties": {}},
            "capabilities": {"trade": True, "data": True},
        },
    )
    assert version.status_code < 400, version.text
    version_id = str(version.json().get("version_id") or "1")

    policy = await client.put(
        f"/api/strategies/{strategy_id}/admission-policy",
        json={"allocation_inr": 5_000_000.0},
    )
    assert policy.status_code < 400, policy.text

    job = await client.post(
        f"/api/strategies/{strategy_id}/jobs",
        json={
            "version_id": version_id,
            "job_kind": "finite",
            "execution_mode": "live",
            "params": {},
            "idempotency_key": f"phase2a-{uuid.uuid4().hex[:8]}",
        },
    )
    assert job.status_code < 400, job.text
    job_body = job.json().get("job") or {}
    job_id = str(job_body.get("job_id") or job_body.get("id") or "")
    assert job_id, job.text

    claim = await client.post(
        f"/api/hosted-supervisor/jobs/{job_id}/claim",
        json={
            "lease_owner": "phase2a-supervisor",
            "expected_lease_epoch": 0,
            "expected_attempt": 1,
            "lease_until": lease_until.isoformat(),
        },
        headers=_supervisor_headers(),
    )
    assert claim.status_code < 400, claim.text
    prepared = await client.post(
        f"/api/hosted-supervisor/jobs/{job_id}/prepare",
        json={
            "lease_owner": "phase2a-supervisor",
            "lease_epoch": int(claim.json()["lease_epoch"]),
            "attempt": 1,
        },
        headers=_supervisor_headers(),
    )
    assert prepared.status_code < 400, prepared.text
    body = prepared.json()
    return {
        "strategy_id": strategy_id,
        "job_id": job_id,
        "run_id": str(body["run_id"]),
        "child_headers": {
            "Authorization": f"Bearer {body['worker_token']}",
            "X-Worker-Session-Nonce": str(body["session_nonce"]),
        },
    }


async def _submit_proposal(client, attempt, body, *, account_scope):
    response = await client.post(
        "/api/algo-workers/worker/proposals",
        json={
            "evaluation_id": f"eval-{uuid.uuid4().hex[:8]}",
            "evaluation_kind": "run_now",
            "strategy_run_id": attempt["run_id"],
            "strategy_id": attempt["strategy_id"],
            "account_scope": account_scope,
            **body,
        },
        headers=attempt["child_headers"],
    )
    return response


async def _execute(client, strategy_id, plan_id, *, approve=True):
    reserved = await client.post(f"/api/strategies/{strategy_id}/plans/{plan_id}/reserve")
    assert reserved.status_code < 400, reserved.text
    reservation = reserved.json()
    published = await client.post(
        f"/api/strategies/{strategy_id}/positions/rebuild?environment=live"
    )
    assert published.status_code < 400, published.text
    if approve:
        approved = await client.post(
            f"/api/strategies/{strategy_id}/plans/{plan_id}/approval",
            json={
                "reservation_id": reservation["reservation_id"],
                "validity_seconds": 3600,
            },
        )
        assert approved.status_code < 400, approved.text
    executed = await client.post(f"/api/strategies/{strategy_id}/plans/{plan_id}/execute")
    return executed, reservation


def _ingest_fill(
    factory,
    *,
    account_id,
    run_id,
    order_id,
    trade_id,
    quantity,
    side,
    symbol,
    token,
    product="CNC",
    terminal=True,
):
    """One ordinary ingestion artifact: a trade fill plus the order's state.

    ``terminal=False`` is a PARTIAL fill: the trade is recorded and the order
    projection stays non-terminal, which is exactly what the broker reports while
    the rest of the order can still work.
    """
    from sqlalchemy import text

    status = "COMPLETE" if terminal else "OPEN"
    product = str(product).upper()
    with factory() as session:
        session.execute(
            text(
                "INSERT INTO live_order_intents (intent_id, client_order_ref, account_id, "
                " strategy_run_id, strategy_family, strategy_name, entry_surface, "
                " broker_order_id, execution_mode, status) "
                "VALUES (:iid, :ref, :account, :run, 'target_weights', :run, 'hosted_plan', "
                " :oid, 'live', 'placed')"
            ),
            {
                "iid": f"lint_{uuid.uuid4().hex[:8]}",
                "ref": f"KA-{trade_id}",
                "account": account_id,
                "run": run_id,
                "oid": order_id,
            },
        )
        session.execute(
            text(
                "INSERT INTO order_trade_fills (account_id, trade_id, order_id, "
                " instrument_token, exchange, tradingsymbol, product, transaction_type, "
                " quantity, price, fill_timestamp, applied_to_position) "
                "VALUES (:account, :tid, :oid, :token, 'NSE', :symbol, :product, :side, "
                " :qty, 1500.0, NOW(), true)"
            ),
            {
                "account": account_id,
                "tid": trade_id,
                "oid": order_id,
                "token": token,
                "symbol": symbol,
                "product": product,
                "side": side,
                "qty": int(quantity),
            },
        )
        session.execute(
            text(
                "INSERT INTO order_state_projection (account_id, order_id, latest_status, "
                " latest_event_timestamp, last_seen_filled_quantity, dirty_for_trade_sync, "
                " needs_reconcile, terminal, exchange, tradingsymbol, instrument_token, "
                " product, transaction_type, updated_at) "
                "VALUES (:account, :oid, :status, NOW(), :qty, false, false, :terminal, "
                " 'NSE', :symbol, :token, :product, :side, NOW()) "
                "ON CONFLICT (account_id, order_id) DO UPDATE SET latest_status = :status, "
                " last_seen_filled_quantity = :qty, terminal = :terminal"
            ),
            {
                "account": account_id,
                "oid": order_id,
                "status": status,
                "terminal": bool(terminal),
                "qty": int(quantity),
                "symbol": symbol,
                "token": token,
                "product": product,
                "side": side,
            },
        )
        session.commit()


def _claim(factory, plan_id, step_no):
    from sqlalchemy import text

    with factory() as session:
        return (
            session.execute(
                text(
                    "SELECT state, broker_order_ids, delta_snapshot, detail "
                    "FROM public.live_plan_submissions "
                    "WHERE plan_id = :pid AND step_no = :step"
                ),
                {"pid": plan_id, "step": int(step_no)},
            )
            .mappings()
            .first()
        )


def _claims(factory, plan_id):
    from sqlalchemy import text

    with factory() as session:
        rows = (
            session.execute(
                text(
                    "SELECT step_no, state, broker_order_ids, delta_snapshot, detail "
                    "FROM public.live_plan_submissions WHERE plan_id = :pid "
                    "ORDER BY step_no"
                ),
                {"pid": plan_id},
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def _execution(factory, plan_id):
    from sqlalchemy import text

    with factory() as session:
        return (
            session.execute(
                text(
                    "SELECT lane, state, step_spec, detail FROM public.live_plan_executions "
                    "WHERE plan_id = :pid"
                ),
                {"pid": plan_id},
            )
            .mappings()
            .first()
        )


def _attributed(factory, strategy_id, account_id):
    from sqlalchemy import text

    with factory() as session:
        return int(
            session.execute(
                text(
                    "SELECT COALESCE(SUM(net_quantity), 0) FROM strategy_position_projection "
                    "WHERE strategy_id = :sid AND account_id = :account "
                    "AND execution_environment = 'live'"
                ),
                {"sid": strategy_id, "account": account_id},
            ).scalar()
            or 0
        )


class _Env:
    """The shared per-test environment: disposable DB, app, clock, consumer."""

    def __init__(self, pg, live_env, *, broker=None, fail_margin=False):
        self.factory = pg["factory"]
        self.account_scope = live_env["account_scope"]
        self.broker = broker or _FakeBroker(order_ids=("O-A", "O-B", "O-C", "O-D"))
        # The REQUEST clock (authority, quote freshness, reservation windows) is
        # the real instant: the reservation the routes create is valid for 900s of
        # wall time, and this suite must not depend on the time of day it runs.
        self.clock = _Clock(datetime.now(timezone.utc))
        # Session timing is independent of the wall-clock lease and quote timestamps.
        self.session = _Clock(self.clock().astimezone(IST).replace(hour=11, minute=0))
        self.lease_until = max(datetime.now(timezone.utc), self.clock()) + timedelta(hours=12)
        self.app, self.executor = _build_app(
            self.factory,
            self.broker,
            self.clock,
            mis_clock=self.session,
            fail_margin=fail_margin,
        )

    def consumer(self):
        from backend.strategies.live_ingestion import LiveOutcomeConsumer

        return LiveOutcomeConsumer(
            session_factory=self.factory,
            clock=self.clock,
            sequence_releaser=self.executor.release_sequence,
        )


def test_option_chain_gating_is_option_only(pg, live_env):
    """CNC trades are untouched without options data; live options fail closed."""

    env = _Env(pg, live_env)
    catalog = _seed_catalog(env.factory)

    async def _run():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )

            # A live CNC plan is proposed, admitted and dispatched even though
            # this app deliberately has NO option session manager configured.
            cnc = await _submit_proposal(
                client,
                attempt,
                {
                    "target_kind": "target_weights",
                    "payload": {
                        "universe_revision_id": catalog["universe_revision_id"],
                        "target_weights": {RELIANCE: 0.0, INFY: 0.02},
                        "reference_prices": {RELIANCE: 1500.0, INFY: 1500.0},
                    },
                },
                account_scope=env.account_scope,
            )
            assert cnc.status_code < 400, cnc.text
            cnc_plan = cnc.json()["plan"]
            executed, _reservation = await _execute(
                client, attempt["strategy_id"], cnc_plan["plan_id"]
            )
            assert executed.status_code < 400, executed.text
            assert executed.json()["broker_order_ids"], executed.text

            # The same app refuses a LIVE option plan before compiling work.
            option = await _submit_proposal(
                client,
                attempt,
                {
                    "target_kind": "option_structure",
                    "payload": {
                        "legs": [
                            {
                                "instrument_token": 900001,
                                "exchange": "NFO",
                                "tradingsymbol": "NIFTY26OCT25000CE",
                                "side": "SELL",
                                "ratio": 1,
                                "reference_price": 100.0,
                            }
                        ],
                        "product": "NRML",
                        "underlying": "NIFTY",
                        "expiry": "2026-10-29",
                        "expiry_policy": "exit_before_cutoff",
                    },
                },
                account_scope=env.account_scope,
            )
            assert option.status_code == 422, option.text
            assert option.json()["detail"]["rejection_reason"] == (
                "OPTION_CHAIN_SNAPSHOT_UNAVAILABLE"
            ), option.text
            assert len(env.broker.calls) == 1
        finally:
            await client.aclose()

    asyncio.run(_run())


# ---------------------------------------------------------------- CNC basket


def test_cnc_full_snapshot_sequences_reductions_before_dependent_increases(pg, live_env):
    """The multi-step engine, end to end, over the public production routes.

    A full-snapshot portfolio target is an ORDERED set: the reducing leg is
    materialized ready and the increasing leg ``withheld`` behind it. A partial
    sell keeps the buy withheld and holds the parent's reservation. S2 releases
    only after the confirmed full sell, fresh quote/funds evidence and one
    keyed authorization event. A restart cannot send the buy again, and the
    parent reservation remains held until every leg is terminal.
    """
    from backend.strategies.live_ingestion import LiveOutcomeConsumer

    env = _Env(pg, live_env, broker=_FakeBroker(order_ids=("OID-INFY-ENTRY", "OID-INFY-EXIT", "OID-REL-BUY")))
    catalog = _seed_catalog(env.factory)
    revision_id = catalog["universe_revision_id"]

    async def _run():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            strategy_id = attempt["strategy_id"]
            # -- open a two-member book: INFY held, RELIANCE explicitly zero.
            entry = await _submit_proposal(
                client,
                attempt,
                {
                    "target_kind": "target_weights",
                    "payload": {
                        "universe_revision_id": revision_id,
                        "target_weights": {RELIANCE: 0.0, INFY: 0.02},
                        "reference_prices": {RELIANCE: 1500.0, INFY: 1500.0},
                    },
                },
                account_scope=env.account_scope,
            )
            assert entry.status_code < 400, entry.text
            entry_plan = entry.json()["plan"]
            entry_resolved = entry_plan["resolved_plan"]
            # FULL SNAPSHOT: the omitted member is an EXPLICIT zero, not an absence.
            zeros = {
                leg["tradingsymbol"]: leg["explicit_zero"] for leg in entry_resolved["legs"]
            }
            assert zeros == {RELIANCE: True, INFY: False}, zeros

            executed, _reservation = await _execute(client, strategy_id, entry_plan["plan_id"])
            assert executed.status_code < 400, executed.text
            assert executed.json()["broker_order_ids"] == ["OID-INFY-ENTRY"], executed.text
            entry_execution = _execution(env.factory, entry_plan["plan_id"])
            assert entry_execution is not None, "no durable parent for the one-leg plan"
            assert entry_execution["lane"] == "target_weights"
            assert entry_execution["state"] == "executing", dict(entry_execution)

            entry_order = executed.json()["broker_order_ids"][0]
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id=entry_order,
                trade_id="TR-INFY-1",
                quantity=66,
                side="BUY",
                symbol=INFY,
                token=INFY_TOKEN,
            )
            consumer = env.consumer()
            counts = await consumer.poll_once()
            assert counts["filled"] == 1, counts
            assert _attributed(env.factory, strategy_id, env.account_scope) == 66

            # -- the rebalancing plan: SELL INFY to zero, BUY RELIANCE.
            rebalance = await _submit_proposal(
                client,
                attempt,
                {
                    "target_kind": "target_weights",
                    "payload": {
                        "universe_revision_id": revision_id,
                        "target_weights": {RELIANCE: 0.04, INFY: 0.0},
                        "reference_prices": {RELIANCE: 1500.0, INFY: 1500.0},
                    },
                },
                account_scope=env.account_scope,
            )
            assert rebalance.status_code < 400, rebalance.text
            plan = rebalance.json()["plan"]
            plan_id = plan["plan_id"]
            executed, reservation = await _execute(client, strategy_id, plan_id)
            assert executed.status_code < 400, executed.text
            body = executed.json()
            # ONLY the reduction was sent: the increase has an unmet prerequisite.
            assert body["broker_order_ids"] == ["OID-INFY-EXIT"], body
            assert len(env.broker.calls) == 2, [c[0].payload for c in env.broker.calls]
            sell_intent, _ = env.broker.calls[-1]
            assert sell_intent.payload["order"]["transaction_type"] == "SELL"
            assert sell_intent.payload["order"]["tradingsymbol"] == INFY

            parent = _execution(env.factory, plan_id)
            assert parent["lane"] == "target_weights"
            spec_by_ref = {row["step_ref"]: row for row in parent["step_spec"]}
            assert len(parent["step_spec"]) == 2, parent["step_spec"]
            sell_spec = next(
                row for row in parent["step_spec"] if row["tradingsymbol"] == INFY
            )
            buy_spec = next(
                row for row in parent["step_spec"] if row["tradingsymbol"] == RELIANCE
            )
            assert sell_spec["depends_on"] == [], sell_spec
            assert buy_spec["depends_on"] == [sell_spec["step_no"]], buy_spec
            assert buy_spec["release_rule"] == "staged_funding_gate"
            assert set(spec_by_ref) == {sell_spec["step_ref"], buy_spec["step_ref"]}

            buy_claim = _claim(env.factory, plan_id, buy_spec["step_no"])
            assert buy_claim["state"] == "withheld", dict(buy_claim)
            assert list(buy_claim["broker_order_ids"]) == []
            # The withheld leg is IN-FLIGHT work for the settlement barrier.
            from backend.strategies.settlement import enumerate_inflight_work

            with env.factory() as session:
                kinds = {
                    item.kind
                    for item in enumerate_inflight_work(
                        account_id=env.account_scope,
                        strategy_id=strategy_id,
                        execution_environment="live",
                        db=session,
                    )
                }
            assert "live_submission_withheld" in kinds, kinds
            assert "live_plan_execution_executing" in kinds, kinds

            # -- a PARTIAL sell keeps the buy withheld and the capacity held.
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="OID-INFY-EXIT",
                trade_id="TR-INFY-2",
                quantity=30,
                side="SELL",
                symbol=INFY,
                token=INFY_TOKEN,
                terminal=False,
            )
            counts = await consumer.poll_once()
            assert counts["partial"] == 1, counts
            assert counts["sequence_released"] == 0, counts
            assert len(env.broker.calls) == 2, "a partial fill released a dependent leg"
            assert _claim(env.factory, plan_id, buy_spec["step_no"])["state"] == "withheld"
            parent = _execution(env.factory, plan_id)
            assert parent["state"] == "executing", dict(parent)
            held = env.executor.ledger.for_plan(plan_id)
            assert str(held["status"]) in ("active", "renewed"), held

            # -- the CONFIRMED full sell fill gives the gate its first executable
            # fact: only now may it read funds and authorize the exact buy.
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="OID-INFY-EXIT",
                trade_id="TR-INFY-3",
                quantity=36,
                side="SELL",
                symbol=INFY,
                token=INFY_TOKEN,
            )
            counts = await consumer.poll_once()
            assert counts["filled"] == 1, counts
            assert counts["sequence_released"] == 1, counts
            assert len(env.broker.calls) == 3, [c[0].payload for c in env.broker.calls]
            buy_intent, _ = env.broker.calls[-1]
            assert buy_intent.payload["order"]["transaction_type"] == "BUY"
            assert buy_intent.payload["order"]["tradingsymbol"] == RELIANCE
            buy_claim = _claim(env.factory, plan_id, buy_spec["step_no"])
            assert buy_claim["state"] == "pending", dict(buy_claim)
            assert list(buy_claim["broker_order_ids"]) == ["OID-REL-BUY"]

            with env.factory() as session:
                from sqlalchemy import text

                reservations = session.execute(
                    text(
                        "SELECT reservation_id FROM public.strategy_reservations "
                        "WHERE plan_id = :plan_id"
                    ),
                    {"plan_id": plan_id},
                ).scalars().all()
                authorizations = session.execute(
                    text(
                        "SELECT detail FROM public.strategy_reservation_events "
                        "WHERE reservation_id = :rid "
                        "AND event = 'staged_increase_authorized'"
                    ),
                    {"rid": str(reservations[0])},
                ).scalars().all()
            assert len(authorizations) == 1
            assert authorizations[0]["authorization_key"] == f"{plan_id}:{buy_spec['step_no']}"
            assert authorizations[0]["quote"]["ltp"] == 1500.0
            assert authorizations[0]["funds_evidence_sha256"]

            # -- restart / duplicate consumer: the durable claim is no longer
            # withheld, so neither path reauthorizes or retransmits the buy.
            calls_before = len(env.broker.calls)
            again = await env.executor.release_sequence()
            assert again["released"] == 0, again
            restarted = LiveOutcomeConsumer(
                session_factory=env.factory,
                clock=env.clock,
                sequence_releaser=_fresh_executor(env).release_sequence,
            )
            counts = await restarted.poll_once()
            assert counts["sequence_released"] == 0, counts
            assert len(env.broker.calls) == calls_before
            assert _claim(env.factory, plan_id, buy_spec["step_no"])["state"] == "pending"
            assert reservation["execution_environment"] == "live"

            # -- the buy's terminal proof is the LAST funding leg. Until it arrives,
            # the parent (and therefore the reservation) remains in flight.
            buy_order = list(buy_claim["broker_order_ids"])[0]
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id=buy_order,
                trade_id="TR-REL-1",
                quantity=int(buy_spec["quantity"]),
                side="BUY",
                symbol=RELIANCE,
                token=RELIANCE_TOKEN,
            )
            counts = await consumer.poll_once()
            assert counts["filled"] == 1, counts
            assert _claim(env.factory, plan_id, buy_spec["step_no"])["state"] == "filled"
            return {"plan_id": plan_id, "buy_step": buy_spec["step_no"], "strategy_id": strategy_id}
        finally:
            await client.aclose()

    result = asyncio.run(_run())
    # Only the terminal BUY let the parent settle; a real fill consumes capacity
    # rather than releasing it, even though a keyed authorization already exists.
    parent = _execution(env.factory, result["plan_id"])
    assert parent["state"] == "settled", dict(parent)
    reservation = env.executor.ledger.for_plan(result["plan_id"])
    assert reservation["status"] == "consumed", dict(reservation)


async def _cnc_weight_target(client, env, attempt, revision_id, *, reliance, infy):
    response = await _submit_proposal(
        client, attempt,
        {
            "target_kind": "target_weights",
            "payload": {
                "universe_revision_id": revision_id,
                "target_weights": {RELIANCE: reliance, INFY: infy},
                "reference_prices": {RELIANCE: 1500.0, INFY: 1500.0},
            },
        },
        account_scope=env.account_scope,
    )
    assert response.status_code < 400, response.text
    return response.json()["plan"]


@pytest.mark.parametrize("first_fill", [9, 3], ids=["settled", "partial"])
def test_invested_cnc_target_weights_can_rebalance(pg, live_env, first_fill):
    env = _Env(pg, live_env)
    catalog = _seed_catalog(env.factory)

    async def scenario():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            strategy_id = attempt["strategy_id"]
            prefix = f"/api/strategies/{strategy_id}"

            async def allocate(amount):
                response = await client.put(
                    f"{prefix}/admission-policy", json={"allocation_inr": amount},
                )
                assert response.status_code < 400, response.text

            async def target(reliance, infy):
                return await _cnc_weight_target(
                    client, env, attempt, catalog["universe_revision_id"],
                    reliance=reliance, infy=infy,
                )

            async def reserve(plan):
                return await client.post(f"{prefix}/plans/{plan['plan_id']}/reserve")

            await allocate(15000)
            settled = first_fill == 9
            entry = await target(0, 0.9 if settled else 0.6)
            executed, reservation = await _execute(client, strategy_id, entry["plan_id"])
            assert executed.status_code < 400, executed.text
            assert executed.json()["broker_order_ids"] == ["O-A"]
            _ingest_fill(
                env.factory, account_id=env.account_scope, run_id=attempt["run_id"],
                order_id="O-A", trade_id="TR-FIRST-MONTH", quantity=first_fill,
                side="BUY", symbol=INFY, token=INFY_TOKEN, terminal=settled,
            )
            if not settled:
                # Positions can publish the fill while the order still reads
                # pending to the live consumer. The published buy counts once.
                published = await client.post(f"{prefix}/positions/rebuild?environment=live")
                assert published.status_code < 400, published.text
                assert [claim["state"] for claim in _claims(env.factory, entry["plan_id"])] == ["pending"]
                assert _attributed(env.factory, strategy_id, env.account_scope) == first_fill
                unfinished = await reserve(await target(0.2, 0.3))
                assert unfinished.status_code < 400, unfinished.text
                assert unfinished.json()["reserved_notional_inr"] == 3000

            counts = await env.consumer().poll_once()
            assert counts["filled" if settled else "partial"] == 1, counts
            assert _attributed(env.factory, strategy_id, env.account_scope) == first_fill
            held = env.executor.ledger.get(reservation["reservation_id"])
            if settled:
                assert held["status"] == "consumed"
                rebalance = await target(0.9, 0)
                executed, _ = await _execute(client, strategy_id, rebalance["plan_id"])
                assert executed.status_code < 400, executed.text
                assert executed.json()["broker_order_ids"] == ["O-B"]
                assert len(env.broker.calls) == 2
                assert env.broker.calls[-1][0].payload["order"]["transaction_type"] == "SELL"
                _ingest_fill(
                    env.factory, account_id=env.account_scope, run_id=attempt["run_id"],
                    order_id="O-B", trade_id="TR-SECOND-MONTH-SELL", quantity=9,
                    side="SELL", symbol=INFY, token=INFY_TOKEN,
                )
                counts = await env.consumer().poll_once()
                assert counts["sequence_released"] == 1, counts
                assert env.broker.calls[-1][0].payload["order"]["transaction_type"] == "BUY"
                _ingest_fill(
                    env.factory, account_id=env.account_scope, run_id=attempt["run_id"],
                    order_id="O-C", trade_id="TR-SECOND-MONTH-BUY", quantity=9,
                    side="BUY", symbol=RELIANCE, token=RELIANCE_TOKEN,
                )
                counts = await env.consumer().poll_once()
                assert counts["filled"] == 1, counts

                above = await target(0.9, 0.1)
                reduction = await target(0.8, 0)
                await allocate(11000)
                refused = await reserve(above)
                assert refused.json()["detail"]["admission"]["rejection_reason"] == "ALLOCATION_EXCEEDED"
                reserved = await reserve(reduction)
                assert reserved.status_code < 400, reserved.text
                assert reserved.json()["reserved_notional_inr"] == 0
            else:
                assert held["status"] in ("active", "renewed")
                # Other commitments are the 4500 remainder and the 3000 reservation.
                refused = await reserve(await target(0.3, 0.3))
                admission = refused.json()["detail"]["admission"]
                assert admission["rejection_reason"] == "ALLOCATION_EXCEEDED"
                assert admission["detail"]["pending_commitments_inr"] == 7500
                assert admission["detail"]["projected_inr"] == 16500

                await _race_last_cnc_headroom(
                    env, [await target(0.2, 0.3), await target(0.2, 0.3)],
                )
        finally:
            await client.aclose()

    asyncio.run(scenario())


async def _race_last_cnc_headroom(env, plans):
    from threading import Barrier

    from backend.strategies.plan_pipeline import PlanExecutionPipeline
    from backend.strategies.reservations import CapacityExceeded

    ready = Barrier(2)
    pipeline = PlanExecutionPipeline(
        session_factory=env.factory,
        margin_reader=lambda account, plan: {"usable": 5000000, "as_of": env.clock()},
    )
    admit = pipeline.admit

    def admit_then_race(plan, *, environment):
        verdict = admit(plan, environment=environment)
        assert verdict["admitted"], verdict
        assert verdict["detail"]["projected_inr"] == 15000
        ready.wait(timeout=10)
        return verdict

    pipeline.admit = admit_then_race
    results = await asyncio.gather(*(
        asyncio.to_thread(pipeline.reserve, plan, environment="live", actor="app:admin")
        for plan in plans
    ), return_exceptions=True)
    accepted = [item for item in results if isinstance(item, dict)]
    declined = [item for item in results if isinstance(item, CapacityExceeded)]
    assert len(accepted) == len(declined) == 1, results
    assert accepted[0]["reserved_notional_inr"] == 3000
    assert declined[0].detail["scope"] == "strategy_post_plan"
    assert declined[0].detail["held_inr"] == 10500


def _fresh_executor(env):
    """A SECOND executor instance: another process reading the same durable rows."""
    _app, executor = _build_app(env.factory, env.broker, env.clock, mis_clock=env.session)
    return executor


async def _open_position(
    client, env, attempt, revision_id, *, order_id="OID-INFY-ENTRY", product="CNC"
):
    """Open a real attributed INFY book so a later plan must REDUCE it."""
    entry = await _submit_proposal(
        client,
        attempt,
        {
            "target_kind": "target_weights",
            "payload": {
                "universe_revision_id": revision_id,
                "product": product,
                "target_weights": {RELIANCE: 0.0, INFY: 0.02},
                "reference_prices": {RELIANCE: 1500.0, INFY: 1500.0},
            },
        },
        account_scope=env.account_scope,
    )
    assert entry.status_code < 400, entry.text
    plan_id = entry.json()["plan"]["plan_id"]
    executed, _reservation = await _execute(client, attempt["strategy_id"], plan_id)
    assert executed.status_code < 400, executed.text
    assert executed.json()["broker_order_ids"] == [order_id], executed.text
    _ingest_fill(
        env.factory,
        account_id=env.account_scope,
        run_id=attempt["run_id"],
        order_id=order_id,
        trade_id=f"TR-OPEN-{uuid.uuid4().hex[:6]}",
        quantity=66,
        side="BUY",
        symbol=INFY,
        token=INFY_TOKEN,
        product=product,
    )
    counts = await env.consumer().poll_once()
    assert counts["filled"] == 1, counts
    assert _attributed(env.factory, attempt["strategy_id"], env.account_scope) == 66


async def _rebalance_plan(client, env, attempt, revision_id, *, product="CNC"):
    """Materialize a two-leg plan: SELL INFY to zero, BUY RELIANCE."""
    response = await _submit_proposal(
        client,
        attempt,
        {
            "target_kind": "target_weights",
            "payload": {
                "universe_revision_id": revision_id,
                "product": product,
                "target_weights": {RELIANCE: 0.04, INFY: 0.0},
                "reference_prices": {RELIANCE: 1500.0, INFY: 1500.0},
            },
        },
        account_scope=env.account_scope,
    )
    assert response.status_code < 400, response.text
    plan_id = response.json()["plan"]["plan_id"]
    executed, _reservation = await _execute(client, attempt["strategy_id"], plan_id)
    assert executed.status_code < 400, executed.text
    parent = _execution(env.factory, plan_id)
    sell_spec = next(row for row in parent["step_spec"] if row["tradingsymbol"] == INFY)
    buy_spec = next(
        row for row in parent["step_spec"] if row["tradingsymbol"] == RELIANCE
    )
    return plan_id, sell_spec, buy_spec, executed.json()


def test_cnc_release_refuses_when_the_attempt_authority_is_gone(pg, live_env):
    """An expired/revoked attempt refuses the dependent leg AND names the reason.

    The sell fills, so the prerequisite IS met - and the release still places
    nothing, because the persisted authority no longer re-derives. That is the
    difference between "sequence the legs" and "keep trading".
    """
    from sqlalchemy import text

    env = _Env(
        pg,
        live_env,
        broker=_FakeBroker(order_ids=("OID-INFY-ENTRY", "OID-INFY-EXIT", "OID-REL-BUY")),
    )
    catalog = _seed_catalog(env.factory)
    revision_id = catalog["universe_revision_id"]

    async def _run():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            await _open_position(client, env, attempt, revision_id)
            plan_id, _sell_spec, buy_spec, body = await _rebalance_plan(
                client, env, attempt, revision_id
            )
            assert body["broker_order_ids"] == ["OID-INFY-EXIT"], body
            calls_before = len(env.broker.calls)

            # The attempt's credential is revoked, so the plan's authority is GONE
            # before the sell's fill is confirmed.
            with env.factory() as session:
                session.execute(
                    text(
                        "UPDATE public.algo_worker_tokens SET status = 'revoked' "
                        "WHERE token_id = (SELECT token_id FROM public.algo_worker_runs "
                        "WHERE strategy_run_id = :run)"
                    ),
                    {"run": attempt["run_id"]},
                )
                session.commit()

            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="OID-INFY-EXIT",
                trade_id="TR-EXIT-GONE",
                quantity=66,
                side="SELL",
                symbol=INFY,
                token=INFY_TOKEN,
            )
            counts = await env.consumer().poll_once()
            # The reduction still resolved (it was already sent); the dependent
            # increase did NOT, and the refusal is named on the claim.
            assert counts["filled"] == 1, counts
            assert counts["sequence_released"] == 0, counts
            assert counts["sequence_blocked"] >= 1, counts
            assert len(env.broker.calls) == calls_before, "an expired attempt placed an order"
            buy_claim = _claim(env.factory, plan_id, buy_spec["step_no"])
            assert buy_claim["state"] == "withheld", dict(buy_claim)
            assert buy_claim["detail"]["release_blocked"] == "TOKEN_NOT_ACTIVE", dict(
                buy_claim["detail"]
            )
            assert list(buy_claim["broker_order_ids"]) == []
            return plan_id
        finally:
            await client.aclose()

    plan_id = asyncio.run(_run())
    # The plan is NOT settled and NOT quietly resolved: the withheld leg keeps it
    # in flight until an operator disposes of it.
    parent = _execution(env.factory, plan_id)
    assert parent["state"] in ("executing", "planned", "blocked"), dict(parent)


def test_non_staged_uncertain_release_is_never_retransmitted(pg, live_env):
    """A transport-uncertain release keeps its work and is NEVER repeated.

    The basket is NON-CNC (MIS product), so it never enters the C1.1 staged
    funding lane: its dependent buy keeps the generic ``all_prerequisites_filled``
    rule and still releases once the reduction fills - no behaviour change. (A
    STAGED CNC basket's dependent buy is now gated; S1 pins that in the sibling
    test above.)
    """
    env = _Env(
        pg,
        live_env,
        broker=_FakeBroker(
            order_ids=("OID-INFY-ENTRY", "OID-INFY-EXIT", "OID-REL-BUY"), fail_on=3
        ),
    )
    catalog = _seed_catalog(env.factory)
    revision_id = catalog["universe_revision_id"]

    async def _run():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            await _open_position(client, env, attempt, revision_id, product="MIS")
            plan_id, _sell_spec, buy_spec, body = await _rebalance_plan(
                client, env, attempt, revision_id, product="MIS"
            )
            assert body["broker_order_ids"] == ["OID-INFY-EXIT"], body
            assert buy_spec["release_rule"] == "all_prerequisites_filled", buy_spec
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="OID-INFY-EXIT",
                trade_id="TR-EXIT-UNC",
                quantity=66,
                side="SELL",
                symbol=INFY,
                token=INFY_TOKEN,
                product="MIS",
            )
            counts = await env.consumer().poll_once()
            assert counts["sequence_released"] == 1, counts
            claim = _claim(env.factory, plan_id, buy_spec["step_no"])
            assert claim["state"] == "uncertain", dict(claim)
            calls_after_uncertain = len(env.broker.calls)
            assert calls_after_uncertain == 3, calls_after_uncertain

            # Two more passes - including from a SECOND executor instance - must
            # not place the order again: an unconfirmed outcome is recovery work.
            await env.executor.release_sequence()
            await _fresh_executor(env).release_sequence()
            counts = await env.consumer().poll_once()
            assert counts["sequence_released"] == 0, counts
            assert len(env.broker.calls) == calls_after_uncertain, [
                call[0].payload for call in env.broker.calls
            ]
            assert _claim(env.factory, plan_id, buy_spec["step_no"])["state"] == "uncertain"
        finally:
            await client.aclose()

    asyncio.run(_run())


# ---------------------------------------------------------------------- MIS


class _MisKite:
    def __init__(self, user_id):
        self.user_id = user_id
        self.access_token = f"phase2a-access-token-{user_id}"
        self.placed = {}
        self.trades = {}

    def profile(self):
        return {"user_id": self.user_id}

    def margins(self):
        return {"equity": {"available": {"live_balance": 1_000_000.0}}}

    def place_order(self, **order):
        order_id = f"MIS-{len(self.placed) + 1}"
        self.placed[order_id] = {
            **order, "order_id": order_id, "instrument_token": INFY_TOKEN,
            "order_timestamp": datetime.now(timezone.utc), "status": "OPEN",
            "filled_quantity": 0, "average_price": 1500,
        }
        return order_id

    def _post(self, route, *, url_args, params):
        assert route == "order.place"
        return self.place_order(**url_args, **params)

    def fill(self, order_id, quantity):
        order = self.placed[order_id]
        order["filled_quantity"] += quantity
        if order["filled_quantity"] == order["quantity"]:
            order["status"] = "COMPLETE"
        order["exchange_update_timestamp"] = datetime.now(timezone.utc)
        self.trades.setdefault(order_id, []).append({
            **order, "trade_id": f"{order_id}-{order['filled_quantity']}", "quantity": quantity,
        })

    def order_trades(self, order_id):
        return self.trades.get(order_id, [])

    def orders(self):
        return [dict(order) for order in self.placed.values()]


@pytest.fixture
def mis_kite(pg, live_env, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from backend.algo_runtime.intent_bridge import KiteOrdersIntentHandler
    from backend.api.routers import worker_execution
    from backend.broker_api.orders import order_runtime, service

    kite = _MisKite(live_env["broker_user_id"])
    factory = pg["factory"]
    monkeypatch.setattr("backend.app.database.SessionLocal", factory)
    monkeypatch.setattr("backend.strategies.journal_bridge.record_request_decision", lambda *_: None)
    monkeypatch.setattr("backend.strategies.journal_bridge.record_decision", lambda **_: None)
    monkeypatch.setattr(service, "SessionLocal", factory)
    monkeypatch.setattr("backend.broker_api.orders.live_order_intents.SessionLocal", factory)
    monkeypatch.setattr(order_runtime, "SessionLocal", factory)
    monkeypatch.setattr(order_runtime, "engine", pg["engine"])
    monkeypatch.setattr(order_runtime, "_ORDER_RUNTIME_SCHEMA_COMPAT_READY", True)
    monkeypatch.setattr(order_runtime, "publish_event", AsyncMock())
    monkeypatch.setattr(order_runtime, "LiveJournalProjector", lambda: SimpleNamespace(project=lambda **_: None))
    monkeypatch.setattr("backend.execution_accounting.kite_costs.build_live_order_cost_contract",
                        lambda **_: SimpleNamespace(journal_payload=lambda: {}))
    monkeypatch.setattr(worker_execution, "_load_live_kite_for_account", lambda _: kite)
    monkeypatch.setattr(worker_execution, "_refresh_live_account_state", AsyncMock(return_value={}))
    monkeypatch.setattr(worker_execution, "_live_broker_positions_for_attribution", AsyncMock(return_value=[]))
    monkeypatch.setattr(KiteOrdersIntentHandler, "_load_kite_client", lambda self, session_id: kite)

    cache = {}

    async def set_key(key, value, *, ex, nx=False):
        if nx and key in cache:
            return False
        cache[key] = value
        return True

    async def clear_key(_script, _keys, key, value):
        if cache.get(key) == value:
            del cache[key]

    monkeypatch.setattr(service, "get_redis", lambda: SimpleNamespace(
        get=AsyncMock(side_effect=cache.get), set=set_key, eval=clear_key,
    ))
    kite.ingestion = order_runtime.CanonicalOrderEventRuntime()
    kite.cache = SimpleNamespace(sync_account_cache_from_db=AsyncMock(), publish_snapshot=AsyncMock())
    return kite


async def _mis_plan(client, env, attempt, quantity, *, product="MIS"):
    response = await _submit_proposal(
        client, attempt,
        {"target_kind": "single_instrument", "payload": {
            "instrument_token": INFY_TOKEN, "exchange": "NSE", "tradingsymbol": INFY,
            "product": product, "target_quantity": quantity, "reference_price": 1500.0,
        }},
        account_scope=env.account_scope,
    )
    assert response.status_code < 400, response.text
    return response.json()["plan"]["plan_id"]


async def _mis_fill(kite, env, order_id, quantity, *, publish=True):
    kite.fill(order_id, quantity)
    await kite.ingestion.ingest_order_book(env.account_scope, [kite.placed[order_id]])
    assert await kite.ingestion.process_pending_events() == 1
    assert await kite.ingestion.sync_dirty_orders(
        kite, kite.cache, account_id=env.account_scope, order_ids=[order_id],
    ) == 1
    if publish:
        return await env.consumer().poll_once()


async def _request_mis_exit(client, attempt, plan_id):
    response = await client.post(
        "/api/algo-workers/worker/executions", headers=attempt["child_headers"],
        json={"strategy_run_id": attempt["run_id"], "plan_id": plan_id, "idempotency_key": "mis-exit"},
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.parametrize("exit_path", ["strategy", "partial_entry", "squareoff", "concurrent", "stale_book"])
def test_mis_exit_through_worker_route_and_writer(pg, live_env, mis_kite, fake_kite_writer, monkeypatch, exit_path):
    from contextlib import aclosing
    from types import SimpleNamespace

    from backend.algo_runtime.intent_bridge import KiteOrdersIntentHandler
    from backend.api.services.protection import BackendProtectionConfig, evaluate_backend_protection
    from backend.api.services.protection_runtime import submit_worker_protection_exit
    from backend.broker_api.orders import service
    from backend.strategies.attribution import publish_book_now
    from backend.strategies.execution_requests import ExecutionRequestService
    from backend.strategies.mis_squareoff import squareoff_schedule
    from backend.strategies.plan_pipeline import PlanExecutionPipeline

    env = _Env(pg, live_env, broker=KiteOrdersIntentHandler(session_factory=pg["factory"]))
    _seed_catalog(env.factory)
    requests = ExecutionRequestService(
        env.factory, pipeline=PlanExecutionPipeline(env.factory, live_executor_factory=lambda: env.executor),
    )

    async def run():
        async with fake_kite_writer() as writer, aclosing(await _operator_client(env.app)) as client:
            writer._interval = 0
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until,
            )
            strategy_id = attempt["strategy_id"]
            entry = await _mis_plan(client, env, attempt, 5)
            executed, _ = await _execute(client, strategy_id, entry)
            assert executed.status_code == 200, executed.text
            assert executed.json()["broker_order_ids"] == ["MIS-1"], executed.text
            held = 2 if exit_path == "partial_entry" else 5
            entry_counts = await _mis_fill(mis_kite, env, "MIS-1", held)
            assert entry_counts["partial" if exit_path == "partial_entry" else "filled"] == 1, entry_counts
            assert _attributed(env.factory, strategy_id, env.account_scope) == held

            async def squareoff():
                repo = env.app.state.algo_worker_repository
                book = await repo.get_strategy_book_for_run(strategy_run_id=attempt["run_id"])
                state = evaluate_backend_protection(
                    BackendProtectionConfig(enabled=True, operations={"mis_squareoff_buffer_sec": 0}),
                    state={}, positions=book["legs"], heartbeat_age_sec=0,
                    now=env.session().replace(hour=15, minute=20), squareoff_schedule=squareoff_schedule(),
                )
                if not state.get("triggered_rule"):
                    return None
                assert state["triggered_rule"] == "mis_squareoff_buffer", state
                return await submit_worker_protection_exit(
                    SimpleNamespace(app=env.app, headers={}), await repo.get_run(attempt["run_id"]), state,
                )

            async def dispatch():
                claimed, = requests.claim_next()
                assert claimed["request_id"] == request["request_id"]
                return await requests.dispatch(claimed["request_id"], claim_id=claimed["dispatch_claim_id"])

            if exit_path == "squareoff":
                squared = await squareoff()
                assert squared["result"]["status"] == "success", squared
            else:
                plan_id = await _mis_plan(client, env, attempt, 0)
                request = await _request_mis_exit(client, attempt, plan_id)
                assert request["status"] == "queued", request
                assert request["approval_id"] is None
                if exit_path == "concurrent":
                    # The hosted order has been accepted but still works when
                    # square-off claims the same coordinate.
                    original = service.OrdersService._record_accepted_claim
                    entered = asyncio.Event()
                    release = asyncio.Event()

                    async def pause_ack(*args, **kwargs):
                        result = await original(*args, **kwargs)
                        entered.set()
                        await release.wait()
                        return result

                    with monkeypatch.context() as patch:
                        patch.setattr(service.OrdersService, "_record_accepted_claim", staticmethod(pause_ack))
                        task = asyncio.create_task(dispatch())
                        try:
                            await asyncio.wait_for(entered.wait(), timeout=10)
                            squared = await squareoff()
                            blocked = squared["result"]["results"][0]
                            assert blocked["not_sent"] and "COORDINATE_WORKING" in blocked["error"], squared
                        finally:
                            release.set()
                            result = await task
                elif exit_path == "stale_book":
                    # Let the other exit book a terminal claim and its fills
                    # after the hosted step is sized, but before its write claim.
                    original_handle = env.broker.handle

                    async def squareoff_before_claim(intent, *, context):
                        squared = await squareoff()
                        assert squared["result"]["status"] == "success", squared
                        await _mis_fill(mis_kite, env, "MIS-2", held, publish=False)
                        assert _attributed(env.factory, strategy_id, env.account_scope) == held
                        return await original_handle(intent, context=context)

                    with monkeypatch.context() as patch:
                        patch.setattr(env.broker, "handle", squareoff_before_claim)
                        result = await dispatch()
                    assert result["status"] == "refused", result
                    assert result["refusal_code"] == "LIVE_MIS_EXIT_SIZE_CHANGED", result
                else:
                    result = await dispatch()
                if exit_path != "stale_book":
                    assert result["status"] == "executed", (result["refusal_code"], result["refusal_detail"], result["execution_detail"])
                    assert result["execution_detail"]["result"]["broker_order_ids"] == ["MIS-2"], result
                    assert result["approval_id"] is None
                replay = await _request_mis_exit(client, attempt, plan_id)
                assert replay["idempotent"] and replay["request_id"] == request["request_id"]
                assert requests.claim_next() == []

            assert [(o["transaction_type"], o["quantity"]) for o in mis_kite.placed.values()] == [
                ("BUY", 5), ("SELL", held),
            ]
            if exit_path != "stale_book":
                exit_counts = await _mis_fill(mis_kite, env, "MIS-2", held)
                if exit_path == "squareoff":
                    publish_book_now(env.factory, account_id=env.account_scope, strategy_id=strategy_id,
                                     execution_environment="live")
                else:
                    assert exit_counts["filled"] == 1, exit_counts
            assert _attributed(env.factory, strategy_id, env.account_scope) == 0
            assert await squareoff() is None
            assert len(mis_kite.placed) == 2
            if exit_path == "strategy":
                env.session.now = env.session().replace(hour=15, minute=20)
                late_plan = await _mis_plan(client, env, attempt, 5)
                refused, _ = await _execute(client, strategy_id, late_plan)
                assert refused.status_code == 409, refused.text
                assert refused.json()["detail"]["rejection_reason"] == "MIS_ENTRY_CUTOFF_PASSED"
                assert len(mis_kite.placed) == 2

    asyncio.run(run())


@pytest.fixture
def legacy_mis_builder(monkeypatch):
    """Materialize the exact legacy rule through the normal plan route."""
    from dataclasses import replace
    from backend.strategies import live_sequence

    def build(ctx):
        return [
            replace(step, release_rule=live_sequence.RULE_MIS_SQUAREOFF)
            if step.quantity and not step.increases_exposure else step
            for step in live_sequence.build_mis_steps(ctx)
        ]

    monkeypatch.setitem(live_sequence._LANE_BUILDERS, live_sequence.LANE_MIS, build)


def test_legacy_mis_squareoff_retains_its_clock(pg, live_env, legacy_mis_builder):
    """MIS: the platform's own square-off clock releases the exit, never a guess.

    A risk-REDUCING MIS step is materialized ``withheld``. Before the exchange's
    scheduled square-off it stays withheld with a NAMED blocker and nothing is
    sent; once the schedule is due, the step is released, sized to the strategy's
    ATTRIBUTED quantity, and the platform records its own square-off evidence.
    """
    from sqlalchemy import text

    env = _Env(pg, live_env, broker=_FakeBroker(order_ids=("OID-MIS-ENTRY", "OID-MIS-EXIT")))
    _seed_catalog(env.factory)

    async def _run():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            strategy_id = attempt["strategy_id"]

            entry = await _submit_proposal(
                client,
                attempt,
                {
                    "target_kind": "single_instrument",
                    "payload": {
                        "instrument_token": INFY_TOKEN,
                        "exchange": "NSE",
                        "tradingsymbol": INFY,
                        "product": "MIS",
                        "target_quantity": 5,
                        "reference_price": 1500.0,
                    },
                },
                account_scope=env.account_scope,
            )
            assert entry.status_code < 400, entry.text
            entry_plan = entry.json()["plan"]
            assert entry_plan["plan_kind"] == "single_instrument"
            assert entry_plan["resolved_plan"]["legs"][0]["product"] == "MIS"
            executed, _reservation = await _execute(client, strategy_id, entry_plan["plan_id"])
            assert executed.status_code < 400, executed.text
            assert executed.json()["broker_order_ids"] == ["OID-MIS-ENTRY"], executed.text
            intent, _ = env.broker.calls[-1]
            assert intent.payload["order"]["product"] == "MIS"
            assert intent.payload["order"]["transaction_type"] == "BUY"

            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="OID-MIS-ENTRY",
                trade_id="TR-MIS-1",
                quantity=5,
                side="BUY",
                symbol=INFY,
                token=INFY_TOKEN,
                product="MIS",
            )
            counts = await env.consumer().poll_once()
            assert counts["filled"] == 1, counts
            assert _attributed(env.factory, strategy_id, env.account_scope) == 5

            # -- the intraday exit: materialized withheld, nothing sent.
            exit_proposal = await _submit_proposal(
                client,
                attempt,
                {
                    "target_kind": "single_instrument",
                    "payload": {
                        "instrument_token": INFY_TOKEN,
                        "exchange": "NSE",
                        "tradingsymbol": INFY,
                        "product": "MIS",
                        "target_quantity": 0,
                        "reference_price": 1500.0,
                    },
                },
                account_scope=env.account_scope,
            )
            assert exit_proposal.status_code < 400, exit_proposal.text
            exit_plan_id = exit_proposal.json()["plan"]["plan_id"]
            # Attributed +5 is not enough on its own: the exit needs no capacity.
            exit_executed, _res = await _execute(client, strategy_id, exit_plan_id)
            assert exit_executed.status_code < 400, exit_executed.text
            assert exit_executed.json()["broker_order_ids"] == [], exit_executed.text
            calls_after_freeze = len(env.broker.calls)
            assert calls_after_freeze == 1, calls_after_freeze
            parent = _execution(env.factory, exit_plan_id)
            assert parent["lane"] == "mis", dict(parent)
            spec = parent["step_spec"][0]
            assert spec["release_rule"] == "mis_squareoff", spec
            claim = _claim(env.factory, exit_plan_id, spec["step_no"])
            assert claim["state"] == "withheld", dict(claim)

            # -- BEFORE the schedule: refused by NAME, and NOTHING is placed.
            today_ist = env.clock().astimezone(IST).date()
            before = datetime(
                today_ist.year, today_ist.month, today_ist.day, 11, 0, tzinfo=IST
            )
            env.session.now = before
            counts = await env.consumer().poll_once()
            assert counts["sequence_released"] == 0, counts
            assert counts["sequence_blocked"] >= 1, {
                key: counts.get(key)
                for key in ("sequence_released", "sequence_blocked", "sequence_error")
            }
            assert len(env.broker.calls) == calls_after_freeze, "a guessed close was placed"
            claim = _claim(env.factory, exit_plan_id, spec["step_no"])
            assert claim["state"] == "withheld", dict(claim)
            assert claim["detail"]["release_blocked"] == "MIS_SQUAREOFF_NOT_DUE", dict(
                claim["detail"]
            )
            with env.factory() as session:
                evidence = session.execute(
                    text(
                        "SELECT COUNT(*) FROM public.strategy_squareoff_evidence "
                        "WHERE strategy_run_id = :run"
                    ),
                    {"run": attempt["run_id"]},
                ).scalar()
            assert int(evidence or 0) == 0, "square-off evidence without a square-off"

            # -- AT the schedule: the platform's own clock releases the exit.
            env.session.now = datetime(
                today_ist.year, today_ist.month, today_ist.day, 15, 25, tzinfo=IST
            )
            counts = await env.consumer().poll_once()
            assert counts["sequence_released"] == 1, counts
            assert len(env.broker.calls) == calls_after_freeze + 1
            exit_intent, _ = env.broker.calls[-1]
            assert exit_intent.payload["order"]["transaction_type"] == "SELL"
            assert exit_intent.payload["order"]["quantity"] == 5
            assert exit_intent.payload["order"]["product"] == "MIS"

            with env.factory() as session:
                row = (
                    session.execute(
                        text(
                            "SELECT outcome, product, exchange, exit_claim_id, detail "
                            "FROM public.strategy_squareoff_evidence "
                            "WHERE strategy_run_id = :run"
                        ),
                        {"run": attempt["run_id"]},
                    )
                    .mappings()
                    .first()
                )
            assert row is not None, "no platform square-off evidence"
            assert str(row["outcome"]) == "squared_off", dict(row)
            assert str(row["product"]) == "MIS"
            assert str(row["exchange"]) == "NSE"
            assert str(row["exit_claim_id"]) == spec["step_ref"]
            detail = row["detail"] if isinstance(row["detail"], dict) else {}
            assert detail.get("release_authority") == "squareoff_clock", detail
            assert detail.get("released_quantity") == 5, detail

            # -- the exit fill closes the book and settles the parent.
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="OID-MIS-EXIT",
                trade_id="TR-MIS-2",
                quantity=5,
                side="SELL",
                symbol=INFY,
                token=INFY_TOKEN,
                product="MIS",
            )
            counts = await env.consumer().poll_once()
            assert counts["filled"] == 1, counts
            assert _attributed(env.factory, strategy_id, env.account_scope) == 0
            settled = _execution(env.factory, exit_plan_id)
            assert settled["state"] == "settled", dict(settled)
            return exit_plan_id
        finally:
            await client.aclose()

    asyncio.run(_run())
# --------------------------------------------------- residual disposition


async def _drive_step_to_repair_required(env, *, order_id, filled, cancelled_residual):
    """A real live step whose broker order was terminally CANCELLED with a residual."""
    from sqlalchemy import text

    with env.factory() as session:
        session.execute(
            text(
                "UPDATE public.order_state_projection SET latest_status = 'CANCELLED', "
                " last_seen_filled_quantity = :filled, terminal = true "
                "WHERE account_id = :account AND order_id = :oid"
            ),
            {"account": env.account_scope, "oid": order_id, "filled": int(filled)},
        )
        session.commit()
    _ = cancelled_residual
    counts = await env.consumer().poll_once()
    assert counts["repair_required"] == 1, counts


async def _materialized_parent_with_withheld_leg(client, env, attempt, revision_id):
    """A parent whose SELL leg filled (66) and whose BUY leg is still withheld."""
    await _open_position(client, env, attempt, revision_id)
    plan_id, _sell_spec, buy_spec, body = await _rebalance_plan(
        client, env, attempt, revision_id
    )
    assert body["broker_order_ids"] == ["OID-INFY-EXIT"], body
    return plan_id, buy_spec


def test_residual_disposition_retains_the_capacity_of_other_legs(pg, live_env):
    """Abandoning ONE residual never releases another leg's allocation.

    Leg 1 fills and leg 2 is still ``withheld``, so the parent's reservation must
    stay exactly where it is: releasing it would un-fund the leg that has not been
    submitted yet. The disposition is bounded, idempotent and audited once.
    """
    from sqlalchemy import text

    from backend.strategies.live_repair import LiveRepairRefusal, LiveRepairService

    env = _Env(pg, live_env, broker=_FakeBroker(order_ids=("OID-INFY-ENTRY", "OID-INFY-EXIT", "OID-REL-BUY")))
    catalog = _seed_catalog(env.factory)
    revision_id = catalog["universe_revision_id"]

    async def _run():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            plan_id, buy_spec = await _materialized_parent_with_withheld_leg(
                client, env, attempt, revision_id
            )
            # The reduction partially fills and is then terminally cancelled: the
            # step is a residual an operator must decide about.
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="OID-INFY-EXIT",
                trade_id="TR-RESIDUAL-1",
                quantity=40,
                side="SELL",
                symbol=INFY,
                token=INFY_TOKEN,
                terminal=False,
            )
            await _drive_step_to_repair_required(
                env, order_id="OID-INFY-EXIT", filled=40, cancelled_residual=26
            )

            # While the attempt is live the disposition is refused outright.
            service = LiveRepairService(
                session_factory=env.factory, clock=env.clock, authority_reader=_live_reader(env)
            )
            with pytest.raises(LiveRepairRefusal) as ctx:
                service.abandon_residual(
                    plan_id=plan_id, actor="operator", reason="operator decision"
                )
            assert ctx.value.reason_code == "LIVE_AUTHORITY_STILL_ACTIVE", ctx.value.detail

            # The operator stops the attempt: the authority is provably gone.
            _stop_attempt(env, attempt)
            result = service.abandon_residual(
                plan_id=plan_id, actor="operator", reason="residual will not be worked"
            )
            assert result["state"] == "residual_abandoned", result
            capacity = result["disposition"]
            # The OTHER leg is still withheld, so nothing may be released.
            assert capacity["capacity_state"] == "retained", capacity
            assert capacity["capacity_released"] is False, capacity
            assert capacity["capacity_retained"] is True, capacity
            assert buy_spec["step_no"] in capacity["outstanding_legs"], capacity
            reservation = service.ledger.for_plan(plan_id)
            assert str(reservation["status"]) in ("active", "renewed"), reservation
            assert _claim(env.factory, plan_id, buy_spec["step_no"])["state"] == "withheld"

            # Idempotent: the second call reports the SAME decision and writes
            # neither a second audit row nor a second barrier event.
            barrier = _barrier_event_count(env, plan_id)
            again = service.abandon_residual(plan_id=plan_id, actor="operator")
            assert again["idempotent"] is True, again
            assert _audit_rows(env, plan_id) == 1
            assert _barrier_event_count(env, plan_id) == barrier
            return plan_id
        finally:
            await client.aclose()

    asyncio.run(_run())


def test_residual_disposition_consumes_capacity_a_real_fill_backs(pg, live_env):
    """A partial fill means the reservation backs exposure: it is consumed, not freed."""
    from backend.strategies.live_repair import LiveRepairService

    env = _Env(pg, live_env, broker=_FakeBroker(order_ids=("OID-INFY-ENTRY", "OID-INFY-EXIT", "OID-REL-BUY")))
    catalog = _seed_catalog(env.factory)
    revision_id = catalog["universe_revision_id"]

    async def _run():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            # A ONE-leg plan, so abandoning its residual leaves every leg terminal:
            # that is the only shape in which the settlement rule may act.
            entry = await _submit_proposal(
                client,
                attempt,
                {
                    "target_kind": "target_weights",
                    "payload": {
                        "universe_revision_id": revision_id,
                        "target_weights": {RELIANCE: 0.0, INFY: 0.02},
                        "reference_prices": {RELIANCE: 1500.0, INFY: 1500.0},
                    },
                },
                account_scope=env.account_scope,
            )
            assert entry.status_code < 400, entry.text
            plan_id = entry.json()["plan"]["plan_id"]
            executed, _reservation = await _execute(client, attempt["strategy_id"], plan_id)
            assert executed.status_code < 400, executed.text
            assert executed.json()["broker_order_ids"] == ["OID-INFY-ENTRY"], executed.text
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="OID-INFY-ENTRY",
                trade_id="TR-RESIDUAL-2",
                quantity=40,
                side="BUY",
                symbol=INFY,
                token=INFY_TOKEN,
                terminal=False,
            )
            await _drive_step_to_repair_required(
                env, order_id="OID-INFY-ENTRY", filled=40, cancelled_residual=26
            )
            _stop_attempt(env, attempt)
            service = LiveRepairService(
                session_factory=env.factory, clock=env.clock, authority_reader=_live_reader(env)
            )
            result = service.abandon_residual(plan_id=plan_id, actor="operator")
            capacity = result["disposition"]
            # 40 of the order FILLED, so the reservation now backs real exposure:
            # it is CONSUMED (the ledger cannot release part of it) rather than
            # handed back to the owner as if nothing had happened.
            assert capacity["capacity_state"] == "settled", capacity
            assert capacity["capacity_consumed"] is True, capacity
            assert capacity["capacity_released"] is False, capacity
            reservation = service.ledger.for_plan(plan_id)
            assert str(reservation["status"]) == "consumed", reservation
            return plan_id
        finally:
            await client.aclose()

    asyncio.run(_run())


def test_residual_disposition_rolls_back_when_the_audit_write_fails(pg, live_env):
    """An audit failure must leave the step untouched - no partial disposition."""
    from backend.strategies.live_repair import LIVE_ENVIRONMENT, LiveRepairService

    env = _Env(pg, live_env, broker=_FakeBroker(order_ids=("OID-INFY-ENTRY", "OID-INFY-EXIT", "OID-REL-BUY")))
    catalog = _seed_catalog(env.factory)
    revision_id = catalog["universe_revision_id"]

    async def _run():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            plan_id, _buy_spec = await _materialized_parent_with_withheld_leg(
                client, env, attempt, revision_id
            )
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="OID-INFY-EXIT",
                trade_id="TR-RESIDUAL-3",
                quantity=40,
                side="SELL",
                symbol=INFY,
                token=INFY_TOKEN,
                terminal=False,
            )
            await _drive_step_to_repair_required(
                env, order_id="OID-INFY-EXIT", filled=40, cancelled_residual=26
            )
            _stop_attempt(env, attempt)
            service = LiveRepairService(
                session_factory=env.factory, clock=env.clock, authority_reader=_live_reader(env)
            )
            barrier_before = _barrier_event_count(env, plan_id)

            def _boom(*_args, **_kwargs):
                raise RuntimeError("audit store unavailable")

            service._record_trail = _boom  # type: ignore[assignment]
            with pytest.raises(Exception) as ctx:
                service.abandon_residual(plan_id=plan_id, actor="operator")
            assert getattr(ctx.value, "reason_code", "") == "LIVE_REPAIR_DISPOSITION_FAILED"
            assert "audit store unavailable" in str(
                (getattr(ctx.value, "detail", {}) or {}).get("error") or ""
            ), (ctx.value, getattr(ctx.value, "detail", None))

            # NOTHING stuck: the step is still repairable, no barrier event landed
            # and no release happened.
            states = {row["step_no"]: row["state"] for row in _claims(env.factory, plan_id)}
            assert "repair_required" in states.values(), states
            assert _barrier_event_count(env, plan_id) == barrier_before
            assert _audit_rows(env, plan_id) == 0
            reservation = service.ledger.for_plan(plan_id)
            assert str(reservation["status"]) in ("active", "renewed"), reservation
            _ = LIVE_ENVIRONMENT
            return plan_id
        finally:
            await client.aclose()

    asyncio.run(_run())


def test_residual_disposition_refuses_unknown_authority_evidence(pg, live_env):
    """UNREADABLE authority is not EVIDENCE OF ABSENCE: the disposition is refused."""
    from sqlalchemy import text

    from backend.strategies.live_repair import LiveRepairRefusal, LiveRepairService

    env = _Env(pg, live_env, broker=_FakeBroker(order_ids=("OID-INFY-ENTRY", "OID-INFY-EXIT", "OID-REL-BUY")))
    catalog = _seed_catalog(env.factory)
    revision_id = catalog["universe_revision_id"]

    async def _run():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            plan_id, _buy_spec = await _materialized_parent_with_withheld_leg(
                client, env, attempt, revision_id
            )
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="OID-INFY-EXIT",
                trade_id="TR-RESIDUAL-4",
                quantity=40,
                side="SELL",
                symbol=INFY,
                token=INFY_TOKEN,
                terminal=False,
            )
            await _drive_step_to_repair_required(
                env, order_id="OID-INFY-EXIT", filled=40, cancelled_residual=26
            )

            # (a) an unreadable reader refuses as UNKNOWN, not as "gone".
            def _unreadable(*_args, **_kwargs):
                raise RuntimeError("authority source offline")

            service = LiveRepairService(
                session_factory=env.factory,
                clock=env.clock,
                authority_reader=_unreadable,
            )
            with pytest.raises(LiveRepairRefusal) as ctx:
                service.abandon_residual(plan_id=plan_id, actor="operator")
            assert ctx.value.reason_code == "LIVE_REPAIR_AUTHORITY_UNKNOWN", ctx.value.detail

            # (b) a reader that raises the platform's OWN authority refusal for a
            # reason that is not proof of absence is ALSO unknown.
            from backend.strategies.live_authority import LiveAuthorityRefusal

            def _inconclusive(*_args, **_kwargs):
                raise LiveAuthorityRefusal("HOSTED_LEASE_MISSING", {"job_id": "j"})

            service = LiveRepairService(
                session_factory=env.factory,
                clock=env.clock,
                authority_reader=_inconclusive,
            )
            with pytest.raises(LiveRepairRefusal) as ctx2:
                service.abandon_residual(plan_id=plan_id, actor="operator")
            assert ctx2.value.reason_code == "LIVE_REPAIR_AUTHORITY_UNKNOWN", ctx2.value.detail

            # (c) a MISSING bound run is unknown too: there is nothing to prove
            # absence with, so the disposition stays refused.
            # The platform cannot produce a plan whose bound run was deleted (the
            # bindings are immutable), so this branch is driven by the smallest
            # inconsistent pair the schema DOES allow: a frozen plan whose envelope
            # names a run that has no row.
            orphan_plan_id = _seed_orphan_repair_step(env, attempt)
            service = LiveRepairService(
                session_factory=env.factory, clock=env.clock
            )
            with pytest.raises(LiveRepairRefusal) as ctx3:
                service.abandon_residual(plan_id=orphan_plan_id, actor="operator")
            assert ctx3.value.reason_code == "LIVE_REPAIR_AUTHORITY_UNKNOWN", ctx3.value.detail
            assert ctx3.value.detail["authority"]["reason"] == "RUN_MISSING", ctx3.value.detail
            with env.factory() as session:
                state = session.execute(
                    text(
                        "SELECT state FROM public.live_plan_submissions "
                        "WHERE plan_id = :pid"
                    ),
                    {"pid": orphan_plan_id},
                ).scalar()
            assert str(state) == "repair_required", state
            states = {row["step_no"]: row["state"] for row in _claims(env.factory, plan_id)}
            assert "repair_required" in states.values(), states
            return plan_id
        finally:
            await client.aclose()

    asyncio.run(_run())


def test_cnc_release_blocks_when_the_book_moved_beyond_this_plans_own_fills(pg, live_env):
    """The tolerated exposure pin is PROVEN, never assumed.

    The approval pins the book the owner approved against. A multi-leg plan
    legitimately moves it -- but so does ANOTHER plan of the same run, a manual
    trade or a corporate action, and then the frozen delta over-targets a book it
    no longer describes. This test moves the parent's own instrument for a reason
    that is NOT this plan's confirmed fills and proves the release is refused by
    NAME, with nothing placed.
    """
    env = _Env(
        pg,
        live_env,
        broker=_FakeBroker(order_ids=("OID-INFY-ENTRY", "OID-INFY-EXIT", "OID-REL-BUY")),
    )
    catalog = _seed_catalog(env.factory)
    revision_id = catalog["universe_revision_id"]

    async def _run():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            await _open_position(client, env, attempt, revision_id)
            plan_id, _sell_spec, buy_spec, body = await _rebalance_plan(
                client, env, attempt, revision_id
            )
            assert body["broker_order_ids"] == ["OID-INFY-EXIT"], body
            calls_before = len(env.broker.calls)

            # The reducing leg fills AS CONFIRMED ...
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="OID-INFY-EXIT",
                trade_id="TR-EXIT-OWN",
                quantity=66,
                side="SELL",
                symbol=INFY,
                token=INFY_TOKEN,
            )
            # ... and something ELSE also moved the same instrument on the same
            # book: an order this plan never submitted (another plan of the run, or
            # a manual trade), owned by the same run so it lands in the strategy's
            # own attributed projection.
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="OID-OTHER-PLAN",
                trade_id="TR-OTHER-PLAN",
                quantity=10,
                side="BUY",
                symbol=INFY,
                token=INFY_TOKEN,
            )

            counts = await env.consumer().poll_once()
            # The reduction resolved; the dependent increase did NOT.
            assert counts["filled"] == 1, counts
            assert counts["sequence_released"] == 0, counts
            assert counts["sequence_blocked"] >= 1, counts
            assert len(env.broker.calls) == calls_before, "a moved book released a frozen delta"
            claim = _claim(env.factory, plan_id, buy_spec["step_no"])
            assert claim["state"] == "withheld", dict(claim)
            assert (
                claim["detail"]["release_blocked"]
                == "LIVE_SEQUENCE_BOOK_MOVED_BEYOND_OWN_FILLS"
            ), dict(claim["detail"])
            proof = dict(claim["detail"].get("release_blocked_detail") or {})
            assert proof.get("identity") == (
                "frozen_current + own_filled_delta == current_attributed"
            ), proof
            mismatch = (proof.get("mismatches") or [{}])[0]
            assert int(mismatch.get("frozen_current_quantity")) == 66, proof
            assert int(mismatch.get("own_filled_delta")) == -66, proof
            assert int(mismatch.get("expected_quantity")) == 0, proof
            assert int(mismatch.get("actual_quantity")) == 10, proof
            assert list(claim["broker_order_ids"]) == []
            return plan_id
        finally:
            await client.aclose()

    plan_id = asyncio.run(_run())
    parent = _execution(env.factory, plan_id)
    assert parent["state"] in ("executing", "planned", "blocked"), dict(parent)


def test_legacy_mis_squareoff_refuses_after_child_authority_ends(pg, live_env, legacy_mis_builder):
    """A dead child's square-off is NOT this path's to place.

    The hosted release pass needs the child's PERSISTED live authority (run open +
    live, active token with ``intents:submit``, a live hosting lease at the current
    attempt). Once that is gone the pass refuses a named blocker and places
    nothing: it never mints or renews new-risk authority for a dead child. Risk
    reduction for that case belongs to the platform's OWN control-plane exit
    (``WorkerProtectionRuntime`` -> ``submit_worker_protection_exit`` ->
    ``exit_control_strategy`` -> ``_exit_live_worker_run``), which submits under a
    control-plane token holding ``runs:exit`` rather than the child's credential.
    This test pins the boundary: hosted refuses, and no square-off evidence is
    invented by a refused release.
    """
    from sqlalchemy import text

    env = _Env(pg, live_env, broker=_FakeBroker(order_ids=("OID-MIS-ENTRY", "OID-MIS-EXIT")))
    _seed_catalog(env.factory)

    async def _run():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            strategy_id = attempt["strategy_id"]

            def _mis_payload(target_quantity):
                return {
                    "target_kind": "single_instrument",
                    "payload": {
                        "instrument_token": INFY_TOKEN,
                        "exchange": "NSE",
                        "tradingsymbol": INFY,
                        "product": "MIS",
                        "target_quantity": int(target_quantity),
                        "reference_price": 1500.0,
                    },
                }

            entry = await _submit_proposal(
                client, attempt, _mis_payload(5), account_scope=env.account_scope
            )
            assert entry.status_code < 400, entry.text
            executed, _reservation = await _execute(
                client, strategy_id, entry.json()["plan"]["plan_id"]
            )
            assert executed.status_code < 400, executed.text
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="OID-MIS-ENTRY",
                trade_id="TR-MIS-DEAD-1",
                quantity=5,
                side="BUY",
                symbol=INFY,
                token=INFY_TOKEN,
                product="MIS",
            )
            counts = await env.consumer().poll_once()
            assert counts["filled"] == 1, counts

            exit_proposal = await _submit_proposal(
                client, attempt, _mis_payload(0), account_scope=env.account_scope
            )
            assert exit_proposal.status_code < 400, exit_proposal.text
            exit_plan_id = exit_proposal.json()["plan"]["plan_id"]
            exit_executed, _res2 = await _execute(client, strategy_id, exit_plan_id)
            assert exit_executed.status_code < 400, exit_executed.text
            assert exit_executed.json()["broker_order_ids"] == [], exit_executed.text
            calls_after_freeze = len(env.broker.calls)
            parent = _execution(env.factory, exit_plan_id)
            spec = parent["step_spec"][0]
            assert _claim(env.factory, exit_plan_id, spec["step_no"])["state"] == "withheld"

            # The attempt ends: the credential is revoked and the job is stopped.
            _stop_attempt(env, attempt)

            counts = await env.consumer().poll_once()
            assert counts["sequence_released"] == 0, counts
            assert counts["sequence_blocked"] >= 1, counts
            assert len(env.broker.calls) == calls_after_freeze, (
                "a dead child's square-off was placed by the hosted path"
            )
            claim = _claim(env.factory, exit_plan_id, spec["step_no"])
            assert claim["state"] == "withheld", dict(claim)
            assert claim["detail"]["release_blocked"] in {
                "TOKEN_NOT_ACTIVE",
                "HOSTED_STOP_REQUESTED",
            }, dict(claim["detail"])
            assert list(claim["broker_order_ids"]) == []
            with env.factory() as session:
                evidence = session.execute(
                    text(
                        "SELECT COUNT(*) FROM public.strategy_squareoff_evidence "
                        "WHERE strategy_run_id = :run"
                    ),
                    {"run": attempt["run_id"]},
                ).scalar()
            assert int(evidence or 0) == 0, "a refused release invented square-off evidence"
            return exit_plan_id
        finally:
            await client.aclose()

    asyncio.run(_run())


def test_a_partial_or_unknown_reduction_never_releases_the_dependent_buy(pg, live_env):
    """S3 §5: a reduction that has not resolved keeps the staged buy withheld - silently.

    A partial fill and a transport-unknown reduction are both "not filled yet": the
    buy stays withheld, no order is placed for it, and because the reduction may
    still resolve NO blocker is recorded while the protocol is still waiting. The
    fake broker is never asked for a second order.
    """
    env = _Env(
        pg,
        live_env,
        broker=_FakeBroker(
            order_ids=("C11-P1-ENTRY", "C11-P1-EXIT", "C11-P2-ENTRY", "C11-P2-EXIT"),
            fail_on=4,
        ),
    )
    catalog = _seed_catalog(env.factory)
    revision_id = catalog["universe_revision_id"]

    async def _run():
        client = await _operator_client(env.app)
        try:
            # -- plan 1: the reduction PARTIALLY fills (still live work).
            partial_attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            await _open_position(
                client, env, partial_attempt, revision_id, order_id="C11-P1-ENTRY"
            )
            partial_plan, partial_sell, partial_buy, body = await _rebalance_plan(
                client, env, partial_attempt, revision_id
            )
            assert body["broker_order_ids"] == ["C11-P1-EXIT"], body
            assert partial_sell["release_rule"] == "immediate", partial_sell
            assert partial_buy["release_rule"] == "staged_funding_gate", partial_buy
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=partial_attempt["run_id"],
                order_id="C11-P1-EXIT",
                trade_id=f"TR-C11-PARTIAL-{uuid.uuid4().hex[:6]}",
                quantity=30,
                side="SELL",
                symbol=INFY,
                token=INFY_TOKEN,
                terminal=False,
            )
            counts = await env.consumer().poll_once()
            assert counts["partial"] == 1, counts
            assert counts["sequence_released"] == 0, counts
            partial_claim = _claim(env.factory, partial_plan, partial_buy["step_no"])
            assert partial_claim["state"] == "withheld", dict(partial_claim)
            assert "release_blocked" not in dict(partial_claim["detail"] or {}), dict(
                partial_claim["detail"]
            )
            assert list(partial_claim["broker_order_ids"]) == []
            calls_after_partial = len(env.broker.calls)

            # -- plan 2: the reduction's SEND outcome is UNKNOWN (transport lost).
            unknown_attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            await _open_position(
                client, env, unknown_attempt, revision_id, order_id="C11-P2-ENTRY"
            )
            unknown_plan, _unknown_sell, unknown_buy, body = await _rebalance_plan(
                client, env, unknown_attempt, revision_id
            )
            # The send raised, so the claim carries no order reference at all.
            assert not body.get("broker_order_ids"), body
            # (``_FakeBroker`` records the ATTEMPT before it raises, so this count
            # includes the failed reduction send.)
            calls_after_reductions = len(env.broker.calls)
            assert calls_after_reductions == calls_after_partial + 2, [
                call[0].payload for call in env.broker.calls
            ]
            sell_claim = _claim(
                env.factory, unknown_plan, _unknown_sell["step_no"]
            )
            assert sell_claim["state"] == "uncertain", dict(sell_claim)
            counts = await env.consumer().poll_once()
            assert counts["sequence_released"] == 0, counts
            unknown_buy_claim = _claim(env.factory, unknown_plan, unknown_buy["step_no"])
            assert unknown_buy_claim["state"] == "withheld", dict(unknown_buy_claim)
            assert "release_blocked" not in dict(unknown_buy_claim["detail"] or {}), dict(
                unknown_buy_claim["detail"]
            )
            # Two more passes (one from a SECOND executor instance) change nothing:
            # an unresolved reduction is waiting, and an uncertain send is never
            # repeated.
            await env.executor.release_sequence()
            await _fresh_executor(env).release_sequence()
            assert len(env.broker.calls) == calls_after_reductions, [
                call[0].payload for call in env.broker.calls
            ]
            # The DEPENDENT increase was never sent for either plan.
            assert [
                call
                for call in env.broker.calls
                if call[0].payload["order"]["transaction_type"] == "BUY"
                and call[0].payload["order"]["tradingsymbol"] == RELIANCE
            ] == []
            assert _claim(env.factory, partial_plan, partial_buy["step_no"])["state"] == "withheld"
            assert _claim(env.factory, unknown_plan, unknown_buy["step_no"])["state"] == "withheld"
        finally:
            await client.aclose()

    asyncio.run(_run())


def test_a_rejected_reduction_names_the_blocked_steps_and_only_dead_authority_abandons_the_buy(
    pg, live_env
):
    """S3 §5 + decision 4: the owner is told WHICH reduction blocked the buy.

    A terminally REJECTED reduction can never fund its dependent buy, so the buy's
    claim names ``STAGED_FUNDING_REDUCTION_NOT_CONFIRMED`` together with the blocked
    funding step. The buy is still never auto-released: only the bounded disposition
    resolves it, only once the plan's authority is PROVABLY gone, and then the
    parent's own rule releases the unused capacity (nothing filled).
    """
    from backend.strategies.live_repair import LiveRepairRefusal, LiveRepairService

    env = _Env(
        pg,
        live_env,
        broker=_FakeBroker(order_ids=("C11-R-ENTRY", "C11-R-EXIT")),
    )
    catalog = _seed_catalog(env.factory)
    revision_id = catalog["universe_revision_id"]

    async def _run():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            await _open_position(
                client, env, attempt, revision_id, order_id="C11-R-ENTRY"
            )
            plan_id, sell_spec, buy_spec, body = await _rebalance_plan(
                client, env, attempt, revision_id
            )
            assert body["broker_order_ids"] == ["C11-R-EXIT"], body
            calls_after_reduction = len(env.broker.calls)

            # The broker terminally REJECTS the sale: no fill, no residual.
            _ingest_rejected_order(
                env,
                order_id="C11-R-EXIT",
                run_id=attempt["run_id"],
                symbol=INFY,
                token=INFY_TOKEN,
            )
            counts = await env.consumer().poll_once()
            assert counts["rejected"] == 1, counts
            assert counts["sequence_released"] == 0, counts
            assert counts["sequence_blocked"] >= 1, counts
            assert len(env.broker.calls) == calls_after_reduction, [
                call[0].payload for call in env.broker.calls
            ]
            buy_claim = _claim(env.factory, plan_id, buy_spec["step_no"])
            assert buy_claim["state"] == "withheld", dict(buy_claim)
            assert list(buy_claim["broker_order_ids"]) == []
            buy_detail = dict(buy_claim["detail"])
            assert (
                buy_detail["release_blocked"] == "STAGED_FUNDING_REDUCTION_NOT_CONFIRMED"
            ), buy_detail
            blocked = dict(buy_detail["release_blocked_detail"])
            assert blocked["blocked_funding_steps"] == [int(sell_spec["step_no"])], blocked
            assert blocked["funding_leg_states"] == {
                str(sell_spec["step_no"]): "rejected"
            }, blocked

            service = LiveRepairService(
                session_factory=env.factory, clock=env.clock, authority_reader=_live_reader(env)
            )
            # While the attempt is LIVE the bounded disposition refuses: another leg
            # (or the buy's own run) might still be worked.
            with pytest.raises(LiveRepairRefusal) as ctx:
                service.abandon_staged_dependent(plan_id=plan_id, actor="operator")
            assert ctx.value.reason_code == "LIVE_AUTHORITY_STILL_ACTIVE", ctx.value.detail

            # UNREADABLE authority is not evidence of absence: still refused.
            def _unreadable(*_args, **_kwargs):
                raise RuntimeError("authority source offline")

            unknown = LiveRepairService(
                session_factory=env.factory, clock=env.clock, authority_reader=_unreadable
            )
            with pytest.raises(LiveRepairRefusal) as ctx2:
                unknown.abandon_staged_dependent(plan_id=plan_id, actor="operator")
            assert ctx2.value.reason_code == "LIVE_REPAIR_AUTHORITY_UNKNOWN", ctx2.value.detail
            assert _claim(env.factory, plan_id, buy_spec["step_no"])["state"] == "withheld"

            # The operator stops the attempt: the authority is provably gone.
            _stop_attempt(env, attempt)
            result = service.abandon_staged_dependent(
                plan_id=plan_id,
                step_no=buy_spec["step_no"],
                actor="operator",
                reason="the reduction was rejected; nothing will fund this buy",
            )
            assert result["state"] == "residual_abandoned", result
            record = dict(result["disposition"])
            assert record["disposition"] == "staged_dependent_abandoned", record
            assert record["prior_state"] == "withheld", record
            assert record["send_outcome"] == "not_sent", record
            assert record["blocker"] == "STAGED_FUNDING_REDUCTION_NOT_CONFIRMED", record
            assert record["blocked_funding_steps"] == [int(sell_spec["step_no"])], record
            assert [leg["state"] for leg in record["funding_legs"]] == ["rejected"], record
            assert record["funding_legs"][0]["filled_quantity"] == 0, record
            # NOTHING filled anywhere in the parent: the unused capacity goes back.
            assert record["capacity_state"] == "settled", record
            assert record["capacity_released"] is True, record
            reservation = env.executor.ledger.for_plan(plan_id)
            assert str(reservation["status"]) == "released", reservation
            claim = _claim(env.factory, plan_id, buy_spec["step_no"])
            assert claim["state"] == "residual_abandoned", dict(claim)
            assert list(claim["broker_order_ids"]) == []
            assert _execution(env.factory, plan_id)["state"] == "settled"

            # Exactly one audit row and one barrier write for the decision.
            assert _audit_rows(env, plan_id) == 1
            barrier_events = _barrier_event_count(env, plan_id)
            again = service.abandon_staged_dependent(
                plan_id=plan_id, step_no=buy_spec["step_no"], actor="operator"
            )
            assert again["idempotent"] is True, again
            assert again["disposition"]["disposition"] == "staged_dependent_abandoned"
            assert _audit_rows(env, plan_id) == 1
            assert _barrier_event_count(env, plan_id) == barrier_events
            # And the buy was NEVER sent: the fake broker only ever saw the reduction
            # (plus the opening buy of the book).
            assert len(env.broker.calls) == calls_after_reduction, [
                call[0].payload for call in env.broker.calls
            ]
            return plan_id
        finally:
            await client.aclose()

    asyncio.run(_run())


def test_a_staged_dependent_disposition_consumes_capacity_a_real_reduction_fill_backs(
    pg, live_env
):
    """S3 §5: a residual disposition consumes, never frees, capacity a fill backs.

    The reduction partially fills and is then terminally cancelled, so the owner
    dispositions the residual: the buy stays withheld (never auto-released) and,
    once the authority is gone, the bounded dependent disposition resolves it. 40
    shares really filled, so the parent's capacity is CONSUMED rather than handed
    back as if nothing had happened.
    """
    from backend.strategies.live_repair import LiveRepairService

    env = _Env(
        pg,
        live_env,
        broker=_FakeBroker(order_ids=("C11-C-ENTRY", "C11-C-EXIT")),
    )
    catalog = _seed_catalog(env.factory)
    revision_id = catalog["universe_revision_id"]

    async def _run():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            await _open_position(
                client, env, attempt, revision_id, order_id="C11-C-ENTRY"
            )
            plan_id, sell_spec, buy_spec, body = await _rebalance_plan(
                client, env, attempt, revision_id
            )
            assert body["broker_order_ids"] == ["C11-C-EXIT"], body
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="C11-C-EXIT",
                trade_id=f"TR-C11-RESIDUAL-{uuid.uuid4().hex[:6]}",
                quantity=40,
                side="SELL",
                symbol=INFY,
                token=INFY_TOKEN,
                terminal=False,
            )
            await _drive_step_to_repair_required(
                env, order_id="C11-C-EXIT", filled=40, cancelled_residual=26
            )
            _stop_attempt(env, attempt)
            service = LiveRepairService(
                session_factory=env.factory, clock=env.clock, authority_reader=_live_reader(env)
            )

            # The REDUCTION's residual is dispositioned; the buy stays withheld and
            # the capacity is retained for it.
            sell_result = service.abandon_residual(
                plan_id=plan_id, step_no=sell_spec["step_no"], actor="operator"
            )
            assert sell_result["disposition"]["capacity_retained"] is True, sell_result
            assert _claim(env.factory, plan_id, buy_spec["step_no"])["state"] == "withheld"

            # The next pass names the DEAD funding leg on the buy - and STILL sends
            # nothing: the disposition is the operator's decision, not the pass's.
            calls_before = len(env.broker.calls)
            counts = await env.executor.release_sequence()
            assert counts["released"] == 0, counts
            assert len(env.broker.calls) == calls_before, [
                call[0].payload for call in env.broker.calls
            ]
            buy_claim = _claim(env.factory, plan_id, buy_spec["step_no"])
            assert buy_claim["state"] == "withheld", dict(buy_claim)
            buy_detail = dict(buy_claim["detail"])
            assert (
                buy_detail["release_blocked"] == "STAGED_FUNDING_REDUCTION_NOT_CONFIRMED"
            ), buy_detail
            assert dict(buy_detail["release_blocked_detail"])["blocked_funding_steps"] == [
                int(sell_spec["step_no"])
            ]

            result = service.abandon_staged_dependent(
                plan_id=plan_id, step_no=buy_spec["step_no"], actor="operator"
            )
            record = dict(result["disposition"])
            assert record["disposition"] == "staged_dependent_abandoned", record
            assert record["funding_legs"][0]["state"] == "residual_abandoned", record
            assert record["funding_legs"][0]["filled_quantity"] == 40, record
            assert record["capacity_consumed"] is True, record
            assert record["capacity_released"] is False, record
            reservation = env.executor.ledger.for_plan(plan_id)
            assert str(reservation["status"]) == "consumed", reservation
            assert _execution(env.factory, plan_id)["state"] == "settled"
            assert len(env.broker.calls) == calls_before, [
                call[0].payload for call in env.broker.calls
            ]
        finally:
            await client.aclose()

    asyncio.run(_run())


def test_a_staged_dependent_buy_is_never_retransmitted_and_the_fence_adopts_its_order(
    pg, live_env
):
    """S3 §5: an uncertain buy is never repeated; a proven-sent one is ADOPTED.

    A handler failure leaves the buy ``uncertain`` with work and capacity held, and
    neither a restart nor a SECOND executor instance ever re-sends it. The bounded
    repair for a LOST RESPONSE is the pre-send fence: the platform's own durable
    record names the order the broker DID accept, so the claim adopts that reference
    and ingestion owns it. Nothing is placed twice.
    """
    from backend.strategies.live_dispatch_fence import LiveDispatchFence
    from backend.strategies.live_repair import LiveRepairRefusal, LiveRepairService

    env = _Env(
        pg,
        live_env,
        broker=_FakeBroker(
            order_ids=(
                "C11-U-ENTRY",
                "C11-U-EXIT",
                "C11-U-BUY",
                "C11-F-ENTRY",
                "C11-F-EXIT",
                "C11-F-BUY",
            ),
            fail_on=3,
        ),
    )
    catalog = _seed_catalog(env.factory)
    revision_id = catalog["universe_revision_id"]

    async def _run():
        client = await _operator_client(env.app)
        try:
            attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            await _open_position(
                client, env, attempt, revision_id, order_id="C11-U-ENTRY"
            )
            plan_id, _sell_spec, buy_spec, body = await _rebalance_plan(
                client, env, attempt, revision_id
            )
            assert body["broker_order_ids"] == ["C11-U-EXIT"], body
            _ingest_fill(
                env.factory,
                account_id=env.account_scope,
                run_id=attempt["run_id"],
                order_id="C11-U-EXIT",
                trade_id=f"TR-C11-UNC-{uuid.uuid4().hex[:6]}",
                quantity=66,
                side="SELL",
                symbol=INFY,
                token=INFY_TOKEN,
            )
            counts = await env.consumer().poll_once()
            assert counts["sequence_released"] == 1, counts
            claim = _claim(env.factory, plan_id, buy_spec["step_no"])
            assert claim["state"] == "uncertain", dict(claim)
            assert list(claim["broker_order_ids"]) == []
            calls_after_uncertain = len(env.broker.calls)
            assert calls_after_uncertain == 3, calls_after_uncertain

            # A restart - including a SECOND executor instance - never repeats it.
            await env.executor.release_sequence()
            await _fresh_executor(env).release_sequence()
            counts = await env.consumer().poll_once()
            assert counts["sequence_released"] == 0, counts
            assert len(env.broker.calls) == calls_after_uncertain, [
                call[0].payload for call in env.broker.calls
            ]
            assert _claim(env.factory, plan_id, buy_spec["step_no"])["state"] == "uncertain"

            # An uncertain buy is neither abandoned nor re-sent: the repair path
            # refuses it by name.
            _stop_attempt(env, attempt)
            service = LiveRepairService(
                session_factory=env.factory, clock=env.clock, authority_reader=_live_reader(env)
            )
            with pytest.raises(LiveRepairRefusal) as ctx:
                service.abandon_staged_dependent(
                    plan_id=plan_id, step_no=buy_spec["step_no"], actor="operator"
                )
            assert ctx.value.reason_code == "LIVE_REPAIR_NOT_REQUIRED", ctx.value.detail
            with pytest.raises(LiveRepairRefusal) as ctx2:
                service.abandon_residual(
                    plan_id=plan_id, step_no=buy_spec["step_no"], actor="operator"
                )
            assert ctx2.value.reason_code == "LIVE_REPAIR_NOT_REQUIRED", ctx2.value.detail
            assert len(env.broker.calls) == calls_after_uncertain

            # -- the LOST-RESPONSE twin: a claim parked in the 'releasing' window
            # whose durable pre-send record names the order the broker accepted.
            fence_attempt = await _prepare_live_attempt(
                client, account_scope=env.account_scope, lease_until=env.lease_until
            )
            await _open_position(
                client, env, fence_attempt, revision_id, order_id="C11-F-ENTRY"
            )
            fence_plan, _fence_sell, fence_buy, body = await _rebalance_plan(
                client, env, fence_attempt, revision_id
            )
            assert body["broker_order_ids"] == ["C11-F-EXIT"], body
            calls_before_adopt = len(env.broker.calls)
            _park_claim_in_releasing(env, plan_id=fence_plan, step_no=fence_buy["step_no"])
            _insert_pre_send_fence_row(
                env,
                plan_id=fence_plan,
                step_no=fence_buy["step_no"],
                broker_order_id="C11-F-ADOPTED",
            )
            repairing = LiveRepairService(
                session_factory=env.factory,
                clock=env.clock,
                dispatch_fence=LiveDispatchFence(session_factory=env.factory),
            )
            adopted = repairing.abandon_residual(
                plan_id=fence_plan, step_no=fence_buy["step_no"], actor="operator"
            )
            assert adopted["state"] == "pending", adopted
            assert adopted["recovered_order_ids"] == ["C11-F-ADOPTED"], adopted
            fence_claim = _claim(env.factory, fence_plan, fence_buy["step_no"])
            assert fence_claim["state"] == "pending", dict(fence_claim)
            assert list(fence_claim["broker_order_ids"]) == ["C11-F-ADOPTED"]
            # The adoption PLACED NOTHING: the fake broker's call count is unchanged.
            assert len(env.broker.calls) == calls_before_adopt, [
                call[0].payload for call in env.broker.calls
            ]
            # A repeat finds ordinary in-flight work and REFUSES: nothing to repair
            # remains, and the adopted reference is never rewritten or re-sent.
            with pytest.raises(LiveRepairRefusal) as ctx3:
                repairing.abandon_residual(
                    plan_id=fence_plan, step_no=fence_buy["step_no"], actor="operator"
                )
            assert ctx3.value.reason_code == "LIVE_REPAIR_NOT_REQUIRED", ctx3.value.detail
            fence_claim = _claim(env.factory, fence_plan, fence_buy["step_no"])
            assert fence_claim["state"] == "pending", dict(fence_claim)
            assert list(fence_claim["broker_order_ids"]) == ["C11-F-ADOPTED"]
            assert len(env.broker.calls) == calls_before_adopt
        finally:
            await client.aclose()

    asyncio.run(_run())


def _ingest_rejected_order(
    env,
    *,
    order_id: str,
    run_id: str,
    symbol: str,
    token: int,
    side: str = "SELL",
    product: str = "CNC",
) -> None:
    """One ordinary ingestion artifact for a terminally REJECTED order: no trades.

    A rejected order has no fill rows at all, so the attribution row that binds the
    order to this plan's run plus a terminal ``order_state_projection`` row IS the
    whole evidence the live outcome consumer reads.
    """
    from sqlalchemy import text

    with env.factory() as session:
        session.execute(
            text(
                "INSERT INTO live_order_intents (intent_id, client_order_ref, account_id, "
                " strategy_run_id, strategy_family, strategy_name, entry_surface, "
                " broker_order_id, execution_mode, status) "
                "VALUES (:iid, :ref, :account, :run, 'target_weights', :run, 'hosted_plan', "
                " :oid, 'live', 'placed')"
            ),
            {
                "iid": f"lint_{uuid.uuid4().hex[:8]}",
                "ref": f"KA-REJ-{uuid.uuid4().hex[:8]}",
                "account": env.account_scope,
                "run": run_id,
                "oid": order_id,
            },
        )
        session.execute(
            text(
                "INSERT INTO order_state_projection (account_id, order_id, latest_status, "
                " latest_event_timestamp, last_seen_filled_quantity, dirty_for_trade_sync, "
                " needs_reconcile, terminal, exchange, tradingsymbol, instrument_token, "
                " product, transaction_type, updated_at) "
                "VALUES (:account, :oid, 'REJECTED', NOW(), 0, false, false, true, 'NSE', "
                " :symbol, :token, :product, :side, NOW())"
            ),
            {
                "account": env.account_scope,
                "oid": order_id,
                "symbol": symbol,
                "token": token,
                "product": str(product).upper(),
                "side": side,
            },
        )
        session.commit()


def _park_claim_in_releasing(env, *, plan_id: str, step_no: int) -> None:
    """Write the crash window a release pass can leave behind: ``releasing``, no order.

    A test can only reach that shape by writing it - the process that leaves it
    behind is dead - and everything that DECIDES about it afterwards reads the
    platform's own durable rows (the claim and the pre-send fence).
    """
    from sqlalchemy import text

    with env.factory() as session:
        session.execute(
            text(
                "UPDATE public.live_plan_submissions SET state = 'releasing', "
                " broker_order_ids = '[]'::jsonb, updated_at = NOW() "
                "WHERE plan_id = :pid AND step_no = :step"
            ),
            {"pid": plan_id, "step": int(step_no)},
        )
        session.commit()


def _insert_pre_send_fence_row(
    env, *, plan_id: str, step_no: int, broker_order_id: str | None = None
) -> None:
    """The durable pre-send record this plan STEP's broker write would have created."""
    from sqlalchemy import text

    with env.factory() as session:
        plan = (
            session.execute(
                text(
                    "SELECT strategy_id, account_id FROM public.strategy_plans "
                    "WHERE plan_id = :pid"
                ),
                {"pid": plan_id},
            )
            .mappings()
            .first()
        )
        session.execute(
            text(
                "INSERT INTO public.live_order_intents "
                "(intent_id, client_order_ref, account_id, strategy_run_id, "
                " strategy_family, strategy_name, entry_surface, idempotency_key, "
                " broker_order_id, execution_mode, status) "
                "VALUES (:iid, :ref, :account, :run, 'target_weights', 'c11', "
                " 'hosted_plan', :key, :oid, 'live', 'pending')"
            ),
            {
                "iid": f"lint_{uuid.uuid4().hex[:8]}",
                "ref": f"KAC{uuid.uuid4().hex[:6].upper()}",
                "account": str(plan["account_id"]),
                "run": f"run_{str(plan['strategy_id'])[:12]}",
                "key": f"live-plan:{plan_id}:step:{int(step_no)}",
                "oid": broker_order_id,
            },
        )
        session.commit()


def _seed_orphan_repair_step(env, attempt) -> str:
    """A frozen plan + repair_required claim whose bound run row does not exist.

    The schema admits it (``strategy_proposals.strategy_run_id`` has no foreign
    key, because the envelope is written before the run in some flows), and it is
    exactly the "incomplete evidence" shape the disposition must refuse.
    """
    import json as _json

    from sqlalchemy import text

    proposal_id = str(uuid.uuid4())
    plan_id = str(uuid.uuid4())
    with env.factory() as session:
        generation = session.execute(
            text(
                "SELECT id FROM public.instrument_catalog_generations "
                "ORDER BY published_at DESC LIMIT 1"
            )
        ).scalar()
        session.execute(
            text(
                "INSERT INTO public.strategy_proposals (proposal_id, strategy_id, "
                " account_id, evaluation_id, evaluation_kind, strategy_run_id, "
                " target_kind, payload, payload_sha256, status) "
                "VALUES (:pid, :sid, :account, :eval, 'run_now', :run, "
                " 'single_instrument', CAST(:payload AS jsonb), 'sha', 'validated')"
            ),
            {
                "pid": proposal_id,
                "sid": attempt["strategy_id"],
                "account": env.account_scope,
                "eval": f"orphan-{uuid.uuid4().hex[:8]}",
                "run": f"run_missing_{uuid.uuid4().hex[:8]}",
                "payload": _json.dumps({"orphan": True}),
            },
        )
        session.execute(
            text(
                "INSERT INTO public.strategy_plans (plan_id, proposal_id, strategy_id, "
                " account_id, plan_kind, plan_hash, logical_plan, resolved_plan, "
                " pinned_catalog_generation) "
                "VALUES (:plan, :pid, :sid, :account, 'single_instrument', 'sha', "
                " CAST(:logical AS jsonb), CAST(:resolved AS jsonb), :gen)"
            ),
            {
                "plan": plan_id,
                "pid": proposal_id,
                "sid": attempt["strategy_id"],
                "account": env.account_scope,
                "logical": _json.dumps({"target_kind": "single_instrument"}),
                "resolved": _json.dumps({"target_kind": "single_instrument", "legs": []}),
                "gen": generation,
            },
        )
        session.execute(
            text(
                "INSERT INTO public.live_plan_submissions (submission_id, plan_id, "
                " step_no, step_ref, strategy_id, account_id, execution_environment, "
                " state, broker_order_ids, delta_snapshot, detail) "
                "VALUES (:sid, :plan, 1, :ref, :strat, :account, 'live', "
                " 'repair_required', '[]'::jsonb, CAST(:delta AS jsonb), "
                " CAST(:detail AS jsonb))"
            ),
            {
                "sid": f"live_sub_{uuid.uuid4().hex}",
                "plan": plan_id,
                "ref": f"live-plan:{plan_id}:step:1",
                "strat": attempt["strategy_id"],
                "account": env.account_scope,
                "delta": _json.dumps({"quantity": 10}),
                "detail": _json.dumps(
                    {"filled_quantity": 4, "residual_quantity": 6, "ordered_quantity": 10}
                ),
            },
        )
        session.commit()
    return plan_id


def _live_reader(env):
    """The PRODUCTION authority reader bound to this test's disposable DB."""
    from backend.strategies.live_authority import live_authority_reader

    return live_authority_reader(env.factory)


def _stop_attempt(env, attempt) -> None:
    """The operator's stop, as the platform records it: revoked credential + reaped lease."""
    from sqlalchemy import text

    with env.factory() as session:
        session.execute(
            text(
                "UPDATE public.algo_worker_tokens SET status = 'revoked' WHERE token_id = "
                "(SELECT token_id FROM public.algo_worker_runs WHERE strategy_run_id = :run)"
            ),
            {"run": attempt["run_id"]},
        )
        session.execute(
            text(
                "UPDATE public.strategy_jobs SET desired_state = 'stopped' "
                "WHERE run_id = :run"
            ),
            {"run": attempt["run_id"]},
        )
        session.commit()


def _barrier_event_count(env, plan_id) -> int:
    from sqlalchemy import text

    with env.factory() as session:
        return int(
            session.execute(
                text(
                    "SELECT COUNT(*) FROM public.strategy_execution_barrier_events "
                    "WHERE detail ->> 'plan_id' = CAST(:pid AS text) "
                    "AND execution_environment = 'live'"
                ),
                {"pid": plan_id},
            ).scalar()
            or 0
        )


def _audit_rows(env, plan_id) -> int:
    from sqlalchemy import text

    with env.factory() as session:
        return int(
            session.execute(
                text(
                    "SELECT COUNT(*) FROM public.strategy_plan_execution_events "
                    "WHERE plan_id = :pid AND event = 'residual_abandoned'"
                ),
                {"pid": plan_id},
            ).scalar()
            or 0
        )


def _go_order_envelope(order, account):
    """JSON shape emitted by json.Marshal(service.OrderUpdateEnvelope)."""
    import json

    # All fields of gokiteconnect/v4 Order are emitted, including zero times,
    # empty strings, nil maps/slices, and integral floats as JSON integers.
    wire = json.loads("""{
        "shard_id": 1, "received_at": "2026-12-08T05:44:00Z",
        "order": {
            "account_id": "", "placed_by": "", "order_id": "", "exchange_order_id": "",
            "parent_order_id": "", "status": "", "status_message": "", "status_message_raw": "",
            "order_timestamp": "0001-01-01T00:00:00Z",
            "exchange_update_timestamp": "0001-01-01T00:00:00Z",
            "exchange_timestamp": "0001-01-01T00:00:00Z",
            "variety": "", "modified": false, "meta": null, "exchange": "",
            "tradingsymbol": "", "instrument_token": 0, "order_type": "",
            "transaction_type": "", "validity": "", "validity_ttl": 0, "product": "",
            "quantity": 0, "disclosed_quantity": 0, "price": 0, "trigger_price": 0,
            "average_price": 0, "filled_quantity": 0, "pending_quantity": 0,
            "cancelled_quantity": 0, "auction_number": "", "market_protection": 0,
            "tag": "", "tags": null, "guid": ""
        }
    }""")
    raw = wire["order"]
    for key in raw.keys() & order.keys():
        value = order[key]
        if isinstance(value, datetime):
            value = value.astimezone(IST).replace(microsecond=0).isoformat()
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        raw[key] = value
    # A dealer can differ from the account that owns the order.
    raw.update(account_id=account, placed_by="DEALER", average_price=1500.25, market_protection=1.5)
    wire["received_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return json.loads(json.dumps(wire))


@pytest.mark.parametrize(("boundary", "product"), [
    ("dispatching", "CNC"),
    ("aged_dispatch", "CNC"),
    ("before_claim", "MIS"),
    ("before_claim_authority_ended", "MIS"),
    ("authority_ended", "CNC"),
    ("claim_without_order", "CNC"),
    ("reply_lost_ws_first", "CNC"),
    ("reply_lost_rest_first", "MIS"),
    ("ws_before_reply", "MIS"),
    ("lease_abandoned", "CNC"),
])
def test_single_order_restarts_and_go_updates(pg, live_env, mis_kite, monkeypatch, boundary, product):
    from contextlib import aclosing, asynccontextmanager, suppress
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from sqlalchemy import text

    from backend.algo_runtime.intent_bridge import KiteOrdersIntentHandler
    from backend.app import bootstrap
    from backend.broker_api.core import redis_events
    from backend.broker_api.orders import admission, market_runtime_client, order_runtime, service
    from backend.broker_api.orders.writer import KiteWriter, connect_writer_database
    from backend.platform.order_alerts import OrderAlertListener
    from backend.strategies.execution_dispatcher import HostedExecutionDispatcher
    from tests.integration.test_hosted_execution_governed_release_postgres import (
        _child_request_execution, _governed_service, _open_autonomous_grant,
    )

    class ProcessDied(BaseException):
        pass

    def build_app():
        return _Env(pg, live_env, broker=KiteOrdersIntentHandler(session_factory=pg["factory"]))

    monkeypatch.setattr(bootstrap, "SessionLocal", pg["factory"])
    monkeypatch.setattr(bootstrap, "build_kite_client", lambda *_args, **_kwargs: mis_kite)
    monkeypatch.setattr(bootstrap, "order_loop_interval", lambda *_args, **_kwargs: (15, 600))
    monkeypatch.setattr(bootstrap, "realtime_positions_service", SimpleNamespace(
        **vars(mis_kite.cache), reconcile_account_positions=AsyncMock(),
    ))
    publish = AsyncMock()
    monkeypatch.setattr(redis_events, "get_redis", lambda: SimpleNamespace(publish=publish))
    owner_alert = Mock()
    monkeypatch.setattr("backend.strategies.execution_requests.alert_owner_nowait", owner_alert)
    alert_keys = set()

    async def remember_alert(key, value, *, nx, ex):
        assert nx and ex > 0
        if key in alert_keys:
            return False
        alert_keys.add(key)
        return True

    @asynccontextmanager
    async def process():
        env = build_app()
        writer = KiteWriter()
        writer._interval = 0
        changed = asyncio.Event()
        requests = _governed_service(env)
        dispatcher = HostedExecutionDispatcher(env.factory, service=requests, owns_writer=writer.owns_writer_lock)
        ws = market_runtime_client.MarketDataRuntime()
        ingestion = order_runtime.CanonicalOrderEventRuntime()
        consumer = env.consumer()
        listener = OrderAlertListener(alert=owner_alert, redis=SimpleNamespace(set=remember_alert))
        ws.add_order_update_listener(listener)
        env.app.state.order_alert_listener = listener
        env.app.state.live_outcome_consumer = consumer
        env.app.state.hosted_execution_dispatcher = dispatcher
        with monkeypatch.context() as patch:
            patch.setattr(service, "kite_writer", writer)
            patch.setattr(bootstrap, "kite_writer", writer)
            patch.setattr(bootstrap, "order_event_runtime", ingestion)
            patch.setattr(market_runtime_client, "order_event_runtime", ingestion)
            writer.start(lambda: connect_writer_database(pg["dsn"]),
                         before_ownership=bootstrap._recover_writer,
                         on_ownership=lambda owned: changed.set() if owned else None)
            try:
                await asyncio.wait_for(changed.wait(), timeout=3)
                yield env, writer, changed, requests, dispatcher, ws, ingestion, consumer
            finally:
                await writer.stop()

    async def run():
        async with process() as (env, writer, _, requests, dispatcher, ws, ingestion, consumer):
            _seed_catalog(env.factory)
            async with aclosing(await _operator_client(env.app)) as client:
                attempt = await _prepare_live_attempt(client, account_scope=env.account_scope, lease_until=env.lease_until)
                plan_id = await _mis_plan(client, env, attempt, 5, product=product)
                await _open_autonomous_grant(client, env, attempt)
                request = await _child_request_execution(client, attempt, plan_id, key="restart-test")
            assert request["status"] == "queued", request
            request_id = request["request_id"]
            strategy_id = attempt["strategy_id"]

            async def stop_attempt():
                async with aclosing(await _operator_client(env.app)) as client:
                    response = await client.post(
                        f"/api/strategies/{strategy_id}/jobs/{attempt['job_id']}/stop",
                        json={"attempt": 1},
                    )
                    assert response.status_code == 200, response.text

            entered, release = asyncio.Event(), asyncio.Event()
            async def pause_reply(*args):
                entered.set()
                await release.wait()
                await accepted(*args)

            async def die_in_writer(*args, **kwargs):
                raise ProcessDied

            def die_before_claim(*args, **kwargs):
                raise ProcessDied

            ws_first = boundary in ("reply_lost_ws_first", "ws_before_reply")
            recovers_fill = boundary.startswith("reply_lost") or boundary in ("ws_before_reply", "lease_abandoned")
            if boundary in ("dispatching", "aged_dispatch", "authority_ended"):
                assert requests.claim_next()[0]["request_id"] == request_id
                if boundary == "authority_ended":
                    await stop_attempt()
                if boundary == "aged_dispatch":
                    counts = requests.recover_abandoned_claims(
                        timeout_seconds=1, now=datetime.now(timezone.utc) + timedelta(seconds=2),
                    )
                    assert counts["unresolved"] == 1
                    assert requests.get(request_id)["status"] == "dispatch_unresolved"
                    owner_alert.reset_mock()
            elif boundary.startswith("before_claim"):
                with monkeypatch.context() as patch:
                    patch.setattr(service.OrdersService, "_claim_placement", die_before_claim)
                    with pytest.raises(ProcessDied):
                        await dispatcher.poll_once()
                if boundary == "before_claim_authority_ended":
                    await stop_attempt()
            elif boundary == "claim_without_order":
                with monkeypatch.context() as patch:
                    patch.setattr(writer, "execute", die_in_writer)
                    with pytest.raises(ProcessDied):
                        await dispatcher.poll_once()
            else:
                accepted = service.OrdersService._record_accepted_claim
                with monkeypatch.context() as patch:
                    patch.setattr(service.OrdersService, "_record_accepted_claim", staticmethod(pause_reply))
                    task = asyncio.create_task(dispatcher.poll_once())
                    try:
                        await asyncio.wait_for(entered.wait(), timeout=5)
                        opened = dict(mis_kite.placed["MIS-1"])
                        mis_kite.fill("MIS-1", 2 if boundary == "ws_before_reply" else 5)
                        complete = _go_order_envelope(mis_kite.placed["MIS-1"], mis_kite.user_id)
                        if ws_first:
                            await ws._handle_order_update_message(complete)
                        if boundary in ("ws_before_reply", "lease_abandoned"):
                            if not ws_first:
                                await ingestion.ingest_order_book(env.account_scope, mis_kite.orders())
                            assert await ingestion.process_pending_events() == 1
                            assert await ingestion.sync_dirty_orders(mis_kite, mis_kite.cache, account_id=env.account_scope) == 1
                        if boundary == "ws_before_reply":
                            assert (await consumer.poll_once())["partial"] == 1, consumer.health()
                            release.set()
                            await task
                            assert _claim(env.factory, plan_id, 1)["state"] == "partial"
                            mis_kite.fill("MIS-1", 3)
                            complete = _go_order_envelope(mis_kite.placed["MIS-1"], mis_kite.user_id)
                            await ws._handle_order_update_message(complete)
                        if boundary == "lease_abandoned":
                            release.set()
                            await task
                            assert consumer.submissions.acquire_lease(
                                plan_id=plan_id, step_no=1, token=consumer.consumer_id, lease_seconds=120
                            )
                        if boundary == "reply_lost_ws_first":
                            # Stop just after the canonical processor claims its batch.
                            with monkeypatch.context() as ingest_patch:
                                ingest_patch.setattr(ingestion, "_process_order_event", die_before_claim)
                                with pytest.raises(ProcessDied):
                                    await ingestion.process_pending_events()
                    finally:
                        if not task.done():
                            task.cancel()
                        with suppress(asyncio.CancelledError):
                            await task
            assert len(mis_kite.placed) == int(recovers_fill)
            if ws_first:
                await asyncio.sleep(0)
                assert owner_alert.call_count == 1

        async with process() as (env, writer, changed, requests, dispatcher, ws, ingestion, consumer):
            if boundary == "claim_without_order":
                await dispatcher.poll_once()
                unknown = requests.get(request_id)
                assert unknown["status"] == "dispatch_unresolved", unknown
                assert unknown["refusal_code"] == "KITE_WRITE_OUTCOME_UNKNOWN"
                assert owner_alert.call_count == 0
                with env.factory() as db:
                    claim, = admission.list_open_claims(db)
                    assert claim["state"] == "unknown"
                dispatcher._clock = lambda: env.clock() + timedelta(hours=1)
                await dispatcher.poll_once()
                assert len(mis_kite.placed) == 0
                assert requests.get(request_id)["status"] == "dispatch_unresolved"
                admission.resolve_claim(env.factory, mis_kite, claim["claim_id"], actor="owner",
                                        outcome="never_created", reason="checked Kite", evidence="no order")
                await dispatcher.poll_once()
                assert requests.get(request_id)["refusal_code"] == "KITE_WRITE_NOT_SENT"
                assert (await consumer.poll_once())["rejected"] == 1, consumer.health()
                assert len(mis_kite.placed) == 0
                return

            if not recovers_fill:
                await dispatcher.poll_once()
                if boundary.endswith("authority_ended"):
                    refused = requests.get(request_id)
                    assert refused["refusal_code"] == "HOSTED_ATTEMPT_STOPPED", refused
                    assert refused["execution_detail"]["outcome_state"] == "not_sent"
                    if boundary.startswith("before_claim"):
                        assert (await consumer.poll_once())["rejected"] == 1, consumer.health()
                        assert _claim(env.factory, plan_id, 1)["state"] == "rejected"
                    assert len(mis_kite.placed) == 0
                    return
                if boundary == "aged_dispatch":
                    # The strategy already saw this as ended, so it is never sent later.
                    settled = requests.get(request_id)
                    assert (settled["status"], settled["refusal_code"]) == ("refused", "KITE_WRITE_NOT_SENT"), settled
                    await dispatcher.poll_once()
                    assert len(mis_kite.placed) == 0
                    return
                executed = requests.get(request_id)
                assert executed["status"] == "executed", executed
                assert len(mis_kite.placed) == 1
                opened = dict(mis_kite.placed["MIS-1"])
                mis_kite.fill("MIS-1", 5)
                complete = _go_order_envelope(mis_kite.placed["MIS-1"], mis_kite.user_id)

            # Exercise the actual immediate REST pass with a 15-second idle
            # cadence. The snapshot, canonical processing and trades are real.
            poll = AsyncMock(wraps=ingestion.ingest_order_book)
            with monkeypatch.context() as patch:
                patch.setattr(ingestion, "ingest_order_book", poll)
                tasks = [
                    asyncio.create_task(bootstrap._order_runtime_worker(env.app, changed)),
                    asyncio.create_task(consumer.run_forever()),
                    asyncio.create_task(dispatcher.run_forever()),
                ]
                try:
                    async with asyncio.timeout(8):
                        while not (
                            poll.await_count and _claim(env.factory, plan_id, 1)["state"] == "filled"
                            and requests.get(request_id)["status"] == "executed"
                        ):
                            await asyncio.sleep(0.02)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
            assert _claim(env.factory, plan_id, 1)["state"] == "filled", consumer.health()
            assert requests.get(request_id)["status"] == "executed"
            assert _attributed(env.factory, strategy_id, env.account_scope) == 5
            await ws._handle_order_update_message(complete)
            await ws._handle_order_update_message(complete)
            await ws._handle_order_update_message(_go_order_envelope(opened, mis_kite.user_id))

            # Separate manual order without an app intent or claim.
            manual = {**mis_kite.placed["MIS-1"], "order_id": "KITE-MANUAL", "tag": "", "quantity": 1,
                      "filled_quantity": 1, "transaction_type": "SELL"}
            mis_kite.trades["KITE-MANUAL"] = [{**manual, "trade_id": "MANUAL-TRADE"}]
            await ws._handle_order_update_message(_go_order_envelope(manual, mis_kite.user_id))
            await ws._handle_order_update_message(_go_order_envelope(manual, mis_kite.user_id))
            await ingestion.process_pending_events()
            await ingestion.sync_dirty_orders(mis_kite, mis_kite.cache, account_id=env.account_scope)
            await consumer.poll_once()
            await dispatcher.poll_once()
            assert len(mis_kite.placed) == 1
            assert requests.get(request_id)["status"] == "executed", requests.get(request_id)
            step = _claim(env.factory, plan_id, 1)
            assert step["state"] == "filled", (step, consumer.health())
            assert _attributed(env.factory, strategy_id, env.account_scope) == 5
            assert _execution(env.factory, plan_id)["state"] == "settled"
            partial_before_reply = boundary == "ws_before_reply"
            with env.factory() as db:
                assert db.execute(text("""
                    SELECT order_id, latest_status, last_seen_filled_quantity, terminal
                    FROM public.order_state_projection WHERE account_id = :account ORDER BY order_id
                """), {"account": env.account_scope}).all() == [
                    ("KITE-MANUAL", "COMPLETE", 1, True), ("MIS-1", "COMPLETE", 5, True),
                ]
                assert db.execute(text("""
                    SELECT order_id, count(*), sum(quantity) FROM public.order_trade_fills
                    WHERE account_id = :account AND applied_to_position GROUP BY order_id ORDER BY order_id
                """), {"account": env.account_scope}).all() == [
                    ("KITE-MANUAL", 1, 1), ("MIS-1", 2 if partial_before_reply else 1, 5),
                ]
                assert db.execute(text("""
                    SELECT count(*) FROM public.canonical_order_events
                    WHERE source = 'ws' AND processing_state = 'processed' AND account_id = :account
                """), {"account": env.account_scope}).scalar_one() == 3 + partial_before_reply
            assert [call.kwargs["key"] for call in owner_alert.call_args_list] == [
                "order:MIS-1:COMPLETE", "order:KITE-MANUAL:COMPLETE",
            ]
            assert [args[0] for args, _ in publish.call_args_list] == ["orders.events"] * (3 + partial_before_reply)

    asyncio.run(run())


@pytest.mark.parametrize("scenario", [
    "hold-through-three", "later-sell", "partial-sell", "trailing", "race",
    "squareoff", "failed-squareoff", "early-close", "late-special-session",
])
def test_live_interval_mis_standing_protection(pg, live_env, mis_kite, fake_kite_writer, monkeypatch, scenario):
    from contextlib import aclosing
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from sqlalchemy import text

    from backend.algo_runtime.intent_bridge import KiteOrdersIntentHandler
    from backend.api.routers import worker_protection
    from backend.api.services import hosted_lifecycle, protection_runtime
    from backend.broker_api.market.exchange_calendar import CSV_SCHEMA_VERSION, import_calendar_csv
    from backend.broker_api.orders.service import OrdersService
    from backend.execution.reduction.executor import ReductionExecutor
    from backend.strategies import market_session, repository, scheduling, service
    from backend.strategies.attribution import SqlAttributionStore, StrategyAttributionService
    from backend.strategies.execution_requests import ExecutionRequestService
    from backend.strategies.plan_pipeline import PlanExecutionPipeline
    from tests.support.hosted_fakes import make_request
    from tests.support.market_session_stub import REAL_SESSION_STATE

    env = _Env(pg, live_env, broker=KiteOrdersIntentHandler(session_factory=pg["factory"]))
    env.app.include_router(worker_protection.router, prefix="/api")
    _seed_catalog(env.factory)
    book = StrategyAttributionService(SqlAttributionStore(env.factory))
    marks = SimpleNamespace(instrument_token=INFY_TOKEN, product="MIS", last_price=1500)
    env.app.state.algo_worker_realtime_positions_service = SimpleNamespace(
        get_positions=AsyncMock(return_value={INFY: marks}),
    )
    env.app.state.reduction_executor = ReductionExecutor(
        session_factory=env.factory, kite_for_account=lambda _: mis_kite, orders_service=OrdersService(),
        attribution_service=book, order_runtime=mis_kite.ingestion, positions_service=mis_kite.cache,
        clock=env.session, market_session=REAL_SESSION_STATE, alert=Mock(),
    )
    monkeypatch.setattr(market_session, "session_state", lambda exchange, _now=None: REAL_SESSION_STATE(exchange, env.session()))
    monkeypatch.setattr(protection_runtime, "publish_event", AsyncMock())
    monkeypatch.setattr(protection_runtime, "alert_owner_nowait", Mock())
    monkeypatch.setattr(worker_protection, "publish_event", AsyncMock())
    monkeypatch.setattr(scheduling, "alert_owner_nowait", Mock())

    early = scenario == "early-close"
    late = scenario == "late-special-session"
    start = env.session().replace(hour=18 if late else 9, minute=25 if early else 20, second=0, microsecond=0)
    env.lease_until = max(env.lease_until, start + timedelta(hours=7))
    env.session.now = start - timedelta(minutes=1)
    from backend.api.routers import worker_shared
    from backend.api.services import hosted_attempt

    for module in (repository, scheduling, hosted_lifecycle, worker_shared):
        monkeypatch.setattr(module, "_utcnow", lambda: env.session().astimezone(timezone.utc))
    monkeypatch.setattr(hosted_attempt, "_now", lambda: env.session().astimezone(timezone.utc))
    monkeypatch.setattr(market_session, "_CALENDAR_DAYS", {})
    monkeypatch.setattr("backend.app.database.get_db_connection", pg["engine"].raw_connection)
    row = "SPECIAL,09:25,09:40" if early else "SPECIAL,18:00,18:40" if late else "REGULAR,09:15,15:30"
    conn = pg["engine"].raw_connection()
    try:
        import_calendar_csv(
            conn, f"session_date,session_type,opens_at,closes_at,verified\n{start.date()},{row},true\n",
            exchange="NSE", segment="CM", source_reference="Controlled test session",
            official_source_document_sha256="a" * 64, parser_version=CSV_SCHEMA_VERSION,
            actor="app:admin", reason="interval test", apply=True,
        )
    finally:
        conn.close()

    def positions():
        sides = (sum(t["quantity"] for trades in mis_kite.trades.values() for t in trades
                     if t["transaction_type"] == side) for side in ("BUY", "SELL"))
        buys, sells = sides
        return {"net": [{"exchange": "NSE", "tradingsymbol": INFY, "product": "MIS",
                         "instrument_token": INFY_TOKEN, "quantity": buys - sells,
                         "day_buy_quantity": buys, "day_sell_quantity": sells}]}

    original_place = mis_kite.place_order
    automatic_exit = False

    def place(**params):
        order_id = original_place(**params)
        if automatic_exit:
            assert params["transaction_type"] == "SELL" and 0 < params["quantity"] <= positions()["net"][0]["quantity"]
            mis_kite.fill(order_id, params["quantity"])
        return order_id

    monkeypatch.setattr(mis_kite, "positions", positions, raising=False)
    monkeypatch.setattr(mis_kite, "place_order", place)
    monkeypatch.setattr(mis_kite, "order_history", lambda order_id: [mis_kite.placed[order_id]], raising=False)
    with env.factory.begin() as db:
        db.execute(text("INSERT INTO account_ingest_state (account_id, last_complete_ingest_at) VALUES (:a, NOW())"),
                   {"a": env.account_scope})
    repo = repository.SqlAlchemyStrategyRepository(env.factory)
    strategy = repo.create_strategy(
        owner_id="app:admin", name="Standing MIS", description=None, execution_mode="live", job_kind="finite",
        account_scope=env.account_scope, max_duration_s=3600, progress_deadline_s=60, stale_exit_policy="none",
    )
    sid = strategy.id
    version = repo.create_version(
        strategy_id=sid, source="print('interval')", source_sha256="a" * 64, parameters_schema={},
        capabilities_snapshot=service.build_capabilities_snapshot(trade=True, data=True), created_by="app:admin",
    )
    schedule = repo.save_schedule(
        strategy_id=sid, version_id=version.id, owner_id="app:admin", job_kind="finite",
        execution_mode="live", schedule_kind="interval", at_time="18:20" if late else "09:20",
        window_end="18:20" if late else "15:10", interval_minutes=5,
    )
    requests = ExecutionRequestService(
        env.factory, pipeline=PlanExecutionPipeline(env.factory, live_executor_factory=lambda: env.executor),
    )
    worker = env.app.state.algo_worker_repository
    request = SimpleNamespace(app=env.app, headers={})

    def evaluator():
        return protection_runtime.WorkerProtectionRuntime(
            worker,
            lambda run: protection_runtime.load_worker_run_pnl_for_protection(request, run),
            lambda run, state: protection_runtime.submit_worker_protection_exit(request, run, state),
            now_fn=env.session, squareoff_schedule={"NSE:MIS": "15:20"},
        )

    async def launch(offset):
        env.session.now = start + timedelta(minutes=offset)
        scheduler = scheduling.ScheduleScheduler(env.factory, job_submitter=scheduling.HostedJobSubmitter(env.factory))
        tick = scheduler.tick(now=env.session())
        assert len(tick["fired"]) == 1, scheduler.occurrences_for_schedule(schedule_id=schedule.id, limit=1)
        queued = repo.get_job_by_occurrence_key(tick["fired"][0])
        assert repo.claim_job(queued.id, lease_owner="test", expected_lease_epoch=0, expected_attempt=1,
                              lease_until=env.lease_until)
        prepared = await hosted_lifecycle.prepare_launch(
            make_request(env.app), strategy_repo=repo, worker_repo=worker, job_id=queued.id,
            lease_owner="test", lease_epoch=1, attempt=1,
        )
        return repo.get_job_by_id(queued.id), {
            "strategy_id": sid, "run_id": prepared["run_id"],
            "child_headers": {"Authorization": f"Bearer {prepared['worker_token']}",
                              "X-Worker-Session-Nonce": prepared["session_nonce"]},
        }

    async def release(current, exit_code=0):
        assert repo.report_process_cleanup(current.id, state="confirmed", actor="test", expected_attempt=1)
        result = await hosted_lifecycle.release(
            strategy_repo=repo, worker_repo=worker, job_id=current.id, lease_owner="test",
            lease_epoch=1, attempt=1, completion="exited", exit_code=exit_code, session_factory=env.factory,
        )
        assert not result["replacement_blocked"], result

    async def plan(client, current, attempt, target):
        response = await _submit_proposal(client, attempt, {
            "evaluation_kind": "scheduled_occurrence", "evaluation_id": current.identity_json["evaluation_id"],
            "target_kind": "single_instrument", "payload": {
                "instrument_token": INFY_TOKEN, "exchange": "NSE", "tradingsymbol": INFY,
                "product": "MIS", "target_quantity": target, "reference_price": 1500,
            },
        }, account_scope=env.account_scope)
        assert response.status_code < 400, response.text
        return response.json()["plan"]["plan_id"]

    async def run():
        nonlocal automatic_exit
        async with fake_kite_writer() as writer, aclosing(await _operator_client(env.app)) as client:
            writer._interval = 0
            policy = await client.put(f"/api/strategies/{sid}/admission-policy", json={"allocation_inr": 5000000})
            assert policy.status_code < 400, policy.text
            current, attempt = await launch(0)
            rule = "trailing_stoploss_pct" if scenario == "trailing" else "stoploss_pct"
            patched = await client.patch(
                f"/api/algo-workers/worker/runs/{current.run_id}/protection", headers=attempt["child_headers"],
                json={"backend_protection": {"enabled": True, "positions": [{
                    "instrument_token": INFY_TOKEN, "product": "MIS", "side": "BUY",
                    "entry_price": 1500, "quantity": 5, rule: 5,
                }]}},
            )
            assert patched.status_code < 400, patched.text
            entered, _ = await _execute(client, sid, await plan(client, current, attempt, 5))
            assert entered.status_code == 200, entered.text
            assert (await _mis_fill(mis_kite, env, "MIS-1", 5))["filled"] == 1
            assert _attributed(env.factory, sid, env.account_scope) == 5
            if scenario == "trailing":
                marks.last_price = 1650
            monitor = evaluator()
            assert (await monitor.evaluate_once())["errors"] == 0
            await release(current)

            if scenario in ("hold-through-three", "trailing"):
                for offset in (5, 10):
                    current, _ = await launch(offset)
                    if scenario == "trailing":
                        row = await worker.get_run(current.run_id)
                        state = row["runtime_state"]["backend_protection_state"]
                        assert state["position_states"][f"token:{INFY_TOKEN}:MIS"]["best_price"] == 1650
                    await release(current)
            elif scenario in ("later-sell", "partial-sell", "race"):
                current, attempt = await launch(5)
                created = await _request_mis_exit(
                    client, attempt, await plan(client, current, attempt, 3 if scenario == "partial-sell" else 0),
                )
                assert created["status"] == "queued", created
                claimed, = requests.claim_next()
                outcome = await requests.dispatch(claimed["request_id"], claim_id=claimed["dispatch_claim_id"])
                assert outcome["status"] == "executed", outcome
                if scenario == "race":
                    marks.last_price = 1320
                    assert await monitor.evaluate_once() == {"evaluated": 1, "triggered": 0, "errors": 0}
                    assert len(mis_kite.placed) == 2
                assert (await _mis_fill(mis_kite, env, "MIS-2", 2 if scenario == "partial-sell" else 5))["filled"] == 1
                if scenario == "race":
                    monitor = evaluator()
                    assert (await monitor.evaluate_once())["triggered"] == 1
                await release(current)
            elif scenario == "failed-squareoff":
                current, _ = await launch(5)
                await release(current, exit_code=7)
            elif scenario == "squareoff":
                current, _ = await launch(350)
                await release(current)

            automatic_exit = True
            monitor = evaluator()
            if scenario in ("squareoff", "failed-squareoff", "early-close", "late-special-session"):
                env.session.now = start.replace(hour=start.hour if early or late else 15, minute=30 if early or late else 20)
                env.app.state.algo_worker_realtime_positions_service.get_positions.side_effect = RuntimeError("No quote")
            else:
                marks.last_price = 1560 if scenario == "trailing" else 1320
            outcome = await monitor.evaluate_once()
            assert outcome["errors"] == 0, outcome
            assert outcome["triggered"] == (0 if scenario in ("later-sell", "race") else 1), outcome
            assert (await monitor.evaluate_once())["triggered"] == 0
            assert _attributed(env.factory, sid, env.account_scope) == 0
            assert positions()["net"][0]["quantity"] == 0
            assert [(o["transaction_type"], o["quantity"]) for o in mis_kite.placed.values()] == (
                [("BUY", 5), ("SELL", 2), ("SELL", 3)] if scenario == "partial-sell" else [("BUY", 5), ("SELL", 5)]
            )

    asyncio.run(run())
