"""Real worker routes, fake clock-independent session, only a disposable PG at 127.0.0.1:15433."""

import asyncio
import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Event
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, text

from tests.integration.test_platform_telemetry_postgres import pg  # noqa: F401 - unique migrated scratch DB


pytestmark = pytest.mark.skipif(os.getenv("SESSION_DECISION_PG_TEST") != "1", reason="disposable PG opt-in")
ROOT = "/api/algo-workers/worker"
SCOPE = {"strategy_run_id": "run"}
PROPOSAL = {
    "target_kind": "single_instrument",
    "payload": {"exchange": "NSE", "tradingsymbol": "TEST", "instrument_token": 100,
                "product": "MIS", "target_quantity": 2},
}


@pytest.fixture(scope="module")
def worker(pg):
    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository
    from backend.api.routers import worker_executions, worker_proposals
    from backend.shared.serialization import _hash_token
    from backend.strategies.proposals import ProposalStore

    factory, _ = pg

    @event.listens_for(factory.kw["bind"], "begin")
    def bounded_lock(connection):
        connection.exec_driver_sql("SET LOCAL lock_timeout = '750ms'")

    now = datetime.now(timezone.utc)
    day = now.date().isoformat()
    occurrence = f"schedule:{day}"
    identity = dict(
        evaluation_kind="session_occurrence", evaluation_id=f"session:{occurrence}:0",
        schedule_id="schedule", session_date=day, occurrence_key=occurrence,
        due_at=(now - timedelta(minutes=10)).isoformat(), stop_at=(now + timedelta(hours=1)).isoformat(),
    )
    token, nonce = uuid4().hex, uuid4().hex
    with factory.begin() as db:
        db.execute(text("""
            INSERT INTO public.strategies (id, owner_id, name, account_scope)
                VALUES ('setup','owner','example','kite:paper');
            INSERT INTO public.hosted_strategies
                (id, owner_id, name, template_id, default_account_scope, max_duration_s,
                 progress_deadline_s, stale_exit_policy)
                VALUES ('setup','owner','example','hosted:setup','kite:paper',3600,300,'none');
            INSERT INTO public.hosted_strategy_versions
                (id, strategy_id, version, source, source_sha256, created_by)
                VALUES ('v1','setup',1,'pass',repeat('a',64),'owner'),
                       ('v2','setup',2,'pass',repeat('b',64),'owner');
            INSERT INTO public.algo_worker_tokens
                (token_id,name,token_hash,account_scope,allowed_actions,allowed_templates)
                VALUES ('child','test',:token_hash,'kite:paper','["proposals:submit"]','["hosted:setup"]');
            INSERT INTO public.algo_worker_runs
                (strategy_run_id,token_id,template_id,account_scope,execution_mode,worker_session_nonce)
                VALUES ('run','child','hosted:setup','kite:paper','paper',:nonce);
            INSERT INTO public.strategy_run_bindings
                (strategy_run_id,strategy_id,owner_id,account_id,execution_environment,bound_by,binding_source)
                VALUES ('run','setup','owner','kite:paper','paper','supervisor','hosted_job');
            INSERT INTO public.strategy_jobs
                (id,strategy_id,version_id,owner_id,account_scope,job_kind,execution_mode,occurrence_key,run_id,
                 token_id,lease_owner,lease_epoch,lease_until,status,max_duration_s,progress_deadline_s,identity_json)
                VALUES ('job','setup','v1','owner','kite:paper','continuous','paper',:occurrence,'run','child',
                        'supervisor',1,now()+interval '1 hour','running',3600,300,CAST(:identity AS jsonb));
            INSERT INTO public.instrument_catalog_generations (id,status,published_at) VALUES (:gen,'published',now());
            INSERT INTO public.instrument_catalog_records
                (instrument_id,identity_key,public_key,exchange,tradingsymbol,lifecycle_status,instrument_type,
                 lot_size,tick_size,current_generation_id)
                VALUES (:iid,'NSE:TEST','NSE:TEST','NSE','TEST','active','EQ',1,0.05,:gen);
            INSERT INTO public.instrument_broker_mappings
                (mapping_id,instrument_id,broker,broker_exchange,broker_symbol,broker_token,valid_from_generation,is_current)
                VALUES (:mid,:iid,'kite','NSE','TEST',100,:gen,true);
        """), dict(identity=json.dumps(identity), occurrence=occurrence, token_hash=_hash_token(token), nonce=nonce,
                   gen=str(uuid4()), iid=str(uuid4()), mid=str(uuid4())))
    app = FastAPI()
    app.include_router(worker_proposals.router, prefix="/api")
    app.include_router(worker_executions.router, prefix="/api")
    app.state.strategies_session_factory = factory
    app.state.algo_worker_repository = SqlAlchemyAlgoWorkerRepository(factory)
    app.state.proposal_store = ProposalStore(session_factory=factory)
    headers = {"Authorization": f"Bearer {token}", "X-Worker-Session-Nonce": nonce}
    return app, factory, headers, occurrence


