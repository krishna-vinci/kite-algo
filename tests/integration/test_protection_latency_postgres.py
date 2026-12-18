"""Synthetic option breaches through the real scheduler, durable CAS and shared writer.

Run separately with pytest -s. These local percentiles exclude market transport,
venue latency and fills. They are diagnostics, never an autonomy qualification.
"""
import asyncio
import json
import math
import os
from datetime import datetime, timezone
from time import perf_counter_ns
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from tests.integration import test_hosted_live_phase2b_protection_postgres as fixture
from tests.integration.test_hosted_live_phase2b_protection_postgres import (
    ACCOUNT, _broker_reads, open_market_session, pg,  # noqa: F401
)


def _seed(factory, preview, index):
    book, legs = [], []
    for offset, (leg, price) in enumerate(zip(preview["legs"], (8, 4), strict=True)):
        # Distinct contracts per setup, never sharing another setup's exit inventory.
        token = 900000 + 2 * index + offset
        symbol = f"NIFTY26DEC{20000 + 50 * (2 * index + offset)}CE"
        book.append(dict(symbol=symbol, token=token, product="NRML",
                         net_quantity=leg["quantity"] if leg["side"] == "BUY" else -leg["quantity"]))
        legs.append(dict(leg_id=f"leg-{offset}", tradingsymbol=symbol, transaction_type=leg["side"],
                         quantity=leg["quantity"], instrument_token=token, entry_fill=price,
                         strike=leg["strike"], option_type=leg["option_type"], expiry_key=preview["expiry"]))
    worker = fixture._seed_live_run(factory, legs=book, protection={})
    frozen = dict(structure_digest=f"latency-{index}", underlying="NIFTY",
                  protection_policy=preview["payload"]["protection_policy"])
    option = fixture._seed_option_run(factory, worker_run_id=worker["run_id"], strategy_id=worker["strategy_id"],
                                      legs=legs, protection=frozen)
    fixture._claim_owner(factory, option, worker["run_id"], frozen)
    fixture._set_worker_run_status(factory, worker["run_id"], "closed")
    return worker["run_id"], book[0]["token"], book[1]["symbol"]


def _percentiles(samples):
    ordered = sorted(samples)
    return {f"p{p}": round(ordered[math.ceil(len(ordered) * p / 100) - 1] / 1e6, 3) for p in (50, 95, 99)}


