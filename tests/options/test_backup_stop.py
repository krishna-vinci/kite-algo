from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api.services.protection_runtime import WorkerProtectionRuntime
from backend.options.execution.durable_store import DurableOptionRunStore
from backend.options.execution.models import OptionRunCreateRequest
from backend.options.protection import backup_stop
from backend.strategies.live_lane_ledger import LiveLaneLedger


SHORT = "NIFTY30OCT25000CE"
HEDGE = "NIFTY30OCT25500CE"


class FakeAlertNotFound(Exception):
    code = 404


class FakeAlertKite:
    def __init__(self):
        self._routes = {}
        self.alerts = {}
        self.events = []
        self.history = {}
        self.fail_delete = False
        self.lose_create_reply = False

    def positions(self):
        return {"net": []}

    def orders(self):
        return []

    def trades(self):
        return []

    def _request(self, route, method, *, params=None, url_args=None):
        self.events.append((method, self._routes[route], params or url_args))
        if route == "backup_stop.alerts":
            if method == "GET":
                return list(self.alerts.values())
            if method == "POST":
                uuid = f"alert-{len(self.alerts) + 1}"
                self.alerts[uuid] = {"uuid": uuid, "status": "enabled", "user_id": "fake", "alert_count": 0, **params}
                if self.lose_create_reply:
                    raise OSError("Kite created the alert but the reply was lost")
                return self.alerts[uuid]
            if self.fail_delete:
                raise OSError("Kite unavailable")
            self.alerts.pop(params["uuid"], None)
            return {}
        uuid = url_args["uuid"]
        if route == "backup_stop.history":
            return self.history.get(uuid, [])
        if uuid not in self.alerts:
            raise FakeAlertNotFound()
        return self.alerts[uuid]


def seed_fake_alert(kite, factory, run_id, symbol=SHORT):
    kite.alerts["alert-1"] = {"uuid": "alert-1", "status": "enabled"}
    with factory.begin() as db:
        db.execute(text("""
            UPDATE public.option_run_states SET metadata = metadata || CAST(:metadata AS jsonb)
            WHERE strategy_run_id = :run_id
        """), {"run_id": run_id, "metadata": json.dumps({
            "backup_stops": {"short": {"uuid": "alert-1", "tradingsymbol": symbol}},
        })})


@pytest.fixture
def factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def attach(connection, _record):
        connection.executescript("""
            ATTACH DATABASE ':memory:' AS public;
            CREATE TABLE public.option_run_states (
                strategy_run_id TEXT PRIMARY KEY, strategy_name TEXT, product TEXT, status TEXT,
                legs TEXT, protection TEXT, metadata TEXT, orders TEXT, trades TEXT,
                completed_legs TEXT, failed_legs TEXT, pending_legs TEXT, updated_at TIMESTAMP
            );
        """)

    yield sessionmaker(bind=engine)
    engine.dispose()


def _run(store, *, run_id="opt_run_backup", environment="live", quantity=75):
    legs = [
        {"leg_id": "short", "tradingsymbol": SHORT, "transaction_type": "SELL", "instrument_token": 42},
        {"leg_id": "hedge", "tradingsymbol": HEDGE, "transaction_type": "BUY", "instrument_token": 43},
    ]
    created = store.create_run(OptionRunCreateRequest(
        strategy_run_id=run_id, strategy_name="spread", product="NRML",
        legs=[{**leg, "exchange": "NFO", "product": "NRML", "quantity": 75, "lot_size": 25} for leg in legs],
        metadata={"execution_environment": environment, "account_id": "kite:fake", "strategy_id": "one",
                  "backup_stops": {"short": {"uuid": "caller-supplied"}}},
    ))
    created.status = "entering"
    created.trades = [
        {"leg_id": "hedge", "transaction_type": "BUY", "quantity": 75, "price": 50},
        {"leg_id": "short", "transaction_type": "SELL", "quantity": quantity, "price": 101.023},
    ]
    return store.save_run(created)


@pytest.fixture
def kite(monkeypatch):
    monkeypatch.setattr(backup_stop, "alert_owner_nowait", Mock())
    broker = FakeAlertKite()
    monkeypatch.setattr(backup_stop, "_kite_for_account", lambda _account: broker)
    return broker


