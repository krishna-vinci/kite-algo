"""In-process scheduled ETF and spread recovery. Only disposable PG and simulated venues."""
import asyncio
from contextlib import aclosing, asynccontextmanager
from datetime import datetime, timedelta, timezone
import os
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import text

from tests.integration import test_hosted_live_phase2a_routes_postgres as equity
from tests.integration import test_hosted_live_phase2b_routes_postgres as options
from tests.integration import test_hosted_execution_governed_release_postgres as governed
from tests.integration import test_live_options_c1_2_postgres as structures
from tests.integration.test_hosted_live_phase2b_routes_postgres import pg, live_env, _funds_boundary  # noqa: F401
from tests.integration.test_hosted_live_phase2a_routes_postgres import mis_kite  # noqa: F401
from tests.support.market_session_stub import open_market_session  # noqa: F401
from tests.strategies.faults import Faults, ProcessStopped

pytestmark = pytest.mark.skipif(
    os.getenv("RECONCILIATION_PG_ADMIN") != "postgresql://postgres:testonly@127.0.0.1:15433/postgres",
    reason="requires isolated recovery database",
)
ETF = "NIFTYBEES"
OWNER = "app:admin"


@pytest.mark.asyncio
async def test_writer_handoff_retains_lock_while_quiesced_and_preserves_budget(pg):
    """Two real advisory-lock contenders, simulated dispatch only."""
    from backend.broker_api.orders.writer import KiteWriteNotSent, KiteWriter, connect_writer_database

    old, new = KiteWriter(retry_seconds=0.05), KiteWriter(retry_seconds=0.05)
    attempted = asyncio.Event()
    sends = []

    async def connect():
        return await connect_writer_database(pg["dsn"])

    async def await_owner(writer):
        async with asyncio.timeout(5):
            while not writer.owns_writer_lock():
                await asyncio.sleep(0.01)

    try:
        old.start(connect)
        await await_owner(old)
        await old.execute("simulated", "one", lambda: sends.append("one"), priority="reduction")
        await old.quiesce()
        new.start(connect, on_ownership=lambda owned: attempted.set())
        # start() reports the initial state before the first election.
        attempted.clear()
        await asyncio.wait_for(attempted.wait(), 5)
        assert old.owns_writer_lock() and not new.owns_writer_lock()
        for writer in (old, new):
            with pytest.raises(KiteWriteNotSent):
                await writer.execute("simulated", "blocked", lambda: sends.append("blocked"))
        await old.stop()
        await await_owner(new)
        assert not old.owns_writer_lock()
        await new.execute("simulated", "two", lambda: sends.append("two"), priority="reduction")
        assert sends == ["one", "two"]
        with pg["factory"]() as db:
            assert db.scalar(text("SELECT count FROM public.kite_write_budget")) == 2
    finally:
        await new.stop()
        await old.stop()


def catalog(factory):
    generation = options._seed_catalog(factory)["generation"]
    with factory.begin() as db:
        db.execute(text("""
            WITH etf AS (
                INSERT INTO public.instrument_catalog_records
                    (instrument_id, identity_key, public_key, exchange, tradingsymbol, lifecycle_status,
                     instrument_type, lot_size, tick_size, current_generation_id)
                VALUES (gen_random_uuid(), 'NSE:NIFTYBEES', 'NSE:NIFTYBEES', 'NSE', :symbol, 'active',
                        'EQ', 1, 0.05, :generation) RETURNING instrument_id
            )
            INSERT INTO public.instrument_broker_mappings
                (mapping_id, instrument_id, broker, broker_exchange, broker_symbol, broker_token,
                 valid_from_generation, is_current)
            SELECT gen_random_uuid(), instrument_id, 'kite', 'NSE', :symbol, :token, :generation, true FROM etf
        """), dict(symbol=ETF, generation=generation, token=equity.INFY_TOKEN))


