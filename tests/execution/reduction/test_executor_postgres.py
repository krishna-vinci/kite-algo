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
        self.deleted_gtts = []
        self.fill = None
        self.hide_until = 0

    def holdings(self):
        return []

    def delete_gtt(self, trigger_id):
        self.deleted_gtts.append(trigger_id)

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
    monkeypatch.setenv("HOSTED_LIVE_LANES", "mis")
    clock = Clock()
    kite = Kite(clock)
    with factory.begin() as db:
        for table in ("reduction_operation_orders", "reduction_operations", "kite_write_claim_orders",
                      "kite_write_claims", "live_order_intents", "canonical_order_events",
                      "order_trade_fills", "order_state_projection", "kite_sessions",
                      "account_close_operations", "platform_live_settings", "strategy_position_projection"):
            db.execute(text(f"DELETE FROM {table}"))
        db.execute(text("INSERT INTO kite_sessions (session_id, access_token, broker_user_id) "
                        "VALUES ('system', 'executor-fake', 'EXECUTOR')"))
    monkeypatch.setattr(service, "SessionLocal", factory)
    monkeypatch.setattr("backend.broker_api.orders.live_order_intents.SessionLocal", factory)
    monkeypatch.setattr(order_runtime, "SessionLocal", factory)
    monkeypatch.setattr(order_runtime, "engine", factory.kw["bind"])
    monkeypatch.setattr(order_runtime, "_ORDER_RUNTIME_SCHEMA_COMPAT_READY", True)
    monkeypatch.setattr(order_runtime, "publish_event", AsyncMock())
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
async def test_partial_autoslice_receipt_sends_the_remainder_next_round(context, monkeypatch):
    from dataclasses import replace

    kite = context.kite
    kite.exchange = "NFO"
    calls = []

    # Model an order above the freeze quantity: only those are autosliced.
    monkeypatch.setattr("backend.execution.reduction.executor.autoslice_order", lambda *args: True)

    def autoslice(route, *, url_args, params):
        calls.append(params["quantity"])
        if len(calls) == 1:
            # One slice is accepted and filled; Kite refuses the other.
            child = kite._send({**params, "quantity": 5}, "PARENT")
            refused = {"error": {"code": 400, "error_type": "InputException", "message": "refused", "data": None}}
            return {"order_id": "PARENT", "children": [{"order_id": child}, refused]}
        child = kite._send(params, "PARENT-2")
        return {"order_id": "PARENT-2", "children": [{"order_id": child}]}

    monkeypatch.setattr(kite, "_post", autoslice, raising=False)
    result = await make_executor(context).reduce(replace(context.target, exchange="NFO"), context.authority)

    assert result.status == "closed", result
    assert calls == [10, 5]
    with context.factory() as db:
        assert db.execute(text("SELECT rounds_used, filled_qty FROM reduction_operations")).one() == (2, 10)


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

    # Model an order above the freeze quantity: only those are autosliced.
    monkeypatch.setattr("backend.execution.reduction.executor.autoslice_order", lambda *args: True)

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
async def test_manual_mis_close_while_reduction_queued_never_reverses(context, monkeypatch):
    kite = context.kite
    positions = kite.positions

    def close_after_claim():
        with context.factory() as db:
            pending = db.scalar(text("SELECT count(*) FROM kite_write_claims WHERE state='pending'"))
        if pending:
            kite.qty, kite.sold = 0, 10
        return positions()

    monkeypatch.setattr(kite, "positions", close_after_claim)
    result = await make_executor(context).reduce(context.target, context.authority)
    assert (result.status, result.detail) == ("noop", "POSITION_FLAT")
    assert not kite.sent and not kite.cancelled
    with context.factory() as db:
        assert db.execute(text("SELECT state FROM kite_write_claims")).scalar_one() == "not_sent"
        assert db.execute(text("SELECT rounds_used FROM reduction_operations")).scalar_one() == 0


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


def bind_strategy(context):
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

    return replace(context.target, strategy_id=strategy_id, run_id=run_id)


def attributed_context(context, monkeypatch, *, fail=False):
    target = bind_strategy(context)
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

    return target, SimpleNamespace(publish=publish, open_positions=AsyncMock(side_effect=read)), publications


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
        release.wait(60)
        return SimpleNamespace(journal_payload=lambda: {"charges_status": "broker_quoted"})

    target, book, _ = attributed_context(context, monkeypatch)
    monkeypatch.setattr("backend.execution_accounting.kite_costs.build_live_order_cost_contract", stalled_quote)
    try:
        result = await asyncio.wait_for(make_executor(context, attribution_service=book).reduce(target, context.authority), 30)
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
    assert kite.deleted_gtts == [78] and response["gtts_cancelled"][0]["id"] == 78
    assert [order["quantity"] for order in kite.sent] == [10]
    assert response["rows"][0]["quantity_at_start"] == 10
    assert response["rows"][0]["quantity_left"] == 0
    assert await closer.status(response["operation_id"]) == response


@pytest.mark.asyncio
async def test_account_close_keeps_stop_when_closed_or_when_the_close_is_rejected(context, monkeypatch):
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
    assert not result["complete"] and result["rows"][0]["quantity_left"] == 10
    # The close was tried first and rejected, so the stop was never cancelled.
    assert kite.cancelled == []
    assert not any("cancelled" in call.kwargs["message"].lower() for call in context.alert.call_args_list)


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
        raise SimulatedCrash("restart after durable step")

    def crash_after_lanes(*args, **kwargs):
        real(*args, **kwargs)
        raise SimulatedCrash("restart after durable step")

    monkeypatch.setattr(obj, name, crash_after_lanes if boundary == "lanes" else crash_after)
    preview = await closer.preview("owner")
    with pytest.raises(SimulatedCrash, match="restart after durable step"):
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


@pytest.mark.asyncio
async def test_account_close_settles_unsettled_claim_before_sizing(context, monkeypatch):
    closer = account_close(context)
    preview = await closer.preview("owner")
    answers = iter([True])
    monkeypatch.setattr(closer.store, "unsettled", lambda *args, retired=None, **kwargs:
                        False if retired else next(answers, False))
    sync = AsyncMock(wraps=closer.executor._sync)
    monkeypatch.setattr(closer.executor, "_sync", sync)
    result = await closer.start("owner", preview["confirm_token"], "Close")
    assert result["complete"]
    assert any(args[1] is context.kite for args, _ in sync.await_args_list)


@pytest.mark.asyncio
async def test_account_close_ignores_gtt_failure_and_removes_flat_stop_without_metadata(context):
    closer = account_close(context)
    context.kite.qty = 0
    context.kite.orders_by_id["STOP"] = dict(order_id="STOP", exchange="NSE", tradingsymbol="ITC",
        product="MIS", status="TRIGGER PENDING", order_type="SL", quantity=1,
        filled_quantity=0, transaction_type="SELL", instrument_token=408065, order_timestamp=context.clock())
    context.kite.orders_by_id["STOP"].pop("instrument_token")
    preview = await closer.preview("owner")
    context.kite.get_gtts = Mock(side_effect=OSError("unavailable"))
    result = await closer.start("owner", preview["confirm_token"], "Close")
    assert result["complete"] and context.kite.cancelled == ["STOP"]
    assert "could not be read" in result["gtt_warning"]


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["normal", "market_closed", "double_click", "restart", "timeout", "disconnect"])
async def test_owner_live_flatten_itc_mis_through_route(context, monkeypatch, scenario):
    import asyncio
    from backend.api.services import flatten_reduction
    from backend.strategies.live_service import LivePlanExecutor
    from tests.api.test_strategy_owner_actions_api import _client, _flatten_url, _post_flatten

    target, book, publications = attributed_context(context, monkeypatch)
    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", ACCOUNT)
    instrument = str(uuid4())
    with context.factory.begin() as db:
        db.execute(text("""
            INSERT INTO instrument_catalog_records
              (instrument_id, identity_key, public_key, exchange, tradingsymbol, name, instrument_type, lot_size)
            VALUES (:instrument, :instrument, 'NSE:ITC', 'NSE', 'ITC', 'ITC', 'EQ', 1)
        """), {"instrument": instrument})
        db.execute(text("""
            INSERT INTO strategy_position_projection
              (account_id, strategy_id, execution_environment, identity_kind, identity_key, product,
               canonical_instrument_id, instrument_token, exchange, tradingsymbol, net_quantity, projection_version)
            VALUES (:account, :strategy, 'live', 'canonical', :instrument, 'MIS',
                    :instrument, 408065, 'NSE', 'ITC', 1, 1)
        """), {"account": ACCOUNT, "strategy": target.strategy_id, "instrument": instrument})

    publish = book.publish

    async def publish_book(**scope):
        result = await publish(**scope)
        with context.factory.begin() as db:
            db.execute(text("UPDATE strategy_position_projection SET net_quantity=:quantity WHERE strategy_id=:strategy"),
                       {"quantity": publications[-1], "strategy": target.strategy_id})
        return result

    book.publish = publish_book
    market_open = scenario != "market_closed"
    executor = make_executor(context, attribution_service=book, market_session=lambda *_: {"open": market_open})
    async_quote_reader = AsyncMock()
    live_plan_executor = LivePlanExecutor(context.factory, quote_reader=async_quote_reader)
    if scenario == "restart":
        poll = executor._poll_round

        async def crash_after_send(*_):
            raise SimulatedCrash("broker accepted before checkpoint")

        monkeypatch.setattr(executor, "_poll_round", crash_after_send)
    if scenario in {"timeout", "disconnect"}:
        poll = executor._poll_round
        entered, release = asyncio.Event(), asyncio.Event()

        async def pause_after_send(*args):
            entered.set()
            await release.wait()
            return await poll(*args)

        monkeypatch.setattr(executor, "_poll_round", pause_after_send)
        if scenario == "timeout":
            monkeypatch.setattr(flatten_reduction, "LIVE_FLATTEN_WAIT_SECONDS", 3)
    async with _client(context.factory, monkeypatch, username="executor-test",
                       reduction_executor=executor, live_plan_executor=live_plan_executor) as client:
        if scenario == "double_click":
            first, response = await asyncio.gather(_post_flatten(client, target.strategy_id),
                                                    _post_flatten(client, target.strategy_id))
            assert first.json()["operation_id"] == response.json()["operation_id"]
        elif scenario == "restart":
            with pytest.raises(SimulatedCrash, match="broker accepted"):
                await _post_flatten(client, target.strategy_id)
            monkeypatch.setattr(executor, "_poll_round", poll)
            response = await _post_flatten(client, target.strategy_id)
        elif scenario in {"timeout", "disconnect"}:
            request = asyncio.create_task(_post_flatten(client, target.strategy_id))
            await asyncio.wait_for(entered.wait(), 30)
            active, _ = next(iter(flatten_reduction.LIVE_FLATTEN_TASKS.values()))
            try:
                if scenario == "disconnect":
                    request.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await request
                else:
                    first = await request
                    assert first.json()["status"] == "in_progress" and first.json()["operation_id"]
                status = await client.get(_flatten_url(target.strategy_id))
                assert status.json()["status"] == "in_progress"
                from backend.strategies.live_adapter import LivePlanAdapter, LiveRefusal
                adapter = LivePlanAdapter(session_factory=context.factory)
                with pytest.raises(LiveRefusal, match="OWNER_FLATTEN_IN_PROGRESS"):
                    await adapter.release_step(
                        {"account_id": ACCOUNT, "strategy_id": target.strategy_id, "plan_id": "previous"},
                        SimpleNamespace(step_no=1), binding={}, authority={},
                    )
            finally:
                release.set()
            await active
            response = await client.get(_flatten_url(target.strategy_id))
        else:
            response = await _post_flatten(client, target.strategy_id)
            if scenario == "market_closed":
                first = response.json()
                assert first["status"] == "blocked" and first["refusal"] == "MARKET_CLOSED"
                assert not context.kite.sent
                market_open = True
                response = await _post_flatten(client, target.strategy_id)
                assert response.json()["operation_id"] == first["operation_id"]
                assert response.json()["items"][0]["detail"]["attempt"] == 2
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "complete", result
    assert result["items"][0]["detail"]["quantity_at_start"] == 1
    assert result["items"][0]["detail"]["quantity_left"] == 0
    assert context.kite.qty == 0
    assert [(order["transaction_type"], order["quantity"]) for order in context.kite.sent] == [("SELL", 1)]
    async_quote_reader.assert_not_awaited()
    with context.factory() as db:
        assert db.execute(text("SELECT count(*) FROM strategy_plans WHERE strategy_id=:strategy"),
                          {"strategy": target.strategy_id}).scalar_one() == 0
        assert db.execute(
            text("SELECT count(*) FROM hosted_execution_requests "
                 "WHERE canonical_strategy_id=:strategy AND hold_status <> 'none'"),
            {"strategy": target.strategy_id},
        ).scalar_one() == 0
        assert db.execute(
            text("SELECT count(*) FROM hosted_execution_requests "
                 "WHERE canonical_strategy_id=:strategy AND approval_status <> 'none'"),
            {"strategy": target.strategy_id},
        ).scalar_one() == 0


