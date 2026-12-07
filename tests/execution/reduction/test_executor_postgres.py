"""Reduction engine tests use scripted Kite and a disposable PostgreSQL database."""

import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from backend.broker_api.orders import order_runtime, service
from backend.execution.reduction.models import ReductionAuthority, ReductionTarget
from tests.support.kite_writer import fake_kite_writer, started_kite_writer  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("A1_EXECUTOR_PG_TEST") != "1", reason="scratch PostgreSQL opt-in")
ACCOUNT = "kite:EXECUTOR"


@pytest.fixture(scope="module")
def factory():
    admin = create_engine("postgresql://postgres:testonly@127.0.0.1:15433/postgres",
                          isolation_level="AUTOCOMMIT", poolclass=NullPool)
    name = f"a1_executor_{uuid4().hex}"
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(admin.url.set(database=name), poolclass=NullPool)
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
            command.upgrade(Config("backend/alembic.ini"), "head")
        yield sessionmaker(engine)
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE "{name}"'))
        admin.dispose()


class Clock:
    def __init__(self):
        self.now = datetime.now(timezone.utc) + timedelta(seconds=2)
        self.elapsed = 0

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)
        self.elapsed += seconds


class Kite:
    access_token = "executor-fake"

    def __init__(self, clock):
        self.clock = clock
        self.qty = 10
        self.sold = 0
        self.exchange = "NSE"
        self.orders_by_id = {}
        self.sent = []
        self.cancelled = []
        self.fill = None
        self.hide_until = 0

    def profile(self):
        return {"user_id": "EXECUTOR"}

    def positions(self):
        return {"net": [{"exchange": self.exchange, "tradingsymbol": "ITC", "product": "MIS",
                         "instrument_token": 408065, "quantity": self.qty,
                         "day_buy_quantity": 10, "day_sell_quantity": self.sold}]}

    def orders(self):
        return list(self.orders_by_id.values()) if self.clock.elapsed >= self.hide_until else []

    def order_history(self, order_id):
        return [self.orders_by_id[order_id]]

    def order_trades(self, order_id):
        order = self.orders_by_id[order_id]
        return [dict(order, trade_id=f"trade-{order_id}", average_price=100, quantity=order["filled_quantity"])] if order["filled_quantity"] else []

    def place_order(self, **params):
        return self._send(params)

    def _send(self, params, parent=None):
        self.sent.append(params)
        order_id = f"ORDER-{len(self.orders_by_id) + 1}"
        amount = params["quantity"] if self.fill is None else self.fill
        assert 0 <= amount <= self.qty and params["transaction_type"] == "SELL"
        self.qty -= amount
        self.sold += amount
        self.orders_by_id[order_id] = {
            **params, "order_id": order_id, "status": "COMPLETE" if amount == params["quantity"] else "OPEN",
            "exchange_order_id": order_id, "instrument_token": 408065,
            "filled_quantity": amount, "average_price": 100, "order_timestamp": self.clock(),
            "exchange_update_timestamp": self.clock(), "parent_order_id": parent,
        }
        return order_id

    def cancel_order(self, variety, order_id):
        self.cancelled.append(order_id)
        self.orders_by_id[order_id].update(status="CANCELLED", exchange_update_timestamp=self.clock())
        self.fill = None
        return order_id


@pytest.fixture
def context(factory, monkeypatch, started_kite_writer):
    clock = Clock()
    kite = Kite(clock)
    with factory.begin() as db:
        for table in ("reduction_operation_orders", "reduction_operations", "kite_write_claim_orders",
                      "kite_write_claims", "live_order_intents", "canonical_order_events",
                      "order_trade_fills", "order_state_projection", "kite_sessions"):
            db.execute(text(f"DELETE FROM {table}"))
        db.execute(text("INSERT INTO kite_sessions (session_id, access_token, broker_user_id) "
                        "VALUES ('system', 'executor-fake', 'EXECUTOR')"))
    monkeypatch.setattr(service, "SessionLocal", factory)
    monkeypatch.setattr("backend.broker_api.orders.live_order_intents.SessionLocal", factory)
    monkeypatch.setattr(order_runtime, "SessionLocal", factory)
    monkeypatch.setattr(order_runtime, "engine", factory.kw["bind"])
    monkeypatch.setattr(order_runtime, "_ORDER_RUNTIME_SCHEMA_COMPAT_READY", True)
    monkeypatch.setattr(order_runtime, "LiveJournalProjector", lambda: SimpleNamespace(project=lambda **_: None))
    monkeypatch.setattr("backend.execution_accounting.kite_costs.build_live_order_cost_contract",
                        lambda **_: SimpleNamespace(journal_payload=lambda: {}))
    started_kite_writer._interval = 0
    runtime = order_runtime.CanonicalOrderEventRuntime()
    runtime._trade_clock = lambda: clock.elapsed
    orders_service = service.OrdersService()

    def raw_request(method, url, _kite, _corr, **_options):
        assert method == "DELETE"
        return {"data": {"order_id": kite.cancel_order("regular", url.rsplit("/", 1)[-1])}}

    monkeypatch.setattr(orders_service, "_raw_request", raw_request)
    target = ReductionTarget(ACCOUNT, "NSE", "ITC", 408065, "MIS", None, None, None)
    authority = ReductionAuthority("account_close", "test-operation", None, "owner", "Close exposure")
    return SimpleNamespace(factory=factory, clock=clock, kite=kite, target=target, authority=authority, alert=Mock(),
                           orders_service=orders_service, runtime=runtime)


def make_executor(context, **overrides):
    from backend.execution.reduction.executor import ReductionExecutor

    kwargs = dict(
        session_factory=context.factory, kite_for_account=lambda _: context.kite, orders_service=context.orders_service,
        attribution_service=None, clock=context.clock, sleep=context.clock.sleep, alert=context.alert,
        catalog=SimpleNamespace(resolve_broker_token=lambda token: SimpleNamespace(
            broker_token=token, exchange=context.kite.exchange, tradingsymbol="ITC", lot_size=1,
            name="ITC", instrument_type="EQ" if context.kite.exchange == "NSE" else "FUT", catalog_generation="test"),
            health=lambda: dict(generation="test", published_at=context.clock(),
                                accepted_exchanges=[context.kite.exchange])),
        market_session=lambda *_: {"open": True}, order_runtime=context.runtime,
        positions_service=SimpleNamespace(sync_account_cache_from_db=AsyncMock(), publish_snapshot=AsyncMock()),
    )
    return ReductionExecutor(**{**kwargs, **overrides})


@pytest.mark.asyncio
async def test_full_fill_is_closed_after_applied_trades(context):
    executor = make_executor(context)
    result = await executor.reduce(context.target, context.authority)
    assert result.status == "closed" and result.remaining == 0
    assert len(context.kite.sent) == 1
    assert context.kite.sent[0]["market_protection"] == -1
    with context.factory() as db:
        assert db.execute(text("SELECT accounting_complete, rounds_used FROM reduction_operations")).one() == (True, 1)
        assert db.execute(text("SELECT filled_qty, fills_ingested_qty FROM reduction_operation_orders")).one() == (10, 10)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_race", [False, True])
