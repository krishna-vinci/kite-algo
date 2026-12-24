"""Task 3 regressions. Uses only a disposable database on port 15433 and fake Kite."""

import asyncio
from collections import OrderedDict
from datetime import datetime, timezone
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from backend.broker_api.orders import admission, order_runtime, service
from tests.support.kite_writer import fake_kite_writer, started_kite_writer  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("A1_ADMISSION_PG_TEST") != "1", reason="scratch PG opt-in")
ACCOUNT = "kite:A"
COORD = dict(account_id=ACCOUNT, exchange="NSE", tradingsymbol="ITC", product="MIS")


@pytest.fixture(scope="module")
def factory():
    admin = create_engine(
        "postgresql://postgres:testonly@127.0.0.1:15433/postgres",
        isolation_level="AUTOCOMMIT", poolclass=NullPool,
    )
    name = "a1_admission_" + uuid4().hex
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(admin.url.set(database=name), poolclass=NullPool)
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
            patch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: None)
            command.upgrade(Config("backend/alembic.ini"), "head")
        yield sessionmaker(engine)
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE "{name}"'))
        admin.dispose()


@pytest.fixture(autouse=True)
def workspace(factory, monkeypatch):
    monkeypatch.setenv("HOSTED_LIVE_LANES", "mis")
    with factory.begin() as db:
        db.execute(text("DELETE FROM kite_write_claim_orders"))
        db.execute(text("DELETE FROM kite_write_claims"))
        db.execute(text("DELETE FROM canonical_order_events"))
        db.execute(text("DELETE FROM order_trade_fills"))
        db.execute(text("DELETE FROM order_state_projection"))
        db.execute(text("DELETE FROM kite_sessions"))
        db.execute(text("INSERT INTO kite_sessions (session_id, access_token, broker_user_id) VALUES ('system', 'fake-A', 'A')"))
    from backend.broker_api.session import kite_session

    monkeypatch.setattr(kite_session, "_verified_accounts", OrderedDict())
    monkeypatch.setattr(service, "SessionLocal", factory)
    monkeypatch.setattr(order_runtime, "SessionLocal", factory)
    monkeypatch.setattr(order_runtime, "engine", factory.kw["bind"])
    monkeypatch.setattr(order_runtime, "_ORDER_RUNTIME_SCHEMA_COMPAT_READY", True)
    monkeypatch.setattr(order_runtime, "LiveJournalProjector", lambda: SimpleNamespace(project=lambda **_: None))
    monkeypatch.setattr("backend.platform.trading_readiness.entry_gate", AsyncMock(return_value=(True, {})))


def claim(factory, *, state=None, tag=None, **fields):
    with factory.begin() as db:
        claim_id = admission.claim_write(
            db, **COORD, side="BUY", quantity=10, purpose="other",
            client_order_ref=tag or uuid4().hex[:10], source="test",
        )
        if state:
            admission.mark_claim(db, claim_id, state=state, **fields)
        return claim_id


def read_claim(factory, claim_id=None):
    with factory() as db:
        return db.execute(text(
            "SELECT * FROM kite_write_claims WHERE (:id IS NULL OR claim_id = :id) ORDER BY created_at"
        ), {"id": claim_id}).mappings().first()


def order(**extra):
    return service.PlaceOrderRequest.model_validate({
        **{key: value for key, value in COORD.items() if key != "account_id"},
        "quantity": 10, "transaction_type": "BUY", "variety": "regular",
        "order_type": "MARKET", **extra,
    })


class Kite:
    access_token = "fake-A"

    def __init__(self, factory):
        self.factory = factory
        self.calls = []

    def profile(self):
        return {"user_id": "A"}

    def place_order(self, **params):
        with self.factory() as db:
            assert db.execute(text(
                "SELECT state FROM kite_write_claims WHERE client_order_ref = :tag"
            ), {"tag": params["tag"]}).scalar_one() == "pending"
        self.calls.append(params)
        return "ORDER-1"


@pytest.mark.parametrize("purpose", ["entry", "reduction", "other"])
def test_unknown_and_unaccounted_claims_block(factory, purpose):
    claim_id = claim(factory, state="unknown")
    for state in ("unknown", "terminal"):
        with pytest.raises(admission.CoordinateWorking), factory.begin() as db:
            admission.claim_write(
                db, **COORD, side="SELL", quantity=1, purpose=purpose,
                client_order_ref="NEXT", source="test",
            )
        if state == "unknown":
            with factory.begin() as db:
                admission.mark_claim(db, claim_id, state="terminal", filled_quantity=4)
    with factory.begin() as db:
        admission.mark_claim(db, claim_id, state="terminal", fills_accounted_quantity=4)
        assert not admission.open_claims(db, **COORD)


@pytest.mark.asyncio
async def test_working_reduction_blocks_increase_and_duplicate_exit_but_not_another_product(factory, started_kite_writer):
    kite = Kite(factory)
    svc = service.OrdersService()
    runs = await asyncio.gather(
        svc.place_order(kite, order(tag="R1"), "c", purpose="reduction"),
        svc.place_order(kite, order(tag="R2"), "c", purpose="reduction"),
        return_exceptions=True,
    )
    assert sum(isinstance(result, admission.CoordinateWorking) for result in runs) == 1
    assert len(kite.calls) == 1
    claim_id = read_claim(factory)["claim_id"]
    with factory.begin() as db:
        admission.mark_claim(db, claim_id, state="working", broker_status="TRIGGER PENDING")
        with pytest.raises(admission.CoordinateWorking):
            admission.claim_write(
                db, **COORD, side="SELL", quantity=1, purpose="entry",
                client_order_ref="ENTRY", source="test",
            )
        assert admission.claim_write(
            db, **{**COORD, "product": "CNC"}, side="BUY", quantity=1, purpose="entry",
            client_order_ref="DELIVERY", source="test",
        )
    with pytest.raises(admission.CoordinateWorking):
        await svc.place_order(kite, order(tag="EXIT"), "exit", purpose="other", priority="reduction")
    assert len(kite.calls) == 1