@pytest.fixture(scope="module")
def delivery_catalog(factory):
    with factory.begin() as db:
        ids = {"instrument": str(uuid4()), "generation": str(uuid4())}
        db.execute(text("""
            INSERT INTO instrument_catalog_generations (id, status, published_at)
            VALUES (:generation, 'published', NOW() - interval '1 week')
        """), ids)
        db.execute(text("""
            INSERT INTO instrument_catalog_records
                (instrument_id, identity_key, public_key, exchange, tradingsymbol, name, instrument_type, lot_size)
            VALUES (:instrument, :instrument, 'NSE:ITC', 'NSE', 'ITC', 'ITC', 'EQ', 1)
        """), ids)
        db.execute(text("""
            INSERT INTO instrument_broker_mappings
                (instrument_id, broker, broker_exchange, broker_symbol, broker_token, valid_from_generation, is_current)
            VALUES (:instrument, 'kite', 'NSE', 'ITC', 408065, :generation, true)
        """), ids)


async def delivery_book(context, monkeypatch, quantity, holding):
    from backend.broker_api.orders.models import PlaceOrderRequest
    from backend.broker_api.orders.worker_execution_links import WorkerExecutionLinksStore
    from backend.strategies.attribution import SqlAttributionStore, StrategyAttributionService

    target = bind_strategy(context)
    kite = context.kite
    identity = dict(exchange="NSE", tradingsymbol="ITC", instrument_token=408065)
    holding.update(identity)
    kite.qty = 0
    bought = 0

    def positions():
        return {"net": [dict(identity, product="CNC", quantity=kite.qty, day_buy_quantity=max(bought, kite.qty + kite.sold),
                             day_sell_quantity=kite.sold)] if kite.qty or kite.sold else []}

    def place(**params):
        nonlocal bought
        amount = params["quantity"] if kite.fill is None else kite.fill
        if params["transaction_type"] == "BUY":
            bought += amount
            kite.qty += amount
        else:
            # Tag-based recovery compares the broker timestamp to the database claim time.
            with context.factory() as db:
                context.clock.now = max(context.clock(), db.scalar(text("SELECT clock_timestamp()")))
            assert amount <= holding["quantity"] + holding.get("t1_quantity", 0) + kite.qty
            kite.qty -= amount
            kite.sold += amount
            holding["used_quantity"] = holding.get("used_quantity", 0) + amount
        order_id = uuid4().hex
        kite.sent.append(params)
        kite.orders_by_id[order_id] = dict(
            params, order_id=order_id, status="COMPLETE" if amount == params["quantity"] else "OPEN",
            exchange_order_id=order_id, instrument_token=408065, average_price=100, filled_quantity=amount,
            order_timestamp=context.clock(), exchange_update_timestamp=context.clock(),
        )
        return order_id

    monkeypatch.setattr(kite, "positions", positions)
    monkeypatch.setattr(kite, "holdings", lambda: [dict(holding)], raising=False)
    monkeypatch.setattr(kite, "place_order", place)
    links = WorkerExecutionLinksStore(context.factory)
    monkeypatch.setattr(service, "worker_execution_links_store", links)
    context.runtime.execution_links_store = links
    redis = SimpleNamespace(set=AsyncMock(return_value=True), eval=AsyncMock(return_value=1))
    monkeypatch.setattr(service, "get_redis", lambda: redis)
    book = StrategyAttributionService(SqlAttributionStore(session_factory=context.factory))
    executor = make_executor(context, attribution_service=book)
    context.clock.now -= timedelta(days=1)
    try:
        buy = await context.orders_service.place_order(kite, PlaceOrderRequest(
            exchange="NSE", tradingsymbol="ITC", product="CNC", transaction_type="BUY",
            quantity=quantity, variety="regular", order_type="MARKET", attribution={
                "strategy_run_id": target.run_id, "strategy_name": target.strategy_id, "strategy_family": "test",
                "execution_mode": "live", "account_ref": ACCOUNT, "entry_surface": "test",
                "client_order_ref": "BUY" + uuid4().hex[:10],
            },
        ), "delivery-entry")
        scope = dict(account_id=ACCOUNT, strategy_id=target.strategy_id, execution_environment="live")
        await executor._observe(scope, kite.orders())
        await executor._sync(scope, kite, [buy.order_id])
        await book.publish(**scope)
        assert [row["net_quantity"] for row in await book.open_positions(**scope)] == [quantity]
    finally:
        context.clock.now += timedelta(days=1)
    kite.qty = bought = 0
    kite.sent.clear()
    kite.orders_by_id.clear()
    return target.strategy_id, book, executor, scope


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["overnight", "t1", "partial", "lost_reply", "pledged", "used", "net_debit",
                                      "reduced_balance", "open_sell", "unreadable", "malformed", "wrong_identity",
                                      "queue_head", "limited", "mixed", "other_exchange"])