async def test_resting_partial_is_cancelled_before_any_remainder(context, monkeypatch, cancel_race):
    kite = context.kite
    kite.fill = 6
    original = kite.cancel_order

    def cancel(variety, order_id):
        reply = original(variety, order_id)
        if cancel_race:
            kite.qty = 0
            kite.sold = 10
            kite.orders_by_id[order_id].update(status="COMPLETE", filled_quantity=10)
        return reply

    monkeypatch.setattr(kite, "cancel_order", cancel)
    result = await make_executor(context).reduce(context.target, context.authority)
    assert result.status == "closed", result
    assert kite.cancelled == ["ORDER-1"]
    assert [row["quantity"] for row in kite.sent] == ([10] if cancel_race else [10, 4])
    assert context.clock.elapsed >= 30


@pytest.mark.asyncio
async def test_three_cancelled_rounds_exhaust_and_alert_once(context, monkeypatch):
    kite = context.kite
    original = kite.cancel_order

    def cancel(variety, order_id):
        reply = original(variety, order_id)
        kite.fill = 1
        return reply

    kite.fill = 1
    monkeypatch.setattr(kite, "cancel_order", cancel)
    executor = make_executor(context)
    result = await executor.reduce(context.target, context.authority)
    assert (result.status, result.remaining) == ("exhausted", 7)
    assert len(kite.sent) == 3
    await executor.reduce(context.target, context.authority)
    await executor.recover()
    assert len(kite.sent) == 3 and context.alert.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["margin", "size", "rate"])
async def test_broker_refusals(context, monkeypatch, reason):
    from kiteconnect.exceptions import GeneralException, InputException

    place = context.kite.place_order
    attempts = 0

    def reject_once(**params):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            if reason == "rate":
                raise GeneralException("Too many requests", code=429)
            raise InputException("Insufficient margin" if reason == "margin" else "maximum slices", code=400)
        return place(**params)

    monkeypatch.setattr(context.kite, "place_order", reject_once)
    result = await make_executor(context).reduce(context.target, context.authority)
    if reason == "rate":
        assert result.status == "closed" and attempts == 2 and context.clock.elapsed == 1
        with context.factory() as db:
            assert db.execute(text("SELECT rounds_used FROM reduction_operations")).scalar_one() == 1
    else:
        assert (result.status, result.detail) == ("blocked", "BROKER_REJECTED")
        assert attempts == 1 and context.alert.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("visible_at", [4, 100])