@pytest.mark.asyncio
async def test_basket_preflight_runs_after_each_claim_and_preserves_earlier_send(factory, started_kite_writer):
    kite = Kite(factory)
    seen = []

    async def check(index, leg):
        with factory() as db:
            state = db.scalar(text("SELECT state FROM kite_write_claims WHERE client_order_ref=:tag"),
                              {"tag": leg.tag})
        seen.append((index, leg.tradingsymbol, state, len(kite.calls)))
        if index == 1:
            raise service.OrderNotSent(409, "position changed while queued")

    basket = service.BasketOrderRequest(orders=[order(tag="FIRST"), order(tag="SECOND", tradingsymbol="INFY")])
    reply = await service.OrdersService().place_basket(
        kite, basket, "exit", priority="reduction", before_send=check,
    )
    assert seen == [(0, "ITC", "pending", 0), (1, "INFY", "pending", 1)]
    assert len(kite.calls) == 1 and reply.results[0].order_id == "ORDER-1"
    assert reply.results[1].not_sent and not reply.results[1].order_id
    with factory() as db:
        assert db.scalar(text("SELECT state FROM kite_write_claims WHERE client_order_ref='SECOND'")) == "not_sent"


@pytest.mark.asyncio
async def test_definite_refusal_frees_coordinate_and_acceptance_survives_update_error(
    factory, started_kite_writer, monkeypatch,
):
    kite = Kite(factory)
    svc = service.OrdersService()
    from backend.broker_api.orders.writer import KiteWriteNotSent

    with monkeypatch.context() as patch:
        patch.setattr("backend.broker_api.orders.live_order_intents.SessionLocal", factory)
        patch.setattr("backend.execution_accounting.kite_costs.build_live_order_cost_contract",
                      lambda **_: SimpleNamespace(journal_payload=lambda: {}))
        patch.setattr(service, "run_kite_write_action", AsyncMock(side_effect=KiteWriteNotSent("KITE_WRITE_QUEUE_TIMEOUT")))
        with pytest.raises(KiteWriteNotSent):
            await svc.place_order(kite, order(tag="REFUSED"), "refused", purpose="reduction")
        refused_order = order(attribution={
            "client_order_ref": "BASKETREFUSED", "account_ref": ACCOUNT, "strategy_run_id": "basket-run",
            "strategy_family": "indicator_strategy", "strategy_name": "test", "execution_mode": "live",
            "entry_surface": "test", "source": "test",
        })
        basket = await svc.place_basket(kite, service.BasketOrderRequest(orders=[refused_order]), "basket",
                                        purpose="other", priority="reduction")
        assert basket.results[0].not_sent is True
        assert basket.results[0].order_id is None
        with factory() as db:
            assert db.execute(text("""
                SELECT i.status, i.error_json->'not_sent', c.state
                FROM live_order_intents i JOIN kite_write_claims c USING (client_order_ref, account_id)
                WHERE i.client_order_ref = 'BASKETREFUSED'
            """)).one() == ("failed", True, "not_sent")
    assert read_claim(factory)["state"] == "not_sent"
    monkeypatch.setattr(admission, "record_accepted", lambda *a, **k: (_ for _ in ()).throw(OSError("DB unavailable")))
    result = await svc.place_order(kite, order(tag="ACCEPTED"), "accepted", purpose="reduction")
    assert result.order_id == "ORDER-1"
    assert len(kite.calls) == 1
    runtime = order_runtime.CanonicalOrderEventRuntime()
    await runtime.ingest_order_book(ACCOUNT, [snapshot("ORDER-1", "ACCEPTED", filled=0, status="OPEN")])
    await runtime.process_pending_events()
    with factory() as db:
        recovered = db.execute(text(
            "SELECT state, broker_order_id FROM kite_write_claims WHERE client_order_ref = 'ACCEPTED'"
        )).one()
    assert recovered == ("working", "ORDER-1")


@pytest.mark.asyncio
async def test_system_account_and_readiness_refusals_are_definite(factory, started_kite_writer, monkeypatch):
    kite = Kite(factory)
    with monkeypatch.context() as patch:
        patch.setattr(kite, "profile", lambda: {"user_id": "B"})
        with pytest.raises(admission.OrderNotSent) as exc:
            await service.OrdersService().place_order(kite, order(), "wrong")
        assert (exc.value.status_code, exc.value.detail) == (409, "ACCOUNT_NOT_RECONCILED")
    monkeypatch.setattr("backend.platform.trading_readiness.entry_gate", AsyncMock(return_value=(False, {})))
    with pytest.raises(admission.OrderNotSent) as exc:
        await service.OrdersService().place_order(kite, order(), "entry", purpose="entry")
    assert (exc.value.status_code, exc.value.detail) == (503, "LIVE_ENTRY_NOT_READY")
    assert not kite.calls and read_claim(factory) is None


def snapshot(order_id, tag, *, quantity=10, filled=10, **extra):
    return {
        "order_id": order_id, "tag": tag, "status": "COMPLETE", "quantity": quantity,
        "filled_quantity": filled, "exchange": "NSE", "tradingsymbol": "ITC", "product": "MIS",
        "transaction_type": "BUY", "instrument_token": 408065,
        "order_timestamp": datetime.now(timezone.utc),
        "exchange_update_timestamp": datetime.now(timezone.utc), **extra,
    }