async def test_owner_flatten_cnc_delivery(context, monkeypatch, delivery_catalog, scenario):
    import asyncio

    from backend.api.services import flatten_reduction
    from tests.api.test_strategy_owner_actions_api import _client, _flatten_item, _flatten_url, _post_flatten

    kite = context.kite
    quantity = 2 if scenario in {"partial", "limited", "mixed"} else 1
    holding = {"quantity": 10 + quantity}
    if scenario == "t1":
        holding.update(quantity=0, t1_quantity=1)
    if scenario in {"pledged", "limited"}:
        holding.update(collateral_quantity=11)
    if scenario in {"partial", "mixed"}:
        holding.update(collateral_quantity=10)
    if scenario == "mixed":
        holding["quantity"] -= 1
    if scenario in {"used", "net_debit", "reduced_balance"}:
        holding.update(quantity=2, used_quantity=2 if scenario != "net_debit" else 0)
    strategy_id, book, executor, scope = await delivery_book(context, monkeypatch, quantity, holding)
    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", ACCOUNT)
    blocked = None
    expected_sells = [1]
    if scenario == "partial":
        kite.fill = 1
        expected_sells = [2, 1]
    if scenario == "limited":
        expected_sells = [1, 1]
    if scenario == "mixed":
        expected_sells = [2]
        kite.qty = 1
    if scenario == "lost_reply":
        # Model setup taking longer than the frozen clock's initial lead over PostgreSQL.
        context.clock.now -= timedelta(minutes=1)
        place = kite.place_order

        def lose_reply(**params):
            place(**params)
            kite.hide_until = 100
            raise TimeoutError("broker accepted before connection was lost")

        monkeypatch.setattr(kite, "place_order", lose_reply)
    if scenario in {"pledged", "used", "net_debit", "reduced_balance", "wrong_identity", "queue_head"}:
        blocked = "BROKER_POSITION_ABSENT"
    if scenario in {"net_debit", "reduced_balance"}:
        kite.qty, kite.sold = -2, 2
    if scenario == "wrong_identity":
        monkeypatch.setattr(kite, "holdings", lambda: [dict(holding, instrument_token=11),
                                                     dict(holding, tradingsymbol="TCS")])
    if scenario == "other_exchange":
        monkeypatch.setattr(kite, "holdings", lambda: [dict(holding, exchange="BSE", instrument_token=128209924)])
    if scenario == "queue_head":
        monkeypatch.setattr(kite, "holdings", Mock(side_effect=[[dict(holding)], [], []]))
    if scenario == "open_sell":
        kite.orders_by_id["manual-sell"] = dict(order_id="manual-sell", exchange="NSE", tradingsymbol="ITC",
                                               product="CNC", status="OPEN", transaction_type="SELL", quantity=1,
                                               filled_quantity=0, pending_quantity=1)
        blocked = "BROKER_ORDER_WORKING"
    if scenario in {"unreadable", "malformed"}:
        read = (Mock(side_effect=OSError("unavailable")) if scenario == "unreadable"
                else lambda: [dict(holding, used_quantity=True)])
        monkeypatch.setattr(kite, "holdings", read)
        blocked = "HOLDINGS_UNAVAILABLE"

    async with _client(context.factory, monkeypatch, username="executor-test", reduction_executor=executor) as client:
        if scenario == "overnight":
            first, response = await asyncio.gather(_post_flatten(client, strategy_id), _post_flatten(client, strategy_id))
            assert first.json()["operation_id"] == response.json()["operation_id"]
        else:
            response = await _post_flatten(client, strategy_id)
        if scenario == "partial" and response.json()["status"] == "in_progress":
            operation_id = response.json()["operation_id"]
            for task, operation in tuple(flatten_reduction.LIVE_FLATTEN_TASKS.values()):
                if operation.get("operation_id") == operation_id:
                    await task
            response = await client.get(_flatten_url(strategy_id))
        if scenario == "limited":
            first = response.json()
            assert first["status"] == "blocked" and first["refusal"] == "BROKER_POSITION_ABSENT", first
            assert _flatten_item(first, "nonoption_reduction")["detail"]["quantity_left"] == 1
            assert kite.sold == 1
            holding["collateral_quantity"] = 10
            response = await _post_flatten(client, strategy_id)
            assert response.json()["operation_id"] == first["operation_id"]
    assert response.status_code == 200, response.text
    if scenario == "lost_reply":
        assert response.json()["refusal"] == "BROKER_OUTCOME_UNKNOWN"
        assert kite.qty == -1 and len(kite.sent) == 1
        kite.hide_until = 0
        executor = make_executor(context, attribution_service=book)
        assert (await executor.recover())["recovered"] == 1
    if blocked:
        body = response.json()
        assert body["status"] == "blocked" and body["refusal"] == blocked, body
        assert not kite.sent and not kite.cancelled
        return
    async with _client(context.factory, monkeypatch, username="executor-test", reduction_executor=executor) as client:
        resumed = await _post_flatten(client, strategy_id)
    assert resumed.status_code == 200 and resumed.json()["status"] == "complete", resumed.text
    completed = resumed.json() if scenario == "lost_reply" else response.json()
    assert completed["status"] == "complete", completed
    item = _flatten_item(completed, "nonoption_reduction")
    assert item["detail"]["quantity_left"] == 0 and item["detail"]["accounting_complete"]
    assert [(row["transaction_type"], row["quantity"]) for row in kite.sent] == [("SELL", n) for n in expected_sells]
    assert kite.sold == quantity and kite.qty == -quantity + (1 if scenario == "mixed" else 0)
    assert holding["quantity"] + holding.get("t1_quantity", 0) + kite.qty == (0 if scenario == "t1" else 10)
    assert await book.open_positions(**scope) == []


@pytest.mark.asyncio
async def test_account_close_keeps_only_flat_cnc_holdings_sales(context, monkeypatch):
    multi_position_kite(context, monkeypatch, [
        ("NSE", "HOLD", "CNC", 0, "EQ", ""), ("NSE", "STOP", "MIS", 0, "EQ", ""),
    ])
    closer = account_close(context)
    holdings = Mock(return_value=[dict(exchange="NSE", tradingsymbol="HOLD", instrument_token=11, quantity=11)])
    monkeypatch.setattr(context.kite, "holdings", holdings, raising=False)
    context.kite.get_gtts = lambda: []
    for order_id, product, symbol, kind in (("hold", "CNC", "HOLD", "LIMIT"), ("stop", "MIS", "STOP", "SL")):
        context.kite.orders_by_id[order_id] = dict(
            order_id=order_id, exchange="NSE", tradingsymbol=symbol, product=product,
            quantity=1, filled_quantity=0, status="OPEN", transaction_type="SELL", order_type=kind,
            order_timestamp=context.clock(),
        )
    preview = await closer.preview("owner")
    response = await closer.start("owner", preview["confirm_token"], "Close")
    assert response["complete"] and context.kite.cancelled == ["stop"]
    holdings.assert_not_called()
    assert not context.kite.sent
    assert next(row for row in response["rows"] if row["symbol"] == "HOLD")["reason"] == "Order on holdings, not touched."


@pytest.mark.asyncio
async def test_account_close_unknown_status_and_unexpected_exception_are_local(context, monkeypatch):
    multi_position_kite(context, monkeypatch, [
        ("NSE", symbol, "MIS", 1, "EQ", "") for symbol in ("UNKNOWN", "ERROR", "SAFE")
    ])
    closer = account_close(context)
    context.kite.orders_by_id["NEW"] = dict(order_id="NEW", exchange="NSE", tradingsymbol="UNKNOWN", product="MIS",
                                           status="NEW_STATUS")
    initial = closer._drive_row

    async def drive_row(op, row, *args):
        if row["tradingsymbol"] == "ERROR":
            raise RuntimeError("unexpected")
        return await initial(op, row, *args)

    monkeypatch.setattr(closer, "_drive_row", drive_row)
    preview = await closer.preview("owner")
    result = await closer.start("owner", preview["confirm_token"], "Close")
    rows = {row["symbol"]: row for row in result["rows"]}
    assert rows["SAFE"]["state"] == "closed"
    assert "unknown order status" in rows["UNKNOWN"]["reason"]
    assert "could not be processed" in rows["ERROR"]["reason"]
    assert any("ERROR" in call.kwargs["message"] for call in context.alert.call_args_list)


@pytest.mark.asyncio
async def test_account_close_responds_after_persistence_and_times_out_only_the_working_phase(context, monkeypatch):
    import asyncio

    multi_position_kite(context, monkeypatch, [
        ("NFO", "SHORT", "NRML", -1, "CE", "ITC"), ("NFO", "HEDGE", "NRML", 1, "PE", "ITC"),
        ("NSE", "ITC", "MIS", 1, "EQ", ""), ("NSE", "OTHER", "MIS", 1, "EQ", ""),
    ])
    closer = account_close(context)
    waiting = asyncio.Event()
    release = asyncio.Event()
    drive = closer._drive_row

    async def stub(op, row, *args):
        if row["tradingsymbol"] == "SHORT":
            waiting.set()
            await release.wait()
            return "working"
        return await drive(op, row, *args)

    monkeypatch.setattr(closer, "_drive_row", stub)
    preview = await closer.preview("owner")
    result = await closer.submit("owner", preview["confirm_token"], "Close")
    assert result["state"] == "open"
    await asyncio.wait_for(waiting.wait(), 5)
    assert await closer.active()
    assert not context.kite.sent
    release.set()
    await asyncio.gather(*tuple(closer._tasks))
    before = closer.store.get(result["operation_id"])["progress"]
    context.clock.now += timedelta(seconds=121)
    await closer.recover()
    progress = closer.store.get(result["operation_id"])["progress"]
    assert progress["phase_started:1"] == before["phase_started:1"]
    assert [row["tradingsymbol"] for row in context.kite.sent] == ["OTHER"]
    rows = {row["symbol"]: row for row in (await closer.status(result["operation_id"]))["rows"]}
    assert rows["HEDGE"]["state"] == rows["ITC"]["state"] == "blocked"


OPTION_EXIT_SHORT, OPTION_EXIT_HEDGE = "NIFTY26DEC25000PE", "NIFTY26DEC24500PE"


