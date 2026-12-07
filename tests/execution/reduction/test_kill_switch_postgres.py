"""Owner kill-switch integration with fake Kite and a disposable PostgreSQL database."""

import os
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import text

from backend.api.services.kill_switch import KillSwitchStore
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
        db.execute(text("TRUNCATE strategy_proposal_journal, strategy_position_projection, platform_live_settings"))


async def start(context, monkeypatch, closer):
    async with _client(context.factory, monkeypatch, account_close_service=closer) as client:
        response = await client.post(KILL_URL, json={"reason": "Emergency close", "confirm": CONFIRM})
        assert response.status_code == 200, response.text
        saved = await client.get(KILL_URL)
        assert saved.status_code == 200, saved.text
        assert saved.json()["account_close"] == response.json()["account_close"]
        return response.json()


def links(context):
    return KillSwitchStore(session_factory=context.factory).latest()["links"]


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
async def test_kill_switch_closes_short_before_stock_and_hedge_despite_job_failure(context, monkeypatch):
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
    assert response["status"] == "blocked" and response["account_close"]["complete"]
    assert response["jobs"][0]["outcome"] == "unreadable"
    assert [order["tradingsymbol"] for order in context.kite.sent] == ["SHORT", "ITC", "HEDGE"]
    assert all(row["quantity"] == 0 for row in net.values())


@pytest.mark.asyncio
async def test_closed_market_reports_remaining_and_explicit_retry_resumes(context, monkeypatch):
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
    assert second["operation_id"] == first["operation_id"]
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
    update_live_settings({"mis": True}, actor_id="owner", reason="Reopened", session_factory=context.factory)
    from backend.api.routers.platform import _kill_switch_service

    app = _app(context.factory, monkeypatch, account_close_service=closer)
    await _kill_switch_service(SimpleNamespace(app=app), context.factory).recover()
    second = await start(context, monkeypatch, closer)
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
    second = await start(context, monkeypatch, closer)
    assert second["operation_id"] == first["operation_id"]
    assert second["status"] == "blocked" and len(links(context)) == len(context.kite.sent) == 3
    alert.assert_called_once()
    assert "ITC 10" in alert.call_args.kwargs["message"]


@pytest.mark.asyncio
async def test_kill_switch_does_not_retry_uncertain_broker_send(context, monkeypatch):
    closer = account_close(context)
    place = Mock(side_effect=TimeoutError("Kite reply lost"))
    monkeypatch.setattr(context.kite, "place_order", place)
    first = await start(context, monkeypatch, closer)
    second = await start(context, monkeypatch, closer)
    assert first["operation_id"] == second["operation_id"]
    assert not second["account_close"]["complete"]
    assert place.call_count == 1 and len(links(context)) == 1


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
