"""Owner kill-switch integration with fake Kite and a disposable PostgreSQL database."""

import asyncio
import os
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import text

from backend.api.services.kill_switch import KillSwitchStore
from backend.api.routers.platform import _kill_switch_service
from backend.platform.settings import read_live_settings, update_live_settings
from tests.api.test_kill_switch import CONFIRM, KILL_URL, _app, _client
from tests.execution.reduction import test_executor_postgres as fixtures
from tests.execution.reduction.test_executor_postgres import (
    ACCOUNT, account_close, attributed_context, context, multi_position_kite,
)
from tests.support.kite_writer import fake_kite_writer, started_kite_writer  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("A1_EXECUTOR_PG_TEST") != "1", reason="scratch PostgreSQL opt-in")


@pytest.fixture(scope="module")
def factory():
    yield from fixtures.factory.__wrapped__()


@pytest.fixture(autouse=True)
def isolate_kill_switch_operations(factory):
    with factory.begin() as db:
        db.execute(text("TRUNCATE strategy_proposal_journal, strategy_position_projection, "
                        "platform_live_settings, platform_live_settings_audit"))


async def start(context, monkeypatch, closer):
    async with _client(context.factory, monkeypatch, account_close_service=closer) as client:
        response = await client.post(KILL_URL, json={"reason": "Emergency close", "confirm": CONFIRM})
        assert response.status_code == 200, response.text
        saved = await client.get(KILL_URL)
        assert saved.status_code == 200, saved.text
        assert saved.json()["operation_id"] == response.json()["operation_id"]
        if response.json()["status"] != "in_progress":
            assert saved.json()["account_close"] == response.json()["account_close"]
        return response.json()


def links(context):
    return KillSwitchStore(session_factory=context.factory).latest()["links"]


def restart(context, monkeypatch, closer):
    app = _app(context.factory, monkeypatch, account_close_service=closer)
    return _kill_switch_service(SimpleNamespace(app=app), context.factory)


async def owner_opens_lane(context, monkeypatch, closer):
    async with _client(context.factory, monkeypatch, account_close_service=closer) as client:
        response = await client.put("/api/platform/live-settings", json={
            "lanes": {"cnc": False, "mis": True, "futures": False, "options": False},
            "reason": "Owner resumes trading",
        })
        assert response.status_code == 200, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("attributed", [False, True])