def _enter(factory, store, run):
    return LiveLaneLedger(session_factory=factory, option_runs=store)._advance_option_run(run)


def test_flag_off_has_no_alert_calls_on_entry_exit_or_sweep(monkeypatch, factory, kite):
    monkeypatch.delenv("OPTION_BACKUP_STOP_ENABLED", raising=False)
    store = DurableOptionRunStore(session_factory=factory)
    run = _run(store)
    assert _enter(factory, store, run) == "entered"
    assert backup_stop.cancel_backup_stops(run.strategy_run_id, kite, session_factory=factory)
    assert "backup_stops" not in store.get_run(run.strategy_run_id).metadata

    asyncio.run(_runtime(factory).evaluate_once())
    assert kite.events == []


def _runtime(factory):
    return WorkerProtectionRuntime(
        repo=SimpleNamespace(session_factory=factory, list_protection_enabled_runs=AsyncMock(return_value=[])),
        pnl_loader=AsyncMock(), exit_submitter=AsyncMock(),
    )


def _legacy(factory, kite, **fields):
    store = DurableOptionRunStore(session_factory=factory)
    run = _run(store)
    assert _enter(factory, store, run) == "entered"
    kite.alerts["a"] = {"name": "legacy", "uuid": "a", "status": "enabled"}
    stop = {"uuid": "a", "name": "legacy", "tradingsymbol": SHORT, "quantity": 75, **fields}
    with factory.begin() as db:
        db.execute(text("""UPDATE public.option_run_states
            SET metadata = json_set(metadata, '$.backup_stops', json(:stops))"""),
            {"stops": json.dumps({"short": stop})})
    return store, run.strategy_run_id


def test_only_exact_directional_index_stop_previews_an_unarmed_short_basket(monkeypatch, factory, kite):
    monkeypatch.setenv("OPTION_BACKUP_STOP_ENABLED", "true")
    store = DurableOptionRunStore(session_factory=factory)
    run = _run(store)
    assert _enter(factory, store, run) == "entered"
    run = store.get_run(run.strategy_run_id)
    rule = {"metric": "index_ltp", "operator": "gte", "threshold": 25100, "role": "hard_stop"}
    run.protection = {"underlying": "NIFTY", "structure_digest": "digest", "rules": [rule]}
    for leg in run.legs:
        leg["option_type"] = "CE"
    assert backup_stop.index_backup_intent(run) is None
    run.legs = run.legs[:1]
    run.trades = [trade for trade in run.trades if trade["leg_id"] == "short"]
    assert backup_stop.index_backup_intent(run) is None  # original completed structure still has two legs
    run.completed_legs = ["short"]
    preview = backup_stop.index_backup_intent(run)
    assert (preview["lhs_tradingsymbol"], preview["operator"], preview["rhs_constant"]) == ("NIFTY 50", ">=", 25100)
    item, = preview["basket"]["items"]
    assert item["params"] == {"transaction_type": "BUY", "product": "NRML", "order_type": "MARKET",
                              "validity": "DAY", "quantity": 75, "price": 0,
                              "market_protection": -1, "variety": "regular"}
    store.save_run(run)
    backup_stop.place_backup_stops(run, kite, session_factory=factory)
    assert not kite.events and not store.get_run(run.strategy_run_id).metadata.get("backup_stops")
    backup_stop.alert_owner_nowait.assert_called_once()
    rule["metric"] = "strategy_mtm"
    assert backup_stop.index_backup_intent(run) is None
    rule["metric"] = "index_ltp"
    run.trades[0]["quantity"] = 25
    assert backup_stop.index_backup_intent(run) is None


@pytest.mark.asyncio
async def test_disabled_legacy_disarm_retries_and_preserves_retirement(monkeypatch, factory, kite):
    monkeypatch.delenv("OPTION_BACKUP_STOP_ENABLED", raising=False)
    store, run_id = _legacy(factory, kite, uuid=None)
    stale = store.get_run(run_id)
    await _runtime(factory).evaluate_once()
    assert kite.alerts and store.get_run(run_id).metadata["backup_stops"]["short"]["uuid"] == "a"
    kite.fail_delete = True
    assert not backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory)
    kite.fail_delete = False
    await _runtime(factory).evaluate_once()
    store.save_run(stale)
    assert store.get_run(run_id).metadata["backup_stops"]["short"]["verified_retired_at"]
    assert not kite.alerts and not backup_stop.backup_stop_exit_candidates(factory)
    kite.events.clear()
    await _runtime(factory).evaluate_once()
    assert not kite.events