@pytest.mark.asyncio
async def test_rest_only_completion_waits_for_all_applied_trades(factory, started_kite_writer, monkeypatch):
    kite = Kite(factory)
    await service.OrdersService().place_order(kite, order(tag="REST1"), "rest")
    claim_id = read_claim(factory)["claim_id"]
    runtime = order_runtime.CanonicalOrderEventRuntime()
    await runtime.ingest_order_book(ACCOUNT, [snapshot("ORDER-1", "REST1")])
    await runtime.process_pending_events()
    assert read_claim(factory, claim_id)["state"] == "terminal"
    positions = SimpleNamespace(sync_account_cache_from_db=AsyncMock(), publish_snapshot=AsyncMock())
    amounts = iter(([], [4], [4, 6]))

    def order_trades(order_id):
        return [dict(
            exchange="NSE", tradingsymbol="ITC", product="MIS", trade_id=f"T{i}", instrument_token=408065,
            order_id=order_id, transaction_type="BUY", quantity=qty, price=100,
        ) for i, qty in enumerate(next(amounts))]

    kite.order_trades = order_trades
    clock = iter((0, 1, 3))
    monkeypatch.setattr(runtime, "_trade_clock", lambda: next(clock))
    for accounted in (0, 4, 10):
        await runtime.sync_dirty_orders(kite, positions, account_id=ACCOUNT)
        assert read_claim(factory, claim_id)["fills_accounted_quantity"] == accounted
        with factory() as db:
            assert bool(admission.open_claims(db, **COORD)) == (accounted < 10)
            assert db.execute(text(
                "SELECT dirty_for_trade_sync FROM order_state_projection WHERE order_id='ORDER-1'"
            )).scalar_one() == (accounted < 10)


@pytest.mark.asyncio
async def test_restart_and_account_scoped_snapshot_never_treat_absence_as_evidence(factory):
    claim_id = claim(factory, tag="RECOVER")
    from backend.broker_api.orders.writer import connect_writer_database

    conn = await connect_writer_database(factory.kw["bind"].url.render_as_string(hide_password=False))
    try:
        await admission.recover_pending(conn, factory)
    finally:
        await conn.close()
    runtime = order_runtime.CanonicalOrderEventRuntime()
    await runtime.ingest_order_book("kite:B", [snapshot("STRANGER", "RECOVER")])
    await runtime.ingest_order_book(ACCOUNT, [])
    await runtime.process_pending_events()
    assert read_claim(factory, claim_id)["state"] == "unknown"
    assert read_claim(factory, claim_id)["broker_order_id"] is None

    kite = Kite(factory)
    kite.order_trades = lambda _: pytest.fail("syncing another account with the current client")
    assert not await runtime.sync_dirty_orders(kite, None, account_id=ACCOUNT)
    await runtime.ingest_order_book(ACCOUNT, [snapshot("OUR-ORDER", "RECOVER", status="OPEN", filled=0)])
    await runtime.process_pending_events()
    row = read_claim(factory, claim_id)
    assert (row["state"], row["broker_order_id"]) == ("working", "OUR-ORDER")


@pytest.mark.asyncio
async def test_partial_autoslice_receipt_counts_only_accepted_children(factory, started_kite_writer):
    kite = Kite(factory)
    kite._post = lambda *a, **kw: {
        "order_id": "P1", "children": [
            {"order_id": "C1"}, {"order_id": "C2"},
            {"error": {"code": 400, "error_type": "MarginException", "message": "Insufficient funds", "data": None}},
        ],
    }
    placed = await service.OrdersService().place_order(kite, order(autoslice=True, tag="SLICE"), "slice")
    assert placed.order_id == "P1"
    runtime = order_runtime.CanonicalOrderEventRuntime()
    c1 = snapshot("C1", "SLICE", tags=["SLICE", "autoslice:P1"], quantity=4, filled=0, status="CANCELLED")
    c2 = snapshot("C2", "SLICE", tags=["SLICE", "autoslice:P1"], quantity=2, filled=0, status="CANCELLED")
    await runtime.ingest_order_book(ACCOUNT, [c1])
    await runtime.process_pending_events()
    assert read_claim(factory)["state"] in ("placed", "working")
    await runtime.ingest_order_book(ACCOUNT, [c1, c2])
    await runtime.process_pending_events()
    assert (read_claim(factory)["state"], read_claim(factory)["quantity"]) == ("terminal", 6)


@pytest.mark.asyncio
async def test_owner_resolves_only_fresh_exact_autoslice_membership_and_audits(factory):
    with factory.begin() as db:
        claim_id = admission.claim_write(
            db, **COORD, side="BUY", quantity=10, purpose="other",
            client_order_ref="LOST", source="test", autoslice=True,
        )
        admission.mark_claim(db, claim_id, state="unknown")
    runtime = order_runtime.CanonicalOrderEventRuntime()
    child = snapshot("C1", "LOST", tags=["LOST", "autoslice:P1"], quantity=6, filled=0, status="CANCELLED")
    await runtime.ingest_order_book(ACCOUNT, [child])
    await runtime.process_pending_events()
    assert read_claim(factory, claim_id)["reconcile_reason"] == "AUTOSLICE_SHORT"

    kite = Kite(factory)
    from fastapi import HTTPException

    def resolve(outcome):
        return admission.resolve_claim(
            factory, kite, claim_id, actor="app:owner", outcome=outcome, reason="checked", evidence="Kite Console",
        )

    kite.orders = lambda: []
    with pytest.raises(HTTPException) as exc:
        resolve("accepted_children_only")
    assert exc.value.detail == "AUTOSLICE_CHILDREN_UNVERIFIED"
    kite.orders = lambda: [child]
    result = resolve("accepted_children_only")
    assert (result["state"], result["quantity"]) == ("terminal", 6)
    with factory() as db:
        audit = db.execute(text("""
            SELECT detail FROM strategy_proposal_journal WHERE detail->>'claim_id' = :id
        """), {"id": claim_id}).scalar_one()
    assert (audit["actor_id"], audit["outcome"], audit["evidence"]) == (
        "app:owner", "accepted_children_only", "Kite Console",
    )


