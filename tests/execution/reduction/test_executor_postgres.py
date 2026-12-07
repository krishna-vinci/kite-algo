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
            broker_token=token, exchange=context.kite.exchange, tradingsymbol="ITC", lot_size=1)),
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