def begin(key, seq):
    return dict(SCOPE, trigger_key=key, snapshot={"price": 99}, watermark={"cursors": {"1": ["123", seq]}})


def commit(claim, proposal=None):
    return dict(SCOPE, **{k: claim[k] for k in ("evaluation_id", "trigger_key", "revision", "lease_epoch")},
                next_state={"count": claim["revision"] + 1}, proposal=proposal)


@pytest.mark.asyncio
async def test_session_race_fences_crashes_and_replays_one_frozen_plan(worker, monkeypatch):
    app, factory, headers, occurrence = worker
    base = f"{ROOT}/decisions"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://session.test", headers=headers,
    ) as client:
        async def post(action, body, status=200):
            response = await client.post(f"{base}/{action}", json=body)
            assert response.status_code == status, response.text
            return response.json()

        from backend.api.routers import worker_proposals

        legacy_first = dict(SCOPE, strategy_id="setup", account_scope="kite:paper",
                            evaluation_id=f"session:{occurrence}:0", evaluation_kind="session_occurrence",
                            **PROPOSAL)
        for change in ("nonce", "lease"):
            async def retire_after_auth(request, **kwargs):
                with factory.begin() as db:
                    if change == "nonce":
                        db.execute(text("UPDATE algo_worker_runs SET worker_session_nonce='rotated' WHERE strategy_run_id='run'"))
                    else:
                        db.execute(text("UPDATE strategy_jobs SET lease_until=now()-interval '1 second' WHERE id='job'"))

            with monkeypatch.context() as patch:
                patch.setattr(worker_proposals, "_start_option_session_before_admission", retire_after_auth)
                response = await client.post(f"{ROOT}/proposals", json=legacy_first)
            assert response.status_code == 409
            assert response.json()["detail"]["rejection_reason"] == "DECISION_AUTHORITY_LOST"
            with factory.begin() as db:
                assert not db.scalar(text("SELECT count(*) FROM strategy_plans"))
                db.execute(text("UPDATE algo_worker_runs SET worker_session_nonce=:nonce WHERE strategy_run_id='run'"),
                           {"nonce": headers["X-Worker-Session-Nonce"]})
                db.execute(text("UPDATE strategy_jobs SET lease_until=now()+interval '1 hour' WHERE id='job'"))

        first = begin("tick:123:1:7:100", 7)
        claims = await asyncio.gather(post("begin", first), post("begin", first))
        assert claims[0] == claims[1]
        assert claims[0]["evaluation_id"] == f"session:{occurrence}:0"
        assert claims[0]["state"] == {}
        saved = await post("checkpoint", SCOPE)
        assert saved["revision"] == 0 and saved["watermark"] == {}
        assert saved["pending_trigger"] == first["trigger_key"]
        second = begin("tick:123:1:12:100", 12)
        assert (await post("begin", second, 409))["detail"]["rejection_reason"] == "DECISION_BACKPRESSURE"
        await post("begin", dict(first, snapshot={"price": 100}), 409)
        await post("commit", dict(commit(claims[0]), lease_epoch=2), 409)
        await post("commit", dict(commit(claims[0]), trigger_key="other"), 409)
        await post("commit", dict(commit(claims[0]), revision=1), 409)
        await post("commit", dict(commit(claims[0]), next_state={"too_big": "a" * 65536}), 409)
        noop = await post("commit", commit(claims[0]))
        assert noop["status"] == "noop" and noop["revision"] == 1
        assert await post("commit", commit(claims[0])) == noop
        await post("commit", dict(commit(claims[0]), next_state={"count": 2}), 409)
        assert await post("begin", first) == noop
        assert (await client.post(f"{ROOT}/proposals", json=dict(
            SCOPE, strategy_id="setup", account_scope="kite:paper", evaluation_id=noop["evaluation_id"],
            evaluation_kind="session_occurrence", **PROPOSAL,
        ))).status_code == 409
        await post("begin", begin("regressed", 4), 409)
        await post("begin", dict(second, snapshot={"input": {"replayed": True}}), 409)
        next_claim = await post("begin", second)
        assert next_claim["state"] == {"count": 1} and next_claim["evaluation_id"].endswith(":1")
        store = app.state.proposal_store
        real_submit = store.submit

        def before_send(submission):
            raise RuntimeError("crash before delivery")

        with monkeypatch.context() as patch:
            patch.setattr(store, "submit", before_send)
            with pytest.raises(RuntimeError, match="crash before delivery"):
                await post("commit", commit(next_claim, PROPOSAL))
        with factory() as db:
            assert db.scalar(text("SELECT count(*) FROM public.strategy_plans")) == 0
        assert (await post("checkpoint", SCOPE))["pending_trigger"] == second["trigger_key"]

        def lost_ack(submission):
            assert real_submit(submission)["status"] == "validated"
            raise RuntimeError("simulated lost acknowledgement")

        with monkeypatch.context() as patch:
            patch.setattr(store, "submit", lost_ack)
            with pytest.raises(RuntimeError, match="simulated lost acknowledgement"):
                await post("commit", commit(next_claim, PROPOSAL))
        saved = await post("checkpoint", SCOPE)
        assert saved["revision"] == 2 and saved["state"] == {"count": 2}
        assert saved["pending_trigger"] == second["trigger_key"]
        await post("begin", begin("third", 13), 409)
        await post("commit", commit(next_claim), 409)
        loop = asyncio.get_running_loop()
        entered_deliver, entered_legacy = asyncio.Event(), asyncio.Event()
        legacy_preflight, start_legacy = asyncio.Event(), asyncio.Event()
        release = Event()
        real_guard = worker_proposals.legacy_session_guard

        async def before_legacy_guard(request, **kwargs):
            # Let legacy auth finish updating token last-use before delivery
            # locks the token row. The race under test is the setup lock.
            assert request.url.path.endswith("/proposals")
            legacy_preflight.set()
            await start_legacy.wait()

        def delayed_submit(submission):
            loop.call_soon_threadsafe(entered_deliver.set)
            assert release.wait(5), "event loop did not release proposal delivery"
            return real_submit(submission)

        @contextmanager
        def seen_legacy(*args, **kwargs):
            loop.call_soon_threadsafe(entered_legacy.set)
            with real_guard(*args, **kwargs):
                yield

        with monkeypatch.context() as patch:
            patch.setattr(store, "submit", delayed_submit)
            patch.setattr(worker_proposals, "legacy_session_guard", seen_legacy)
            patch.setattr(worker_proposals, "_start_option_session_before_admission", before_legacy_guard)
            legacy = asyncio.create_task(client.post(f"{ROOT}/proposals", json=dict(
                SCOPE, strategy_id="setup", account_scope="kite:paper", evaluation_id=next_claim["evaluation_id"],
                evaluation_kind="session_occurrence", **PROPOSAL,
            )))
            await asyncio.wait_for(legacy_preflight.wait(), 3)
            delivery = asyncio.create_task(post("commit", commit(next_claim, PROPOSAL)))
            try:
                await asyncio.wait_for(entered_deliver.wait(), 3)
                start_legacy.set()
                await asyncio.wait_for(entered_legacy.wait(), 3)
                assert not legacy.done(), "legacy lock wait blocked the app event loop"
            finally:
                start_legacy.set()
                release.set()
                delivered, blocked_legacy = await asyncio.gather(delivery, legacy)
            assert blocked_legacy.status_code == 409, blocked_legacy.text
            assert blocked_legacy.json()["detail"]["rejection_reason"] == "SESSION_DECISION_LEDGER_REQUIRED"
        results = [await post("begin", second), delivered]
        assert results[0] == results[1] and results[0]["status"] == "delivered"
        assert results[0]["proposal_result"]["plan"]["plan_id"]
        assert (await post("checkpoint", SCOPE))["pending_trigger"] is None
        with factory.begin() as db:
            assert db.scalar(text("SELECT count(*) FROM public.strategy_plans")) == 1
            assert db.scalar(text("SELECT count(*) FROM public.algo_worker_runs")) == 1
            assert db.scalar(text("SELECT count(*) FROM public.hosted_execution_requests")) == 0
            assert db.scalar(text("SELECT count(*) FROM public.strategy_proposal_journal WHERE event='plan_created'")) == 1

        # A separate, explicit SDK call creates one request, even if its first
        # acknowledgement never reaches the strategy. Nothing dispatches it.
        from types import SimpleNamespace
        from fastapi.testclient import TestClient
        from kite_algo_worker.client import AlgoWorkerConfig, KiteAlgoWorkerClient
        from kite_algo_worker.decisions import request_decision_execution

        sdk = KiteAlgoWorkerClient(AlgoWorkerConfig(base_url="http://testserver", token="in-memory"))
        sdk.session.close()
        with TestClient(app, headers=headers) as transport:
            sdk.session = transport
            ctx = SimpleNamespace(
                run_id="run", template_id="hosted:setup", execution_mode="paper",
                session=SimpleNamespace(schedule_id="schedule", date=occurrence.split(":")[1]),
                run=SimpleNamespace(session_nonce=headers["X-Worker-Session-Nonce"],
                                    config=SimpleNamespace(account_scope="kite:paper")),
                request_execution=lambda plan, **kw: sdk.request_execution(
                    "run", plan, session_nonce=headers["X-Worker-Session-Nonce"], **kw,
                ),
            )
            original = request_decision_execution(ctx, results[0])
            retry = request_decision_execution(ctx, results[1])
            assert retry["request_id"] == original["request_id"]
            assert retry["idempotent"] and retry["status"] == "awaiting_approval"
        with factory.begin() as db:
            assert db.scalar(text("SELECT count(*) FROM public.hosted_execution_requests")) == 1
        from backend.platform.decision_journal import decision_journal

        monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:paper")
        journal = decision_journal(factory, owner="owner", strategy_id="setup", environment="paper")
        assert {item["outcome"] for item in journal["decisions"]} == {"hold", "proposed"}
        proposal, = [item for item in journal["decisions"] if item["outcome"] == "proposed"]
        assert proposal["changes"] == [{"instrument": "NSE:TEST", "target": 2, "previous": None}]
        assert decision_journal(factory, owner="owner", strategy_id="setup", environment="live")["decisions"] == []
        # Even a modified SDK cannot attach an order proposal to a historical
        # reconstruction or to feedback from an execution.
        for seq, (key, data) in enumerate((
            ("rebuild:123:1:13:100", {"replayed": True}),
            ("event:fill", {"kind": "fill"}),
            ("event:position", {"kind": "position"}),
        ), start=13):
            state_only = await post("begin", dict(begin(key, seq), snapshot={"input": data}))
            refused = await post("commit", commit(state_only, PROPOSAL), 409)
            assert refused["detail"]["rejection_reason"] == "DECISION_STATE_ONLY"
            assert (await post("commit", commit(state_only)))["status"] == "noop"
            assert (await post("checkpoint", SCOPE))["watermark"]["cursors"]["1"] == ["123", seq]
        missing_header = await client.post(f"{base}/begin", json=second, headers={"X-Worker-Session-Nonce": ""})
        assert missing_header.status_code == 409
        with factory.begin() as db:
            db.execute(text("UPDATE public.strategy_jobs SET lease_epoch=2 WHERE id='job'"))
        for stale in (first, second):
            blocked = await post("begin", stale, 409)
            assert blocked["detail"]["rejection_reason"] == "DECISION_BINDING_MISMATCH"
        await post("commit", commit(next_claim, PROPOSAL), 409)
        with factory.begin() as db:
            db.execute(text("UPDATE public.strategy_jobs SET version_id='v2' WHERE id='job'"))
        blocked = await post("checkpoint", SCOPE, 409)
        assert blocked["detail"]["rejection_reason"] == "DECISION_STATE_MIGRATION_REQUIRED"
        with factory.begin() as db:
            assert db.scalar(text("SELECT count(*) FROM public.strategy_plans")) == 1
            assert db.scalar(text("SELECT count(*) FROM public.hosted_session_decisions")) == 5
            assert db.scalar(text("SELECT count(*) FROM public.hosted_session_decisions WHERE status='noop'")) == 4