@pytest.mark.asyncio
async def test_independent_trigger_scan_never_infers_a_fill_from_flatness(factory, kite):
    store, run_id = _legacy(factory, kite, cancelled=True)
    kite.history["a"] = [{"triggered_at": "fake"}]
    kite.orders = Mock(return_value=[])
    assert (await _runtime(factory).evaluate_once())["errors"] == 1
    run = store.get_run(run_id)
    assert run.metadata["backup_stop_exit_started"] and run.metadata["backup_stops"]["short"]["triggered"]
    assert SHORT in backup_stop.alert_owner_nowait.call_args.kwargs["message"]
    assert not backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory)
    assert kite.orders.call_count == 2
    assert backup_stop.backup_stop_exit_candidates(factory) == [run_id]


@pytest.mark.parametrize("fault", ["missing", "history", "ambiguous", "resting", "fill", "positions", "race"])
def test_uncertain_legacy_evidence_blocks_new_buy(factory, kite, fault):
    store, run_id = _legacy(factory, kite, uuid=None if fault == "ambiguous" else "a")
    if fault == "missing":
        kite.alerts.clear()
    elif fault == "history":
        kite.history["a"] = None
    elif fault == "ambiguous":
        kite.alerts["b"] = {**kite.alerts["a"], "uuid": "b"}
    elif fault == "positions":
        kite.positions = lambda: {}
    elif fault == "race":
        kite.history = Mock()
        kite.history.get.side_effect = [[], [{"triggered_at": "during delete"}]]
    else:
        activity = [{"tradingsymbol": SHORT, "transaction_type": "BUY", "order_type": "LIMIT", "status": "OPEN"}]
        setattr(kite, "orders" if fault == "resting" else "trades", lambda: activity)
    assert not backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory)
    assert backup_stop.backup_pending(store.get_run(run_id))
    assert backup_stop.backup_stop_exit_candidates(factory, account_id="kite:fake") == [run_id]
    if fault in {"resting", "fill"}:
        kite.orders = kite.trades = lambda: []
        assert not backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory)
        assert store.get_run(run_id).metadata["backup_stops"]["short"]["ambiguous_activity_at"]


def test_unavailable_snapshot_after_verified_deletion_retries_without_another_delete(factory, kite):
    store, run_id = _legacy(factory, kite)
    kite.positions = Mock(side_effect=[OSError("timeout"), {"net": []}])
    assert not backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory)
    with factory() as db:
        assert backup_stop.backup_increase_blocker(db, strategy_id="one", account_id="kite:fake")["option_run_id"] == run_id
        assert not backup_stop.backup_increase_blocker(db, strategy_id="other", account_id="kite:fake")
    assert backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory)
    assert not backup_stop.backup_pending(store.get_run(run_id))
    with factory() as db:
        assert not backup_stop.backup_increase_blocker(db, strategy_id="one", account_id="kite:fake")
    assert sum(method == "DELETE" for method, _, _ in kite.events) == 1


def test_index_preview_refuses_mixed_direction_and_never_splits_a_large_basket(factory):
    store = DurableOptionRunStore(session_factory=factory)
    run = _run(store)
    run.status = "entered"
    run.protection = {"underlying": "NIFTY", "structure_digest": "digest", "rules": [
        {"metric": "index_ltp", "operator": "lte", "threshold": 25100, "role": "hard_stop"}]}
    run.legs, run.trades, run.completed_legs = [], [], []

    def add(index, side, kind):
        leg_id = str(index)
        run.legs.append(dict(leg_id=leg_id, instrument_token=index, quantity=75, lot_size=25,
                             transaction_type=side, tradingsymbol=f"NIFTY30OCT{25000 + 50 * index}{kind}",
                             option_type=kind, exchange="NFO", product="NRML"))
        run.trades.append(dict(leg_id=leg_id, transaction_type=side, quantity=75))
        run.completed_legs.append(leg_id)

    add(1, "BUY", "CE")
    add(2, "SELL", "PE")
    add(3, "SELL", "PE")
    preview = backup_stop.index_backup_intent(run)
    assert preview["operator"] == "<=" and len(preview["basket"]["items"]) == 2
    add(4, "SELL", "CE")
    assert not backup_stop.index_backup_intent(run)
    run.legs[-1].update(option_type="PE", tradingsymbol="NIFTY30OCT24900PE")
    for index in range(5, 23):
        add(index, "SELL", "PE")
    assert not backup_stop.index_backup_intent(run)