@pytest.fixture(scope="module")
def owner_exit_catalog(factory):
    from backend.broker_api.instruments.catalog import InstrumentCatalog

    generation = str(uuid4())
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO instrument_catalog_generations (id, status, published_at, accepted_exchanges)
            VALUES (:generation, 'published', NOW(), ARRAY['NFO'])
        """), {"generation": generation})
        for symbol, token in ((OPTION_EXIT_SHORT, 11), (OPTION_EXIT_HEDGE, 12)):
            params = {"generation": generation, "symbol": symbol, "key": f"NFO:{symbol}", "token": token}
            instrument = db.execute(text("""
                INSERT INTO instrument_catalog_records
                    (identity_key, public_key, exchange, tradingsymbol, name, instrument_type,
                     lot_size, current_generation_id)
                VALUES (:key, :key, 'NFO', :symbol, 'NIFTY', 'PE', 1, :generation)
                RETURNING instrument_id
            """), params).scalar_one()
            db.execute(text("""
                INSERT INTO instrument_broker_mappings
                    (instrument_id, broker, broker_exchange, broker_symbol,
                     broker_token, valid_from_generation, is_current)
                VALUES (:instrument, 'kite', 'NFO', :symbol, :token, :generation, TRUE)
            """), {**params, "instrument": instrument})
    return InstrumentCatalog(factory)


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["closed", "exhausted", "uncertain", "legacy", "invalid", "missing", "reopened"])
async def test_owner_option_executor_accounts_physical_children_before_any_hedge(context, monkeypatch, request, scenario):
    from backend.api.services.option_run_repair import live_owner_exit_reduction_boundary
    from backend.options.execution.models import OptionRunState
    from backend.options.protection.staged_exit import StagedStructureExit

    exhausted = scenario == "exhausted"
    hidden = False
    target, _, _ = attributed_context(context, monkeypatch)
    # The missing case has a nearby strike in the published catalog.
    short = "NIFTY26DEC25050PE" if scenario == "missing" else OPTION_EXIT_SHORT
    hedge = OPTION_EXIT_HEDGE
    net = multi_position_kite(context, monkeypatch, [
        ("NFO", short, "NRML", -4, "PE", "NIFTY"),
        ("NFO", hedge, "NRML", 2, "PE", "NIFTY"),
    ], partial={short} if exhausted else ())
    if scenario == "reopened":
        original = context.kite.positions
        reads = 0

        def reopened():
            nonlocal reads
            reads += 1
            if reads == 2:
                net["NFO", short, "NRML"].update(day_buy_quantity=4, day_sell_quantity=8)
            return original()

        monkeypatch.setattr(context.kite, "positions", reopened)
    script = context.kite._post
    broker_book = context.kite.orders
    monkeypatch.setattr(context.kite, "orders", lambda: [] if hidden else broker_book())

    def autoslice(route, *, url_args, params):
        nonlocal hidden
        if params["tradingsymbol"] != short or exhausted:
            return script(route, url_args=url_args, params=params)
        replies = [script(route, url_args=url_args, params={**params, "quantity": 2}) for _ in range(2)]
        children = [child for reply in replies for child in reply["children"]]
        for child in children:
            context.kite.orders_by_id[child["order_id"]]["parent_order_id"] = "short-parent"
        if scenario == "uncertain":
            hidden = True
            raise TimeoutError("Lost broker acknowledgement")
        return {"order_id": "short-parent", "children": children}

    # Model orders above the freeze quantity: only those are autosliced.
    monkeypatch.setattr("backend.execution.reduction.executor.autoslice_order", lambda *args: True)
    monkeypatch.setattr(context.kite, "_post", autoslice)
    book = SimpleNamespace(publish=AsyncMock(return_value={"projection_version": 1}),
                           open_positions=AsyncMock(side_effect=lambda **_: [
                               dict(row, net_quantity=row["quantity"]) for row in net.values()
                           ]))
    executor = make_executor(context, attribution_service=book)
    boundary = live_owner_exit_reduction_boundary(executor, strategy_id=target.strategy_id, actor="owner")
    legs = [dict(leg_id=symbol, tradingsymbol=symbol, exchange="NFO", product="NRML",
                 instrument_token=net["NFO", symbol, "NRML"]["instrument_token"],
                 transaction_type=side, quantity=qty)
            for symbol, side, qty in ((short, "SELL", 4), (hedge, "BUY", 2))]
    if scenario in {"legacy", "invalid", "missing"}:
        executor.metadata.catalog = request.getfixturevalue("owner_exit_catalog")
        legs[0]["instrument_token"] = 0 if scenario == "invalid" else None
        legs[1]["instrument_token"] = "invalid" if scenario == "invalid" else None
    run = OptionRunState(strategy_run_id="opt_owner", strategy_name="spread", product="NRML", status="exiting",
                         legs=legs, trades=[dict(leg) for leg in legs])

    class RunStore:
        def claim_stage(self, run_id, claim, **_):
            run.orders.append(claim)
            return True, None

        def get_run(self, _):
            return run

        def record_orders(self, _, records):
            run.orders.extend(records)

        def record_trades_once(self, _, trades, *, dedupe_key):
            seen = {trade.get(dedupe_key) for trade in run.trades}
            appended = [trade for trade in trades if trade.get(dedupe_key) not in seen]
            run.trades.extend(appended)
            return appended, [trade for trade in trades if trade.get(dedupe_key) in seen]

    staged = StagedStructureExit(session_factory=context.factory, run_store=RunStore(), place_orders=boundary,
                                 clock=context.clock)
    monkeypatch.setattr(staged, "resolve_run_for_worker_run", lambda **_: (run, {}))
    worker = {"strategy_run_id": target.run_id, "account_scope": ACCOUNT}
    submitted = await staged.submit(worker_run=worker, trigger={"status": "triggered"})
    if scenario == "reopened":
        assert submitted["leg_outcomes"][0]["error"] == "OPTION_TURNOVER_CHANGED"
        assert not context.kite.sent
        return
    if scenario == "missing":
        assert submitted["submitted"] is False
        outcome = submitted["leg_outcomes"][0]
        assert (outcome["state"], outcome["reduction_status"], outcome["error"]) == (
            "not_sent", "blocked", "INSTRUMENT_METADATA_MISSING",
        )
        assert not context.kite.sent
        return
    assert context.kite.sent
    assert all(order["tradingsymbol"] == short for order in context.kite.sent)
    if scenario == "uncertain":
        assert submitted["reason"] == "stage_send_unknown"
        again = await staged.submit(worker_run=worker, trigger={"status": "triggered"})
        assert again["reason"] == "stage_send_unknown" and len(context.kite.sent) == 2
        return
    outcome = submitted["leg_outcomes"][0]
    assert outcome["filled_quantity"] == (3 if exhausted else 4)
    assert len(outcome["physical_orders"]) == (3 if exhausted else 2)
    if not exhausted:
        await staged.submit(worker_run=worker, trigger={"status": "triggered"})
        assert context.kite.sent[-1]["tradingsymbol"] == hedge
    else:
        assert net["NFO", hedge, "NRML"]["quantity"] == 2
        assert outcome["reduction_status"] == "exhausted"


@pytest.mark.asyncio
@pytest.mark.parametrize("winner", ["flatten", "sender"])
@pytest.mark.parametrize("product", ["MIS", "CNC"])
async def test_flatten_and_hosted_claim_have_one_winner(context, monkeypatch, winner, product):
    import asyncio
    from threading import Event
    from backend.api.services.owner_actions import OwnerActionsService
    from backend.broker_api.orders.admission import CoordinateWorking
    from backend.broker_api.orders.writer import OrderNotSent
    from backend.strategies.live_adapter import LiveSubmissionStore
    from backend.strategies.attribution_models import OrderRequestStep

    target, _, _ = attributed_context(context, monkeypatch)
    plan, proposal, generation = (str(uuid4()) for _ in range(3))
    args = {"plan": plan, "proposal": proposal, "strategy": target.strategy_id, "account": ACCOUNT,
            "run": target.run_id, "generation": generation}
    with context.factory.begin() as db:
        db.execute(text("INSERT INTO instrument_catalog_generations (id, status) VALUES (:generation, 'published')"), args)
        db.execute(text("""
            INSERT INTO strategy_plans (plan_id, proposal_id, strategy_id, account_id, evaluation_id,
                                        evaluation_kind, strategy_run_id, job_id, target_kind, payload,
                                        payload_sha256, proposal_status, plan_kind, plan_hash,
                                        logical_plan, resolved_plan, pinned_catalog_generation)
            VALUES (:plan, :proposal, :strategy, :account, 'sched:race:2026-12-09', 'scheduled_occurrence',
                    :run, 'race-job', 'single_instrument', '{}', 'test', 'validated', 'single_instrument',
                    'test', '{}', '{}', :generation)
        """), args)
    submissions = LiveSubmissionStore(session_factory=context.factory)
    ref = f"{plan}:1"
    submissions.claim(plan_id=plan, step_no=1, step_ref=ref, strategy_id=target.strategy_id, account_id=ACCOUNT,
                      execution_environment="live", delta_snapshot={}, state="releasing")
    scope = dict(strategy_id=target.strategy_id, account_id=ACCOUNT, execution_environment="live")
    service = OwnerActionsService(session_factory=context.factory)
    intent_params = dict(exchange="NSE", tradingsymbol="ITC", product=product, transaction_type="SELL", quantity=1,
                         tag="RACE")
    entered, release = Event(), Event()

    def attach(db, claim_id):
        if winner == "flatten":
            entered.set()
            assert release.wait(5)
        submissions.fence_placement(db, plan_id=plan, step_no=1, step_ref=ref, claim_id=claim_id)
        if winner == "sender":
            entered.set()
            assert release.wait(5)

    async def send():
        return await asyncio.to_thread(context.orders_service._claim_placement, ACCOUNT, ACCOUNT, intent_params,
                                       purpose="other", priority="reduction", source="hosted_adapter",
                                       autoslice=False, on_claim=attach)

    send_task = asyncio.create_task(send())
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        fence_task = asyncio.create_task(asyncio.to_thread(service._flatten_release_fence, scope))
        if winner == "flatten":
            assert not await fence_task
            release.set()
            with pytest.raises(OrderNotSent, match="SUBMISSION_FENCED"):
                await send_task
        else:
            release.set()
            claim = await send_task
            await fence_task
            assert submissions.get(plan_id=plan, step_no=1)["detail"]["kite_write_claim_id"] == claim
    finally:
        release.set()
    async def flatten_claim():
        return await asyncio.to_thread(
            context.orders_service._claim_placement, ACCOUNT, ACCOUNT,
            dict(intent_params, tag="FLATTEN"), purpose="reduction", priority="reduction",
            source="reduction_executor", autoslice=False,
        )

    if winner == "sender":
        with pytest.raises(CoordinateWorking):
            await flatten_claim()
    else:
        assert await flatten_claim()

    with context.factory() as db:
        assert db.execute(text(
            "SELECT count(*) FROM kite_write_claims WHERE client_order_ref IN ('RACE', 'FLATTEN')"
        )).scalar_one() == 1
        assert db.query(OrderRequestStep).filter_by(plan_id=plan).one().state == (
            "releasing" if winner == "sender" else "rejected"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(("ratio", "strategy_units", "account_units"), [("10:1", 10, 20), ("2:1", 10, 10), ("3:2", 3, 4)])
async def test_corporate_action_confirm_and_flatten(context, monkeypatch, delivery_catalog, ratio, strategy_units, account_units):
    import asyncio

    from backend.api.routers import platform
    from backend.journaling.live_projector import LiveJournalProjector
    from backend.journaling.repository import JournalRepository
    from backend.platform.owner_views import strategy_fills, trade_results
    from backend.strategies import corporate_actions, daily_loss
    from tests.api.test_strategy_owner_actions_api import _client, _post_flatten

    holding = {"quantity": account_units, "average_price": 100, "isin": "INE154A01025"}
    strategy_id, book, executor, scope = await delivery_book(context, monkeypatch, strategy_units, holding)
    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", ACCOUNT)
    monkeypatch.setenv("APP_ALLOWED_ORIGINS", "http://test")
    monkeypatch.setattr(context.kite, "trades", lambda: [], raising=False)
    alert = Mock()
    monkeypatch.setattr(corporate_actions, "alert_owner_nowait", alert)
    with context.factory.begin() as db:
        db.execute(text("DELETE FROM strategy_holding_observations"))
        db.execute(text("DELETE FROM strategy_position_projection WHERE strategy_id != :strategy"),
                   {"strategy": strategy_id})

    before = context.clock() - timedelta(hours=23)
    # The entry fill is already part of the holding before the event.
    corporate_actions.observe_holdings(context.factory, ACCOUNT, [holding], [], before)
    new, old = map(int, ratio.split(":"))
    if ratio == "2:1":
        holding.update(close_price=50, average_price=50)
        corporate_actions.observe_holdings(context.factory, ACCOUNT, [holding], [], context.clock() - timedelta(minutes=1))
        assert not alert.called
    holding.update(quantity=account_units * new // old, average_price=100 * old / new,
                   exchange="BSE", instrument_token=500875)
    observed = datetime.now(timezone.utc)
    corporate_actions.observe_holdings(context.factory, ACCOUNT, [holding], [], observed - timedelta(seconds=1))
    corporate_actions.observe_holdings(context.factory, ACCOUNT, [holding], [], observed)
    assert alert.call_count == 1
    assert [row["net_quantity"] for row in await book.open_positions(**scope)] == [strategy_units]

    base = "/api/platform/corporate-actions"
    async with _client(context.factory, monkeypatch, username="executor-test", reduction_executor=executor,
                       platform_session_factory=context.factory) as client:
        client._transport.app.include_router(platform.router, prefix="/api")
        cases = (await client.get(base)).json()["cases"]
        case, = [case for case in cases if case["strategy_id"] == strategy_id]
        assert case["before"]["quantity"] == account_units
        assert case["after"]["quantity"] == holding["quantity"] and case["proposed_ratio"] == ratio
        first = await _post_flatten(client, strategy_id)
        assert first.json()["refusal"] == corporate_actions.REASON and not context.kite.sent
        confirm = f"{base}/{case['id']}/confirm"
        assert (await client.post(confirm, json={"ratio": ratio}, headers={"Origin": "https://other.example"})).status_code == 403
        first, again = await asyncio.gather(*(
            client.post(confirm, json={"ratio": ratio}, headers={"Origin": "http://test"}) for _ in range(2)
        ))
        assert first.status_code == 200, first.text
        result = first.json()
        assert result["new_quantity"] == strategy_units * new // old
        assert result["discarded_fraction"] == ("1/2" if ratio == "3:2" else None)
        assert again.json() == result
        assert not [case for case in (await client.get(base)).json()["cases"] if case["strategy_id"] == strategy_id]

        held = result["new_quantity"]
        assert (await book.rebuild(**scope))["unchanged"]
        assert [row["net_quantity"] for row in await book.open_positions(**scope)] == [held]
        strategy = SimpleNamespace(id=strategy_id, default_account_scope=ACCOUNT, default_execution_mode="live")
        stats = trade_results(strategy_fills(context.factory, strategy))
        assert stats["fills"] == 1 and stats["realized_pnl"] == 0
        assert stats["open"][(408065, "CNC")] == (held, round(strategy_units * 100 / held, 4))
        assert daily_loss.strategy_daily_realized_loss_inr(**scope, session_factory=context.factory,
                                                          now=context.clock()) == 0
        if ratio == "10:1":
            with pytest.MonkeyPatch.context() as patch:
                patch.setenv("DATABASE_URL", context.factory.kw["bind"].url.render_as_string(hide_password=False))
                config = Config("backend/alembic.ini")
                with context.factory.begin() as db:
                    # Earlier tests of this module seed steps with no live parent; the
                    # 000071 upgrade refuses an open step that has no holder request.
                    db.execute(text("DELETE FROM public.order_request_steps WHERE request_id IS NULL"))
                command.downgrade(config, "20261209_000063")
                try:
                    assert (await book.rebuild(**scope))["unchanged"]
                finally:
                    command.upgrade(config, "head")

        repository = JournalRepository(context.factory)
        journal = LiveJournalProjector(repository=repository)
        journal.project()
        order_ids, _ = book.store.resolve_owned_orders(account_id=ACCOUNT)
        run_ids = book.store.bound_run_ids(**scope)
        buy, = [order_id for order_id, run_id in order_ids.items() if run_id in run_ids]
        fact = repository.find_v2_execution_fact_by_source(source_type="live_fill", source_fact_key=f"{ACCOUNT}:trade-{buy}")
        episode = repository.get_episode_detail(str(fact.episode_id))
        assert episode.status == "open" and episode.metadata["net_quantity_by_instrument"] == {"408065:CNC": held}

        trade = context.kite.order_trades
        monkeypatch.setattr(context.kite, "order_trades", lambda order_id: [
            dict(fill, average_price=strategy_units * 100 / held) for fill in trade(order_id)
        ])

        closed = await _post_flatten(client, strategy_id)
        assert closed.json()["status"] == "complete", closed.text
        assert [(order["transaction_type"], order["quantity"]) for order in context.kite.sent] == [("SELL", held)]
        assert holding["quantity"] - context.kite.sold == (account_units * new // old) - held
        assert await book.open_positions(**scope) == []
        journal.project()
        episode = repository.get_episode_detail(str(fact.episode_id))
        assert episode.status == "closed"
        facts = repository.list_execution_facts_for_episode(str(episode.id))
        assert [(f.side, f.quantity) for f in facts] == [("BUY", strategy_units), ("SELL", held)]
        assert sum(f.gross_cash_flow for f in facts) == 0
        assert daily_loss.strategy_daily_realized_loss_inr(**scope, session_factory=context.factory,
                                                          now=context.clock()) == 0


@pytest.mark.asyncio
async def test_corporate_action_confirmation_rejects_a_second_credit(context, monkeypatch, delivery_catalog):
    from fastapi import HTTPException
    from backend.strategies import corporate_actions

    holding = {"quantity": 10, "average_price": 100, "isin": "INE154A01025"}
    strategy_id, book, _, scope = await delivery_book(context, monkeypatch, 10, holding)
    monkeypatch.setattr(corporate_actions, "alert_owner_nowait", Mock())
    with context.factory.begin() as db:
        db.execute(text("DELETE FROM strategy_holding_observations"))
        db.execute(text("DELETE FROM strategy_position_projection WHERE strategy_id != :strategy"),
                   {"strategy": strategy_id})
    now = datetime.now(timezone.utc)
    observe = corporate_actions.observe_holdings
    observe(context.factory, ACCOUNT, [holding], [], now - timedelta(hours=3))
    holding.update(quantity=20, average_price=50)
    observe(context.factory, ACCOUNT, [holding], [], now - timedelta(hours=2))
    case, = [case for case in corporate_actions.list_open(context.factory, "app:executor-test")
             if case["strategy_id"] == strategy_id]

    def confirm():
        corporate_actions.resolve(context.factory, "app:executor-test", case["id"], "2:1")

    with pytest.raises(HTTPException, match="fresh holding"):
        confirm()
    for index, unavailable in enumerate(([], [dict(holding, discrepancy=True)])):
        stamp = now - timedelta(seconds=10 - index * 3)
        observe(context.factory, ACCOUNT, [holding], [], stamp)
        observe(context.factory, ACCOUNT, unavailable, [], stamp + timedelta(seconds=1))
        observe(context.factory, ACCOUNT, [holding], [], stamp)  # A delayed older poll cannot undo an absence.
        with pytest.raises(HTTPException, match="latest holding"):
            confirm()
    holding.update(quantity=40, average_price=25)
    observe(context.factory, ACCOUNT, [holding], [], now)
    with pytest.raises(HTTPException, match="latest holding"):
        confirm()
    holding.update(quantity=20, average_price=50)
    observe(context.factory, ACCOUNT, [holding], [], now + timedelta(hours=1))
    with pytest.raises(HTTPException, match="fresh holding"):
        confirm()
    assert [row["net_quantity"] for row in await book.open_positions(**scope)] == [10]
    corporate_actions.resolve(context.factory, "app:executor-test", case["id"])


@pytest.mark.asyncio
async def test_corporate_action_ignores_trades_settlement_pledge_and_relabelling(context, monkeypatch, delivery_catalog):
    from backend.strategies import corporate_actions

    holding = {"quantity": 0, "t1_quantity": 10, "average_price": 100, "isin": "INE154A01025"}
    strategy_id, book, _, scope = await delivery_book(context, monkeypatch, 10, holding)
    alert = Mock()
    monkeypatch.setattr(corporate_actions, "alert_owner_nowait", alert)
    with context.factory.begin() as db:
        db.execute(text("DELETE FROM strategy_holding_observations"))
    before = context.clock() - timedelta(hours=23)
    observe = corporate_actions.observe_holdings
    observe(context.factory, ACCOUNT, [holding], [], before)
    holding.update(quantity=10, t1_quantity=0, collateral_quantity=5, exchange="BSE")
    observe(context.factory, ACCOUNT, [holding], [], context.clock())
    holding.update(quantity=20)  # A hand buy at market, no change in average.
    observe(context.factory, ACCOUNT, [holding], [
        {"trade_id": "manual", "tradingsymbol": "ITC", "product": "CNC",
         "exchange": "BSE", "quantity": 10, "fill_timestamp": context.clock()},
    ], context.clock() + timedelta(seconds=1))
    holding.update(quantity=40, average_price=50)
    with context.factory.begin() as db:
        params = {"account": ACCOUNT, "id": uuid4().hex, "at": context.clock() + timedelta(seconds=1, microseconds=100),
                  "run": book.store.bound_run_ids(**scope, db=db).pop()}
        # Even a same-day strategy trade that makes the holding look split must be excluded.
        db.execute(text("""
            INSERT INTO order_trade_fills (account_id, trade_id, order_id, instrument_token, exchange,
                tradingsymbol, product, transaction_type, quantity, price, fill_timestamp)
            VALUES (:account, :id, :id, 408065, 'NSE', 'ITC', 'CNC', 'BUY', 20, 50, :at)
        """), params)
        db.execute(text("""
            INSERT INTO worker_live_execution_links (strategy_run_id, account_id, broker_order_id, trade_id)
            VALUES (:run, :account, :id, :id)
        """), params)
    observe(context.factory, ACCOUNT, [holding], [], context.clock() + timedelta(seconds=2))
    assert not alert.called
    assert not [case for case in corporate_actions.list_open(context.factory, "app:executor-test")
                if case["strategy_id"] == strategy_id]


@pytest.mark.asyncio
async def test_corporate_action_detected_at_writer_can_be_dismissed(context, monkeypatch, delivery_catalog):
    from backend.broker_api.orders.models import PlaceOrderRequest
    from backend.broker_api.orders.writer import OrderNotSent
    from backend.strategies import corporate_actions
    from backend.strategies.proposals import ProposalStore, ProposalSubmission

    holding = {"quantity": 10, "average_price": 100, "isin": "INE154A01025"}
    strategy_id, _, executor, scope = await delivery_book(context, monkeypatch, 10, holding)
    run_id = executor.binding_store.bound_run_ids(**scope).pop()
    corporate_clock = datetime.now(timezone.utc)
    monkeypatch.setattr(context.kite, "trades", lambda: [], raising=False)
    monkeypatch.setattr(corporate_actions, "alert_owner_nowait", Mock())
    with context.factory.begin() as db:
        db.execute(text("DELETE FROM strategy_holding_observations"))
    before = corporate_clock - timedelta(hours=23)
    corporate_actions.observe_holdings(context.factory, ACCOUNT, [holding], [], before)
    original_preflight = context.orders_service._check_cnc_action

    def detect_after_claim(*args):
        original_preflight(*args)
        holding.update(quantity=20, average_price=50)
        corporate_actions.observe_holdings(context.factory, ACCOUNT, [holding], [],
                                          datetime.now(timezone.utc) + timedelta(microseconds=1))
        case, = [case for case in corporate_actions.list_open(context.factory, "app:executor-test")
                 if case["strategy_id"] == strategy_id]
        from fastapi import HTTPException

        with pytest.raises(HTTPException, match="open order"):
            corporate_actions.resolve(context.factory, "app:executor-test", case["id"], "2:1")

    monkeypatch.setattr(context.orders_service, "_check_cnc_action", detect_after_claim)

    async def place(side):
        return await context.orders_service.place_order(context.kite, PlaceOrderRequest(
            exchange="NSE", tradingsymbol="ITC", product="CNC", transaction_type=side,
            quantity=1, variety="regular", order_type="MARKET", attribution={
                "strategy_run_id": run_id, "strategy_name": strategy_id, "strategy_family": "test",
                "execution_mode": "live", "account_ref": ACCOUNT, "entry_surface": "test",
                "client_order_ref": "ITC" + uuid4().hex[:10],
            },
        ), "corporate-action-writer")

    with pytest.raises(OrderNotSent, match=corporate_actions.REASON):
        await place("SELL")
    monkeypatch.setattr(context.orders_service, "_check_cnc_action", original_preflight)
    with pytest.raises(OrderNotSent, match=corporate_actions.REASON):
        await place("BUY")
    assert not context.kite.sent
    proposals = ProposalStore(context.factory)
    def propose(strategy, strategy_run, units):
        return proposals.submit(ProposalSubmission(
            strategy, ACCOUNT, f"split-target-{units}", "run_now", strategy_run, "single_instrument",
            payload=dict(exchange="NSE", tradingsymbol="ITC", instrument_token=408065, product="CNC",
                         target_quantity=units, reference_price=50),
        ))

    for units in (0, 11):
        proposal = propose(strategy_id, run_id, units)
        assert proposal["status"] == "refused" and proposal["refusal"]["rejection_reason"] == corporate_actions.REASON
    other = bind_strategy(context)
    assert propose(other.strategy_id, other.run_id, 1)["status"] == "validated"
    case, = [case for case in corporate_actions.list_open(context.factory, "app:executor-test")
             if case["strategy_id"] == strategy_id]
    assert corporate_actions.resolve(context.factory, "app:executor-test", case["id"])["status"] == "dismissed"
    await place("SELL")
    assert [order["quantity"] for order in context.kite.sent] == [1]


@pytest.fixture
def conversion_case(context, monkeypatch, delivery_catalog):
    from backend.strategies import conversion

    context.clock.now = datetime.now(timezone.utc).replace(hour=5, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(conversion, "_now", context.clock)
    monkeypatch.setattr(conversion.market_session, "verified_session_window",
                        lambda *_: conversion.market_session.session_window("NSE"))
    monkeypatch.setattr(conversion, "alert_owner_nowait", Mock())
    monkeypatch.setattr("backend.platform.trading_readiness.entry_gate", AsyncMock(return_value=(True, {})))
    monkeypatch.setenv("HOSTED_LIVE_LANES", "mis,cnc")
    monkeypatch.setenv("HOSTED_LIVE_ENABLED", "true")
    target = bind_strategy(context)
    scope = dict(account_id=ACCOUNT, strategy_id=target.strategy_id, owner_id="app:executor-test",
                 execution_environment="live")
    order_id = "conversion-buy-" + uuid4().hex
    with context.factory.begin() as db:
        db.execute(text("DELETE FROM public.strategy_position_conversions"))
        db.execute(text("DELETE FROM public.strategy_position_projection"))
        db.execute(text("""
            UPDATE public.strategy_corporate_action_events SET status = 'resolved'
            WHERE account_id = :account_id AND status IN ('detected', 'escalated')
        """), scope)
        db.execute(text("""
            INSERT INTO strategy_admission_policies (strategy_id, account_id, allocation_inr, updated_by)
            VALUES (:strategy_id, :account_id, 1000, :owner_id)
        """), scope)
        db.execute(text("""
            INSERT INTO order_trade_fills (account_id, trade_id, order_id, instrument_token, exchange,
                tradingsymbol, product, transaction_type, quantity, price, fill_timestamp, applied_to_position)
            VALUES (:account_id, :order, :order, 408065, 'NSE', 'ITC', 'MIS', 'BUY', 10, 100, :at, true)
        """), {**scope, "order": order_id, "at": context.clock() - timedelta(minutes=10)})
        db.execute(text("""
            INSERT INTO worker_live_execution_links (strategy_run_id, account_id, broker_order_id, trade_id)
            VALUES (:run, :account_id, :order, :order)
        """), {**scope, "run": target.run_id, "order": order_id})
    kite = context.kite
    kite.cnc = 0
    kite.cash = 10000
    kite.conversions = []
    kite.trade_rows = [dict(order_id=order_id, trade_id=order_id, quantity=10, transaction_type="BUY",
                            exchange="NSE", tradingsymbol="ITC", product="MIS")]
    identity = dict(exchange="NSE", tradingsymbol="ITC", instrument_token=408065, last_price=100.0)

    def positions():
        rows = [dict(identity, product=product, quantity=qty, day_buy_quantity=max(0, qty), day_sell_quantity=0)
                for product, qty in (("MIS", kite.qty), ("CNC", kite.cnc)) if qty]
        return {"day": rows, "net": rows}

    def apply(**params):
        assert params == dict(exchange="NSE", tradingsymbol="ITC", transaction_type="BUY", position_type="day",
                              quantity=params["quantity"], old_product="MIS", new_product="CNC")
        with context.factory() as db:
            assert db.scalar(text("SELECT state FROM public.strategy_position_conversions WHERE state = 'sending'")) == "sending"
        kite.conversions.append(params)
        kite.qty -= params["quantity"]
        kite.cnc += params["quantity"]
        return True

    monkeypatch.setattr(kite, "positions", positions)
    monkeypatch.setattr(kite, "trades", lambda: kite.trade_rows, raising=False)
    monkeypatch.setattr(kite, "order_margins", lambda orders: [
        {"total": order["quantity"] * (100 if order["product"] == "CNC" else 20)} for order in orders
    ], raising=False)
    monkeypatch.setattr(kite, "margins", lambda: {"equity": {"available": {"live_balance": kite.cash}}}, raising=False)
    monkeypatch.setattr(kite, "convert_position", apply, raising=False)
    return SimpleNamespace(
        service=conversion.PositionConversion(context.factory, kite=kite), scope=scope, kite=kite,
        target=target, context=context,
        request=lambda quantity=10, key="once": conversion.ConversionRequest(
            exchange="NSE", tradingsymbol="ITC", quantity=quantity, idempotency_key=key,
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("quantity", [4, 10])
async def test_position_conversion_partial_and_full(conversion_case, quantity):
    import asyncio

    from backend.platform.owner_views import strategy_fills, strategy_trades, trade_results
    from backend.strategies.daily_loss import realized_pnl_for_session, session_date

    case = conversion_case
    # The owner's own units stay in their original products.
    case.kite.qty += 5
    case.kite.cnc += 9
    case.kite.trade_rows.append(dict(case.kite.trade_rows[0], order_id="manual", trade_id="manual", quantity=5))
    request = case.request(quantity)
    preview = await case.service.preview(case.scope, request)
    assert preview["quantity_available"] == 10 and preview["extra_cash_inr"] == quantity * 80
    first, duplicate = await asyncio.gather(*(case.service.convert(case.scope, request) for _ in range(2)))
    assert first["id"] == duplicate["id"]
    first = await case.service.convert(case.scope, request)
    assert first["status"] == "converted" and first["stop_quantity_remaining"] == 10 - quantity
    assert "intraday stop" in first["message"]
    assert len(case.kite.conversions) == 1 and (case.kite.qty, case.kite.cnc) == (15 - quantity, 9 + quantity)

    strategy = SimpleNamespace(id=case.scope["strategy_id"], default_account_scope=ACCOUNT, default_execution_mode="live")
    factory = case.context.factory
    book_scope = {key: value for key, value in case.scope.items() if key != "owner_id"}
    assert case.service.attribution.publish_now(**book_scope)["unchanged"]
    assert {p["product"]: p["net_quantity"] for p in
            case.service.store.open_positions_for_run(strategy_run_id=case.target.run_id)["legs"]
            } == ({"MIS": 10 - quantity, "CNC": quantity} if quantity < 10 else {"CNC": 10})
    fills = strategy_fills(factory, strategy)
    result = trade_results(fills)
    assert result["fills"] == 1 and result["realized_pnl"] == 0
    assert result["open"][(408065, "CNC")] == (quantity, 100)
    assert len(strategy_trades(factory, strategy)) == 1
    pnl = realized_pnl_for_session(fills, session_day=session_date(case.context.clock()))
    assert pnl.fill_count == 1 and pnl.gross_pnl_inr == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["lost_success", "lost_failure", "not_applied", "refused", "low_cash", "different_trades", "manual_shares"])
async def test_position_conversion_outcomes(conversion_case, monkeypatch, scenario):
    from kiteconnect.exceptions import InputException

    from backend.broker_api.orders.writer import OrderNotSent
    from backend.strategies.conversion import ConversionResolution, PositionConversion, alert_owner_nowait
    from backend.strategies.conversion import pending as conversion_pending

    case = conversion_case
    apply = case.kite.convert_position
    calls = 0

    def reply(**params):
        nonlocal calls
        calls += 1
        if scenario == "refused":
            raise InputException("Kite refused", code=400)
        if scenario not in ("lost_failure", "not_applied"):
            apply(**params)
        if scenario == "different_trades":
            case.kite.trade_rows.append(dict(case.kite.trade_rows[0], trade_id="new"))
        raise TimeoutError("Kite response lost")

    monkeypatch.setattr(case.kite, "convert_position", reply)
    if scenario == "low_cash":
        case.kite.cash = 799
        with pytest.raises(OrderNotSent) as exc:
            await case.service.convert(case.scope, case.request())
        assert exc.value.detail["code"] == "CONVERSION_INSUFFICIENT_CASH"
        assert calls == 0
        return
    if scenario == "manual_shares":
        case.kite.qty += 8
    expected = {"lost_success": "converted", "refused": "refused"}.get(scenario, "unknown")
    result = await case.service.convert(case.scope, case.request())
    assert result["status"] == expected
    restarted = PositionConversion(case.context.factory, kite=case.kite)
    restarted.recover_pending(ACCOUNT)
    assert (await restarted.convert(case.scope, case.request()))["status"] == expected
    assert calls == 1
    assert [row["id"] for row in restarted.unknown(case.scope)] == ([result["id"]] if expected == "unknown" else [])
    if expected == "unknown":
        assert alert_owner_nowait.call_count == 1
    if scenario == "lost_failure":
        result = restarted.resolve(case.scope, result["id"], ConversionResolution(
            converted=False, evidence="Kite support confirmed no position conversion."
        ))
        assert result["status"] == "refused" and calls == 1
    if scenario == "not_applied":
        # Unchanged positions after the wait free the shares, so their stop works again.
        monkeypatch.setattr("backend.strategies.conversion.NOT_APPLIED_AFTER", timedelta(0))
        restarted.recover_pending(ACCOUNT)
        result = await restarted.convert(case.scope, case.request())
        assert (result["status"], result["reason"], calls) == ("refused", "CONVERSION_NOT_APPLIED", 1)
        with case.context.factory() as db:
            assert not conversion_pending(db, ACCOUNT)


@pytest.mark.asyncio
async def test_position_conversion_fences_stop_flatten_and_strategy_sell(conversion_case, monkeypatch):
    import asyncio
    from threading import Event

    from backend.api.services.flatten_reduction import close_book
    from backend.api.services.interval_protection import submit_interval_exit
    from backend.broker_api.orders import admission
    from backend.broker_api.orders.writer import OrderNotSent
    from backend.strategies.mis_squareoff import check_live_exit_size

    case = conversion_case
    context = case.context
    entered, release = Event(), Event()
    apply = case.kite.convert_position

    def pause(**params):
        entered.set()
        if not release.wait(5):
            raise TimeoutError("Test conversion wait expired")
        return apply(**params)

    monkeypatch.setattr(case.kite, "convert_position", pause)
    book = case.service.attribution
    executor = make_executor(context, attribution_service=book)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        algo_worker_repository=SimpleNamespace(session_factory=context.factory), reduction_executor=executor,
    )))
    run = {"strategy_run_id": case.target.run_id}
    stop = {"exit_claim_id": uuid4().hex, "triggered_rule": "position_stoploss"}
    convert = asyncio.create_task(case.service.convert(case.scope, case.request(4)))
    try:
        assert await asyncio.to_thread(entered.wait, 4)
        assert (await submit_interval_exit(request, run, stop))["status"] == "deferred"
        detail = await close_book(SimpleNamespace(session_factory=context.factory, reduction_executor=executor),
                                  case.scope, dict(exchange="NSE", tradingsymbol="ITC", product="MIS",
                                                   net_quantity=10, instrument_id="ITC"), "flatten", "owner", {})
        assert detail[:2] == ("blocked", "CONVERSION_IN_PROGRESS")
        with pytest.raises(OrderNotSent, match="CONVERSION_IN_PROGRESS"), context.factory.begin() as db:
            admission.claim_write(db, account_id=ACCOUNT, exchange="NSE", tradingsymbol="ITC", product="MIS",
                                  side="SELL", quantity=10, purpose="other", priority="reduction",
                                  client_order_ref="STRATEGY-SELL", source="hosted_adapter")
        assert not case.kite.sent
    finally:
        release.set()
    assert (await convert)["status"] == "converted"
    with pytest.raises(OrderNotSent, match="LIVE_MIS_EXIT_SIZE_CHANGED"):
        check_live_exit_size(context.factory, account_id=ACCOUNT, run_id=case.target.run_id, exchange="NSE",
                             symbol="ITC", signed_quantity=-10, require_binding=True)
    check_live_exit_size(context.factory, account_id=ACCOUNT, run_id=case.target.run_id, exchange="NSE",
                         symbol="ITC", signed_quantity=-6, require_binding=True)


@pytest.mark.asyncio
async def test_position_conversion_refuses_working_squareoff_and_cutoff(conversion_case):
    from backend.broker_api.orders import admission
    from backend.broker_api.orders.writer import OrderNotSent

    case = conversion_case
    with case.context.factory.begin() as db:
        claim = admission.claim_write(db, account_id=ACCOUNT, exchange="NSE", tradingsymbol="ITC", product="MIS",
                                      side="SELL", quantity=10, purpose="other", priority="reduction",
                                      client_order_ref="SQUAREOFF", source="worker_exit")
    with pytest.raises(OrderNotSent, match="CONVERSION_EXIT_IN_FLIGHT"):
        await case.service.convert(case.scope, case.request())
    with case.context.factory.begin() as db:
        admission.mark_claim(db, claim, state="not_sent")
    case.context.clock.now = case.context.clock().replace(hour=9, minute=49, second=59)
    with pytest.raises(OrderNotSent, match="CONVERSION_SQUAREOFF_DUE"):
        await case.service.convert(case.scope, case.request())
    assert not case.kite.conversions


@pytest.mark.asyncio
@pytest.mark.parametrize("acknowledged", [False, True])
async def test_position_conversion_resumes_after_restart(conversion_case, monkeypatch, acknowledged):
    from backend.strategies.conversion import PositionConversion

    case = conversion_case
    if acknowledged:
        # A persisted acknowledgement is sufficient even with other MIS owners.
        case.kite.qty += 8
    else:
        apply = case.kite.convert_position

        def lose_reply(**params):
            apply(**params)
            raise TimeoutError("Kite response lost")

        monkeypatch.setattr(case.kite, "convert_position", lose_reply)
    checkpoint = "_finish" if acknowledged else "_recover"
    monkeypatch.setattr(case.service, checkpoint, Mock(side_effect=OSError("process stopped before publication")))
    with pytest.raises(OSError, match="stopped before publication"):
        await case.service.convert(case.scope, case.request())
    restarted = PositionConversion(case.context.factory, kite=case.kite)
    restarted.recover_pending(ACCOUNT)
    assert (await restarted.convert(case.scope, case.request()))["status"] == "converted"
    assert len(case.kite.conversions) == 1


@pytest.mark.asyncio
async def test_position_conversion_paper_preserves_funds_and_lots(conversion_case, monkeypatch):
    from decimal import Decimal

    from backend.paper_runtime.repository import SqlAlchemyPaperRepository
    from backend.paper_runtime.service import PaperTradingService
    from backend.platform.owner_views import strategy_fills, trade_results
    from backend.strategies.conversion import PositionConversion

    case = conversion_case
    factory = case.context.factory
    run_id = uuid4().hex
    with factory.begin() as db:
        db.execute(text("DELETE FROM public.paper_accounts"))
        db.execute(text("""
            INSERT INTO algo_worker_runs (strategy_run_id, token_id, template_id, account_scope, execution_mode)
            VALUES (:run, 'test-token', 'test', :account_id, 'paper')
        """), {**case.scope, "run": run_id})
        db.execute(text("""
            INSERT INTO strategy_run_bindings (
                strategy_run_id, strategy_id, owner_id, account_id, execution_environment, bound_by, binding_source
            ) VALUES (:run, :strategy_id, :owner_id, :account_id, 'paper', :owner_id, 'audited_mapping')
        """), {**case.scope, "run": run_id})
    instrument = dict(instrument_token=408065, exchange="NSE", tradingsymbol="ITC", instrument_type="EQ", lot_size=1)
    paper = PaperTradingService(
        repository=SqlAlchemyPaperRepository(factory),
        instruments_repository=SimpleNamespace(get_instrument_by_exchange_symbol=lambda *_: instrument),
        default_starting_balance=2000,
    )
    monkeypatch.setattr(paper, "_market_snapshot", AsyncMock(return_value={"last_price": 100}))
    monkeypatch.setattr("backend.paper_runtime.service.publish_event", AsyncMock())
    monkeypatch.setattr("backend.paper_runtime.service._utcnow", case.context.clock)
    scope = {**case.scope, "execution_environment": "paper"}
    service = PositionConversion(factory, paper=paper)

    async def place(side, product, qty, **attrs):
        return await paper.place_order(account_scope=ACCOUNT, order_payload={
            "exchange": "NSE", "tradingsymbol": "ITC", "transaction_type": side, "product": product,
            "order_type": "MARKET", "quantity": qty,
        }, attribution={"strategy_run_id": run_id, "strategy_id": scope["strategy_id"], **attrs})

    assert (await place("BUY", "MIS", 10))["status"] == "filled"
    before = await paper.ensure_account(ACCOUNT)
    case.context.clock.now += timedelta(seconds=1)
    result = await service.convert(scope, case.request(4))
    assert result["status"] == "converted" and result["extra_cash_inr"] == 320
    assert (await service.convert(scope, case.request(4))) == result
    account = await paper.ensure_account(ACCOUNT)
    assert (account.available_funds, account.blocked_funds, account.realized_pnl) == (
        before.available_funds - 320, before.blocked_funds + 320, before.realized_pnl,
    )
    lots = paper.repository.list_open_position_lots(ACCOUNT)
    assert {lot.product: (lot.remaining_quantity, lot.entry_price) for lot in lots} == {
        "MIS": (6, Decimal("100")), "CNC": (4, Decimal("100")),
    }
    case.context.clock.now += timedelta(days=1)
    assert (await place("SELL", "MIS", 10, reduces_long=True))["status"] == "rejected"
    assert (await place("SELL", "CNC", 4, reduces_long=True))["status"] == "filled"
    strategy = SimpleNamespace(id=scope["strategy_id"], default_account_scope=ACCOUNT, default_execution_mode="paper")
    assert trade_results(strategy_fills(factory, strategy)) == {
        "fills": 2, "realized_pnl": 0, "open": {(408065, "MIS"): (6, 100)},
    }
    assert not case.kite.conversions


@pytest.mark.asyncio
async def test_position_conversion_sells_next_day_t1_and_closes_original_journal(conversion_case, monkeypatch):
    from dataclasses import replace

    from backend.broker_api.orders.worker_execution_links import WorkerExecutionLinksStore
    from backend.journaling.live_projector import LiveJournalProjector
    from backend.journaling.repository import JournalRepository
    from backend.platform.owner_views import strategy_fills, trade_results
    from backend.strategies.account_truth import AccountTruthStore

    case = conversion_case
    context = case.context
    factory = context.factory
    kite = case.kite
    buy = kite.trade_rows[0]
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO live_order_intents (intent_id, client_order_ref, account_id, strategy_run_id, strategy_family,
                                            strategy_name, entry_surface, broker_order_id)
            VALUES (:id, :id, :account, :run, 'single_instrument', 'conversion test', 'hosted', :id)
        """), dict(id=buy["order_id"], account=ACCOUNT, run=case.target.run_id))
    truth = AccountTruthStore(factory)
    truth.ingest_trades(account_id=ACCOUNT, trades=[dict(buy, instrument_token=408065, average_price=100)])
    assert (await case.service.convert(case.scope, case.request()))["status"] == "converted"
    journal = JournalRepository(factory)
    projector = LiveJournalProjector(repository=journal)
    projector.project()
    entry = journal.find_v2_execution_fact_by_source(source_type="live_fill", source_fact_key=f"{ACCOUNT}:{buy['trade_id']}")
    assert entry is not None
    episode = journal.get_episode_detail(str(entry.episode_id))
    assert episode.status == "open"
    assert episode.metadata["net_quantity_by_instrument"] == {"408065:CNC": 10}
    assert [fact.quantity for fact in journal.list_execution_facts_for_episode(str(episode.id))] == [10]
    assert all(qty == 0 for qty in truth.manual_residual_by_coordinate(account_id=ACCOUNT).values())

    context.clock.now += timedelta(days=1)
    kite.orders_by_id.clear()
    kite.qty = 10
    holding = dict(exchange="BSE", tradingsymbol="ITC", instrument_token=500875, quantity=8, t1_quantity=10)

    def overnight_positions():
        return {"net": [dict(exchange="NSE", tradingsymbol="ITC", instrument_token=408065, product="CNC",
                             quantity=-kite.sold, day_sell_quantity=kite.sold, day_buy_quantity=0)] if kite.sold else []}

    monkeypatch.setattr(kite, "positions", overnight_positions)
    monkeypatch.setattr(kite, "holdings", lambda: [holding], raising=False)
    links = WorkerExecutionLinksStore(factory)
    monkeypatch.setattr(service, "worker_execution_links_store", links)
    context.runtime.execution_links_store = links
    monkeypatch.setattr(service, "get_redis", lambda: SimpleNamespace(
        set=AsyncMock(return_value=True), eval=AsyncMock(return_value=1),
    ))
    executor = make_executor(context, attribution_service=case.service.attribution)
    result = await executor.reduce(replace(case.target, product="CNC"), replace(context.authority, kind="owner_flatten"))
    assert result.status == "closed", result
    assert [(order["product"], order["quantity"]) for order in kite.sent] == [("CNC", 10)]
    assert holding["t1_quantity"] + holding["quantity"] - kite.sold == 8
    strategy = SimpleNamespace(id=case.scope["strategy_id"], default_account_scope=ACCOUNT, default_execution_mode="live")
    assert trade_results(strategy_fills(factory, strategy)) == {"open": {}, "fills": 2, "realized_pnl": 0}
    projector.project()
    episode = journal.get_episode_detail(str(entry.episode_id))
    assert episode.status == "closed"
    assert [(fact.side, fact.quantity) for fact in journal.list_execution_facts_for_episode(str(episode.id))] == [
        ("BUY", 10), ("SELL", 10),
    ]