@pytest.mark.asyncio
async def test_tick_to_committed_claim_and_writer(pg, monkeypatch):
    from backend.api.routers import worker_shared
    from backend.api.services import protection_runtime
    from backend.api.services.protection_scheduler import ProtectionScheduler
    from backend.broker_api.orders import service
    from backend.broker_api.orders.writer import KiteWriter, connect_writer_database
    from backend.options.market.service import OptionsMarketService
    from backend.options.strategy.ready_made import ReadyMadeRequest, build_ready_made
    from tests.support.ready_made_chain import ReadyMadeChain

    width = int(os.getenv("HOSTED_SUPERVISOR_CONCURRENCY", "3"))
    rounds = int(os.getenv("PROTECTION_LATENCY_ROUNDS", "4"))
    assert width > 0 and rounds > 0
    chain = ReadyMadeChain()
    preview = build_ready_made(OptionsMarketService(chain), ReadyMadeRequest.model_validate(
        {"structure": "bull_call_spread", "exits": {"time_exit": None}}), now=chain.now)
    engine = create_engine(pg["dsn"], pool_size=5, max_overflow=5, pool_pre_ping=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    writer = KiteWriter()
    try:
        runs = [_seed(factory, preview, i) for i in range(2 * width * rounds)]
        venue = fixture._AcceptThenLoseResponseKite()
        venue.positions = lambda: fixture._fake_kite_positions(factory, ACCOUNT, seeded_positions=True)
        venue.orders = lambda: []
        redis = fixture._FakeAsyncRedis()
        redis.publish = AsyncMock(return_value=1)
        monkeypatch.setattr("backend.broker_api.core.redis_events.get_redis", lambda: redis)
        monkeypatch.setattr("backend.app.database.SessionLocal", factory)
        monkeypatch.setattr("backend.broker_api.orders.live_order_intents.SessionLocal", factory)
        monkeypatch.setattr(service.worker_execution_links_store, "session_factory", factory)
        monkeypatch.setattr(service, "SessionLocal", factory)
        monkeypatch.setattr(service, "get_redis", lambda: redis)
        monkeypatch.setattr(service, "kite_writer", writer)
        monkeypatch.setattr(worker_shared, "_load_live_kite_for_account", lambda scope: venue)
        monkeypatch.setattr(protection_runtime, "alert_owner_nowait", lambda **kw: None)
        with factory.begin() as db:
            db.execute(text("""INSERT INTO kite_sessions (session_id, access_token, broker_user_id)
                VALUES ('system', :token, :user)"""), dict(token=venue.access_token, user=ACCOUNT.removeprefix("kite:")))
        orders = service.OrdersService()
        monkeypatch.setattr(orders, "order_margins", lambda *a, **kw: [])
        monkeypatch.setattr(orders, "charges_orders", lambda *a, **kw: [])
        now = datetime(2026, 12, 15, 9, tzinfo=timezone.utc)
        runtime, request = fixture._runtime(factory, venue, pnl_legs=[], now_fn=lambda: now, orders_service=orders)
        runtime.structure_exit_submitter = lambda run, state: protection_runtime.submit_worker_protection_structure_exit(
            request, run, state)
        starts, claims, sends, marks = {}, {}, [], {1: 100}
        persist = runtime.repo.update_run_backend_protection_state_with_events

        async def timed_persist(run, state, **kwargs):
            result = await persist(run, state, **kwargs)
            if result is not None and state.get("exit_claim_id") and kwargs.get("expected_exit_claim_id") is None:
                claims.setdefault(run, []).append((state["exit_claim_id"], perf_counter_ns()))
            return result

        async def tick(token):
            return {"last_price": marks[token], "received_at": now}

        async def index_token(*args):
            return 1

        def handoff(**params):
            sends.append((params["tradingsymbol"], perf_counter_ns(), params["transaction_type"]))
            return f"synthetic-{params['tradingsymbol']}"

        venue.place_order = handoff
        venue._post = lambda route, url_args=None, params=None, **kw: handoff(**params)
        runtime.repo.update_run_backend_protection_state_with_events = timed_persist
        runtime.index_tick_loader = runtime.option_tick_loader = tick
        runtime.index_token_resolver = index_token
        scheduler = ProtectionScheduler(runtime)
        scheduler.refresh_tokens()
        await scheduler.drain()
        writer.start(lambda: connect_writer_database(pg["dsn"]))
        async with asyncio.timeout(5):
            while not writer.owns_writer_lock():
                await asyncio.sleep(0.01)
        for _, token, _ in runs:
            marks.update({token: 8, token + 1: 4})
        for batch in (1, width):
            claim_ns, handoff_ns = [], []
            for _ in range(rounds * width // batch):
                wave = [runs.pop() for _ in range(batch)]
                for run, token, _ in wave:
                    marks[token] = 6.4
                    starts[run] = perf_counter_ns()
                    scheduler.on_tick(token, await tick(token))
                await asyncio.wait_for(scheduler.drain(), timeout=60)
                for run, token, symbol in wave:
                    state = fixture._protection_state(pg, run)
                    assert state.get("triggered_rule") == "option:premium_stop", state
                    [(claim, stamp)] = claims[run]
                    assert state["exit_claim_id"] == claim
                    assert [s for s in sends if s[0] == symbol], state
                    [sent] = [ts for sym, ts, side in sends if sym == symbol and side == "BUY"]
                    assert starts[run] <= stamp <= sent
                    claim_ns.append(stamp - starts[run])
                    handoff_ns.append(sent - starts[run])
            print("PROTECTION_LATENCY", json.dumps(dict(
                concurrent_breaches=batch, samples=len(claim_ns), debounce_ms=scheduler.debounce_ms,
                tick_to_claim_ms=_percentiles(claim_ns), tick_to_fake_venue_ms=_percentiles(handoff_ns),
            )), flush=True)
        assert len(sends) == len(claims) == len(starts) == 2 * rounds * width
        with factory() as db:
            assert db.scalar(text("SELECT count(*) FROM worker_live_execution_links")) == len(sends)
    finally:
        await writer.stop()
        engine.dispose()
