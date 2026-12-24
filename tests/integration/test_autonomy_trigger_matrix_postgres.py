"""Offline session + independent option exit boundaries. Not a live qualification.

Only the worker session ledger, frozen plan and option run store use scratch PG.
Calendar, worker transport, venue, broker projections and process loss are simulated.
"""
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from tests.integration.test_platform_telemetry_postgres import pg  # noqa: F401
from tests.integration.test_session_decisions_postgres import PROPOSAL, worker  # noqa: F401
from tests.integration.test_setup_load_postgres import _setup


pytestmark = pytest.mark.skipif(os.getenv("AUTONOMY_MATRIX_PG_TEST") != "1", reason="disposable PG opt-in")
EVENTS = ("price", "indicator", "screener", "fill", "position")
ROWS = ("received_tick", "sampled_tick", "seconds", "minutes", "session", "daily", "weekly", "monthly", *EVENTS)
FAULTS = ("clean", "child", "runner", "app", "host", "network", "feed", "token", "stall",
          "ambiguous", "partial", "storage", "pause")


@pytest.fixture(scope="module")
def factory(worker):
    # Reuse the migrated paper catalog and leave an unrelated active sibling.
    engine = create_engine(worker[1].kw["bind"].url, pool_size=3, max_overflow=0, pool_timeout=2)
    try:
        yield sessionmaker(bind=engine)
    finally:
        engine.dispose()


async def _protect(factory, key, fault):
    from tests.strategies.faults import Faults, ProcessStopped
    from backend.broker_api.orders.writer import OrderNotSent
    from backend.execution.reduction.models import BrokerPosition
    from backend.options.execution.durable_store import DurableOptionRunStore
    from backend.options.execution.models import OptionRunCreateRequest
    from backend.options.protection.staged_exit import StagedStructureExit

    script = {"network": "before_send", "app": "before_persistence", "ambiguous": "reply_lost"}
    venue = Faults(*([script[fault]] if fault in script else []))
    store = DurableOptionRunStore(session_factory=factory)
    symbol = "NIFTY26D2225800CE"
    run_id = f"opt_run_{key}"
    run = store.create_run(OptionRunCreateRequest(
        strategy_run_id=run_id, strategy_name=key, product="NRML", metadata={"execution_environment": "live"},
        legs=[dict(leg_id="hedge", tradingsymbol=symbol, instrument_token=1234,
                   transaction_type="BUY", quantity=65, lot_size=5)],
    ))
    run.status = "entered"
    run.trades = [dict(leg_id="hedge", transaction_type="BUY", quantity=65)]
    store.save_run(run)
    receipts = []
    status = {}
    timeline = []

    async def place(*, legs, idempotency_key, **_):
        leg, = legs
        try:
            order = venue.place(leg, idempotency_key)
        except OrderNotSent as exc:
            receipts.append(dict(client_order_ref=leg["client_order_ref"], status="failed",
                                 claim_state="not_sent", error_json={"not_sent": True}))
            return {"legs": [{"index": 0, "error": exc.detail}]}
        return {"legs": [{"index": 0, "order_id": order}]}

    async def sweep(*, duplicate_updates=False):
        # Reopen persisted claims after every step. Only venue observations survive here.
        reopened = DurableOptionRunStore(session_factory=factory)
        record = reopened.record_orders

        def persist(*args, **kwargs):
            venue.checkpoint("before_persistence")
            return record(*args, **kwargs)

        reopened.record_orders = persist
        def evidence():
            db = factory()
            execute = db.execute

            def project(statement, *args, **kwargs):
                if "kite_write_claims" in str(statement):
                    result = MagicMock()
                    result.mappings.return_value.all.return_value = receipts
                    return result
                return execute(statement, *args, **kwargs)

            db.execute = project
            return db
        net = 65 - sum(f["quantity"] for f in venue.fills)
        staged = StagedStructureExit(
            session_factory=evidence, run_store=reopened, place_orders=place,
            clock=lambda: venue.now, load_broker_positions=AsyncMock(return_value={
                ("NFO", symbol, "NRML"): BrokerPosition("NFO", symbol, 1234, "NRML", net, 65, 65-net),
            }),
        )
        staged.resolve_run_for_worker_run = lambda **_: (reopened.get_run(run_id), {})
        copies = 2 if duplicate_updates else 1
        staged.order_fills = Mock(return_value={oid: [f for f in venue.fills if f["order_id"] == oid] * copies
                                               for oid in status})
        staged.order_terminal_status = Mock(return_value=status)
        result = await staged.submit(worker_run={"strategy_run_id": key, "account_scope": "kite:test"},
                                     trigger={"status": "triggered"})
        timeline.append(result.get("reason"))
        return result

    def publish(order, state):
        ref = venue.accepted[order]["leg"]["client_order_ref"]
        qty = sum(f["quantity"] for f in venue.fills if f["order_id"] == order)
        receipts.append(dict(ref=ref, client_order_ref=ref, broker_order_id=order, broker_status=state,
                             state="terminal", filled_quantity=qty, autoslice=False, status="submitted"))
        status[order] = f"{state}|TERMINAL"

    if fault == "app":
        with pytest.raises(ProcessStopped):
            await sweep()
    elif fault == "ambiguous":
        assert (await sweep())["reason"] == "stage_send_unknown"
    elif fault == "network":
        assert (await sweep())["reason"] == "stage_not_sent"
        assert not venue.accepted and store.get_run(run_id).orders
        assert (await sweep())["submitted"]
    else:
        assert (await sweep())["submitted"]
    if fault in ("app", "ambiguous"):
        venue.advance(301)
        assert (await sweep())["reason"] == "stage_send_unknown"
    assert list(venue.accepted) == ["close-1"]
    if fault == "partial":
        venue.fill("close-1", 30)
        publish("close-1", "CANCELLED")
        # A late fill after the initial cancel observation changes residual sizing.
        venue.fill("close-1", 5)
        publish("close-1", "CANCELLED")
        venue.advance(301)
        assert (await sweep())["submitted"]
        assert venue.accepted["close-2"]["leg"]["quantity"] == 30
        venue.fill("close-2", 30)
        publish("close-2", "COMPLETE")
    else:
        venue.fill("close-1", 65)
        publish("close-1", "COMPLETE")
    # Deliver duplicate broker rows to the real fill translator and row-locked append.
    final = await sweep(duplicate_updates=True)
    assert final["complete"], final
    saved = store.get_run(run_id)
    assert saved.status == "exited" and StagedStructureExit.own_open_by_leg(saved) == {"hedge": 0}
    assert len(saved.trades) == 1 + len(venue.fills)
    assert [(t["trade_id"], t["quantity"]) for t in saved.trades[1:]] == [
        (fill["trade_id"], fill["quantity"]) for fill in venue.fills
    ]
    assert saved.metadata["protection_exit_evidence"] == "confirmed_exit_fills"
    assert len(venue.attempts) == 1 + int(fault in ("network", "partial"))
    return dict(protection=timeline, sends=len(venue.attempts), orders=list(venue.accepted),
                fills=[(f["trade_id"], f["quantity"]) for f in venue.fills], residual=0)