def test_unverified_legacy_activity_cannot_expire_out_of_the_daily_book(factory, kite, monkeypatch):
    store, run_id = _legacy(factory, kite)
    clock = Mock(return_value="2026-12-17T18:29:59+00:00")
    monkeypatch.setattr(backup_stop, "_now", clock)
    kite.orders = Mock(side_effect=[OSError("history unavailable"), []])
    assert not backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory)
    clock.return_value = "2026-12-17T18:30:01+00:00"
    assert not backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory)
    assert backup_stop.backup_pending(store.get_run(run_id))


@pytest.fixture
def qualified_basket(factory, kite, monkeypatch):
    """The fake venue provides an exhaustive child receipt missing from raw Kite."""
    from backend.options.protection import backup_basket
    from backend.strategies.account_truth import AccountTruthStore

    monkeypatch.setenv("OPTION_BACKUP_STOP_ENABLED", "1")
    store = DurableOptionRunStore(session_factory=factory)
    run = _run(store)
    run.status = "entered"
    run.protection = {"underlying": "NIFTY", "structure_digest": "digest", "rules": [
        {"metric": "index_ltp", "operator": "gte", "threshold": 25100, "role": "hard_stop"}]}
    run.legs[0]["option_type"] = "CE"
    run.legs[1].update(option_type="PE", tradingsymbol="NIFTY30OCT24500PE")
    run.legs.append(dict(run.legs[0], leg_id="other", tradingsymbol="NIFTY30OCT25500CE", instrument_token=44))
    run.completed_legs = [leg["leg_id"] for leg in run.legs]
    run.trades.append(dict(run.trades[1], leg_id="other"))
    run = store.save_run(run)
    monkeypatch.setattr(backup_basket.OptionProtectionOwnerStore, "read", lambda *_a, **_kw: {
        "state": "active", "action_state": "none", "account_id": "kite:fake", "strategy_id": "one",
        "execution_environment": "live", "owner_run_id": "worker", "policy": run.protection,
    })
    monkeypatch.setattr(AccountTruthStore, "verify_option_residual", lambda *_a, **_kw: None)
    monkeypatch.setattr(backup_stop.KiteAlerts, "verified_child_ids",
                        lambda self, uuid, history, intent: history[0]["confirmed_orders"])
    kite.get_gtts = lambda: []
    kite.book = [dict(exchange=leg["exchange"], tradingsymbol=leg["tradingsymbol"], product=leg["product"],
                      instrument_token=leg["instrument_token"], quantity=75 if leg["transaction_type"] == "BUY" else -75,
                      day_buy_quantity=75 if leg["transaction_type"] == "BUY" else 0,
                      day_sell_quantity=75 if leg["transaction_type"] == "SELL" else 0) for leg in run.legs]
    kite.positions = lambda: {"net": kite.book}
    with factory.begin() as db:
        db.connection().connection.driver_connection.executescript("""
            CREATE TABLE public.order_state_projection (
                account_id TEXT, order_id TEXT, latest_status TEXT, terminal INT, last_seen_filled_quantity INT,
                dirty_for_trade_sync INT, needs_reconcile INT, transaction_type TEXT, exchange TEXT,
                tradingsymbol TEXT, product TEXT, instrument_token INT);
            CREATE TABLE public.order_trade_fills (
                account_id TEXT, order_id TEXT, trade_id TEXT, price REAL, quantity INT, fill_timestamp INT,
                transaction_type TEXT, exchange TEXT, tradingsymbol TEXT, product TEXT, instrument_token INT);
            CREATE TABLE public.worker_live_execution_links (
                account_id TEXT, broker_order_id TEXT, strategy_run_id TEXT, basket_execution_id TEXT,
                trade_id TEXT, UNIQUE(account_id,broker_order_id));
        """)
    return store, run