def test_owner_never_created_requires_unknown_fresh_absence_and_evidence(factory):
    claim_id = claim(factory, state="unknown", tag="ABSENT")
    kite = Kite(factory)
    from fastapi import HTTPException

    def resolve(evidence="order history"):
        return admission.resolve_claim(
            factory, kite, claim_id, actor="app:owner", outcome="never_created", reason="verified", evidence=evidence,
        )

    kite.orders = lambda: [snapshot("O", "ABSENT")]
    with pytest.raises(HTTPException):
        resolve()
    kite.orders = lambda: None
    with pytest.raises(HTTPException):
        resolve()
    kite.orders = lambda: []
    with pytest.raises(HTTPException):
        resolve(" ")
    assert read_claim(factory, claim_id)["state"] == "unknown"
    assert resolve()["state"] == "not_sent"


def test_yesterdays_placement_is_unknown_until_terminal_broker_evidence(factory):
    from fastapi import HTTPException

    claim_id = claim(factory, tag="YESTERDAY")
    with factory.begin() as db:
        admission.mark_claim(db, claim_id, state="placed", broker_order_id="YESTERDAY-ORDER")
        db.execute(text("UPDATE kite_write_claims SET created_at = NOW() - interval '1 day' WHERE claim_id = :id"),
                   {"id": claim_id})
        assert admission.list_open_claims(db)[0]["state"] == "unknown"

    kite = Kite(factory)
    kite.orders = lambda: []
    kite.order_history = lambda oid: [snapshot(oid, "YESTERDAY", status="OPEN", filled=0)]

    def resolve(outcome):
        return admission.resolve_claim(
            factory, kite, claim_id, actor="app:owner", outcome=outcome, reason="checked", evidence="Kite history",
        )

    with pytest.raises(HTTPException, match="WRITE_CLAIM_HAS_BROKER_EVIDENCE"):
        resolve("never_created")
    with pytest.raises(HTTPException, match="AUTOSLICE_CHILDREN_UNVERIFIED"):
        resolve("accepted_children_only")
    kite.order_history = lambda oid: [snapshot(oid, "YESTERDAY", status="CANCELLED", filled=0)]
    assert resolve("accepted_children_only")["state"] == "terminal"
    with factory() as db:
        assert not admission.list_open_claims(db)


@pytest.mark.asyncio
async def test_broker_rejection_frees_claim_and_modify_updates_only_on_ack(factory, started_kite_writer, monkeypatch):
    kite = Kite(factory)
    svc = service.OrdersService()
    with monkeypatch.context() as patch:
        def reject(**kwargs):
            raise service.KiteInputException("rejected")

        patch.setattr(kite, "place_order", reject)
        with pytest.raises(service.BrokerOrderRejected):
            await svc.place_order(kite, order(tag="REJECT"), "reject", purpose="reduction")
    assert read_claim(factory)["state"] == "rejected"
    placed = await svc.place_order(kite, order(tag="MODIFY"), "place", purpose="reduction")
    assert placed.order_id == "ORDER-1"
    with factory() as db:
        claim_id = db.execute(text("SELECT claim_id FROM kite_write_claims WHERE client_order_ref='MODIFY'")).scalar_one()
    req = service.ModifyOrderRequest(quantity=8)
    monkeypatch.setattr(svc, "_raw_request", lambda *a, **kw: {"data": {"order_id": "ORDER-1"}})
    await svc.modify_order(kite, "regular", "ORDER-1", req, "modify")
    assert read_claim(factory, claim_id)["quantity"] == 8

    def timeout(*args, **kwargs):
        from fastapi import HTTPException
        raise HTTPException(502, "lost response")

    monkeypatch.setattr(svc, "_raw_request", timeout)
    with pytest.raises(service.HTTPException):
        await svc.modify_order(kite, "regular", "ORDER-1", service.ModifyOrderRequest(quantity=7), "modify")
    assert read_claim(factory, claim_id)["quantity"] == 8
    runtime = order_runtime.CanonicalOrderEventRuntime()
    await runtime.ingest_order_book(ACCOUNT, [snapshot("ORDER-1", "MODIFY", quantity=7, filled=0, status="OPEN")])
    await runtime.process_pending_events()
    assert read_claim(factory, claim_id)["quantity"] == 7


def test_coordinate_lock_refuses_within_two_seconds(factory):
    from time import monotonic

    with factory.begin() as holding:
        holding.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {
            "key": "coord:kite:A:NSE:ITC:MIS",
        })
        started = monotonic()
        with pytest.raises(admission.CoordinateWorking):
            claim(factory)
        assert 1.8 <= monotonic() - started < 3.5


@pytest.mark.asyncio
async def test_autoslice_child_modify_is_reconciled_from_later_snapshot(factory, started_kite_writer):
    kite = Kite(factory)
    kite._post = lambda *a, **kw: {"order_id": "P2", "children": [{"order_id": "C3"}, {"order_id": "C4"}]}
    await service.OrdersService().place_order(kite, order(autoslice=True, tag="MSLICE"), "slice")
    runtime = order_runtime.CanonicalOrderEventRuntime()
    tags = ["MSLICE", "autoslice:P2"]
    await runtime.ingest_order_book(ACCOUNT, [
        snapshot("C3", "MSLICE", tags=tags, quantity=6, filled=0, status="OPEN"),
        snapshot("C4", "MSLICE", tags=tags, quantity=4, filled=0, status="OPEN"),
    ])
    await runtime.process_pending_events()
    modified = snapshot("C3", "MSLICE", tags=tags, quantity=8, filled=0, status="OPEN", modified=True)
    await runtime.ingest_order_book(ACCOUNT, [modified])
    await runtime.process_pending_events()
    assert read_claim(factory)["quantity"] == 12


