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
        metadata={"execution_environment": environment, "account_id": "kite:fake",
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

    with factory.begin() as db:
        db.execute(text("UPDATE public.option_run_states SET status = 'exited', metadata = :metadata"), {
            "metadata": json.dumps({**run.metadata, "backup_stops": {"short": {"uuid": "leftover"}}}),
        })
    runtime = WorkerProtectionRuntime(
        repo=SimpleNamespace(session_factory=factory, list_protection_enabled_runs=AsyncMock(return_value=[])),
        pnl_loader=AsyncMock(), exit_submitter=AsyncMock(),
    )
    asyncio.run(runtime.evaluate_once())
    assert kite.events == []


def test_live_filled_short_arms_once_and_stale_lifecycle_writes_preserve_it(monkeypatch, factory, kite):
    monkeypatch.setenv("OPTION_BACKUP_STOP_ENABLED", "true")
    monkeypatch.delenv("OPTION_BACKUP_STOP_MULTIPLE", raising=False)
    store = DurableOptionRunStore(session_factory=factory)
    paper = _run(store, run_id="paper", environment="paper")
    assert _enter(factory, store, paper) == "entered"
    run = _run(store, quantity=25)
    assert _enter(factory, store, run) == "entering"
    assert kite.events == []

    run.trades[1]["price"] = 100.95
    run.trades.append({"leg_id": "short", "transaction_type": "SELL", "quantity": 50, "price": 101.06})
    store.save_run(run)
    assert _enter(factory, store, run) == "entered"
    assert _enter(factory, store, run) == "entering"  # CAS loser
    entered = store.get_run(run.strategy_run_id)
    backup_stop.place_backup_stops(entered, kite, session_factory=factory)
    run.status = "exiting"
    assert store.save_run_if_status(run, allowed_from=("entered",))
    assert store.get_run(run.strategy_run_id).metadata["backup_stops"] == entered.metadata["backup_stops"]
    stop, = entered.metadata["backup_stops"].values()
    assert (stop["uuid"], stop["tradingsymbol"], stop["quantity"], stop["trigger"]) == (
        "alert-1", SHORT, 75, 303.05,
    )
    assert stop["created_at"]
    form, = [params for method, _, params in kite.events if method == "POST"]
    assert form["lhs_tradingsymbol"] == SHORT
    assert form["lhs_exchange"] == "NFO"
    assert form["lhs_attribute"] == "LastTradedPrice"
    assert form["operator"] == ">="
    assert form["rhs_constant"] == 303.05
    item, = json.loads(form["basket"])["items"]
    assert item["tradingsymbol"] == SHORT
    assert item["params"] == {
        "transaction_type": "BUY", "product": "NRML", "order_type": "MARKET",
        "validity": "DAY", "quantity": 75, "price": 0, "market_protection": -1, "variety": "regular",
    }


@pytest.mark.asyncio
async def test_failed_cancel_retries_in_sweep_and_records_trigger(monkeypatch, factory, kite):
    monkeypatch.setenv("OPTION_BACKUP_STOP_ENABLED", "true")
    alert = Mock()
    monkeypatch.setattr(backup_stop, "alert_owner_nowait", alert)
    store = DurableOptionRunStore(session_factory=factory)
    run = _run(store)
    assert _enter(factory, store, run) == "entered"
    run_id = run.strategy_run_id
    kite.history["alert-1"] = [{"triggered_at": "now"}]
    kite.alerts["alert-1"]["status"] = "disabled"
    kite.fail_delete = True
    assert not backup_stop.cancel_backup_stops(run_id, kite, session_factory=factory)
    stop = store.get_run(run_id).metadata["backup_stops"]["short"]
    assert stop["triggered"] is True and not stop.get("cancelled")
    assert [(call.kwargs["key"], SHORT in call.kwargs["message"]) for call in alert.call_args_list] == [
        (f"option-backup-stop:triggered:{run_id}", True),
        (f"option-backup-stop:cancel:{run_id}", False),
    ]

    with factory.begin() as db:
        db.execute(text("""
            UPDATE public.option_run_states
            SET status = 'exited', metadata = json_remove(metadata, '$.backup_stop_exit_started')
        """))
    runtime = WorkerProtectionRuntime(
        repo=SimpleNamespace(session_factory=factory, list_protection_enabled_runs=AsyncMock(return_value=[])),
        pnl_loader=AsyncMock(), exit_submitter=AsyncMock(),
    )
    kite.fail_delete = False
    await runtime.evaluate_once()
    stop = store.get_run(run_id).metadata["backup_stops"]["short"]
    assert stop["cancelled"] and stop["triggered"]
    assert kite.events[-2:] == [
        ("DELETE", "/alerts", {"uuid": "alert-1"}), ("GET", "/alerts/{uuid}", {"uuid": "alert-1"}),
    ]
    kite.events.clear()
    await runtime.evaluate_once()
    assert kite.events == []
    runtime.exit_submitter.assert_not_called()


def test_ambiguous_create_keeps_entry_and_cancels_by_durable_name(monkeypatch, factory, kite):
    monkeypatch.setenv("OPTION_BACKUP_STOP_ENABLED", "true")
    alert = Mock()
    monkeypatch.setattr(backup_stop, "alert_owner_nowait", alert)
    kite.lose_create_reply = True
    store = DurableOptionRunStore(session_factory=factory)
    run = _run(store)
    assert _enter(factory, store, run) == "entered"
    assert alert.call_args.kwargs["key"] == f"option-backup-stop:create:{run.strategy_run_id}"
    entered = store.get_run(run.strategy_run_id)
    assert "uuid" not in entered.metadata["backup_stops"]["short"]
    assert backup_stop.cancel_backup_stops(run.strategy_run_id, kite, session_factory=factory)
    assert not kite.alerts
    assert store.get_run(run.strategy_run_id).metadata["backup_stops"]["short"]["uuid"] == "alert-1"
    kite.events.clear()
    backup_stop.place_backup_stops(entered, kite, session_factory=factory)
    assert not kite.events