def test_practice_prices_skip_unfinished_bars_and_other_books(worker):
    from backend.platform.owner_views import practice_holdings
    from backend.strategies.models import HostedStrategy

    _, factory, _, _ = worker
    with factory() as db:
        db.execute(text("""
            INSERT INTO strategies (id, owner_id, name, account_scope)
                VALUES ('other','another-owner','another setup','different');
            INSERT INTO strategy_position_projection
            (account_id,strategy_id,execution_environment,identity_kind,identity_key,canonical_instrument_id,
             instrument_token,exchange,tradingsymbol,product,net_quantity,projection_version)
            VALUES ('kite:paper','setup','paper','canonical','a',gen_random_uuid(),100,'NSE','TEST','CNC',2,1),
                   ('kite:paper','setup','live','canonical','b',gen_random_uuid(),200,'NSE','LIVE','CNC',3,1),
                   ('different','other','paper','canonical','c',gen_random_uuid(),300,'NSE','OTHER','CNC',4,1);
            WITH doc AS (
                INSERT INTO exchange_calendar_source_documents
                (exchange,segment,official_source_reference,official_source_document_sha256,
                 canonical_csv_sha256,parser_version,calendar_version,actor,reason)
                VALUES ('NSE','CM','test',repeat('a',64),repeat('b',64),'test',9876,'test','test')
                RETURNING source_document_id
            )
            INSERT INTO exchange_calendar_sessions
            SELECT 'NSE','CM',current_date-n,9876,'REGULAR','09:15','15:30',true,source_document_id
            FROM doc, generate_series(2,3) n;
            INSERT INTO historical_candles (instrument_token,interval,ts,open,high,low,close,updated_at)
            SELECT 100,'day',CAST(current_date-n AS timestamp) AT TIME ZONE 'Asia/Kolkata',90,120,80,
                   100+n, (current_date-n + time '12:00') AT TIME ZONE 'Asia/Kolkata'
            FROM generate_series(2,3) n;
            UPDATE historical_candles SET updated_at=now() WHERE instrument_token=100 AND close=103
        """))
        result = practice_holdings(db, db.get(HostedStrategy, "setup"))
        assert result["marks"] == {"NSE:TEST": {
            "token": 100, "day": db.scalar(text("SELECT current_date-3")), "close": 103,
        }}
        assert result["reason"] is None