def test_failed_recheck_before_post_leaves_exit_clear(qualified_basket, kite, factory):
    store, run = qualified_basket
    kite.positions = Mock(side_effect=[{"net": kite.book}, OSError("rate limited")])
    backup_stop.place_backup_stops(run, kite, session_factory=factory)
    current = store.get_run(run.strategy_run_id)
    assert current.metadata["backup_stops"]["structure"]["state"] == "not_sent"
    assert not backup_stop.backup_pending(current)
    assert backup_stop.cancel_backup_stops(run.strategy_run_id, kite, session_factory=factory)
    assert not any(method == "POST" for method, _, _ in kite.events)


def test_basket_delete_reply_after_midnight_cannot_use_the_new_daily_book(qualified_basket, kite, factory, monkeypatch):
    store, run = qualified_basket
    backup_stop.place_backup_stops(run, kite, session_factory=factory)
    clock = Mock(return_value="2026-12-17T18:29:59+00:00")
    monkeypatch.setattr(backup_stop, "_now", clock)
    delete = backup_stop.KiteAlerts.delete

    def late_reply(client, uuid):
        delete(client, uuid)
        clock.return_value = "2026-12-17T18:30:01+00:00"

    monkeypatch.setattr(backup_stop.KiteAlerts, "delete", late_reply)
    assert not backup_stop.cancel_backup_stops(run.strategy_run_id, kite, session_factory=factory)
    assert not backup_stop.cancel_backup_stops(run.strategy_run_id, kite, session_factory=factory)
    assert backup_stop.backup_pending(store.get_run(run.strategy_run_id))


def test_enabled_trigger_disarmed_despite_lost_reply(qualified_basket, kite, factory, monkeypatch):
    store, run = qualified_basket
    run_id = run.strategy_run_id
    backup_stop.place_backup_stops(run, kite, session_factory=factory)
    kite.history["alert-1"] = [{"confirmed_orders": {"a": "short", "b": "other"}}]
    delete = backup_stop.KiteAlerts.delete

    def lost_reply(client, uuid):
        assert backup_stop.backup_triggered(store.get_run(run_id))
        delete(client, uuid)
        raise OSError("delete response lost")

    monkeypatch.setattr(backup_stop.KiteAlerts, "delete", lost_reply)
    assert not backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory, monitor_only=True)
    assert not kite.alerts
    assert not backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory)
    current = store.get_run(run_id)
    assert backup_stop.backup_pending(current) and backup_stop.backup_triggered(current)
    assert current.metadata["backup_stops"]["structure"]["children"] == {"a": "short", "b": "other"}
    assert sum(method == "DELETE" for method, _, _ in kite.events) == 1


def test_one_qualified_basket_survives_lost_create_and_disable(qualified_basket, kite, factory, monkeypatch):
    store, run = qualified_basket
    kite.lose_create_reply = True
    backup_stop.place_backup_stops(run, kite, session_factory=factory)
    assert backup_stop.backup_pending(store.get_run(run.strategy_run_id))
    backup_stop.place_backup_stops(run, kite, session_factory=factory)
    assert backup_stop.cancel_backup_stops(run.strategy_run_id, kite, session_factory=factory, monitor_only=True)
    stop = store.get_run(run.strategy_run_id).metadata["backup_stops"]["structure"]
    assert stop["uuid"] == "alert-1" and stop["state"] == "armed"
    (payload,) = [body for method, _, body in kite.events if method == "POST"]
    assert payload["lhs_exchange"] == "INDICES"
    items = json.loads(payload["basket"])["items"]
    assert [item["tradingsymbol"] for item in items] == [SHORT, HEDGE]
    assert all(item["params"]["transaction_type"] == "BUY" and item["params"]["market_protection"] == -1
               for item in items)
    monkeypatch.delenv("OPTION_BACKUP_STOP_ENABLED")
    assert backup_stop.cancel_backup_stops(run.strategy_run_id, kite, session_factory=factory, monitor_only=True)
    assert not kite.alerts and not backup_stop.backup_pending(store.get_run(run.strategy_run_id))