@pytest.mark.asyncio
async def test_existing_exit_checks_unaccounted_fill_side(factory, started_kite_writer):
    kite = Kite(factory)
    svc = service.OrdersService()
    entry = claim(factory, state="terminal", filled_quantity=10)
    sell = dict(transaction_type="SELL")
    await svc.place_order(kite, order(tag="STOP", **sell), "stop", purpose="other", priority="reduction")
    assert len(kite.calls) == 1
    with factory.begin() as db:
        exit_id = db.execute(text(
            "SELECT claim_id FROM kite_write_claims WHERE client_order_ref='STOP'"
        )).scalar_one()
        admission.mark_claim(db, exit_id, state="terminal", filled_quantity=4)
    with pytest.raises(admission.CoordinateWorking):
        await svc.place_order(kite, order(tag="WAIT", quantity=6, **sell), "exit", purpose="other", priority="reduction")
    assert len(kite.calls) == 1
    with factory.begin() as db:
        admission.mark_claim(db, exit_id, state="terminal", fills_accounted_quantity=4)
    await svc.place_order(kite, order(tag="REMAINDER", quantity=6, **sell), "exit", purpose="other", priority="reduction")
    assert len(kite.calls) == 2
    assert read_claim(factory, entry)["fills_accounted_quantity"] == 0