async def schedule(env, client, monkeypatch):
    from backend.api.services import hosted_lifecycle
    from backend.strategies import market_session, repository, scheduling, service
    from tests.support.hosted_fakes import make_request

    repo = repository.SqlAlchemyStrategyRepository(env.factory)
    scheduled = {}
    for name in (ETF, "spread"):
        setup = repo.create_strategy(
            owner_id=OWNER, name=name, description=None, execution_mode="live", job_kind="continuous",
            account_scope=env.account_scope, max_duration_s=60000, progress_deadline_s=600, stale_exit_policy="none",
        )
        version = repo.create_version(
            strategy_id=setup.id, source="pass", source_sha256="a" * 64, parameters_schema={},
            capabilities_snapshot=service.build_capabilities_snapshot(trade=True, data=True), created_by=OWNER,
            risk_policy={"allowed_structure_families": ["vertical_spread"], "naked_permitted": False}
            if name == "spread" else None,
        )
        response = await client.put(f"/api/strategies/{setup.id}/admission-policy",
                                    json={"allocation_inr": 5_000_000})
        assert response.status_code == 200, response.text
        await governed._open_autonomous_grant(client, env, {"strategy_id": setup.id})
        scheduled[name] = repo.create_schedule(
            strategy_id=setup.id, version_id=version.id, owner_id=OWNER, job_kind="continuous",
            execution_mode="live", schedule_kind="market_session", at_time="09:15", exchange="NSE",
            start_offset_min=0, stop_offset_min=0,
        )

    # Supply a verified session covering the DB clock. Keep real occurrence,
    # job, launch, worker nonce, setup binding and proposal authorization.
    now = datetime.now(market_session.IST)
    opening = max(now.replace(hour=0, minute=0, second=0), now - timedelta(seconds=2))
    closing = min(now.replace(hour=23, minute=59, second=59), now + timedelta(hours=2))

    def hours(exchange, day):
        if day != now.date():
            raise RuntimeError("CALENDAR_DAY_NOT_COVERED")
        return (opening.time(), closing.time()), "offline-calendar"

    monkeypatch.setattr(market_session, "verified_session_day", hours)
    scheduler = scheduling.ScheduleScheduler(env.factory, job_submitter=scheduling.HostedJobSubmitter(env.factory))
    tick = scheduler.tick(now=now)
    assert len(tick["fired"]) == 2, tick
    attempts = {}
    for name, row in scheduled.items():
        job = repo.get_job_by_occurrence_key(f"{row.id}:{now.date()}")
        assert repo.claim_job(job.id, lease_owner="test", expected_lease_epoch=0, expected_attempt=1,
                              lease_until=env.lease_until)
        prepared = await hosted_lifecycle.prepare_launch(
            make_request(env.app), strategy_repo=repo, worker_repo=env.app.state.algo_worker_repository,
            job_id=job.id, lease_owner="test", lease_epoch=1, attempt=1,
        )
        attempts[name] = dict(strategy_id=row.strategy_id, job_id=job.id, run_id=prepared["run_id"],
                              child_headers={"Authorization": f"Bearer {prepared['worker_token']}",
                                             "X-Worker-Session-Nonce": prepared["session_nonce"]})
    assert not scheduler.tick(now=now)["fired"]
    return attempts


