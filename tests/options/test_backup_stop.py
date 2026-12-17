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
                self.alerts[uuid] = {"uuid": uuid, "status": "enabled", **params}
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
