"""Owner diagnostics over the existing disposable phase 2A broker simulation."""

import asyncio
from contextlib import aclosing
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import text

from tests.integration.test_hosted_live_phase2a_routes_postgres import (
    INFY,
    INFY_TOKEN,
    RELIANCE,
    _Env,
    _FakeBroker,
    _execute,
    _funds_boundary,  # noqa: F401
    _ingest_fill,
    _operator_client,
    _prepare_live_attempt,
    _seed_catalog,
    _submit_proposal,
    live_env,  # noqa: F401
    pg,  # noqa: F401
)
from tests.support.market_session_stub import open_market_session  # noqa: F401

from backend.api.routers import strategy_execution_diagnostics as route
from backend.api.services.execution_diagnostics import _leg_view


def test_diagnostics_separates_dispatch_ack_and_delayed_partial_fills():
    ack = datetime(2026, 12, 17, 4, 0, tzinfo=timezone.utc)
    fill = {"first_fill_at": ack + timedelta(seconds=3), "last_fill_at": ack + timedelta(seconds=7),
            "order_id": "fake-order", "quantity": 4, "notional": Decimal("600"), "symbol": "TEST",
            "exchange": "NSE", "side": "BUY", "product": "CNC", "instrument_token": 1}
    step = {"step_no": 1, "writer_claimed_at": ack - timedelta(milliseconds=20),
            "spec": {"side": "BUY", "quantity": 10}}
    result = _leg_view({}, step, [{"id": "fake-order", "ack": ack}], {}, [fill])
    assert result["claim_to_ack_ms"] == 20
    assert result["ack_to_first_fill_ms"] == 3000
    assert result["fill_span_ms"] == 4000
    assert result["target_quantity"] == 10 and result["filled_quantity"] == 4
    assert result["average_fill_price"] == 150
    assert result["decision_price"] is None and result["slippage_per_unit"] is None
    assert result["broker_sent_at"] is None


def test_diagnostics_exposes_only_the_authenticated_current_run_and_account(pg, live_env, monkeypatch):
    env = _Env(pg, live_env, broker=_FakeBroker(order_ids=("FAKE-E6-ORDER",)))
    env.app.include_router(route.router, prefix="/api")
    revision = _seed_catalog(env.factory)["universe_revision_id"]

    async def check():
        async with aclosing(await _operator_client(env.app)) as client:
            attempt = await _prepare_live_attempt(client, account_scope=env.account_scope, lease_until=env.lease_until)
            other = await _prepare_live_attempt(client, account_scope=env.account_scope, lease_until=env.lease_until)
            response = await _submit_proposal(client, attempt, {
                "target_kind": "target_weights",
                "payload": {"universe_revision_id": revision, "target_weights": {INFY: 0.02, RELIANCE: 0.0},
                            "reference_prices": {INFY: 1500, RELIANCE: 1500}},
            }, account_scope=env.account_scope)
            assert response.status_code < 400, response.text
            plan_id = response.json()["plan"]["plan_id"]
            response, _ = await _execute(client, attempt["strategy_id"], plan_id)
            assert response.status_code < 400, response.text
            for account, trade_id, quantity in ((env.account_scope, "fake-trade-a", 15),
                                                 (env.account_scope, "fake-trade-b", 15),
                                                 ("kite:other-account", "fake-other-trade", 800)):
                _ingest_fill(env.factory, account_id=account, run_id=attempt["run_id"], order_id="FAKE-E6-ORDER",
                             trade_id=trade_id, quantity=quantity, side="BUY", symbol=INFY, token=INFY_TOKEN,
                             terminal=False)
            with env.factory.begin() as db:
                db.execute(text("""
                    INSERT INTO public.strategy_plans (proposal_id, strategy_id, account_id, job_id, strategy_run_id,
                        evaluation_id, evaluation_kind, target_kind, payload, payload_sha256, proposal_status)
                    VALUES ('00000000-0000-0000-0000-000000000e60', :strategy_id, :account, :job_id, :other_run,
                        'fake-foreign-evaluation', 'run_now', 'target_weights', '{}', 'fake-hash', 'refused')
                """), {**attempt, "account": env.account_scope, "other_run": other["run_id"]})
            base = f"/api/strategies/{attempt['strategy_id']}/jobs"
            path = f"{base}/{attempt['job_id']}/execution-diagnostics"
            report = await client.get(path)
            assert report.status_code == 200, report.text
            report = report.json()
            assert report["run_id"] == attempt["run_id"]
            evaluation, = report["evaluations"]
            assert evaluation["plan_id"] == plan_id
            assert evaluation["decision_at"] is None
            assert evaluation["queued_at"] and evaluation["dispatch_started_at"]
            leg, = evaluation["legs"]
            assert leg["filled_quantity"] == 30 and leg["average_fill_price"] == 1500
            assert leg["ack_recorded_at"] and leg["first_fill_at"] <= leg["last_fill_at"]
            assert leg["broker_sent_at"] is None
            assert (await client.get(f"{base}/{other['job_id']}/execution-diagnostics")).status_code == 404
            env.app.dependency_overrides[route.require_strategy_owner] = lambda: "app:other"
            try:
                assert (await client.get(path)).status_code == 404
            finally:
                env.app.dependency_overrides.pop(route.require_strategy_owner)
            monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:other-account")
            assert (await client.get(path)).status_code == 403

    asyncio.run(check())