@pytest.mark.asyncio
async def test_position_conversion_owner_route_requires_same_origin(conversion_case, monkeypatch):
    from tests.api.test_strategy_owner_actions_api import _client

    case = conversion_case
    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", ACCOUNT)
    monkeypatch.setenv("APP_ALLOWED_ORIGINS", "http://test")
    monkeypatch.setattr("backend.api.routers.worker_shared._load_live_kite_for_account", lambda _: case.kite)
    path = f"/api/strategies/{case.scope['strategy_id']}/owner-actions/conversion"
    payload = case.request(4).model_dump()
    async with _client(case.context.factory, monkeypatch, username="executor-test") as client:
        view = await client.get(path, params={"exchange": "NSE", "tradingsymbol": "ITC", "quantity": 4})
        assert view.status_code == 200 and view.json()["stop_quantity_remaining"] == 6
        denied = await client.post(path, json=payload, headers={"Origin": "https://foreign.example"})
        assert denied.status_code == 403 and not case.kite.conversions
        converted = await client.post(path, json=payload, headers={"Origin": "http://test"})
        assert converted.status_code == 200 and converted.json()["status"] == "converted", converted.text


@pytest.mark.asyncio
async def test_position_conversion_strategy_needs_current_autonomous_grant(conversion_case, monkeypatch):
    from backend.broker_api.orders.writer import OrderNotSent
    from backend.strategies.execution_authorization import ExecutionAuthorizationService
    from backend.strategies.repository import SqlAlchemyStrategyRepository

    case = conversion_case
    factory = case.context.factory
    repo = SqlAlchemyStrategyRepository(factory)
    strategy, owner = case.scope["strategy_id"], case.scope["owner_id"]
    version = repo.create_version(
        strategy_id=strategy, source="pass", source_sha256="a" * 64, parameters_schema={"type": "object"},
        capabilities_snapshot={"capabilities": {"trade": True}}, created_by=owner,
    )
    job = repo.create_job(strategy_id=strategy, version_id=version.id, owner_id=owner, job_kind="finite", execution_mode="live")
    with factory.begin() as db:
        db.execute(text("""
            UPDATE strategy_jobs SET status = 'running', lease_until = :lease, run_id = :run, token_id = 'test-token'
            WHERE id = :id
        """), {"id": job.id, "lease": case.context.clock() + timedelta(hours=1), "run": case.target.run_id})
    job = repo.get_job(owner, job.id)
    with pytest.raises(OrderNotSent, match="AUTHORIZATION_MODE_NOT_AUTONOMOUS"):
        await case.service.convert(case.scope, case.request(), job=job)
    auth = ExecutionAuthorizationService(factory)
    auth.set_mode(owner, strategy, "autonomous", actor=owner)
    with pytest.raises(OrderNotSent, match="GRANT_REQUIRED"):
        await case.service.convert(case.scope, case.request(), job=job)
    monkeypatch.setenv("HOSTED_LIVE_ENABLED", "true")
    auth.issue_grant(owner, strategy, actor=owner, idempotency_key="grant", version_id=version.id,
                     execution_environment="live")
    assert (await case.service.convert(case.scope, case.request(), job=job))["status"] == "converted"
    assert len(case.kite.conversions) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("scenario", "reason"), [
    ("short", "CONVERSION_SHORT_POSITION"),
    ("derivative", "CONVERSION_EQUITY_REQUIRED"),
    ("direction", "CONVERSION_DIRECTION_UNSUPPORTED"),
    ("market_closed", "MARKET_CLOSED"),
    ("split", "CORPORATE_ACTION_SUSPECTED"),
    ("strategy_limit", "CONVERSION_STRATEGY_MONEY_LIMIT"),
])
async def test_position_conversion_named_refusals(conversion_case, scenario, reason):
    from backend.broker_api.orders.writer import OrderNotSent

    case = conversion_case
    request = case.request()
    if scenario == "short":
        with case.context.factory.begin() as db:
            db.execute(text("UPDATE order_trade_fills SET transaction_type = 'SELL'"))
    elif scenario == "derivative":
        request = request.model_copy(update={"exchange": "NFO"})
    elif scenario == "direction":
        request = request.model_copy(update={"old_product": "CNC", "new_product": "MIS"})
    elif scenario == "market_closed":
        case.context.clock.now = case.context.clock().replace(hour=10, minute=1)
    elif scenario == "split":
        with case.context.factory.begin() as db:
            db.execute(text("""
                INSERT INTO strategy_corporate_action_events
                    (account_id, instrument_token, exchange, tradingsymbol, product, action_kind)
                VALUES (:account, 408065, 'NSE', 'ITC', 'CNC', 'unclassified')
            """), {"account": ACCOUNT})
    elif scenario == "strategy_limit":
        with case.context.factory.begin() as db:
            db.execute(text("UPDATE strategy_admission_policies SET allocation_inr = 999 WHERE strategy_id = :strategy"),
                       {"strategy": case.scope["strategy_id"]})
    with pytest.raises(OrderNotSent, match=reason):
        await case.service.convert(case.scope, request)
    assert not case.kite.conversions