def test_portfolio_handoff_requires_reviewed_sources_fresh_paper_grant_and_settlement(worker):
    import hashlib
    from pathlib import Path
    from types import SimpleNamespace

    from backend.strategies import portfolio_versions
    from backend.strategies.session_decisions import SessionDecisions

    source = Path("examples/hosted_platform/nifty500_dual_engine.py").read_bytes()
    assert hashlib.sha256(source).hexdigest() == portfolio_versions.MONTHLY
    _, factory, _, _ = worker
    job = SimpleNamespace(strategy_id="setup", owner_id="owner", account_scope="kite:paper",
                          execution_mode="paper", id="next", run_id="next", version_id="monthly",
                          occurrence_key="tomorrow", lease_epoch=1, attempt=1)
    prior = SimpleNamespace(status="delivered", version_id="original", job_id="job",
                            occurrence_key="yesterday", run_id="run")
    decisions = SessionDecisions(factory, job, "", "")
    with factory() as db:
        db.execute(text("""
            INSERT INTO hosted_strategy_versions (id,strategy_id,version,source,source_sha256,created_by)
            VALUES ('original','setup',3,'old',:old,'owner'),('monthly','setup',4,'new',:new,'owner');
            UPDATE strategy_jobs SET version_id='original',status='stopped',reconciled_at=now() WHERE id='job';
        """), {"old": portfolio_versions.ORIGINAL, "new": portfolio_versions.MONTHLY})
        assert not decisions._paper_successor(db, prior)
        db.execute(text("""
            INSERT INTO hosted_execution_grants (grant_id,owner_id,strategy_id,canonical_strategy_id,
              version_id,version_number,source_sha256,account_id,execution_environment,policy_hash,
              issued_by,request_key,content_sha256)
            VALUES ('g','owner','setup','setup','monthly',4,:new,'kite:paper','paper',repeat('a',64),
                    'owner','paper-upgrade',repeat('b',64))
        """), {"new": portfolio_versions.MONTHLY})
        # The earlier SDK delivery test can leave a pending request in this module fixture.
        if db.scalar(text("SELECT count(*) FROM hosted_execution_requests WHERE status='awaiting_approval'")):
            assert not decisions._paper_successor(db, prior)
            db.execute(text("UPDATE hosted_execution_requests SET status='rejected' WHERE status='awaiting_approval'"))
        assert decisions._paper_successor(db, prior)
        for field, value in (("status", "pending"), ("version_id", "v1"), ("occurrence_key", "tomorrow")):
            assert not decisions._paper_successor(db, SimpleNamespace(**{**vars(prior), field: value}))
        job.execution_mode = "live"
        assert not decisions._paper_successor(db, prior)
        job.execution_mode = "paper"
        db.execute(text("UPDATE strategy_jobs SET reconciled_at=NULL WHERE id='job'"))
        assert not decisions._paper_successor(db, prior)