@pytest.mark.parametrize("fault", ["quantity", "direction", "duplicate", "unknown_child", "order_count"])
def test_unverified_basket_never_unblocks_exit(qualified_basket, kite, factory, fault):
    store, run = qualified_basket
    backup_stop.place_backup_stops(run, kite, session_factory=factory)
    alert = kite.alerts["alert-1"]
    if fault == "quantity":
        basket = json.loads(alert["basket"])
        basket["items"][0]["params"]["quantity"] = 50
        alert["basket"] = basket
    if fault == "direction":
        alert["operator"] = "<="
    if fault == "duplicate":
        kite.alerts["b"] = {**alert, "uuid": "b"}
        with factory.begin() as db:
            db.execute(text("UPDATE public.option_run_states SET metadata=json_remove(metadata,'$.backup_stops.structure.uuid')"))
    if fault == "unknown_child":
        kite.history["alert-1"] = [{"confirmed_orders": {"a": "short"}}]
        alert.update(status="disabled")
    if fault == "order_count":
        alert.update(status="disabled", alert_count=1)
    assert not backup_stop.cancel_backup_stops(run.strategy_run_id, kite, session_factory=factory)
    assert backup_stop.backup_pending(store.get_run(run.strategy_run_id))
    assert not any(method == "DELETE" for method, _, _ in kite.events)


@pytest.mark.asyncio
async def test_triggered_basket_waits_for_limit_and_ingestion_then_drives_full_exit(
    qualified_basket, kite, factory, monkeypatch,
):
    from datetime import datetime, timezone
    from backend.options.protection.staged_exit import StagedStructureExit

    store, run = qualified_basket
    run_id = run.strategy_run_id
    backup_stop.place_backup_stops(run, kite, session_factory=factory)
    kite.alerts["alert-1"].update(status="disabled", alert_count=1)
    kite.history["alert-1"] = [{"confirmed_orders": {"a": "short", "b": "other"}}]
    orders = [dict(row, order_id=oid, status="COMPLETE" if oid == "a" else "OPEN", transaction_type="BUY",
                   quantity=75, filled_quantity=75 if oid == "a" else 0,
                   pending_quantity=0 if oid == "a" else 75, order_type="LIMIT")
              for row, oid in zip((kite.book[0], kite.book[2]), ("a", "b"))]
    kite.orders = lambda: orders
    kite.trades = lambda: [dict(orders[0], trade_id="t1")]
    kite.book[0].update(quantity=0, day_buy_quantity=75)
    monkeypatch.delenv("OPTION_BACKUP_STOP_ENABLED")
    assert not backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory, monitor_only=True)
    stop = store.get_run(run_id).metadata["backup_stops"]["structure"]
    assert stop["working"] == ["b"] and stop["triggered_at"]
    orders[1].update(status="REJECTED", pending_quantity=0)
    assert not backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory)
    with factory.begin() as db:
        for row in orders:
            db.execute(text("""INSERT INTO public.order_state_projection VALUES
                ('kite:fake',:order_id,:status,1,:filled_quantity,0,0,'BUY','NFO',:tradingsymbol,'NRML',:instrument_token)
            """), row)
        db.execute(text("""INSERT INTO public.order_trade_fills VALUES
            ('kite:fake','a','t1',80,75,1,'BUY','NFO',:tradingsymbol,'NRML',42)"""), orders[0])
    assert backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory)
    assert backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory)
    current = store.get_run(run_id)
    assert not backup_stop.backup_pending(current) and backup_stop.backup_triggered(current)
    assert StagedStructureExit.own_open_by_leg(current) == {"short": 0, "hedge": 75, "other": -75}
    with factory() as db:
        assert backup_stop.backup_increase_blocker(db, strategy_id="one", account_id="kite:fake")
        assert db.execute(text("SELECT COUNT(*) FROM public.worker_live_execution_links")).scalar() == 2
    runtime = _runtime(factory)
    monkeypatch.setattr(runtime, "_option_run_store", lambda: store)
    runtime._claim_option_exit = AsyncMock(return_value=True)
    assert await runtime._evaluate_option_owner_run(
        {}, {}, {}, {"option_run_id": run_id}, now=datetime.now(timezone.utc))
    assert runtime._claim_option_exit.await_args.kwargs["triggered_rule"] == "option:backup_ato"
    exits, _ = StagedStructureExit(session_factory=factory).plan_exit(current)
    assert [(leg["tradingsymbol"], leg["quantity"]) for leg in exits] == [(HEDGE, 75)]