@pytest.mark.asyncio
async def test_profile_failure_allows_only_current_system_token(factory, started_kite_writer, monkeypatch):
    from unittest.mock import Mock

    from backend.broker_api.session.kite_session import get_client_account_id

    def unavailable():
        raise OSError("profile unavailable")

    kite = Kite(factory)
    monkeypatch.setattr(kite, "profile", unavailable)
    svc = service.OrdersService()
    await svc.place_order(kite, order(tag="SYSTEM"), "exit", purpose="other", priority="reduction")
    assert len(kite.calls) == 1
    second_client = Kite(factory)
    second_client.profile = Mock(side_effect=unavailable)
    assert get_client_account_id(second_client, session_factory=factory) == ACCOUNT
    second_client.profile.assert_not_called()
    with factory.begin() as db:
        db.execute(text("UPDATE kite_sessions SET access_token='rotated' WHERE session_id='system'"))
    assert get_client_account_id(second_client, session_factory=factory) is None
    kite.access_token = "unverified"
    with pytest.raises(admission.OrderNotSent, match="ACCOUNT_NOT_RECONCILED"):
        await svc.place_order(kite, order(tag="UNVERIFIED"), "exit", priority="reduction")
    assert len(kite.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", [False, True])
async def test_bracket_stop_waits_only_for_unknown_claim(factory, started_kite_writer, monkeypatch, blocked):
    from unittest.mock import Mock

    from backend.broker_api.orders import bracket_runtime

    alerts = Mock()
    monkeypatch.setattr(bracket_runtime, "alert_owner_nowait", alerts)
    store = bracket_runtime.BracketRuntimeStore(factory)
    kite = Kite(factory)
    svc = service.OrdersService()
    blocker = claim(factory, tag="ENTRYTAG", state="unknown" if blocked else "placed",
                    broker_order_id=None if blocked else "ENTRY")
    with factory.begin() as db:
        db.execute(text("DELETE FROM bracket_actions"))
        db.execute(text("DELETE FROM bracket_intents"))
        bracket = store.create_bracket_intent(
            db, strategy_run_id="RUN", account_id=ACCOUNT,
            config={"entry": {"broker_order_id": "ENTRY", "quantity": 10}, "stoploss": {"quantity": 10}},
        )
        bracket_id = bracket["bracket_intent_id"]
        store.update_bracket_status(db, bracket_intent_id=bracket_id, status="arming_exits" if blocked else "entry_working")
        if blocked:
            action = store.enqueue_action(db, bracket_intent_id=bracket_id, strategy_run_id="RUN",
                                          account_id=ACCOUNT, action_type="place_stoploss")
        else:
            db.execute(text("""
                INSERT INTO live_order_intents (
                    intent_id, client_order_ref, broker_order_id, account_id, strategy_run_id,
                    strategy_family, strategy_name, entry_surface, status, bracket_intent_id
                ) VALUES ('bracket-entry-test', 'ENTRYTAG', 'ENTRY', :account, 'RUN',
                          'indicator_strategy', 'test', 'worker_bracket', 'placed', :bracket)
            """), {"account": ACCOUNT, "bracket": bracket_id})
    if not blocked:
        runtime = order_runtime.CanonicalOrderEventRuntime()
        await runtime.ingest_order_book(ACCOUNT, [snapshot("ENTRY", "ENTRYTAG")])
        await runtime.process_pending_events()
        assert read_claim(factory, blocker)["state"] == "terminal"
        assert read_claim(factory, blocker)["fills_accounted_quantity"] == 0
    attempts = []

    async def place(**kwargs):
        tag = kwargs["payload"]["client_order_ref"]
        attempts.append((kwargs["idempotency_key"], tag))
        result = await svc.place_order(kite, order(tag=tag, transaction_type="SELL"), "stop",
                                       purpose="other", priority="reduction")
        return {"order_id": result.order_id}

    async def run():
        await bracket_runtime.run_bracket_executor_once(store=store, place_order_fn=place, cancel_order_fn=AsyncMock())

    def due(*, aged=False):
        with factory.begin() as db:
            db.execute(text("UPDATE bracket_actions SET next_attempt_at=NOW(), "
                            "created_at=CASE WHEN :aged THEN NOW()-interval '31 seconds' ELSE created_at END"),
                       {"aged": aged})

    await run()
    if blocked:
        for count, delay in enumerate((1, 2, 5, 10, 10), 1):
            with factory() as db:
                action_row = store.get_action(db, action_id=action["action_id"])
            assert action_row["status"] == "pending"
            assert action_row["error"]["not_sent"] is True
            assert action_row["attempt_count"] == count
            assert (action_row["next_attempt_at"] - action_row["updated_at"]).total_seconds() == pytest.approx(delay, abs=0.2)
            if count < 5:
                due(aged=True)
                await run()
        assert not kite.calls
        alerts.assert_called_once()
        kite.orders = lambda: []
        await asyncio.to_thread(
            admission.resolve_claim, factory, kite, blocker, actor="app:admin",
            outcome="never_created", reason="Checked submission", evidence="Fake broker submission log",
        )
        due()
        await run()
        alerts.assert_called_once()
    else:
        alerts.assert_not_called()
    assert len(kite.calls) == 1
    assert len({key for key, _ in attempts}) == len({tag for _, tag in attempts}) == len(attempts)
    await run()
    assert len(kite.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("proof,claim_state,retry,mixed", [
    (True, None, True, False), (True, "not_sent", True, False),
    (False, None, False, False), (True, "unknown", False, False),
    (True, None, True, True),
])
async def test_option_stage_retries_only_with_durable_proof(factory, proof, claim_state, retry, mixed):
    from backend.options.protection.staged_exit import StagedStructureExit

    tag = uuid4().hex[:16]
    if claim_state:
        claim(factory, state=claim_state, tag=tag)
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO live_order_intents
                (intent_id, client_order_ref, account_id, strategy_run_id, strategy_family,
                 strategy_name, execution_mode, entry_surface, status, error_json)
            VALUES (:intent, :tag, :account, 'run', 'options_strategy', 'options', 'live',
                    'hosted_option_protection', 'failed', jsonb_build_object('not_sent', CAST(:proof AS boolean)))
        """), {"intent": f"lint_{tag}", "tag": tag, "account": ACCOUNT, "proof": proof})
    placed = AsyncMock(return_value={"legs": [{"index": 0, "order_id": "SECOND"}]})
    stage = {"state": "unknown", "stage_digest": "first", "attempt": 1,
             "lease_until": datetime.now(timezone.utc).isoformat(), "account_id": ACCOUNT,
             "legs": [{"client_order_ref": tag, "tradingsymbol": "ITC", "transaction_type": "BUY",
                       "exchange": "NSE", "product": "MIS", "quantity": 10}]}
    planned = [{key: value for key, value in stage["legs"][0].items() if key != "client_order_ref"}]
    if mixed:
        accepted = {**planned[0], "tradingsymbol": "ACCEPTED"}
        stage["legs"].insert(0, {**accepted, "client_order_ref": "ACCEPTED", "order_id": "FIRST"})
        planned.insert(0, accepted)
    run = SimpleNamespace(strategy_run_id="option-run", orders=[stage], status="entered", metadata={}, trades=[])
    store = SimpleNamespace(get_run=lambda _: run, claim_stage=lambda *args, **kwargs: (True, None))
    engine = StagedStructureExit(session_factory=factory, run_store=store, place_orders=placed)
    engine.resolve_run_for_worker_run = lambda **_: (run, {})
    engine.reconcile_own_fills = lambda _: {}
    engine.plan_exit = lambda _: (planned, {})
    engine.run_is_flat = lambda _: False
    engine.known_run_legs = lambda _: [{"tradingsymbol": "ITC", "leg_id": "short"}]
    engine._record_stage = lambda _, record: run.orders.append(record)
    await engine.submit(worker_run={"strategy_run_id": "run", "account_scope": ACCOUNT}, trigger={"status": "triggered"})
    assert placed.await_count == int(retry)
    if retry:
        sent = placed.await_args.kwargs["legs"]
        assert [leg["tradingsymbol"] for leg in sent] == ["ITC"]
        assert sent[0]["client_order_ref"] != tag
        assert run.orders[-1]["state"] == "submitted"


@pytest.mark.asyncio
async def test_stale_recovery_includes_claim_without_heartbeat_but_skips_protected_worker(factory):
    # This production query uses PostgreSQL JSON booleans and interval arithmetic.
    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository

    claimed, protected = (f"run-{uuid4().hex}" for _ in range(2))
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO algo_worker_runs
                (strategy_run_id, token_id, template_id, account_scope, execution_mode, status,
                 worker_session_nonce, worker_session_claimed_at, last_heartbeat_at, runtime_state_json)
            VALUES (:claimed, 'worker', 'test', :account, 'paper', 'open', 'nonce-1',
                    NOW() - INTERVAL '1 day', NULL, '{}'),
                   (:protected, 'worker', 'test', :account, 'live', 'open', 'nonce-2',
                    NOW() - INTERVAL '1 day', NOW() - INTERVAL '1 day',
                    '{"backend_protection": {"enabled": true, "operations": {"exit_on_worker_stale": true}}}')
        """), {"claimed": claimed, "protected": protected, "account": ACCOUNT})
    rows = await SqlAlchemyAlgoWorkerRepository(factory).list_stale_recovery_runs()
    assert {row["strategy_run_id"] for row in rows} & {claimed, protected} == {claimed}