async def test_lost_response_adopts_by_tag_only(context, monkeypatch, visible_at):
    kite = context.kite
    real = kite.place_order

    def lost(**params):
        real(**params)
        kite.hide_until = visible_at
        raise TimeoutError("lost")

    monkeypatch.setattr(kite, "place_order", lost)
    executor = make_executor(context)
    result = await executor.reduce(context.target, context.authority)
    assert result.status == ("closed" if visible_at <= 10 else "uncertain"), result
    if visible_at > 10:
        assert (await executor.recover())["recovered"] == 0
        kite.hide_until = 0
        assert (await executor.recover())["recovered"] == 1
        assert (await executor.reduce(context.target, context.authority)).status == "closed"
    assert len(kite.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("catches_up", [True, False])
async def test_position_catch_up_uses_already_applied_same_side_fills(context, monkeypatch, catches_up):
    from backend.broker_api.orders import admission

    kite = context.kite
    with context.factory.begin() as db:
        cid = admission.claim_write(db, account_id=ACCOUNT, exchange="NSE", tradingsymbol="ITC", product="MIS",
                                    side="SELL", quantity=2, purpose="other", client_order_ref="BEFORE", source="test")
        admission.mark_claim(db, cid, state="terminal", filled_quantity=2, fills_accounted_quantity=2)
    positions = kite.positions

    def lagged():
        payload = positions()
        if catches_up and context.clock.elapsed >= 2:
            payload["net"][0]["day_sell_quantity"] += 2
        return payload

    monkeypatch.setattr(kite, "positions", lagged)
    result = await make_executor(context).reduce(context.target, context.authority)
    assert result.status == ("closed" if catches_up else "blocked")
    if not catches_up:
        assert result.detail == "POSITIONS_LAGGING" and not kite.sent
    assert context.clock.elapsed == (2 if catches_up else 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("exchange", ["NFO", "BFO"])
async def test_autoslice_uses_one_round_and_waits_for_both_children(context, monkeypatch, exchange):
    from dataclasses import replace

    kite = context.kite
    kite.exchange = exchange

    def autoslice(route, *, url_args, params):
        assert route == "order.place" and params["autoslice"] == "true"
        # Only one callback reaches Kite. The separate IDs model the broker's own slices.
        children = [kite._send({**params, "quantity": 5}, "PARENT") for _ in range(2)]
        return {"order_id": "PARENT", "children": [{"order_id": oid} for oid in children]}

    monkeypatch.setattr(kite, "_post", autoslice, raising=False)
    trades = kite.order_trades
    monkeypatch.setattr(kite, "order_trades", lambda oid: [] if oid == "ORDER-2" and context.clock.elapsed < 2 else trades(oid))
    result = await make_executor(context).reduce(replace(context.target, exchange=exchange), context.authority)
    assert result.status == "closed", result
    assert [(row["id"], row["filled"], row["accounted"]) for row in result.orders] == [
        ("PARENT", 0, 0), ("ORDER-1", 5, 5), ("ORDER-2", 5, 5),
    ]
    with context.factory() as db:
        assert db.execute(text("SELECT rounds_used, filled_qty FROM reduction_operations")).one() == (1, 10)
    assert context.clock.elapsed >= 2


@pytest.mark.asyncio
@pytest.mark.parametrize("case,code", [
    ("exchange", "EXCHANGE_NOT_SUPPORTED"), ("cnc", "CNC_NEGATIVE_IS_HOLDING_SALE"),
    ("account", "ACCOUNT_NOT_RECONCILED"), ("metadata", "INSTRUMENT_METADATA_MISSING"),
    ("closed", "MARKET_CLOSED"), ("positions", "POSITIONS_UNAVAILABLE"),
])
async def test_executor_guards_before_claim(context, monkeypatch, case, code):
    from dataclasses import replace

    target = context.target
    overrides = {}
    if case == "exchange":
        target = replace(target, exchange="MCX")
    if case == "cnc":
        target = replace(target, product="CNC")
        payload = context.kite.positions()
        payload["net"][0].update(quantity=-10, product="CNC")
        monkeypatch.setattr(context.kite, "positions", lambda: payload)
    if case == "account":
        target = replace(target, account_id="kite:OTHER")
    if case == "metadata":
        overrides["catalog"] = SimpleNamespace(resolve_broker_token=lambda tok: SimpleNamespace(
            broker_token=tok, lot_size=0, exchange="NSE", tradingsymbol="WRONG"))
    if case == "closed":
        overrides["market_session"] = lambda *_: {"open": False}
    if case == "positions":
        monkeypatch.setattr(context.kite, "positions", lambda: {"net": None})
    result = await make_executor(context, **overrides).reduce(target, context.authority)
    assert (result.status, result.detail) == ("blocked", code)
    assert not context.kite.sent and not context.kite.cancelled
    with context.factory() as db:
        assert db.execute(text("SELECT count(*) FROM kite_write_claims")).scalar_one() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("unstable", [False, True])
async def test_queue_head_resizes_and_refunds_unsent_claims(context, monkeypatch, unstable):
    kite = context.kite
    reads = 0
    original = kite.positions

    def changing():
        nonlocal reads
        reads += 1
        if unstable or reads == 2:
            kite.qty = 10 if reads % 2 else 5
        return original()

    monkeypatch.setattr(kite, "positions", changing)
    result = await make_executor(context).reduce(context.target, context.authority)
    if unstable:
        assert (result.status, result.detail) == ("blocked", "POSITIONS_UNSTABLE")
        assert not kite.sent
    else:
        assert result.status == "closed" and [row["quantity"] for row in kite.sent] == [5]
    with context.factory() as db:
        assert db.execute(text("SELECT rounds_used FROM reduction_operations")).scalar_one() == (0 if unstable else 1)
        assert db.execute(text("SELECT count(*) FROM kite_write_claims WHERE state='not_sent'")).scalar_one() == (4 if unstable else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("permanent", [False, True])
async def test_writer_no_send_retries_do_not_consume_round(context, monkeypatch, permanent):
    from backend.broker_api.orders.writer import KiteWriteNotSent

    original = service.run_kite_write_action
    attempts = 0

    async def refuse(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if permanent or attempts <= 3:
            raise KiteWriteNotSent("KITE_WRITE_QUEUE_TIMEOUT")
        return await original(*args, **kwargs)

    monkeypatch.setattr(service, "run_kite_write_action", refuse)
    result = await make_executor(context).reduce(context.target, context.authority)
    assert result.status == ("blocked" if permanent else "closed")
    assert attempts == 4 and context.clock.elapsed == 7
    assert len(context.kite.sent) == int(not permanent)
    with context.factory() as db:
        assert db.execute(text("SELECT rounds_used FROM reduction_operations")).scalar_one() == int(not permanent)


@pytest.mark.asyncio
async def test_coordinate_working_yields_without_retry(context):
    from backend.broker_api.orders import admission

    with context.factory.begin() as db:
        admission.claim_write(db, account_id=ACCOUNT, exchange="NSE", tradingsymbol="ITC",
                              product="MIS", side="BUY", quantity=1, purpose="entry",
                              client_order_ref="BLOCKER", source="test")
    result = await make_executor(context).reduce(context.target, context.authority)
    assert (result.status, result.detail) == ("working", "COORDINATE_WORKING")
    assert not context.kite.sent and context.clock.elapsed == 0


@pytest.mark.asyncio
async def test_chain_lock_and_caller_cancellation(context, monkeypatch):
    import asyncio
    from dataclasses import replace
    from fastapi import HTTPException

    entered, release = asyncio.Event(), asyncio.Event()
    original = service.run_kite_write_action

    async def pause(*args, **kwargs):
        entered.set()
        await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(service, "run_kite_write_action", pause)
    first = make_executor(context)
    task = asyncio.create_task(first.reduce(context.target, context.authority))
    await asyncio.wait_for(entered.wait(), 3)
    rival = make_executor(context)
    try:
        loser = await rival.reduce(context.target, context.authority)
        assert loser.status == "working"
        assert (await rival.recover()) == {"scanned": 1, "recovered": 0, "errors": 0}
        with pytest.raises(HTTPException, match="REDUCTION_FINGERPRINT_MISMATCH"):
            await rival.reduce(replace(context.target, target_qty=5), context.authority)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        await asyncio.gather(*first._tasks)
    result = await rival.reduce(context.target, context.authority)
    assert result.status == "closed" and len(context.kite.sent) == 1


def attributed_context(context, monkeypatch, *, fail=False):
    from dataclasses import replace
    from backend.strategies.repository import SqlAlchemyStrategyRepository

    owner = "app:executor-test"
    strategy = SqlAlchemyStrategyRepository(context.factory).create_strategy(
        owner_id=owner, name=f"executor-{uuid4().hex[:8]}", description=None, execution_mode="live",
        job_kind="finite", account_scope=ACCOUNT, max_duration_s=3600, progress_deadline_s=600,
        stale_exit_policy="exit_on_worker_stale",
    )
    strategy_id = str(strategy.id)
    run_id = uuid4().hex
    with context.factory.begin() as db:
        db.execute(text("""
            INSERT INTO algo_worker_runs (strategy_run_id, token_id, template_id, account_scope, execution_mode, status)
            VALUES (:run, 'test-token', 'test', :account, 'live', 'closed')
        """), {"run": run_id, "account": ACCOUNT})
        db.execute(text("""
            INSERT INTO strategy_run_bindings (
                strategy_run_id, strategy_id, owner_id, account_id, execution_environment, bound_by, binding_source
            ) VALUES (:run, :strategy, :owner, :account, 'live', :owner, 'audited_mapping')
        """), {"run": run_id, "strategy": strategy_id, "owner": owner, "account": ACCOUNT})

    redis = SimpleNamespace(set=AsyncMock(return_value=True), eval=AsyncMock(return_value=1))
    monkeypatch.setattr(service, "get_redis", lambda: redis)
    context.kite.qty = 1
    publications = []

    async def publish(**scope):
        if fail == "publish":
            raise RuntimeError("rebuild failed")
        with context.factory() as db:
            applied = db.execute(text(
                "SELECT COALESCE(SUM(quantity), 0) FROM order_trade_fills WHERE applied_to_position AND account_id=:account"
            ), {"account": ACCOUNT}).scalar_one()
        publications.append(1 - applied)
        return {"projection_version": len(publications)}

    async def read(**scope):
        assert publications
        if fail == "read":
            raise RuntimeError("book read failed")
        return [] if publications[-1] == 0 else [
            {"instrument_token": 408065, "exchange": "NSE", "tradingsymbol": "ITC",
             "product": "MIS", "net_quantity": publications[-1]}
        ]

    return (replace(context.target, strategy_id=strategy_id, run_id=run_id),
            SimpleNamespace(publish=publish, open_positions=AsyncMock(side_effect=read)), publications)


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, "publish", "read"])
async def test_strategy_book_is_republished_and_scoped_to_the_stopped_run(context, monkeypatch, fail):
    target, book, publications = attributed_context(context, monkeypatch, fail=fail)
    executor = make_executor(context, attribution_service=book)
    result = await executor.reduce(target, context.authority)
    if fail:
        assert (result.status, result.detail) == ("blocked", "STRATEGY_BOOK_UNAVAILABLE")
        assert not context.kite.sent
        assert book.open_positions.await_count == (4 if fail == "read" else 0)
    else:
        assert result.status == "closed"
        assert [row["quantity"] for row in context.kite.sent] == [1]
        assert publications[-1] == 0 and publications.count(0) == 1
        with context.factory() as db:
            assert db.execute(text("SELECT accounting_complete, ledger_version FROM reduction_operations")).one() == (
                True, len(publications),
            )
            assert db.execute(text("SELECT strategy_run_id FROM live_order_intents")).scalar_one() == target.run_id


class SimulatedCrash(BaseException):
    pass


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["open", "broker_orders", "size", "claim_transaction", "queued",
                                  "broker_sent", "terminal", "trades", "accounted", "finished"])
async def test_crash_boundaries_recover_without_duplicate_placement(context, monkeypatch, step):
    from inspect import iscoroutinefunction

    executor = make_executor(context)
    funcs = {
        "open": (executor.store, "open_or_resume"),
        "broker_orders": (executor, "_clear_working_orders"),
        "size": (executor, "_sizing"),
        "claim_transaction": (executor.store, "record_order"),
        "queued": (service, "run_kite_write_action"),
        "broker_sent": (service, "run_kite_write_action"),
        "terminal": (executor, "_observe"),
        "trades": (executor, "_sync"),
        "accounted": (executor.store, "account_round"),
        "finished": (executor.store, "finish"),
    }
    obj, attr = funcs[step]
    original = getattr(obj, attr)

    def crash_after(*args, **kwargs):
        original(*args, **kwargs)
        raise SimulatedCrash(step)

    async def crash_after_async(*args, **kwargs):
        if step != "queued":
            await original(*args, **kwargs)
        raise SimulatedCrash(step)

    with monkeypatch.context() as patch:
        patch.setattr(obj, attr, crash_after_async if iscoroutinefunction(original) else crash_after)
        with pytest.raises(SimulatedCrash, match=step):
            await executor.reduce(context.target, context.authority)
    recovery = make_executor(context)
    await recovery.recover()
    await recovery.recover()
    result = await recovery.reduce(context.target, context.authority)
    assert len(context.kite.sent) <= 3
    assert sum(row["quantity"] for row in context.kite.sent) <= 10
    if step == "queued":
        assert result.status == "uncertain" and not context.kite.sent
    else:
        assert result.status == "closed", result
        assert len(context.kite.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", ["day", "session", "state"])
async def test_recovery_accounts_old_sent_work_but_cannot_send_again(context, monkeypatch, stale):
    kite = context.kite
    kite.fill = 6
    active = True
    executor = make_executor(context, market_session=lambda *_: {"open": active})
    original = executor._sync

    async def crash(*args, **kwargs):
        await original(*args, **kwargs)
        raise SimulatedCrash("accounting")

    with monkeypatch.context() as patch:
        patch.setattr(executor, "_sync", crash)
        with pytest.raises(SimulatedCrash):
            await executor.reduce(context.target, context.authority)
    if stale == "day":
        await context.clock.sleep(86400)
    elif stale == "session":
        active = False
    else:
        with context.factory.begin() as db:
            db.execute(text("UPDATE reduction_operations SET state='uncertain'"))
    await executor.recover()
    with context.factory() as db:
        assert db.execute(text("""
            SELECT state, accounting_complete, filled_qty, last_error->>'code'
            FROM reduction_operations
        """)).one() == ("blocked", True, 6, "OPERATION_STALE")
    assert len(kite.sent) == 1


@pytest.mark.asyncio
async def test_caller_leaves_after_send_and_accounting_finishes(context, monkeypatch):
    import asyncio

    entered, release = asyncio.Event(), asyncio.Event()
    executor = make_executor(context)
    sync = executor._sync

    async def pause(*args, **kwargs):
        entered.set()
        await release.wait()
        return await sync(*args, **kwargs)

    monkeypatch.setattr(executor, "_sync", pause)
    caller = asyncio.create_task(executor.reduce(context.target, context.authority))
    await asyncio.wait_for(entered.wait(), 3)
    assert len(context.kite.sent) == 1
    run_tasks = tuple(executor._tasks)
    caller.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await caller
    finally:
        shutdown = asyncio.create_task(executor.stop(timeout=3))
        await asyncio.sleep(0)
        assert not shutdown.done()
        release.set()
        results = await asyncio.gather(*run_tasks)
        await shutdown
    assert results[0].status == "closed"
    assert results[0].orders[0]["accounted"] == 10


@pytest.mark.asyncio
async def test_engine_does_not_send_through_unknown_terminal_fill(context, monkeypatch):
    kite = context.kite
    external = {
        "order_id": "MANUAL", "status": "COMPLETE", "exchange": "NSE", "tradingsymbol": "ITC",
        "product": "MIS", "instrument_token": 408065, "transaction_type": "SELL", "quantity": 1,
        "filled_quantity": 1, "average_price": 100, "order_timestamp": context.clock(),
    }
    kite.orders_by_id["MANUAL"] = external
    monkeypatch.setattr(kite, "order_trades", lambda _: [])
    result = await make_executor(context).reduce(context.target, context.authority)
    assert (result.status, result.detail) == ("blocked", "ORDER_FILLS_NOT_ACCOUNTED")
    assert not kite.sent
    with context.factory() as db:
        assert db.execute(text("SELECT count(*) FROM kite_write_claims")).scalar_one() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("at_head", [False, True])
async def test_transient_positions_reads_back_off_without_consuming_rounds(context, monkeypatch, at_head):
    kite = context.kite
    positions = kite.positions
    reads = 0

    def flaky():
        nonlocal reads
        reads += 1
        if int(at_head) < reads <= 3 + int(at_head):
            raise OSError("temporarily unavailable")
        return positions()

    monkeypatch.setattr(kite, "positions", flaky)
    result = await make_executor(context).reduce(context.target, context.authority)
    assert result.status == "closed"
    assert context.clock.elapsed == 7
    assert len(kite.sent) == 1
    with context.factory() as db:
        assert db.execute(text("SELECT rounds_used FROM reduction_operations")).scalar_one() == 1


@pytest.mark.asyncio
async def test_token_rejection_during_position_read_is_not_retried(context, monkeypatch):
    from kiteconnect.exceptions import TokenException

    positions = Mock(side_effect=TokenException("expired", code=403))
    monkeypatch.setattr(context.kite, "positions", positions)
    result = await make_executor(context).reduce(context.target, context.authority)
    assert (result.status, result.detail) == ("blocked", "KITE_SESSION_INVALID")
    assert positions.call_count == 1 and context.clock.elapsed == 0


@pytest.mark.asyncio
async def test_old_uncertain_recovery_checks_at_most_once_each_ten_minutes(context, monkeypatch):
    kite = context.kite
    send = kite.place_order

    def lose_reply(**params):
        send(**params)
        kite.hide_until = 200000
        raise TimeoutError

    monkeypatch.setattr(kite, "place_order", lose_reply)
    executor = make_executor(context)
    assert (await executor.reduce(context.target, context.authority)).status == "uncertain"
    await context.clock.sleep(86400)
    assert (await executor.recover())["scanned"] == 1
    assert (await executor.recover())["scanned"] == 0
    await context.clock.sleep(600)
    assert (await executor.recover())["scanned"] == 1
    assert len(kite.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("other_order", [None, "reduction", "manual"])
async def test_protection_order_cancellation_fences_bracket_rearming(context, monkeypatch, other_order):
    from dataclasses import replace

    from backend.broker_api.orders import admission, bracket_runtime

    target, book, _ = attributed_context(context, monkeypatch)
    authority = replace(context.authority, kind="owner_flatten")
    store = bracket_runtime.BracketRuntimeStore(context.factory)
    kite = context.kite
    with context.factory.begin() as db:
        bracket = store.create_bracket_intent(
            db, strategy_run_id=target.run_id, account_id=ACCOUNT,
            config={"entry": {"broker_order_id": "ENTRY", "quantity": 1}, "target": {"quantity": 1}},
        )
        bracket_id = bracket["bracket_intent_id"]
        store.update_bracket_status(db, bracket_intent_id=bracket_id, status="arming_exits")
        action = store.enqueue_action(db, bracket_intent_id=bracket_id, strategy_run_id=target.run_id,
                                      account_id=ACCOUNT, action_type="place_target")
        db.execute(text("""
            INSERT INTO live_order_intents
              (intent_id, account_id, strategy_run_id, client_order_ref, broker_order_id, strategy_family,
               strategy_name, execution_mode, entry_surface, bracket_intent_id, status)
            VALUES (:id, :account, :run, :tag, 'STOP', 'indicator_strategy',
                    'test', 'live', 'worker_bracket', :bracket, 'placed')
        """), {"id": uuid4().hex, "tag": uuid4().hex[:12], "run": target.run_id,
                "account": ACCOUNT, "bracket": bracket_id})
        tag = db.execute(text("SELECT client_order_ref FROM live_order_intents WHERE bracket_intent_id=:id"),
                         {"id": bracket_id}).scalar_one()
        cid = admission.claim_write(
            db, account_id=ACCOUNT, exchange="NSE", tradingsymbol="ITC", product="MIS",
            quantity=1, side="SELL", purpose="reduction" if other_order == "reduction" else "other",
            source="test", client_order_ref=tag,
        )
        admission.record_accepted(db, cid, "STOP")
    kite.orders_by_id["STOP"] = {
        "order_id": "STOP", "tag": tag, "status": "TRIGGER PENDING", "exchange": "NSE",
        "tradingsymbol": "ITC", "product": "MIS", "instrument_token": 408065, "transaction_type": "SELL",
        "quantity": 1, "filled_quantity": 0, "order_timestamp": context.clock(),
    }
    if other_order == "manual":
        kite.orders_by_id["MANUAL"] = {**kite.orders_by_id["STOP"], "order_id": "MANUAL", "tag": ""}
    result = await make_executor(context, attribution_service=book).reduce(target, authority)
    if other_order:
        assert result.status == ("working" if other_order == "reduction" else "blocked")
        assert not kite.cancelled and not kite.sent
        with context.factory() as db:
            assert store.get_bracket_intent(db, strategy_run_id=target.run_id, bracket_intent_id=bracket_id)["status"] == "arming_exits"
        return
    assert result.status == "closed" and kite.cancelled == ["STOP"]
    place = AsyncMock()
    await bracket_runtime.execute_bracket_action_once(
        action=action, store=store, place_order_fn=place, cancel_order_fn=AsyncMock(),
    )
    place.assert_not_awaited()
    with context.factory() as db:
        assert store.get_bracket_intent(db, strategy_run_id=target.run_id, bracket_intent_id=bracket_id)["status"] in {
            "cancelling", "completed",
        }


@pytest.mark.asyncio
async def test_reduction_cost_quote_yields_unavailable_contract_after_two_seconds(context, monkeypatch):
    import asyncio
    import threading

    release = threading.Event()
    began = threading.Event()

    def stalled_quote(**kwargs):
        began.set()
        release.wait(5)
        return SimpleNamespace(journal_payload=lambda: {"charges_status": "broker_quoted"})

    target, book, _ = attributed_context(context, monkeypatch)
    monkeypatch.setattr("backend.execution_accounting.kite_costs.build_live_order_cost_contract", stalled_quote)
    try:
        result = await asyncio.wait_for(make_executor(context, attribution_service=book).reduce(target, context.authority), 4)
        assert result.status == "closed" and began.is_set() and not release.is_set()
        with context.factory() as db:
            assert db.execute(text("SELECT cost_contract_json->>'charges_status' FROM live_order_intents")).scalar_one() == "unavailable"
    finally:
        release.set()


@pytest.mark.asyncio
async def test_permanent_head_read_refunds_the_round(context, monkeypatch):
    kite = context.kite
    positions = kite.positions
    reads = 0

    def unavailable_at_head():
        nonlocal reads
        reads += 1
        if reads > 1:
            raise OSError("positions unavailable")
        return positions()

    monkeypatch.setattr(kite, "positions", unavailable_at_head)
    result = await make_executor(context).reduce(context.target, context.authority)
    assert (result.status, result.detail) == ("blocked", "POSITIONS_UNAVAILABLE")
    assert not kite.sent and reads == 5 and context.clock.elapsed == 7
    with context.factory() as db:
        assert db.execute(text("SELECT rounds_used FROM reduction_operations")).scalar_one() == 0
        assert db.execute(text("SELECT state FROM kite_write_claims")).scalar_one() == "not_sent"


@pytest.mark.asyncio
async def test_executor_leaves_working_protection_when_initial_sizing_cannot_send(context):
    kite = context.kite
    kite.qty = 0
    kite.orders_by_id["STOP"] = dict(order_id="STOP", exchange="NSE", tradingsymbol="ITC",
                                     product="MIS", status="TRIGGER PENDING", order_type="SL",
                                     quantity=10, filled_quantity=0, transaction_type="SELL")
    result = await make_executor(context).reduce(context.target, context.authority)
    assert result.status == "noop"
    assert not kite.cancelled and not kite.sent


@pytest.mark.asyncio
async def test_executor_warns_if_protection_cancelled_then_order_refused(context, monkeypatch):
    from kiteconnect.exceptions import InputException

    kite = context.kite
    kite.orders_by_id["STOP"] = dict(order_id="STOP", exchange="NSE", tradingsymbol="ITC", product="MIS",
                                     status="TRIGGER PENDING", order_type="SL", quantity=10, filled_quantity=0,
                                     transaction_type="SELL", instrument_token=408065, order_timestamp=context.clock())
    monkeypatch.setattr(kite, "place_order", Mock(side_effect=InputException("margin blocked", code=400)))
    result = await make_executor(context).reduce(context.target, context.authority)
    assert result.status == "blocked" and kite.cancelled == ["STOP"]
    assert any("stop-loss was cancelled" in call.kwargs["message"].lower()
               and "open without" in call.kwargs["message"].lower() for call in context.alert.call_args_list)


def account_close(context, **overrides):
    from backend.execution.reduction.account_close import AccountCloseService
    from backend.platform.settings import update_live_settings

    context.kite.get_gtts = lambda: [{"id": 78, "status": "active"}]
    context.lane_update = Mock(side_effect=update_live_settings)
    with context.factory.begin() as db:
        db.execute(text("DELETE FROM account_close_operations"))
    return AccountCloseService(make_executor(context, **overrides), secret=lambda: "test-only",
                               lane_update=context.lane_update)


@pytest.mark.asyncio
async def test_account_close_persists_approved_stop_and_closes_lanes_before_cancel(context, monkeypatch):
    from backend.platform.settings import update_live_settings

    closer = account_close(context)
    update_live_settings({"mis": True}, actor_id="owner", account_daily_loss_cap_inr=500,
                         session_factory=context.factory)
    kite = context.kite
    kite.orders_by_id["STOP"] = dict(order_id="STOP", variety="regular", exchange="NSE", tradingsymbol="ITC",
                                     product="MIS", status="TRIGGER PENDING", order_type="SL", quantity=10,
                                     filled_quantity=0, transaction_type="SELL", instrument_token=408065,
                                     order_timestamp=context.clock())
    cancel = kite.cancel_order

    def verify_cancel(variety, order_id):
        assert context.lane_update.call_count == 1
        with context.factory() as db:
            plans = db.execute(text("SELECT manifest FROM account_close_operations")).scalars().all()
            assert plans[0]["rows"][0]["orders"][0]["order_id"] == "STOP"
            lane_settings = db.execute(text("SELECT lanes, account_daily_loss_cap_inr FROM platform_live_settings")).one()
            assert not any(lane_settings.lanes.values()) and lane_settings.account_daily_loss_cap_inr == 500
        return cancel(variety, order_id)

    monkeypatch.setattr(kite, "cancel_order", verify_cancel)
    preview = await closer.preview("owner")
    assert "stay active" in preview["gtt_warning"]
    assert preview["gtts"] == [{"id": 78, "status": "active"}]
    response = await closer.start("owner", preview["confirm_token"], "Close account")
    assert response["complete"] and kite.cancelled == ["STOP"]
    assert [order["quantity"] for order in kite.sent] == [10]
    assert response["rows"][0]["quantity_at_start"] == 10
    assert response["rows"][0]["quantity_left"] == 0
    assert await closer.status(response["operation_id"]) == response


@pytest.mark.asyncio
async def test_account_close_leaves_stop_when_closed_and_alerts_if_send_fails_after_cancel(context, monkeypatch):
    from kiteconnect.exceptions import InputException

    closer = account_close(context, market_session=lambda *_: {"open": False})
    kite = context.kite
    kite.orders_by_id["STOP"] = dict(order_id="STOP", variety="regular", exchange="NSE", tradingsymbol="ITC",
                                     product="MIS", status="TRIGGER PENDING", order_type="SL", quantity=10,
                                     filled_quantity=0, transaction_type="SELL", instrument_token=408065,
                                     order_timestamp=context.clock())
    preview = await closer.preview("owner")
    result = await closer.start("owner", preview["confirm_token"], "Close account")
    assert not result["complete"] and result["rows"][0]["quantity_left"] == 10
    assert not kite.cancelled and not kite.sent
    closer.executor.market_session = lambda *_: {"open": True}
    monkeypatch.setattr(kite, "place_order", Mock(side_effect=InputException("margin blocked", code=400)))
    result = await closer.start("owner", preview["confirm_token"], "Retry close")
    assert not result["complete"] and kite.cancelled == ["STOP"]
    assert any("stop-loss was cancelled and the position is open without it" in call.kwargs["message"].lower()
               for call in context.alert.call_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["positions", "orders", "books"])
async def test_account_close_confirmation_changes_before_any_effect(context, monkeypatch, field):
    from fastapi import HTTPException

    closer = account_close(context)
    preview = await closer.preview("owner")
    if field == "positions":
        context.kite.qty = 7
    elif field == "orders":
        context.kite.orders_by_id["NEW"] = dict(order_id="NEW", exchange="NSE", tradingsymbol="ITC",
                                                 product="MIS", status="OPEN", transaction_type="BUY", quantity=1)
    else:
        monkeypatch.setattr(closer.store, "books", lambda _: [
            dict(strategy_id="book", run_id="run", exchange="NSE", tradingsymbol="ITC", product="MIS",
                 instrument_token=408065, quantity=7, unresolved_reason=None),
        ])
    with pytest.raises(HTTPException) as exc:
        await closer.start("owner", preview["confirm_token"], "Close account")
    assert exc.value.status_code == 409 and exc.value.detail["preview"]["confirm_token"] != preview["confirm_token"]
    assert not context.kite.cancelled and not context.kite.sent
    context.lane_update.assert_not_called()


@pytest.mark.asyncio
async def test_account_close_recovers_same_parent_and_coalesces_confirmations(context, monkeypatch):
    import asyncio

    closer = account_close(context)
    preview = await closer.preview("owner")
    entered, release = asyncio.Event(), asyncio.Event()
    drive = closer._drive

    async def interrupted_after_manifest(*_):
        entered.set()
        await release.wait()
        raise RuntimeError("restart before lanes")

    monkeypatch.setattr(closer, "_drive", interrupted_after_manifest)
    first = asyncio.create_task(closer.start("owner", preview["confirm_token"], "Close account"))
    await entered.wait()
    same = await closer.start("owner", preview["confirm_token"], "Close account again")
    assert same["state"] == "open" and not context.kite.sent
    release.set()
    with pytest.raises(RuntimeError, match="restart before lanes"):
        await first
    monkeypatch.setattr(closer, "_drive", drive)
    await closer.recover()
    result = await closer.status(same["operation_id"])
    assert result["complete"] and len(context.kite.sent) == 1


def multi_position_kite(context, monkeypatch, specifications, *, reject=(), partial=()):
    import threading

    kite = context.kite
    guard = threading.Lock()
    net = {}
    instruments = []
    for token, (exchange, symbol, product, quantity, kind, name) in enumerate(specifications, 11):
        net[exchange, symbol, product] = dict(exchange=exchange, tradingsymbol=symbol, product=product,
                                             instrument_token=token, quantity=quantity,
                                             day_buy_quantity=max(0, quantity), day_sell_quantity=max(0, -quantity))
        if kind:
            instruments.append(dict(exchange=exchange, tradingsymbol=symbol, instrument_token=token,
                                    instrument_type=kind, name=name, lot_size=1))

    def positions():
        with guard:
            return {"net": [dict(row) for row in net.values()]}

    def send(**params):
        from kiteconnect.exceptions import InputException

        with guard:
            exchange, symbol, product = (params[key] for key in ("exchange", "tradingsymbol", "product"))
            order_quantity = params["quantity"]
            side = params["transaction_type"]
            kite.sent.append(params)
            if symbol in reject:
                raise InputException("fake broker rejection", code=400)
            row = net[exchange, symbol, product]
            signed = order_quantity if side == "BUY" else -order_quantity
            assert abs(signed) <= abs(row["quantity"]) and signed * row["quantity"] < 0
            filled = 1 if symbol in partial else order_quantity
            row["quantity"] += filled if side == "BUY" else -filled
            row[f"day_{side.lower()}_quantity"] += filled
            order_id = f"ID-{len(kite.sent)}"
            kite.orders_by_id[order_id] = dict(
                params, order_id=order_id, status="COMPLETE" if filled == order_quantity else "OPEN",
                instrument_token=row["instrument_token"], exchange_order_id=order_id,
                filled_quantity=filled, average_price=100,
                order_timestamp=context.clock(), exchange_update_timestamp=context.clock(),
            )
            return order_id

    def post(route, *, url_args, params):
        assert route == "order.place" and params["autoslice"] == "true"
        order_id = send(**params)
        parent_id = f"PARENT-{order_id}"
        kite.orders_by_id[order_id]["parent_order_id"] = parent_id
        return {"order_id": parent_id, "children": [{"order_id": order_id}]}

    monkeypatch.setattr(kite, "positions", positions)
    monkeypatch.setattr(kite, "orders", lambda: list(kite.orders_by_id.copy().values()))
    monkeypatch.setattr(kite, "instruments", lambda exchange: [r for r in instruments if r["exchange"] == exchange],
                        raising=False)
    monkeypatch.setattr(kite, "place_order", send)
    monkeypatch.setattr(kite, "_post", post, raising=False)
    return net


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["blocked", "exhausted"])
async def test_account_close_failed_short_holds_hedges_and_independent_rows_finish(context, monkeypatch, failure):
    multi_position_kite(context, monkeypatch, [
        ("NFO", "ITC-CE", "MIS", -4, "CE", "ITC"),
        ("NFO", "ITC-PE", "MIS", 3, "PE", "ITC"),
        ("NSE", "ITC", "MIS", 2, "EQ", "ITC LIMITED"),
        ("NFO", "NIFTY-FUT", "MIS", 3, "FUT", "NIFTY"),
        ("NFO", "NIFTY-PE", "MIS", 2, "PE", "NIFTY"),
    ], reject={"ITC-CE"} if failure == "blocked" else (), partial={"ITC-CE"} if failure == "exhausted" else ())
    closer = account_close(context)
    preview = await closer.preview("owner")
    result = await closer.start("owner", preview["confirm_token"], "Close account")
    short_sends = 1 if failure == "blocked" else 3
    assert [order["tradingsymbol"] for order in context.kite.sent] == ["ITC-CE"] * short_sends + ["NIFTY-FUT", "NIFTY-PE"]
    by_symbol = {row["symbol"]: row for row in result["rows"]}
    assert not result["complete"] and by_symbol["ITC-CE"]["state"] == failure
    assert by_symbol["ITC"]["state"] == by_symbol["ITC-PE"]["state"] == "blocked"
    assert "still needs its hedge" in by_symbol["ITC"]["reason"]


@pytest.mark.asyncio
async def test_account_close_missing_metadata_holds_all_longs_while_reporting_exclusions(context, monkeypatch):
    multi_position_kite(context, monkeypatch, [
        ("NFO", "UNLISTED", "MIS", -4, "", ""),
        ("NFO", "NIFTY-PE", "MIS", 2, "PE", "NIFTY"),
        ("NSE", "CASH", "MIS", 3, "EQ", ""),
        ("NSE", "HOLDING", "CNC", -2, "EQ", ""),
        ("MCX", "COPPER", "NRML", 2, "", ""),
        ("CDS", "USDINR", "NRML", -3, "", ""),
    ])
    closer = account_close(context)
    preview = await closer.preview("owner")
    result = await closer.start("owner", preview["confirm_token"], "Close account")
    by_symbol = {row["symbol"]: row for row in result["rows"]}
    assert not result["complete"]
    assert [order["tradingsymbol"] for order in context.kite.sent] == ["CASH"]
    assert by_symbol["HOLDING"]["state"] == "noop"
    assert by_symbol["COPPER"]["state"] == by_symbol["USDINR"]["state"] == "unsupported"
    assert "could not be verified" in by_symbol["UNLISTED"]["reason"]
    assert "long option hedges were kept" in by_symbol["NIFTY-PE"]["reason"]
    assert any("outside the supported" in call.kwargs["message"] for call in context.alert.call_args_list)


@pytest.mark.asyncio
async def test_account_close_phase_gate_and_three_concurrent_coordinates(context, monkeypatch):
    import asyncio

    multi_position_kite(context, monkeypatch, [
        *(("NSE", f"CASH{i}", "MIS", 5, "EQ", "") for i in range(4)),
        ("NFO", "NIFTY-PE", "MIS", 2, "PE", "NIFTY"),
    ])
    closer = account_close(context)
    entered, release = asyncio.Event(), asyncio.Event()
    starts = []
    reduce = closer.executor.reduce

    async def slow_cash(target, authority):
        starts.append(target.tradingsymbol)
        if target.exchange == "NSE":
            if len(starts) == 3:
                entered.set()
            await release.wait()
        return await reduce(target, authority)

    monkeypatch.setattr(closer.executor, "reduce", slow_cash)
    preview = await closer.preview("owner")
    task = asyncio.create_task(closer.start("owner", preview["confirm_token"], "Close account"))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        assert len(starts) == 3 and set(starts) <= {f"CASH{i}" for i in range(4)}
        assert not context.kite.sent
    finally:
        release.set()
    result = await task
    assert result["complete"]
    assert {row["tradingsymbol"] for row in context.kite.sent[:4]} == {f"CASH{i}" for i in range(4)}
    assert context.kite.sent[-1]["tradingsymbol"] == "NIFTY-PE"


@pytest.mark.asyncio
async def test_account_close_cancels_flat_entry_and_refuses_new_worker_entry_during_close(context, monkeypatch):
    from backend.broker_api.orders.admission import claim_write
    from backend.broker_api.orders.writer import OrderNotSent

    closer = account_close(context)
    kite = context.kite
    kite.qty = 0
    kite.orders_by_id["ENTRY"] = dict(order_id="ENTRY", exchange="NSE", tradingsymbol="ITC",
                                      product="MIS", status="OPEN", order_type="LIMIT", quantity=10,
                                      filled_quantity=0, transaction_type="BUY", instrument_token=408065,
                                      order_timestamp=context.clock())
    root = kite.cancel_order

    def cancel(variety, order_id):
        with pytest.raises(OrderNotSent) as exc, context.factory.begin() as db:
            claim_write(db, account_id=ACCOUNT, exchange="NSE", tradingsymbol="NEW", product="MIS",
                        side="BUY", quantity=1, purpose="entry", client_order_ref="raw-worker", source="test")
        assert exc.value.detail == "ACCOUNT_CLOSE_IN_PROGRESS"
        return root(variety, order_id)

    monkeypatch.setattr(kite, "cancel_order", cancel)
    preview = await closer.preview("owner")
    assert preview["rows"][0]["quantity_at_start"] == 0
    result = await closer.start("owner", preview["confirm_token"], "Close account")
    assert result["complete"] and kite.cancelled == ["ENTRY"] and not kite.sent


@pytest.mark.asyncio
async def test_owner_retry_increases_settled_attempt_and_checks_final_positions(context, monkeypatch):
    from kiteconnect.exceptions import InputException

    closer = account_close(context)
    place = context.kite.place_order
    monkeypatch.setattr(context.kite, "place_order", Mock(side_effect=InputException("margin blocked", code=400)))
    preview = await closer.preview("owner")
    first = await closer.start("owner", preview["confirm_token"], "Close account")
    assert first["state"] == "blocked"
    monkeypatch.setattr(context.kite, "place_order", place)
    result = await closer.start("owner", preview["confirm_token"], "Retry close")
    assert result["complete"] and result["operation_id"] != first["operation_id"]
    with context.factory() as db:
        assert {value[0][-2:] for value in db.execute(text("SELECT operation_id FROM reduction_operations"))} == {":1", ":2"}


@pytest.mark.asyncio
async def test_account_close_earlier_day_never_starts_new_work(context, monkeypatch):
    closer = account_close(context)
    preview = await closer.preview("owner")
    drive = closer._drive

    async def restart(*_):
        raise RuntimeError("restart")

    monkeypatch.setattr(closer, "_drive", restart)
    with pytest.raises(RuntimeError, match="restart"):
        await closer.start("owner", preview["confirm_token"], "Close account")
    operation = closer.store.active(ACCOUNT)
    context.clock.now += timedelta(days=1)
    monkeypatch.setattr(closer, "_drive", drive)
    await closer.recover()
    result = await closer.status(operation["operation_id"])
    assert result["state"] == "blocked" and result["rows"][0]["quantity_left"] == 10
    assert not context.kite.sent and not context.kite.cancelled
    context.lane_update.assert_not_called()


@pytest.mark.asyncio
async def test_strategy_hedge_is_blocked_by_short_of_the_same_underlying(context, monkeypatch):
    from dataclasses import replace

    target, book, _ = attributed_context(context, monkeypatch)
    net = multi_position_kite(context, monkeypatch, [
        ("NSE", "ITC", "MIS", 2, "EQ", ""),
        ("NFO", "ITC-PE", "MIS", -4, "PE", "ITC"),
    ])
    net["NSE", "ITC", "MIS"]["instrument_token"] = 408065
    result = await make_executor(context, attribution_service=book).reduce(
        target, replace(context.authority, kind="owner_flatten"),
    )
    assert result.detail == "HEDGE_PROTECTS_OPEN_SHORT" and not context.kite.sent


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["lanes", "cancel", "child"])
async def test_account_close_resumes_checkpoints_after_restart(context, monkeypatch, boundary):
    closer = account_close(context)
    kite = context.kite
    kite.orders_by_id["STOP"] = dict(order_id="STOP", exchange="NSE", tradingsymbol="ITC",
                                     product="MIS", status="TRIGGER PENDING", order_type="SL", quantity=10,
                                     filled_quantity=0, transaction_type="SELL", instrument_token=408065,
                                     order_timestamp=context.clock())
    if boundary == "lanes":
        obj, name = context.lane_update, "side_effect"
    elif boundary == "cancel":
        obj, name = closer.executor, "cancel_and_account"
    else:
        obj, name = closer.executor, "reduce"
    real = getattr(obj, name)

    async def crash_after(*args, **kwargs):
        await real(*args, **kwargs)
        raise RuntimeError("restart after durable step")

    def crash_after_lanes(*args, **kwargs):
        real(*args, **kwargs)
        raise RuntimeError("restart after durable step")

    monkeypatch.setattr(obj, name, crash_after_lanes if boundary == "lanes" else crash_after)
    preview = await closer.preview("owner")
    with pytest.raises(RuntimeError, match="restart after durable step"):
        await closer.start("owner", preview["confirm_token"], "Close account")
    operation = closer.store.active(ACCOUNT)
    monkeypatch.setattr(obj, name, real)
    await closer.recover()
    result = await closer.status(operation["operation_id"])
    assert result["complete"] and kite.cancelled == ["STOP"] and len(kite.sent) == 1
    assert context.lane_update.call_count == 1


@pytest.mark.asyncio
async def test_final_positions_read_is_required_for_complete(context, monkeypatch):
    from backend.execution.reduction.executor import ReductionBlocked

    closer = account_close(context)
    preview = await closer.preview("owner")
    positions = closer._positions

    # The row finishes first. Fail the independent aggregate verification.
    drive_row = closer._drive_row

    async def fail_final(*args, **kwargs):
        result = await drive_row(*args, **kwargs)
        closer._positions = AsyncMock(side_effect=ReductionBlocked("POSITIONS_UNAVAILABLE"))
        return result

    monkeypatch.setattr(closer, "_drive_row", fail_final)
    operation = await closer.start("owner", preview["confirm_token"], "Close account")
    assert not operation["complete"] and context.kite.qty == 0
    monkeypatch.setattr(closer, "_drive_row", drive_row)
    closer._positions = positions
    await closer.recover()
    assert (await closer.status(operation["operation_id"]))["complete"]
    assert len(context.kite.sent) == 1


@pytest.mark.asyncio
async def test_account_close_random_books_never_send_through_flat(context, monkeypatch):
    import random
    from collections import defaultdict

    rng = random.Random(607)
    targets = [attributed_context(context, monkeypatch)[0] for _ in range(4)]
    cases = [(f"ASSET{i}", rng.randint(-20, 20), [rng.randint(-16, 16) for _ in range(rng.randrange(5))])
             for i in range(12)]
    cases += [("OFFSET", 0, [9, -9]), ("TOPUP", 17, [11, 2, -6]), ("SHORT", -11, [-10, 3])]
    net = multi_position_kite(context, monkeypatch, [
        ("NSE", symbol, "MIS", quantity, "EQ", "") for symbol, quantity, _ in cases
    ])
    books = defaultdict(list)
    for symbol, _, quantities in cases:
        token = net["NSE", symbol, "MIS"]["instrument_token"]
        for target, quantity in zip(targets, quantities):
            if quantity:
                books[target.strategy_id].append(
                    dict(strategy_id=target.strategy_id, run_id=target.run_id, instrument_token=token,
                         exchange="NSE", tradingsymbol=symbol, product="MIS", quantity=quantity,
                         unresolved_reason=None)
                )

    async def book_open_positions(*, account_id, strategy_id, **_):
        run_id = next(target.run_id for target in targets if target.strategy_id == strategy_id)
        with context.factory() as db:
            fills = dict(db.execute(text("""
                SELECT f.tradingsymbol, SUM(CASE f.transaction_type WHEN 'BUY' THEN f.quantity ELSE -f.quantity END)
                FROM order_trade_fills f JOIN live_order_intents i
                    ON i.account_id = f.account_id AND i.broker_order_id = f.order_id
                WHERE f.account_id = :account AND i.strategy_run_id = :run AND f.applied_to_position
                GROUP BY f.tradingsymbol
            """), {"account": account_id, "run": run_id}).all())
        return [dict(row, net_quantity=row["quantity"] + fills.get(row["tradingsymbol"], 0))
                for row in books[strategy_id]]

    closer = account_close(context, attribution_service=SimpleNamespace(
        publish=AsyncMock(return_value={"projection_version": 1}), open_positions=book_open_positions,
    ))
    monkeypatch.setattr(closer.store, "books", lambda _: [row for records in books.values() for row in records])
    preview = await closer.preview("owner")
    result = await closer.start("owner", preview["confirm_token"], "Close account")
    assert result["complete"], result["rows"]
    submitted = defaultdict(list)
    for row in context.kite.sent:
        submitted[row["tradingsymbol"]].append(row["quantity"] if row["transaction_type"] == "BUY" else -row["quantity"])
    for symbol, opening, _ in cases:
        assert sum(submitted[symbol]) == -opening
        assert sum(map(abs, submitted[symbol])) == abs(opening)
    offset = next(row for row in result["rows"] if row["symbol"] == "OFFSET")
    assert "9 units of opposing strategy books were reserved" in offset["reason"]


@pytest.mark.asyncio
async def test_strategy_long_option_does_not_fence_itself_at_queue_head(context, monkeypatch):
    from dataclasses import replace

    target, _, _ = attributed_context(context, monkeypatch)
    net = multi_position_kite(context, monkeypatch, [("NFO", "ITC-PE", "MIS", 2, "PE", "ITC")])
    token = net["NFO", "ITC-PE", "MIS"]["instrument_token"]
    book = SimpleNamespace(
        publish=AsyncMock(return_value={"projection_version": 1}),
        open_positions=AsyncMock(return_value=[dict(exchange="NFO", tradingsymbol="ITC-PE", product="MIS",
                                                    instrument_token=token, net_quantity=2)]),
    )
    result = await make_executor(context, attribution_service=book).reduce(
        replace(target, exchange="NFO", tradingsymbol="ITC-PE", instrument_token=token),
        replace(context.authority, kind="owner_flatten"),
    )
    assert result.status == "closed", result
    assert [order["quantity"] for order in context.kite.sent] == [2]


@pytest.mark.asyncio
async def test_account_close_keeps_stop_when_first_strategy_book_is_unreadable(context, monkeypatch):
    target, book, _ = attributed_context(context, monkeypatch, fail="publish")
    closer = account_close(context, attribution_service=book)
    kite = context.kite
    kite.orders_by_id["STOP"] = dict(order_id="STOP", exchange="NSE", tradingsymbol="ITC",
                                     product="MIS", status="TRIGGER PENDING", order_type="SL", quantity=1,
                                     filled_quantity=0, transaction_type="SELL", instrument_token=408065,
                                     order_timestamp=context.clock())
    monkeypatch.setattr(closer.store, "books", lambda _: [
        dict(strategy_id=target.strategy_id, run_id=target.run_id, quantity=1, unresolved_reason=None,
             exchange=target.exchange, tradingsymbol=target.tradingsymbol, product=target.product,
             instrument_token=target.instrument_token),
    ])
    preview = await closer.preview("owner")
    result = await closer.start("owner", preview["confirm_token"], "Close account")
    assert result["state"] == "blocked"
    assert result["rows"][0]["reason"] == "The platform could not verify the strategy book or its live run."
    assert not kite.cancelled and not kite.sent