def _feed_recovery(fault):
    from backend.broker_api.orders.market_runtime_client import FeedGap, OrderedTickSubscription

    def subscribe():
        return OrderedTickSubscription(maxsize=1, max_age_seconds=5, on_close=lambda: None,
                                       cursors={1: ("101", 4)})

    tick = dict(instrument_token=100, sequence=5, shard_id=1, feed_epoch="101", received_at=datetime.now(timezone.utc))
    if fault == "feed":
        for reason, changes in [
            ("sequence_gap", {"sequence": 6}), ("duplicate_or_reordered", {"sequence": 4}),
            ("duplicate_or_reordered", {"sequence": 3}), ("epoch_changed", {"feed_epoch": "102"}),
            ("stale_or_invalid_timestamp", {"received_at": tick["received_at"] - timedelta(seconds=60)}),
            ("queue_overflow", {}),
        ]:
            sub = subscribe()
            sub._put_nowait(dict(tick, **changes))
            if not changes:
                sub._put_nowait(dict(tick, sequence=6))
            with pytest.raises(FeedGap, match=reason):
                sub.get_nowait()
    else:
        sub = subscribe()
        sub._fail("shard_disconnected")
        with pytest.raises(FeedGap, match="shard_disconnected"):
            sub.get_nowait()
    restored = subscribe()
    restored._put_nowait(tick)
    assert restored.get_nowait() == tick


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ROWS)
@pytest.mark.parametrize("fault", FAULTS)
async def test_trigger_fault(factory, kind, fault, record_property):
    from tests.strategies.faults import Faults, ProcessStopped
    from backend.api.routers.worker_proposals import _submit_envelope
    from backend.strategies.models import StrategyJob
    from backend.strategies.proposals import ProposalStore
    from backend.strategies.session_decisions import Begin, Commit, SessionDecisions
    from kite_algo_worker.cadence import Cadence, Trigger

    key = f"matrix-{kind}-{fault}"
    start = datetime.now(timezone.utc) - timedelta(minutes=1)
    day = start.date().isoformat()
    ctx = _setup(factory, 0, start, case_id=key).ctx
    ctx.client.preview_cadence = lambda *_: dict(status="ready", first_at=start.isoformat(), session_date=day,
                                                 cutoff=(start+timedelta(hours=1)).isoformat(), period_key=f"{kind}:{day}")
    trigger = Trigger(1, "event" if kind in EVENTS else kind, "NSE", instruments=(100,),
                      event_kind=kind if kind in EVENTS else "",
                      source="latest_quote" if kind in ("seconds", "minutes") else "clock")
    feedback = kind in ("fill", "position")
    timeline = []
    script = {"child": ["claimed", "ack"], "app": ["ack" if feedback else "plan"],
              "pause": ["pause"], "stall": ["claimed"]}
    stops = Faults(*script.get(fault, []))

    def sql(statement):
        with factory.begin() as db:
            result = db.execute(text(statement), {"key": key})
            return result.scalar() if result.returns_rows else result.rowcount

    def connect():
        with factory() as db:
            job = db.get(StrategyJob, key)
        return SessionDecisions(factory, job, key, ctx.run.session_nonce)

    ledger = connect()

    def submit(frozen):
        result = _submit_envelope(ProposalStore(session_factory=factory), frozen, ledger.scope, key)
        assert result.status == "validated"
        stops.checkpoint("plan")
        return result

    def finish(row):
        if row.status == "pending":
            row = ledger.deliver(row.evaluation_id, submit)
        # This adapter feeds synthetic market timestamps to the SDK while the
        # real PostgreSQL rows use wall time. Keep the exposed claim time on
        # the simulated clock so the freshness gate sees a coherent fixture.
        return dict(row, state=row.state_before, decision_time=(start + timedelta(seconds=2)).isoformat())

    def commit(payload, **_):
        row = finish(ledger.commit(Commit(**payload)))
        stops.checkpoint("ack")
        return row

    ctx.client.begin_decision = lambda payload, **_: finish(ledger.begin(Begin(**payload)))
    ctx.client.commit_decision = commit

    def callback(inputs):
        assert inputs["state"] == {} and inputs["revision"] == 0
        timeline.append(inputs["trigger_key"])
        stops.checkpoint("claimed")
        if stops.script and stops.script[0] == "pause":
            stops.script.popleft()
            sql("UPDATE strategy_jobs SET desired_state='paused' WHERE id=:key")
        return {"proposal": None if feedback else PROPOSAL, "next_state": {"count": 1}}

    def dispatch(fn=callback, replayed=False):
        cadence = Cadence(ctx, trigger, day=day)
        for seq in (1, 2) if kind == "sampled_tick" else (2,):
            now = start + timedelta(seconds=seq)
            data = dict(instrument_token=100, last_price=100+seq, received_at=now.isoformat(), replayed=replayed,
                        shard_id=1, feed_epoch="101", sequence=seq, cursors={"1": ["101", seq]},
                        producer="fixture", event_id=key, kind=kind, occurred_at=now.isoformat())
            result = cadence.dispatch(fn, data=data, now=now)
            if seq == 1:
                assert result["status"] == "skipped"
        return result

    def refused():
        with pytest.raises(HTTPException) as err:
            dispatch()
        assert err.value.detail["rejection_reason"] == "DECISION_AUTHORITY_LOST"

    if fault in ("child", "app", "stall"):
        with pytest.raises(ProcessStopped):
            dispatch()
        pending = ledger.checkpoint()
        assert pending["revision"] == int(fault == "app")
        if fault != "app" or not feedback:
            assert pending["pending_trigger"] == timeline[0]
        if fault == "stall":
            with pytest.raises(HTTPException) as err:
                ledger.begin(Begin(strategy_run_id=key, trigger_key="other", snapshot={}, watermark={}))
            assert err.value.detail["rejection_reason"] == "DECISION_BACKPRESSURE"
            from backend.api.services.protection import evaluate_backend_protection, validate_backend_protection_payload

            stale = validate_backend_protection_payload({
                "enabled": True, "operations": {"exit_on_worker_stale": True, "worker_stale_sec": 30},
            })
            response = evaluate_backend_protection(
                stale, state={}, positions=[dict(product="MIS", net_quantity=2, average_price=100, last_price=100,
                                                exchange="NSE", instrument_token=100)],
                heartbeat_age_sec=60, now=start, squareoff_schedule={},
            )
            assert response["triggered_rule"] == "worker_stale"
    elif fault == "runner":
        with factory.begin() as busy:
            busy.execute(text("SELECT id FROM strategy_jobs WHERE id='job' FOR UPDATE"))
            sql("UPDATE strategy_jobs SET lease_until=now()+interval '1 hour' WHERE id=:key")
            sql("UPDATE strategy_jobs SET lease_epoch=lease_epoch+1 WHERE id=:key")
            refused()
            assert sql("SELECT count(*) FROM strategy_jobs WHERE id IN ('job',:key) AND status='running'") == 2
            assert connect().checkpoint()["revision"] == 0
    elif fault in ("host", "pause"):
        if fault == "host":
            sql("UPDATE strategy_jobs SET desired_state='paused' WHERE id=:key")
        refused()
        ledger = connect()
        refused()
    elif fault in ("network", "feed"):
        assert dispatch(replayed=True)["status"] == "skipped"
        _feed_recovery(fault)
    elif fault == "token":
        sql("UPDATE algo_worker_tokens SET expires_at=now()-interval '1 second' WHERE token_id=:key")
        refused()
        sql("UPDATE algo_worker_tokens SET expires_at=NULL WHERE token_id=:key")
        ledger.nonce = "wrong-session"
        refused()
        ledger = connect()
        ledger.scope["account_id"] = "wrong-account"
        refused()
        _feed_recovery(fault)
    elif fault == "storage":
        def fail_commit(conn, cursor, statement, *args):
            if "UPDATE public.hosted_session_decisions" in statement:
                conn.connection.driver_connection.close()

        engine = factory.kw["bind"]
        event.listen(engine, "before_cursor_execute", fail_commit)
        try:
            with pytest.raises(DBAPIError, match="closed"):
                dispatch()
        finally:
            event.remove(engine, "before_cursor_execute", fail_commit)
        assert ledger.checkpoint()["revision"] == 0 and ledger.checkpoint()["pending_trigger"] == timeline[0]

    count = "SELECT count(*) FROM strategy_plans WHERE strategy_id=:key"
    assert sql(count) == int(fault == "app" and not feedback)
    protection = await _protect(factory, key, fault)
    if fault in ("host", "pause"):
        refused()
        sql("UPDATE strategy_jobs SET desired_state='started' WHERE id=:key")
    ledger = connect()
    if fault == "child":
        with pytest.raises(ProcessStopped):
            dispatch()
        assert ledger.checkpoint()["revision"] == 1
        ledger = connect()
    if feedback and fault == "clean":
        with pytest.raises(ValueError, match="cannot propose recursively"):
            dispatch(lambda _: {"proposal": PROPOSAL, "next_state": {}})
    result = dispatch()
    assert result["status"] == ("noop" if feedback else "delivered")
    assert not stops.script
    checkpoint = ledger.checkpoint()
    assert checkpoint["pending_trigger"] is None and checkpoint["revision"] == 1
    assert checkpoint["state"] == {"count": 1} and checkpoint["watermark"] == result["watermark"]
    assert len(set(timeline)) == 1
    assert dispatch(lambda _: pytest.fail("duplicate callback"))["decision_hash"] == result["decision_hash"]
    assert sql(count) == int(not feedback)
    assert sql("SELECT count(*) FROM hosted_session_decisions WHERE strategy_id=:key") == 1
    states = [hashlib.sha256(json.dumps(s, sort_keys=True).encode()).hexdigest()
              for s in (result["state"], checkpoint["state"])]
    record_property("evidence", json.dumps(dict(
        key=key, attempts=timeline, decision=result["decision_hash"], state_hashes=states,
        epochs=[1, ledger.job.lease_epoch], watermark=checkpoint["watermark"],
        pending=checkpoint["pending_trigger"], plan_count=sql(count), **protection,
    )))