async def decision(client, worker, action, **fields):
    response = await client.post(
        f"/api/algo-workers/worker/decisions/{action}", headers=worker["child_headers"],
        json={"strategy_run_id": worker["run_id"], **fields},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def freeze(client, worker, target):
    claim = await decision(client, worker, "begin", trigger_key="scheduled-open",
                           snapshot={"event": "opening"}, watermark={"cursors": {"1": ["101", 1]}})
    pins = {key: claim[key] for key in ("evaluation_id", "trigger_key", "revision", "lease_epoch")}
    return await decision(client, worker, "commit", **pins, next_state={"decided": True}, proposal=target)


def assert_recovered_etf_trace(env, worker, request_id, plan_id, claim_id):
    from backend.journaling.live_projector import LiveJournalProjector
    from backend.journaling.repository import JournalRepository
    from backend.journaling.strategy_journal import StrategyJournal, local_day

    # The ingestion fixture suppresses background projection. Replay the real
    # projector twice and require a single episode for the recovered fill.
    projector = LiveJournalProjector(repository=JournalRepository(env.factory))
    projector.project()
    projector.project()
    with env.factory() as db:
        trace = db.execute(text("""
            SELECT c.claim_id, o.broker_order_id, f.trade_id, f.quantity, b.net_quantity, f.fill_timestamp
            FROM hosted_strategies h
            JOIN strategy_jobs j ON j.strategy_id=h.id AND j.owner_id=h.owner_id
            JOIN algo_worker_runs w ON w.strategy_run_id=j.run_id AND w.token_id=j.token_id
            JOIN hosted_session_decisions d ON d.job_id=j.id AND d.run_id=w.strategy_run_id
                AND d.attempt=j.attempt AND d.lease_epoch=j.lease_epoch AND d.version_id=j.version_id
            JOIN strategy_plans p ON p.strategy_id=h.id AND p.evaluation_id=d.evaluation_id
                AND p.job_id=j.id AND p.plan_id::text=d.proposal_result#>>'{plan,plan_id}'
            JOIN hosted_execution_requests r ON r.plan_id=p.plan_id AND r.plan_hash=p.plan_hash
                AND r.job_id=j.id AND r.strategy_run_id=w.strategy_run_id AND r.token_id=w.token_id
                AND r.attempt=j.attempt AND r.lease_epoch=j.lease_epoch AND r.evaluation_id=d.evaluation_id
            JOIN order_request_steps s ON s.request_id=r.request_id AND s.plan_id=p.plan_id
            JOIN kite_write_claims c ON c.claim_id=s.detail->>'kite_write_claim_id' AND c.account_id=r.account_id
            JOIN kite_write_claim_orders o ON o.claim_id=c.claim_id AND o.account_id=c.account_id
                AND s.broker_order_ids=jsonb_build_array(o.broker_order_id)
            JOIN order_trade_fills f ON f.account_id=o.account_id AND f.order_id=o.broker_order_id
            JOIN strategy_position_projection b ON b.strategy_id=h.id AND b.account_id=f.account_id
                AND b.instrument_token=f.instrument_token AND b.product=f.product AND b.execution_environment='live'
            JOIN journal_execution_facts x ON x.source_fact_key=f.account_id || ':' || f.trade_id
                AND x.order_id=f.order_id AND x.trade_id=f.trade_id AND x.quantity=f.quantity
            JOIN journal_episodes e ON e.id=x.episode_id
            JOIN journal_execution_contexts ctx ON ctx.id=e.execution_context_id AND ctx.external_run_id=j.run_id
            WHERE h.id=:strategy_id AND h.owner_id=:owner AND j.id=:job_id AND j.run_id=:run_id
              AND j.attempt=1 AND d.status='delivered' AND d.trigger_key='scheduled-open'
              AND r.request_id=:request AND r.status='executed' AND r.live_state='settled'
              AND p.plan_id=:plan AND s.step_no=1 AND s.state='filled'
              AND c.state='terminal' AND c.fills_accounted_quantity=c.filled_quantity
              AND f.account_id=:account AND f.tradingsymbol=:symbol AND f.product='CNC'
        """), dict(strategy_id=worker["strategy_id"], job_id=worker["job_id"], run_id=worker["run_id"],
                   owner=OWNER, request=request_id, plan=plan_id, account=env.account_scope, symbol=ETF)).one()
    assert tuple(trace[:5]) == (claim_id, "MIS-1", "MIS-1-5", 5, 5)
    review = StrategyJournal(env.factory).day(owner=OWNER, environment="live", day=local_day(trace.fill_timestamp))
    trade, = [item for item in review["trades"] if item["strategy_id"] == worker["strategy_id"]]
    leg, = trade["legs"]
    fill, = leg["fills"]
    assert (leg["symbol"], leg["open_quantity"], fill["order_id"], fill["trade_id"]) == (ETF, 5, "MIS-1", "MIS-1-5")


@pytest.mark.asyncio
async def test_scheduled_etf_and_spread_recover_original_work(pg, live_env, mis_kite, monkeypatch):
    from backend.algo_runtime.intent_bridge import KiteOrdersIntentHandler
    from backend.strategies.proposals import ProposalStore

    monkeypatch.setattr("backend.platform.owner_alerts._send", AsyncMock())
    monkeypatch.delenv("OPTION_SHARED_HEDGE_RELEASE_ENABLED", raising=False)
    catalog(pg["factory"])
    monkeypatch.setattr(equity, "INFY", ETF)
    monkeypatch.setattr(mis_kite, "margins", lambda: {"equity": {"available": {"live_balance": 5_000_000.0}}})
    etf_writer = KiteOrdersIntentHandler(session_factory=pg["factory"])
    order_ids = ("peer-hedge", "peer-short", "hedge", "short")
    venue = options._FakeBroker(order_ids=order_ids)

    class Broker:
        async def handle(self, intent, *, context=None):
            handler = etf_writer if intent.payload["order"]["product"] == "CNC" else venue
            return await handler.handle(intent, context=context)

    env = options._Env(pg, live_env, broker=Broker())
    governed._include_execution_routes(env.app)
    async with aclosing(await options._operator_client(env.app)) as client:
        workers = await schedule(env, client, monkeypatch)
        etf = {"target_kind": "single_instrument", "payload": {
            "instrument_token": equity.INFY_TOKEN, "exchange": "NSE", "tradingsymbol": ETF,
            "product": "CNC", "target_quantity": 5, "reference_price": 1500.0,
        }}
        frozen = {}
        submit = ProposalStore.submit
        fault = Faults("proposal_accepted")

        def stop_after_acceptance(store, submission):
            result = submit(store, submission)
            assert result["status"] == "validated", result
            frozen[submission.strategy_id] = result["plan"]["plan_id"]
            if submission.strategy_id == workers[ETF]["strategy_id"]:
                fault.checkpoint("proposal_accepted")
            return result

        with monkeypatch.context() as patch:
            patch.setattr(ProposalStore, "submit", stop_after_acceptance)
            lost, spread = await asyncio.gather(
                freeze(client, workers[ETF], etf),
                freeze(client, workers["spread"], options._option_payload(phase="entry")),
                return_exceptions=True,
            )
        assert isinstance(lost, ProcessStopped), repr(lost)
        assert isinstance(spread, dict), repr(spread)
        assert spread["status"] == "delivered", spread

        saved = await decision(client, workers[ETF], "checkpoint")
        assert saved["pending_trigger"] == "scheduled-open" and saved["state"] == {"decided": True}
        for name, worker in workers.items():
            restored = await decision(client, worker, "begin", trigger_key="scheduled-open",
                                      snapshot={"event": "opening"}, watermark={"cursors": {"1": ["101", 1]}})
            assert restored["proposal_result"]["plan"]["plan_id"] == frozen[worker["strategy_id"]]
            assert (await decision(client, worker, "checkpoint"))["pending_trigger"] is None
        with env.factory() as db:
            assert db.scalar(text("SELECT count(*) FROM public.strategy_plans")) == 2

        peer = await options._prepare_live_attempt(client, account_scope=env.account_scope, lease_until=env.lease_until)
        proposal = await options._submit_proposal(client, peer, options._option_payload(phase="entry"),
                                                  account_scope=env.account_scope)
        peer_plan = proposal.json()["plan"]["plan_id"]
        response, _ = await options._execute(client, peer["strategy_id"], peer_plan)
        assert response.status_code == 200, response.text

        async def fill(worker, order, qty, *, partial=False, continuation=False):
            hedge = order.endswith("hedge")
            # The second trade belongs to the original hedge intent.
            ingest = structures._ingest_protection_fill if continuation else options._ingest_fill
            ingest(
                env.factory, account_id=env.account_scope, order_id=order,
                **({} if continuation else {"run_id": worker["run_id"]}),
                trade_id=f"{order}-{qty}", quantity=qty, side="BUY" if hedge else "SELL",
                symbol=options.OPT_HEDGE if hedge else options.OPT_SHORT,
                token=options.OPT_HEDGE_TOKEN if hedge else options.OPT_SHORT_TOKEN, terminal=not partial,
            )
            if continuation:
                with env.factory.begin() as db:
                    db.execute(text("""
                        UPDATE public.order_state_projection SET last_seen_filled_quantity = :total
                        WHERE account_id = :account AND order_id = :order
                    """), dict(total=options.LOT, account=env.account_scope, order=order))
            return await env.consumer().poll_once()

        assert (await fill(peer, "peer-hedge", options.LOT))["sequence_released"] == 1
        assert (await fill(peer, "peer-short", options.LOT))["filled"] == 1
        peer_run = structures._option_run(env.factory, peer_plan)
        assert peer_run["status"] == "entered", peer_run

        async def request(name):
            worker = workers[name]
            return await governed._child_request_execution(
                client, worker, frozen[worker["strategy_id"]], key=f"milestone-{name}"
            )

        # Seed inventory admitted by the previous policy. The current policy
        # must refuse this second spread even before its first leg is sent.
        from backend.strategies import financing

        with env.factory() as db:
            plan = db.execute(text("""
                SELECT plan_id, strategy_id, account_id, resolved_plan FROM public.strategy_plans
                WHERE plan_id=:plan
            """), {"plan": frozen[workers["spread"]["strategy_id"]]}).mappings().one()
            conflict = financing.option_direction_conflict(db, plan, execution_environment="live")
            assert conflict["conflicting_strategy_id"] == peer["strategy_id"]
        current_policy = financing.option_direction_conflict
        monkeypatch.setattr(financing, "option_direction_conflict", lambda *args, **kwargs: None)
        investing, trading = await asyncio.gather(request(ETF), request("spread"))
        assert investing["status"] == trading["status"] == "queued", (investing, trading)

        from backend.broker_api.orders import admission, service
        from backend.broker_api.orders.writer import KiteWriter, connect_writer_database
        from backend.strategies.execution_requests import ExecutionRequestService
        from backend.strategies.plan_pipeline import PlanExecutionPipeline

        monkeypatch.setattr("backend.strategies.execution_requests.alert_owner_nowait", Mock())
        monkeypatch.setattr("backend.api.services.protection_runtime.alert_owner_nowait", Mock())
        monkeypatch.setattr("backend.api.services.protection_runtime.publish_event", AsyncMock())

        @asynccontextmanager
        async def writer_process():
            writer = KiteWriter()
            writer._interval = 0
            monkeypatch.setattr(service, "kite_writer", writer)
            ready = asyncio.Event()
            writer.start(lambda: connect_writer_database(pg["dsn"]),
                         before_ownership=lambda conn: admission.recover_pending(conn, env.factory),
                         on_ownership=lambda owned: ready.set() if owned else None)
            try:
                await asyncio.wait_for(ready.wait(), timeout=5)
                pipeline = PlanExecutionPipeline(env.factory, live_executor_factory=lambda: env.executor,
                                                 margin_reader=env.executor._margin_reader)
                yield ExecutionRequestService(env.factory, pipeline=pipeline)
            finally:
                await writer.stop()

        async def drop_reply(*args, **kwargs):
            raise ProcessStopped()

        request_id = investing["request_id"]
        async with writer_process() as requests:
            assert len(requests.claim_next(limit=5)) == 2
            result = await requests.dispatch(trading["request_id"])
            assert result["status"] == "executed", (result["refusal_code"], result["refusal_detail"])
            assert len(venue.calls) == 3
            with monkeypatch.context() as patch:
                patch.setattr(service.OrdersService, "_record_accepted_claim", staticmethod(drop_reply))
                with pytest.raises(ProcessStopped):
                    await requests.dispatch(request_id)
            assert list(mis_kite.placed) == ["MIS-1"]
            assert mis_kite.placed["MIS-1"]["product"] == "CNC"

        async with writer_process() as restarted:
            restarted.recover_single_orders(now=datetime.now(timezone.utc))
            assert restarted.get(request_id)["status"] == "dispatch_unresolved"
            assert not restarted.claim_next()
            with env.factory() as db:
                unknown, = admission.list_open_claims(db)
                assert unknown["state"] == "unknown"
            await equity._mis_fill(mis_kite, env, "MIS-1", 5, publish=False)
            restarted.recover_single_orders(now=datetime.now(timezone.utc))
            assert restarted.get(request_id)["status"] == "executed"
            assert (await env.consumer().poll_once())["filled"] == 1
            assert list(mis_kite.placed) == ["MIS-1"]

            etf_plan = frozen[workers[ETF]["strategy_id"]]
            step = equity._claim(env.factory, etf_plan, 1)
            assert step["state"] == "filled"
            assert step["detail"]["kite_write_claim_id"] == unknown["claim_id"]
            assert equity._execution(env.factory, etf_plan)["state"] == "settled"

        spread = workers["spread"]
        assert (await fill(spread, "hedge", 40, partial=True))["partial"] == 1
        assert len(venue.calls) == 3
        assert (await fill(spread, "hedge", 35, continuation=True))["sequence_released"] == 1
        assert (await fill(spread, "short", options.LOT))["filled"] == 1
        monkeypatch.setattr(financing, "option_direction_conflict", current_policy)
        assert (await env.executor.release_sequence())["released"] == 0
        assert [(call.payload["order"]["tradingsymbol"], call.payload["order"]["transaction_type"])
                for call, _ in venue.calls] == [(options.OPT_HEDGE, "BUY"), (options.OPT_SHORT, "SELL")] * 2
        spread_run = structures._option_run(env.factory, frozen[spread["strategy_id"]])
        assert spread_run["status"] == "entered"

        from backend.strategies.attribution import publish_book_now

        def book(worker):
            publish_book_now(env.factory, account_id=env.account_scope, strategy_id=worker["strategy_id"],
                             execution_environment="live")
            with env.factory() as db:
                return list(db.execute(text("""
                    SELECT product, tradingsymbol, net_quantity, unresolved_reason
                    FROM public.strategy_position_projection
                    WHERE strategy_id = :strategy AND execution_environment = 'live' AND net_quantity <> 0
                    ORDER BY net_quantity
                """), {"strategy": worker["strategy_id"]}))

        vertical = [("NRML", options.OPT_SHORT, -options.LOT, None), ("NRML", options.OPT_HEDGE, options.LOT, None)]
        holding = [("CNC", ETF, 5, None)]
        assert book(spread) == book(peer) == vertical
        assert book(workers[ETF]) == holding

        assert_recovered_etf_trace(env, workers[ETF], request_id, etf_plan, unknown["claim_id"])

        # A dead worker's stale policy must leave the peer's identical legs intact.
        structures._arm_stale_protection(env.factory, spread["run_id"])
        structures._revoke_worker_token(env.factory, spread["run_id"])
        basket = structures._ProtectionBasket(env.factory)
        clock = structures._S5Clock()

        # Independent simulated order history, including fills which the local
        # projection may temporarily mark uncertain.
        def completed(order_id, order):
            symbol = order["tradingsymbol"]
            return dict(order_id=order_id, exchange="NFO", product="NRML", tradingsymbol=symbol,
                        instrument_token=options.OPT_SHORT_TOKEN if symbol == options.OPT_SHORT else options.OPT_HEDGE_TOKEN,
                        transaction_type=order["transaction_type"], quantity=order["quantity"],
                        status="COMPLETE", filled_quantity=order["quantity"], pending_quantity=0)

        history = [completed(order_id, intent.payload["order"])
                   for order_id, (intent, _) in zip(order_ids, venue.calls, strict=True)]
        orders = Mock(side_effect=lambda: list(history))
        protection = structures._protection_runtime(env.factory, basket, now_fn=clock, orders=orders)

        async def evaluate(expected):
            report = await protection.evaluate_once()
            assert report["errors"] == 0 and len(basket.placed) == expected, report
            clock.advance(120)

        def confirm(run, symbol, side, token):
            leg, = structures._submitted_stage_legs(env.factory, run["id"])
            assert (leg["tradingsymbol"], leg["transaction_type"], leg["quantity"]) == (symbol, side, options.LOT)
            history.append(completed(leg["order_id"], leg))
            structures._ingest_protection_fill(
                env.factory, account_id=env.account_scope, order_id=leg["order_id"], trade_id=f"exit-{leg['order_id']}",
                quantity=options.LOT, side=side, symbol=symbol, token=token,
            )

        # A manual BUY leaves exactly one setup's expected short in the account.
        # Even with the peer proof enabled this is not proof of which lot remains.
        await evaluate(0)
        positions = structures._fake_kite_positions
        with monkeypatch.context() as patch:
            patch.setenv("OPTION_SHARED_HEDGE_RELEASE_ENABLED", "1")
            for bought in (options.LOT, options.LOT // 2):
                def manual_close(factory, account):
                    snapshot = positions(factory, account)
                    short, = [row for row in snapshot["net"] if row["tradingsymbol"] == options.OPT_SHORT]
                    assert short["quantity"] == -2 * options.LOT
                    short["quantity"] += bought
                    short["day_buy_quantity"] += bought
                    return snapshot

                patch.setattr(structures, "_fake_kite_positions", manual_close)
                await evaluate(0)
            patch.setattr(structures, "_fake_kite_positions", positions)
            await evaluate(1)
        confirm(spread_run, options.OPT_SHORT, "BUY", options.OPT_SHORT_TOKEN)

        # The same fully reconciled evidence is insufficient without opt-in.
        await evaluate(1)
        monkeypatch.setenv("OPTION_SHARED_HEDGE_RELEASE_ENABLED", "1")
        # Neither an unreadable venue nor an order absent from our local
        # projection can be treated as a clean broker order snapshot.
        orders.reset_mock()
        orders.side_effect = lambda: None
        await evaluate(1)
        orders.assert_called()
        orders.reset_mock()
        orders.side_effect = lambda: list(history)
        history.append(dict(history[0], order_id="outside", status="OPEN", filled_quantity=0,
                            pending_quantity=options.LOT))
        await evaluate(1)
        orders.assert_called()
        history.pop()

        # Make an otherwise clean broker read too old at verification.
        from time import monotonic

        with monkeypatch.context() as patch:
            patch.setattr("backend.options.protection.shared_exit.monotonic", lambda: monotonic() + 6)
            await evaluate(1)

        # Extra broker exposure cannot be explained by the sibling's owned book.
        def drift(factory, account):
            snapshot = positions(factory, account)
            short, = [row for row in snapshot["net"] if row["tradingsymbol"] == options.OPT_SHORT]
            assert short["quantity"] == -options.LOT
            short["quantity"] -= options.LOT
            short["day_sell_quantity"] += options.LOT
            return snapshot

        with monkeypatch.context() as patch:
            patch.setattr(structures, "_fake_kite_positions", drift)
            await evaluate(1)

        # Pending backup or uncertain entry fills also defeat the ownership proof.
        def peer_evidence(statement):
            with env.factory.begin() as db:
                assert db.execute(text(statement), {"peer": peer_run["id"], "account": env.account_scope}).rowcount == 1

        assert "backup_stops" not in peer_run["metadata"]
        peer_evidence("""
            UPDATE public.option_run_states
            SET metadata = metadata || '{"backup_stops":{"peer":{"alert_id":"pending"}}}'::jsonb
            WHERE strategy_run_id = :peer
        """)
        # Keep the synthetic backup pending during evaluation, before the broker sweep.
        assert (await protection.evaluate_runs(None))["errors"] == 0
        assert len(basket.placed) == 1
        clock.advance(120)
        peer_evidence("""
            UPDATE public.option_run_states SET metadata = metadata - 'backup_stops'
            WHERE strategy_run_id = :peer
        """)
        peer_evidence("""
            UPDATE public.order_state_projection SET terminal = false, latest_status = 'OPEN'
            WHERE account_id = :account AND order_id = 'peer-hedge'
        """)
        await evaluate(1)
        peer_evidence("""
            UPDATE public.order_state_projection SET terminal = true, latest_status = 'COMPLETE'
            WHERE account_id = :account AND order_id = 'peer-hedge'
        """)
        assert book(spread) == vertical[1:]
        assert book(peer) == vertical

        from backend.options.execution.durable_store import DurableOptionRunStore

        orders.reset_mock()
        await evaluate(2)
        orders.assert_called()
        durable = DurableOptionRunStore(session_factory=env.factory).get_run(spread_run["id"])
        assert any(row.get("peer_inventory_verified") for row in durable.orders)
        confirm(spread_run, options.OPT_HEDGE, "SELL", options.OPT_HEDGE_TOKEN)
        await evaluate(2)
        assert structures._owner_row(env.factory, spread_run["id"])["state"] == "released"
        assert structures._owner_row(env.factory, peer_run["id"])["owner_run_id"] == peer["run_id"]
        assert book(spread) == []
        assert book(peer) == vertical
        assert book(workers[ETF]) == holding
