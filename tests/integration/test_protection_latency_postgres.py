"""Synthetic option breaches through the real scheduler, durable CAS and shared writer.

Run separately with pytest -s. These local percentiles exclude market transport,
venue latency and fills. They are diagnostics, never an autonomy qualification.
Set PROTECTION_LATENCY_WITH_DECISIONS=1 to add a same-process workload of
SDK callbacks and durable decision commits. This bypasses HTTP and hosted
child processes and does not replace the independent mixed-setup load gate.
PROTECTION_LATENCY_WITH_PLAN_READS=1 overlaps each wave with both real
plan-detail routes via ASGI and a 500-member frozen plan on the same pool.
"""
import asyncio
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from itertools import count
from time import perf_counter, perf_counter_ns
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


def _plan_reader(factory, monkeypatch):
    from uuid import uuid4

    import httpx
    from fastapi import FastAPI
    from backend.api.routers import strategies
    from tests.integration import test_proposals_plans_postgres as plans

    case = plans.TestTargetWeightsPlan()
    case.INSTRUMENTS = {**case.INSTRUMENTS, **{f"EXTRA{i}": str(uuid4()) for i in range(497)}}
    case._seed(factory)
    plan = case._submit(factory)["plan"]
    # Proposal fixtures seed the accounting identity. The owner API also
    # requires a matching hosted setup.
    plans._exec(factory, """
        INSERT INTO hosted_strategies (id,owner_id,name,template_id,default_account_scope,
            max_duration_s,progress_deadline_s,stale_exit_policy)
        VALUES ('stg-W','app:o','Portfolio','hosted:stg-W','kite:A',3600,300,'none')
    """)
    plans.seed_generation(factory, plans.G2, plans.T2)
    app = FastAPI()
    app.include_router(strategies.router)
    app.state.strategies_session_factory = factory
    app.dependency_overrides[strategies.require_strategy_owner] = lambda: "app:o"
    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:A")

    async def requests():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for path in ("by-id/" + plan["plan_id"], plan["proposal_id"]):
                started = perf_counter_ns()
                response = await client.get("/strategies/stg-W/plans/" + path)
                assert response.status_code == 200, response.text[:240]
                windows.append((started, perf_counter_ns()))
                row = response.json()
                assert row["plan_hash"] == plan["plan_hash"]
                assert len(row["resolved_plan"]["legs"]) == 500
                assert row["invalidation_state"]["reason"] == "CATALOG_GENERATION_UNRELATED"

    async def read():
        # Include response rendering. The earlier SQL-only probe omitted it.
        task = asyncio.create_task(requests())
        try:
            while not task.done():
                before = perf_counter_ns()
                await asyncio.wait([task], timeout=0.010)
                spacing.append(perf_counter_ns() - before)
            await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    windows, spacing = [], []
    return read, windows, spacing