@pytest.mark.asyncio
async def test_exiting_worker_recovery_sends_only_refused_leg(factory, monkeypatch):
    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository, WorkerToken
    from backend.api.routers import worker_execution
    from backend.api.schemas.worker import WorkerExitRequest
    from backend.api.services.runtime_recovery import build_worker_runtime_recovery_service

    run_id = f"run-{uuid4().hex}"
    token = WorkerToken("worker", "worker", ACCOUNT, ["live"], ["runs:exit"], [])
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO algo_worker_runs (strategy_run_id, token_id, template_id, account_scope, execution_mode, metadata_json)
            VALUES (:run, 'worker', 'test', :account, 'live',
                    '{"strategy_family":"indicator_strategy","strategy_name":"test"}')
        """), {"run": run_id, "account": ACCOUNT})
    legs = [
        {"instrument_token": i, "exchange": "NSE", "tradingsymbol": symbol, "product": "MIS",
         "net_quantity": 1, "broker_net_quantity": 1}
        for i, symbol in enumerate(("ACCEPTED", "REFUSED", "AMBIGUOUS"), 1)
    ]
    monkeypatch.setattr(worker_execution, "_load_live_kite_for_account", lambda _: Kite(factory))
    monkeypatch.setattr(worker_execution, "_refresh_live_account_state", AsyncMock(return_value={}))
    monkeypatch.setattr(worker_execution, "_live_run_legs", AsyncMock(return_value=legs))
    repo = SqlAlchemyAlgoWorkerRepository(factory)
    place = AsyncMock(side_effect=[
        SimpleNamespace(model_dump=lambda **_: {
            "status": "partial", "results": [
                {"index": 0, "order_id": "first", "status": "success"},
                {"index": 1, "status": "failed", "not_sent": True},
                {"index": 2, "status": "failed", "not_sent": False},
            ],
        }),
        SimpleNamespace(model_dump=lambda **_: {
            "status": "success", "results": [{"index": 0, "order_id": "second", "status": "success"}],
        }),
    ])
    app = SimpleNamespace(state=SimpleNamespace(algo_worker_repository=repo, strategies_session_factory=factory,
                                                algo_worker_orders_service=SimpleNamespace(place_basket=place)))
    request = SimpleNamespace(app=app, headers={})
    await worker_execution._exit_live_worker_run(request=request, token=token, run=await repo.get_run(run_id),
                                                  payload=WorkerExitRequest(reason="test"))
    recovery = build_worker_runtime_recovery_service(app, stale_action_seconds=10, claimed_without_heartbeat_seconds=10)
    recovery.live_flatness_loader = AsyncMock(return_value={"account_flat": False})
    recovery.active_basket_loader = lambda _: False
    passes = await asyncio.gather(recovery.recover_exiting_runs_once(), recovery.recover_exiting_runs_once())
    assert all(result["errored"] == 0 for result in passes)
    assert [[row.tradingsymbol for row in args.args[1].orders] for args in place.await_args_list] == [
        ["ACCEPTED", "REFUSED", "AMBIGUOUS"], ["REFUSED"],
    ]
    assert place.await_args_list[0].kwargs["idempotency_key"] != place.await_args_list[1].kwargs["idempotency_key"]
    await worker_execution._exit_live_worker_run(request=request, token=token, run=await repo.get_run(run_id),
                                                  payload=WorkerExitRequest(reason="different key", idempotency_key="again"))
    assert place.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["cancelled", "rejected", "unknown", "crash", "exhausted"])
async def test_worker_exit_can_restart_only_from_finished_claims(factory, monkeypatch, outcome):
    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository, WorkerToken
    from backend.api.routers import worker_execution
    from backend.api.schemas.worker import WorkerExitRequest
    from backend.api.services.runtime_recovery import build_worker_runtime_recovery_service

    run_id = f"restart-{uuid4().hex}"
    token = WorkerToken("worker", "worker", ACCOUNT, ["live"], ["runs:exit"], [])
    with factory.begin() as db:
        db.execute(text("DELETE FROM algo_worker_runs WHERE strategy_run_id LIKE 'restart-%'"))
        db.execute(text("""
            INSERT INTO algo_worker_runs (strategy_run_id, token_id, template_id, account_scope, execution_mode, metadata_json)
            VALUES (:run, 'worker', 'test', :account, 'live',
                    '{"strategy_family":"indicator_strategy","strategy_name":"test"}')
        """), {"run": run_id, "account": ACCOUNT})
    leg = {"instrument_token": 408065, "exchange": "NSE", "tradingsymbol": "ITC", "product": "MIS",
           "net_quantity": 10, "broker_net_quantity": 10}
    monkeypatch.setattr(worker_execution, "_load_live_kite_for_account", lambda _: Kite(factory))
    monkeypatch.setattr(worker_execution, "_refresh_live_account_state", AsyncMock(return_value={}))
    monkeypatch.setattr(worker_execution, "_live_run_legs", AsyncMock(side_effect=lambda *_: [dict(leg)]))
    repo = SqlAlchemyAlgoWorkerRepository(factory)
    alert = Mock()
    monkeypatch.setattr("backend.platform.owner_alerts.alert_owner_nowait", alert)
    tags = []

    async def place(_kite, req, _corr, **kwargs):
        if outcome == "crash":
            raise RuntimeError("crash before intent")
        tag = (req.orders[0].attribution or {}).get("client_order_ref") or uuid4().hex[:12]
        tags.append(tag)
        oid = f"BROKER-{len(tags)}" if outcome != "rejected" else None
        with factory.begin() as db:
            cid = admission.claim_write(db, **COORD, side="SELL", quantity=req.orders[0].quantity,
                                        purpose="other", client_order_ref=tag, source="test")
            state = {"cancelled": "terminal", "exhausted": "terminal", "rejected": "rejected", "unknown": "unknown"}[outcome]
            filled = 6 if outcome == "cancelled" and len(tags) == 1 else 0
            admission.mark_claim(db, cid, state=state, broker_order_id=oid, filled_quantity=filled,
                                 fills_accounted_quantity=filled, broker_status="CANCELLED" if state == "terminal" else None)
        return SimpleNamespace(model_dump=lambda **_: {"status": "success" if oid else "failed", "results": [
            {"index": 0, "order_id": oid, "status": "success" if oid else "failed"},
        ]})

    orders = AsyncMock(side_effect=place)
    app = SimpleNamespace(state=SimpleNamespace(algo_worker_repository=repo, strategies_session_factory=factory,
                                                algo_worker_orders_service=SimpleNamespace(place_basket=orders)))
    request = SimpleNamespace(app=app, headers={})

    async def manual():
        return await worker_execution._exit_live_worker_run(request=request, token=token, run=await repo.get_run(run_id),
                                                             payload=WorkerExitRequest(reason="test"))

    if outcome == "crash":
        with pytest.raises(RuntimeError, match="crash before intent"):
            await manual()
    else:
        await manual()
    if outcome == "cancelled":
        leg.update(net_quantity=4, broker_net_quantity=4)
    rec = build_worker_runtime_recovery_service(app, stale_action_seconds=10, claimed_without_heartbeat_seconds=10)
    rec.live_flatness_loader = AsyncMock(return_value={"is_flat": False})
    rec.active_basket_loader = lambda _: False
    for _ in range(4 if outcome == "exhausted" else 1):
        await rec.recover_exiting_runs_once()
    if outcome == "cancelled":
        assert [call.args[1].orders[0].quantity for call in orders.await_args_list] == [10, 4]
    elif outcome == "exhausted":
        assert orders.await_count == 3
        assert alert.call_count == 1
    else:
        assert orders.await_count == 1
        await manual()
        assert orders.await_count == (2 if outcome == "rejected" else 1)
    if len(tags) > 1:
        assert len(set(tags)) == len(tags)
        assert len({call.kwargs["idempotency_key"] for call in orders.await_args_list}) == len(tags)



def test_entry_lane_default_and_persisted_all_closed_only_gate_entries(factory, monkeypatch):
    from backend.platform.settings import update_live_settings

    def place(purpose, ref):
        with factory.begin() as db:
            return admission.claim_write(db, **COORD, side="BUY", quantity=1, purpose=purpose,
                                         client_order_ref=ref, source="test")

    monkeypatch.delenv("HOSTED_LIVE_LANES", raising=False)
    with pytest.raises(admission.OrderNotSent, match="LIVE_LANES_CLOSED"):
        place("entry", "DEFAULT")
    monkeypatch.setenv("HOSTED_LIVE_LANES", "mis")
    with factory.begin() as db:
        assert admission.claim_write(db, **COORD, side="BUY", quantity=1, purpose="entry",
                                     client_order_ref="ENV", source="test")
        db.execute(text("DELETE FROM kite_write_claims"))
    update_live_settings({}, actor_id="owner", session_factory=factory)
    try:
        with pytest.raises(admission.OrderNotSent, match="LIVE_LANES_CLOSED"):
            place("entry", "CLOSED")
        assert place("other", "MANUAL")
        with factory.begin() as db:
            db.execute(text("DELETE FROM kite_write_claims"))
        assert place("reduction", "EXIT")
        with factory.begin() as db:
            db.execute(text("UPDATE platform_live_settings SET lanes = '[]'::jsonb"))
        with pytest.raises(admission.OrderNotSent, match="LIVE_LANES_CLOSED"):
            place("entry", "UNREADABLE")
    finally:
        with factory.begin() as db:
            db.execute(text("DELETE FROM platform_live_settings"))


@pytest.mark.asyncio
async def test_reduction_rechecks_pending_quantity_after_queue_wait(factory, started_kite_writer):
    kite = Kite(factory)

    async def changed():
        with factory.begin() as db:
            db.execute(text("UPDATE kite_write_claims SET quantity=1 WHERE client_order_ref='WAIT'"))

    with pytest.raises(service.OrderNotSent, match="EXIT_CLAIM_CHANGED"):
        await service.OrdersService().place_order(
            kite, order(tag="WAIT"), "wait", purpose="reduction", priority="reduction", before_send=changed,
        )
    assert not kite.calls
    assert read_claim(factory)["state"] == "not_sent"


def test_only_the_same_bracket_can_share_a_working_exit_claim(factory):
    from backend.broker_api.orders.bracket_runtime import BracketRuntimeStore

    store = BracketRuntimeStore(factory)
    with factory.begin() as db:
        bracket = store.create_bracket_intent(
            db, strategy_run_id="RUN", account_id=ACCOUNT, config={"stoploss": {"broker_order_id": "STOP1"}},
        )
        db.execute(text("""
            INSERT INTO live_order_intents (
                intent_id, client_order_ref, account_id, strategy_run_id,
                strategy_family, strategy_name, entry_surface, status, bracket_intent_id
            ) VALUES ('queued-target', 'TARGET1', :account, 'RUN',
                      'indicator_strategy', 'test', 'worker_bracket', 'pending', :bracket)
        """), {"account": ACCOUNT, "bracket": bracket["bracket_intent_id"]})
        terms = dict(**COORD, side="SELL", quantity=10, purpose="other", priority="reduction")
        claim_id = admission.claim_write(db, **terms, source="bracket_exit", client_order_ref="SL1")
        admission.record_accepted(db, claim_id, "STOP1")
        for source in ("worker_intent", "bracket_exit"):
            with pytest.raises(admission.CoordinateWorking):
                admission.claim_write(db, **terms, source=source, client_order_ref="NOTSIBLING")
        assert admission.claim_write(db, **terms, source="bracket_exit", client_order_ref="TARGET1")