async def test_kill_switch_closes_manual_and_attributed_quantity(context, monkeypatch, attributed):
    book = None
    if attributed:
        monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", ACCOUNT)
        target, book, _ = attributed_context(context, monkeypatch)
        context.kite.qty = 2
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
                VALUES (:account, :strategy, 'live', 'canonical', :instrument, 'MIS', :instrument, 408065, 'NSE', 'ITC', 1, 1)
            """), {"account": ACCOUNT, "strategy": target.strategy_id, "instrument": instrument})
    else:
        from backend.options.execution.durable_store import DurableOptionRunStore
        from backend.options.execution.models import OptionRunCreateRequest
        from tests.options.test_backup_stop import FakeAlertKite, seed_fake_alert

        alerts = FakeAlertKite()
        store = DurableOptionRunStore(session_factory=context.factory)
        run = store.create_run(OptionRunCreateRequest(
            strategy_name="option backup", product="NRML", legs=[{
                "leg_id": "short", "tradingsymbol": "NIFTY30OCT25000CE", "transaction_type": "SELL",
                "lot_size": 75, "quantity": 75, "exchange": "NFO", "product": "NRML",
            }], metadata={"execution_environment": "live", "account_id": ACCOUNT},
        ))
        seed_fake_alert(alerts, context.factory, run.strategy_run_id)
        monkeypatch.delenv("OPTION_BACKUP_STOP_ENABLED", raising=False)
        monkeypatch.setattr(context.kite, "trades", alerts.trades, raising=False)
        monkeypatch.setattr(context.kite, "_routes", alerts._routes, raising=False)
        monkeypatch.setattr(context.kite, "_request", alerts._request, raising=False)
        send = context.kite.place_order

        def place_order(**kwargs):
            assert not alerts.alerts
            assert alerts.events[-1] == ("GET", "/alerts/{uuid}/history", {"uuid": "alert-1"})
            return send(**kwargs)

        monkeypatch.setattr(context.kite, "place_order", place_order)
    closer = account_close(context, attribution_service=book)
    expected = context.kite.qty
    response = await start(context, monkeypatch, closer)
    assert response["status"] == "complete", response
    assert response["account_close"]["gtts"][0]["id"] == 78
    assert [item["quantity"] for item in context.kite.sent] == ([1, 1] if attributed else [expected])
    assert all(item["transaction_type"] == "SELL" for item in context.kite.sent)
    assert links(context)[0]["operation_id"] == response["account_close"]["operation_id"]
    with context.factory() as db:
        assert db.execute(text("SELECT DISTINCT authority_kind FROM reduction_operations")).scalars().all() == ["kill_switch"]


@pytest.mark.asyncio
async def test_kill_switch_waits_for_proven_job_stops_before_closing_the_account(context, monkeypatch):
    from backend.api.services.kill_switch import KillSwitchService

    closer = account_close(context)
    net = multi_position_kite(context, monkeypatch, [
        ("NFO", "SHORT", "NRML", -2, "CE", "ITC"),
        ("NFO", "HEDGE", "NRML", 2, "CE", "ITC"),
        ("NSE", "ITC", "MIS", 1, "EQ", "ITC"),
    ])
    failure = Mock(side_effect=RuntimeError("job database unavailable"))
    monkeypatch.setattr(KillSwitchService, "_stop_jobs", failure)
    monkeypatch.setattr(KillSwitchService, "_jobs_stopped", lambda _: False)
    response = await start(context, monkeypatch, closer)
    failure.assert_called_once()
    # An unreadable job ledger is not proof the jobs stopped, so nothing is sold.
    assert response["status"] == "blocked" and response["account_close"] is None
    assert response["jobs"][0]["outcome"] == "unreadable"
    assert response["waiting_on_jobs"][0]["state"] == "unreadable"
    assert context.kite.sent == []
    assert [row["quantity"] for row in net.values()] == [-2, 2, 1]


@pytest.mark.asyncio
async def test_closed_market_reports_remaining_and_explicit_retry_starts_fresh(context, monkeypatch):
    opened = False
    closer = account_close(context, market_session=lambda *_: {"open": opened})
    alert = Mock()
    monkeypatch.setattr("backend.api.services.kill_switch.alert_owner_nowait", alert)
    first = await start(context, monkeypatch, closer)
    assert first["status"] == "blocked"
    assert not any(first["lanes_closed"].values()) and context.kite.sent == []
    row = first["account_close"]["rows"][0]
    assert row["quantity_left"] == 10 and row["reason"].startswith("The exchange is closed.")
    assert "again after it opens" in alert.call_args.kwargs["message"]
    opened = True
    second = await start(context, monkeypatch, closer)
    assert first["live_state"] == "market_closed"
    assert second["operation_id"] != first["operation_id"]
    assert second["status"] == "complete" and len(context.kite.sent) == 1


@pytest.mark.asyncio
async def test_kill_switch_adopts_existing_owner_account_close(context, monkeypatch):
    closer = account_close(context)
    manifest = await closer._manifest(context.kite, ACCOUNT)
    existing = closer.store.create(ACCOUNT, "owner", "Owner close", closer.day(), manifest, context.clock())
    response = await start(context, monkeypatch, closer)
    assert response["account_close"]["operation_id"] == existing["operation_id"]
    assert response["status"] == "complete" and len(context.kite.sent) == 1
    assert len(links(context)) == 1
    assert closer.store.get(existing["operation_id"])["manifest"].get("authority_kind", "account_close") == "account_close"


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["operation", "lanes_closed", "jobs", "manifest", "accepted", "live_complete"])
async def test_kill_switch_resumes_every_durable_boundary(context, monkeypatch, boundary):
    closer = account_close(context)
    store = KillSwitchStore(session_factory=context.factory)

    class Crash(BaseException):
        pass

    # Simulate a process dying after the named transaction commits.
    def crash_after(callback, predicate=lambda *_args, **_kwargs: True):
        def wrapped(*args, **kwargs):
            value = callback(*args, **kwargs)
            if predicate(*args, **kwargs):
                raise Crash
            return value
        return wrapped

    def verify_lanes(*args, **kwargs):
        assert not any(read_live_settings(context.factory).lanes.values())
        return place(*args, **kwargs)

    place = context.kite.place_order
    monkeypatch.setattr(context.kite, "place_order", verify_lanes)
    with monkeypatch.context() as patch:
        if boundary == "operation":
            patch.setattr(KillSwitchStore, "record", crash_after(KillSwitchStore.record))
        elif boundary in {"lanes_closed", "jobs", "live_complete"}:
            field = "live_verified" if boundary == "live_complete" else boundary
            patch.setattr(KillSwitchStore, "checkpoint", crash_after(
                KillSwitchStore.checkpoint, lambda _self, _op, changes: bool(changes.get(field)) or field == "jobs" and "jobs" in changes,
            ))
        elif boundary == "manifest":
            patch.setattr(closer.store, "create", crash_after(closer.store.create))
        else:
            original = closer.executor._poll_round

            async def crash_after_send(*_args, **_kwargs):
                if context.kite.sent:
                    raise Crash
                return await original(*_args, **_kwargs)

            patch.setattr(closer.executor, "_poll_round", crash_after_send)
        with pytest.raises(Crash):
            await start(context, monkeypatch, closer)
    first = store.latest()
    assert first is not None
    if boundary in {"manifest", "accepted"}:
        assert closer.store.active_ids(context.clock(), closer.day()) == []
    if boundary != "live_complete":
        update_live_settings({"mis": True}, actor_id="automation", reason="Reopened", session_factory=context.factory)
    service = restart(context, monkeypatch, closer)
    await service.recover()
    second = service.latest()
    assert second["operation_id"] == first["header"]["operation_id"]
    assert len(links(context)) == 1 and len(context.kite.sent) == 1
    assert second["status"] == "complete" and not any(read_live_settings(context.factory).lanes.values())


@pytest.mark.asyncio
async def test_kill_switch_attempt_limit_alerts_only_once(context, monkeypatch):
    closer = account_close(context)
    multi_position_kite(context, monkeypatch, [("NSE", "ITC", "MIS", 10, "EQ", "ITC")], reject={"ITC"})
    alert = Mock()
    monkeypatch.setattr("backend.api.services.kill_switch.alert_owner_nowait", alert)
    first = await start(context, monkeypatch, closer)
    service = restart(context, monkeypatch, closer)
    await service.recover()
    assert first["live_state"] == "attempt_limit"
    assert len(links(context)) == len(context.kite.sent) == 3
    multi_position_kite(context, monkeypatch, [("NSE", "ITC", "MIS", 10, "EQ", "ITC")])
    context.kite.sent.clear()
    second = await start(context, monkeypatch, closer)
    assert second["operation_id"] != first["operation_id"]
    assert second["status"] == "complete" and len(links(context)) == len(context.kite.sent) == 1
    alert.assert_called_once()
    assert "ITC 10" in alert.call_args.kwargs["message"]


@pytest.mark.asyncio
async def test_kill_switch_does_not_retry_uncertain_broker_send(context, monkeypatch):
    closer = account_close(context)
    net = multi_position_kite(context, monkeypatch, [
        ("NSE", "ITC", "MIS", 10, "EQ", "ITC"), ("NSE", "TCS", "MIS", 0, "EQ", "TCS"),
    ])
    place = context.kite.place_order
    calls = []

    def lose_first_ack(**params):
        calls.append(params["tradingsymbol"])
        if params["tradingsymbol"] == "ITC":
            raise TimeoutError("Kite reply lost")
        return place(**params)

    monkeypatch.setattr(context.kite, "place_order", lose_first_ack)
    first = await start(context, monkeypatch, closer)
    assert first["live_state"] == "owner_action_required"
    old_close = first["account_close"]["operation_id"]
    net["NSE", "TCS", "MIS"]["quantity"] = 2
    net["NSE", "TCS", "MIS"]["day_buy_quantity"] = 2
    second = await start(context, monkeypatch, closer)
    assert first["operation_id"] != second["operation_id"]
    assert not second["account_close"]["complete"]
    assert calls == ["ITC", "TCS"] and len(links(context)) == 1
    assert old_close in closer.store.active_ids(context.clock(), closer.day())


@pytest.mark.asyncio
async def test_kill_switch_closes_position_opened_during_the_previous_close(context, monkeypatch):
    closer = account_close(context)
    snapshot = closer.live_remainder

    async def remainder(account):
        assert account == ACCOUNT
        if len(context.kite.sent) == 1:
            context.kite.qty = 3
        return await snapshot(account)

    monkeypatch.setattr(closer, "live_remainder", remainder)
    response = await start(context, monkeypatch, closer)
    assert response["status"] == "complete", response
    assert [order["quantity"] for order in context.kite.sent] == [10, 3]
    assert len(links(context)) == 2


@pytest.mark.asyncio
async def test_kill_switch_respects_owner_reopen_after_block_and_restart(context, monkeypatch):
    closer = account_close(context, market_session=lambda *_: {"open": False})
    first = await start(context, monkeypatch, closer)
    assert first["status"] == "blocked"
    await owner_opens_lane(context, monkeypatch, closer)
    service = restart(context, monkeypatch, closer)
    for _ in range(4):
        await service.recover()
        assert read_live_settings(context.factory).lanes["mis"]
    service = restart(context, monkeypatch, closer)
    await service.recover()
    assert read_live_settings(context.factory).lanes["mis"]
    assert service.latest()["live_state"] == "ended_by_owner"
    assert service.latest()["ended_by_owner"]["actor_id"] == "app:admin"
    assert context.kite.sent == []


@pytest.mark.asyncio
async def test_kill_switch_unverified_account_ends_without_retrying_job_stops(context, monkeypatch):
    from unittest.mock import AsyncMock

    from backend.api.services.kill_switch import KillSwitchService
    from backend.execution.reduction.executor import ReductionBlocked

    closer = account_close(context)
    kite = AsyncMock(side_effect=ReductionBlocked("ACCOUNT_NOT_RECONCILED"))
    monkeypatch.setattr(closer.executor, "_kite", kite)
    stops = Mock(return_value=[])
    monkeypatch.setattr(KillSwitchService, "_stop_jobs", stops)
    first = await start(context, monkeypatch, closer)
    assert first["live_state"] == "owner_action_required"
    await restart(context, monkeypatch, closer).recover()
    stops.assert_called_once()
    kite.assert_awaited_once()


@pytest.mark.asyncio
async def test_kill_switch_does_not_stop_next_day_jobs(context, monkeypatch):
    from backend.strategies.repository import SqlAlchemyStrategyRepository
    from tests.api.test_strategy_owner_actions_api import _seed_job

    closer = account_close(context)
    store = KillSwitchStore(session_factory=context.factory)
    store.record(operation_id="crashed-yesterday", actor_id="app:admin", reason="Stop", confirm=CONFIRM,
                 targets=[], created_at=context.clock() - timedelta(days=1))
    repo = SqlAlchemyStrategyRepository(context.factory)
    strategy = repo.create_strategy(owner_id="app:admin", name="Next day", description=None,
                                    execution_mode="paper", job_kind="finite", account_scope="kite:paper",
                                    max_duration_s=3600, progress_deadline_s=600, stale_exit_policy="exit_on_worker_stale")
    job_id = _seed_job(context.factory, strategy_id=strategy.id)
    service = restart(context, monkeypatch, closer)
    await service.recover()
    with context.factory() as db:
        assert db.execute(text("SELECT status FROM strategy_jobs WHERE id=:id"), {"id": job_id}).scalar_one() == "queued"
    assert service.latest()["live_state"] == "day_changed"
    assert not context.kite.sent


@pytest.mark.asyncio
async def test_kill_switch_post_times_out_and_get_shows_work_in_progress(context, monkeypatch):
    from backend.api.services import kill_switch

    closer = account_close(context)
    hold, entered = asyncio.Event(), asyncio.Event()
    drive = closer._drive

    async def delayed(*args, **kwargs):
        entered.set()
        await hold.wait()
        return await drive(*args, **kwargs)

    monkeypatch.setattr(closer, "_drive", delayed)
    monkeypatch.setattr(kill_switch, "POST_WAIT_SECONDS", 1.25)
    async with _client(context.factory, monkeypatch, account_close_service=closer) as client:
        try:
            response = await asyncio.wait_for(client.post(KILL_URL, json={"confirm": CONFIRM}), 3)
            assert response.json()["status"] == "in_progress"
            await asyncio.wait_for(entered.wait(), 3)
            saved = (await client.get(KILL_URL)).json()
            assert saved["operation_id"] == response.json()["operation_id"]
            assert saved["account_close"]["rows"][0]["symbol"] == "ITC"
            assert context.kite.sent == []
        finally:
            hold.set()
            await kill_switch.drain_kill_switch()
        assert (await client.get(KILL_URL)).json()["status"] == "complete"
        assert len(context.kite.sent) == 1


@pytest.mark.asyncio
async def test_kill_switch_owner_change_during_live_work_stops_new_sends(context, monkeypatch):
    from backend.api.services import kill_switch
    from backend.broker_api.orders import service as orders

    closer = account_close(context)
    guard_entered, release = asyncio.Event(), asyncio.Event()
    write = orders.run_kite_write_action

    async def pause_placement(*args, before_send, **kwargs):
        async def preflight():
            await before_send()
            guard_entered.set()
            await release.wait()

        return await write(*args, before_send=preflight, **kwargs)

    monkeypatch.setattr(orders, "run_kite_write_action", pause_placement)
    monkeypatch.setattr(kill_switch, "POST_WAIT_SECONDS", 0.75)
    request = asyncio.create_task(start(context, monkeypatch, closer))
    try:
        await asyncio.wait_for(guard_entered.wait(), 4)
        await owner_opens_lane(context, monkeypatch, closer)
    finally:
        release.set()
        await request
        await kill_switch.drain_kill_switch()
    assert restart(context, monkeypatch, closer).latest()["live_state"] == "ended_by_owner"
    assert read_live_settings(context.factory).lanes["mis"] and not context.kite.sent


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True])
async def test_kill_switch_owner_end_still_accounts_an_accepted_order(context, monkeypatch, partial):
    closer = account_close(context)
    if partial:
        context.kite.fill = 4

    class Crash(BaseException):
        pass

    async def crash_after_send(*_args):
        assert len(context.kite.sent) == 1
        raise Crash

    with monkeypatch.context() as patch:
        patch.setattr(closer.executor, "_poll_round", crash_after_send)
        with pytest.raises(Crash):
            await start(context, monkeypatch, closer)
    await owner_opens_lane(context, monkeypatch, closer)
    service = restart(context, monkeypatch, closer)
    await service.recover()
    assert service.latest()["live_state"] == "ended_by_owner"
    await closer.recover()
    if partial:
        assert not context.kite.cancelled
        assert closer.store.active_ids(context.clock(), closer.day())
        context.kite.orders_by_id["ORDER-1"].update(status="CANCELLED", exchange_update_timestamp=context.clock())
        await closer.recover()
    with context.factory() as db:
        assert db.execute(text("SELECT quantity FROM order_trade_fills WHERE applied_to_position")).scalar_one() == (
            4 if partial else 10
        )
    assert closer.store.active_ids(context.clock(), closer.day()) == []
    assert len(context.kite.sent) == 1 and read_live_settings(context.factory).lanes["mis"]


@pytest.mark.asyncio
async def test_unresolved_legacy_alert_preserves_hedge_and_allows_independent_close(context, monkeypatch):
    from backend.options.execution.durable_store import DurableOptionRunStore
    from backend.options.execution.models import OptionRunCreateRequest
    from tests.options.test_backup_stop import FakeAlertKite, HEDGE, SHORT, seed_fake_alert

    multi_position_kite(context, monkeypatch, [
        ("NFO", SHORT, "NRML", -75, "CE", "NIFTY"),
        ("NFO", HEDGE, "NRML", 75, "CE", "NIFTY"),
        ("NSE", "CASH", "MIS", 3, "EQ", ""),
    ])
    alerts = FakeAlertKite()
    alerts.fail_delete = True
    run = DurableOptionRunStore(session_factory=context.factory).create_run(OptionRunCreateRequest(
        strategy_name="legacy backup", product="NRML", legs=[
            {"leg_id": symbol, "tradingsymbol": symbol, "transaction_type": side, "lot_size": 75,
             "quantity": 75, "product": "NRML", "exchange": "NFO"} for symbol, side in [(SHORT, "SELL"), (HEDGE, "BUY")]
        ], metadata={"execution_environment": "live", "account_id": ACCOUNT},
    ))
    seed_fake_alert(alerts, context.factory, run.strategy_run_id)
    monkeypatch.setattr(context.kite, "_routes", alerts._routes, raising=False)
    monkeypatch.setattr(context.kite, "_request", alerts._request, raising=False)
    monkeypatch.setattr("backend.options.protection.backup_stop.alert_owner_nowait", Mock())
    monkeypatch.delenv("OPTION_BACKUP_STOP_ENABLED", raising=False)
    response = await start(context, monkeypatch, account_close(context))
    assert response["status"] != "complete"
    assert [order["tradingsymbol"] for order in context.kite.sent] == ["CASH"]
    assert ("DELETE", "/alerts", {"uuid": "alert-1"}) in alerts.events