def test_position_conversion_migration_round_trip(factory, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", factory.kw["bind"].url.render_as_string(hide_password=False))
    config = Config("backend/alembic.ini")
    command.downgrade(config, "20261209_000065")
    try:
        with factory() as db:
            assert db.scalar(text("SELECT to_regclass('public.strategy_position_conversions')")) is None
        command.upgrade(config, "20261209_000066")
        with factory() as db:
            assert db.scalar(text("SELECT to_regclass('public.strategy_position_conversions')")) == "strategy_position_conversions"
    finally:
        # Later tests share this database and use the current strategy model.
        command.upgrade(config, "head")


@pytest.mark.asyncio
async def test_queued_strategy_reduction_cannot_sell_a_peers_last_unit(context, monkeypatch):
    target, book, _ = attributed_context(context, monkeypatch)
    peer = bind_strategy(context)
    with context.factory.begin() as db:
        db.execute(text("""
            INSERT INTO strategy_position_projection
              (account_id, strategy_id, execution_environment, identity_kind, identity_key,
               product, instrument_token, exchange, tradingsymbol, net_quantity, projection_version)
            VALUES (:account, :strategy, 'live', 'raw', 'ITC', 'MIS', 408065, 'NSE', 'ITC', 1, 1)
        """), {"account": ACCOUNT, "strategy": peer.strategy_id})

    original = context.kite.positions
    reads = 0

    def positions():
        nonlocal reads
        reads += 1
        context.kite.qty = 2 if reads == 1 else 1
        return original()

    monkeypatch.setattr(context.kite, "positions", positions)
    authority = ReductionAuthority("owner_flatten", "flatten-peer", None, "owner", "Flatten strategy")
    result = await make_executor(context, attribution_service=book).reduce(target, authority)
    assert result.detail == "PEER_INVENTORY_RESERVED"
    assert reads >= 2
    assert not context.kite.sent