async def _run_decision_load(setups, ready, stop, periods):
    from tests.integration.test_setup_load_postgres import _dispatch

    loop = asyncio.get_running_loop()
    first = datetime.now(timezone.utc)
    began = perf_counter()
    pending, blocked = {}, set()
    offered = committed = 0
    for setup in setups:
        setup.preview["first_at"] = first.isoformat()

    def dispatch(index, received, stamp, seq):
        period = [perf_counter_ns(), None]
        periods.append(period)
        _dispatch(setups[index], received, stamp, seq)
        period[1] = perf_counter_ns()

    with ThreadPoolExecutor(max_workers=2) as pool:
        for slot in count():
            offset = slot / 4
            if stop.is_set():
                break
            try:
                async with asyncio.timeout(max(0, began + offset - perf_counter())):
                    await stop.wait()
            except TimeoutError:
                pass
            if stop.is_set():
                break
            # Regular arrivals at 4 Hz, clock and event consumers at 1 Hz,
            # and five daily consumers once. Give each setup an ordered stream.
            end = 20 if slot == 0 else 15 if slot % 4 == 0 else 5
            stamp = first + timedelta(seconds=offset)
            for index in range(end):
                offered += 1
                if index in blocked or (index in pending and not pending[index].done()):
                    blocked.add(index)
                    continue
                if index in pending:
                    pending.pop(index).result()
                    committed += 1
                seq = slot + 1 if index < 5 else slot // 4 + 1
                pending[index] = loop.run_in_executor(pool, dispatch, index, began + offset, stamp, seq)
            ready.set()
        if pending:
            await asyncio.gather(*pending.values())
            committed += len(pending)
    return dict(offered=offered, committed=committed, blocked=offered - committed,
                setups_with_gaps=len(blocked), decision_threads=2, stream_hz=4)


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
    decision_task = None
    decision_stop = asyncio.Event()
    decision_periods = []
    try:
        read_plan = None
        if os.getenv("PROTECTION_LATENCY_WITH_PLAN_READS") == "1":
            read_plan, read_windows, spacing = _plan_reader(factory, monkeypatch)
        runs = [_seed(factory, preview, i) for i in range(2 * width * rounds)]
        decision_setups = []
        if os.getenv("PROTECTION_LATENCY_WITH_DECISIONS") == "1":
            from tests.integration.test_setup_load_postgres import _setup

            first = datetime.now(timezone.utc)
            decision_setups = [
                _setup(factory, i, first, case_id=f"protection-load-{i}") for i in range(20)
            ]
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
        if decision_setups:
            ready = asyncio.Event()
            decision_task = asyncio.create_task(
                _run_decision_load(decision_setups, ready, decision_stop, decision_periods)
            )
            await asyncio.wait_for(ready.wait(), timeout=5)
        overlaps = 0
        for batch in (1, width):
            claim_ns, handoff_ns = [], []
            claim_overlaps = handoff_overlaps = plan_overlaps = 0
            for _ in range(rounds * width // batch):
                wave = [runs.pop() for _ in range(batch)]
                for run, token, _ in wave:
                    marks[token] = 6.4
                    starts[run] = perf_counter_ns()
                    scheduler.on_tick(token, await tick(token))
                if read_plan:
                    await asyncio.wait_for(asyncio.gather(scheduler.drain(), read_plan()), timeout=60)
                else:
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
                    if read_plan:
                        plan_overlaps += any(
                            begin <= stamp and end >= starts[run] for begin, end in read_windows
                        )
                    if decision_task is not None:
                        concurrent = [
                            begin for begin, end in decision_periods if end is None or end >= starts[run]
                        ]
                        claim_overlaps += any(begin <= stamp for begin in concurrent)
                        handoff_overlaps += any(begin <= sent for begin in concurrent)
            metrics = dict(
                concurrent_breaches=batch, samples=len(claim_ns), debounce_ms=scheduler.debounce_ms,
                tick_to_claim_ms=_percentiles(claim_ns), tick_to_fake_venue_ms=_percentiles(handoff_ns),
            )
            if read_plan:
                assert plan_overlaps, "no plan read overlapped a tick-to-claim interval"
                metrics["claim_samples_overlapping_plan_read"] = plan_overlaps
            if decision_task is not None:
                metrics["claim_samples_overlapping_decision"] = claim_overlaps
                metrics["handoff_samples_overlapping_decision"] = handoff_overlaps
                overlaps += claim_overlaps
            print("PROTECTION_LATENCY", json.dumps(metrics), flush=True)
        if read_plan:
            read_ns = [end - begin for begin, end in read_windows]
            assert len(read_ns) == 2 * rounds * (width + 1)
            print("PLAN_READS", len(read_ns), _percentiles(read_ns))
            print("PLAN_LOOP_MAX_INTERVAL_MS", round(max(spacing) / 1_000_000, 3))
        assert len(sends) == len(claims) == len(starts) == 2 * rounds * width
        with factory() as db:
            assert db.scalar(text("SELECT count(*) FROM worker_live_execution_links")) == len(sends)
        if decision_task is not None:
            decision_stop.set()
            load = await decision_task
            with factory() as db:
                durable_commits = db.scalar(text("""
                    SELECT count(*) FROM hosted_session_decisions
                    WHERE strategy_id LIKE 'protection-load-%' AND status='noop'
                      AND next_state->>'n' = CAST(revision + 1 AS text)
                """))
            assert durable_commits == load["committed"] == len(decision_periods)
            print("PROTECTION_DECISION_LOAD", json.dumps(load), flush=True)
            assert overlaps > 0, "no option claim window overlapped a decision"
            assert load["blocked"] == load["setups_with_gaps"] == 0, load
    finally:
        try:
            if decision_task is not None:
                decision_stop.set()
                await asyncio.gather(decision_task, return_exceptions=True)
        finally:
            await writer.stop()
            engine.dispose()
