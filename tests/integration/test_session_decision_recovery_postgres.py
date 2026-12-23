"""Crash after the session decision commit, before the worker receives a proposal result."""

import asyncio
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy import text

from tests.integration.test_hosted_supervisor_lifecycle_postgres import (
    _seed_job, env, hosted_lifecycle, make_request, pytestmark, StubJournalService, temp_db,  # noqa: F401
)


@pytest.mark.parametrize("case", ["never_delivered", "lost_ack", "delivered", "conflict", "unproven"])
def test_restart_resolves_only_the_retired_attempts_exact_envelope(env, monkeypatch, case, request):
    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository
    from backend.api.routers.worker_proposals import _submit_envelope
    from backend.strategies.execution_requests import ExecutionRequestConflict, ExecutionRequestService
    from backend.strategies.models import HostedStrategySchedule, StrategyJob
    from backend.strategies.proposals import ProposalStore
    from backend.strategies.session_decisions import Begin, Commit, Proposal, SessionDecisions

    factory, _ = env
    monkeypatch.setenv("HOSTED_PAPER_SESSION_RESTART", "1")
    monkeypatch.setattr(hosted_lifecycle, "alert_owner_nowait", lambda **kw: None)
    repo, seed = _seed_job(factory)
    app = FastAPI()
    app.state.strategies_session_factory = factory
    app.state.algo_worker_repository = worker = SqlAlchemyAlgoWorkerRepository(factory)
    app.state.journal_service = StubJournalService()
    web_request = make_request(app)
    now = datetime.now(timezone.utc)
    schedule = uuid4().hex
    occurrence = f"{schedule}:{now.date()}"
    with factory.begin() as db:
        job = db.get(StrategyJob, seed.id)
        job.job_kind = "continuous"
        job.occurrence_key = occurrence
        job.identity_json = dict(
            evaluation_kind="session_occurrence", evaluation_id=f"session:{occurrence}:0",
            occurrence_key=occurrence, schedule_id=schedule, session_date=now.date().isoformat(),
            schedule_updated_at=now.isoformat(), due_at=(now - timedelta(minutes=1)).isoformat(),
            stop_at=(now + timedelta(minutes=20)).isoformat(),
        )
        db.add(HostedStrategySchedule(
            id=schedule, strategy_id=job.strategy_id, owner_id=job.owner_id, version_id=job.version_id,
            job_kind=job.job_kind, account_scope=job.account_scope, execution_mode="paper",
            max_duration_s=job.max_duration_s, progress_deadline_s=job.progress_deadline_s,
            schedule_kind="market_session", at_time="09:15", start_offset_min=0, stop_offset_min=0,
            exchange="NSE", enabled=True, updated_at=now,
        ))
        if not db.scalar(text("SELECT count(*) FROM instrument_catalog_generations")):
            db.execute(text("""
                INSERT INTO instrument_catalog_generations (id,status,published_at) VALUES (:gen,'published',now());
                INSERT INTO instrument_catalog_records
                    (instrument_id,identity_key,public_key,exchange,tradingsymbol,lifecycle_status,instrument_type,
                     lot_size,tick_size,current_generation_id)
                    VALUES (:iid,'NSE:TEST','NSE:TEST','NSE','TEST','active','EQ',1,0.05,:gen);
                INSERT INTO instrument_broker_mappings
                    (mapping_id,instrument_id,broker,broker_exchange,broker_symbol,broker_token,valid_from_generation,is_current)
                    VALUES (:mid,:iid,'kite','NSE','TEST',100,:gen,true)
            """), dict(gen=str(uuid4()), iid=str(uuid4()), mid=str(uuid4())))

    auth = dict(strategy_repo=repo, worker_repo=worker, job_id=seed.id, lease_owner="sup-A", lease_epoch=1, attempt=1)
    launch = asyncio.run(hosted_lifecycle.prepare_launch(web_request, **auth))
    first = repo.get_job_by_id(seed.id)
    ledger = SessionDecisions(factory, first, first.token_id, launch["session_nonce"])
    trigger = Begin(strategy_run_id=first.run_id, trigger_key="tick:1", snapshot={}, watermark={"slot": 1})
    claim = ledger.begin(trigger)
    saved = ledger.commit(Commit(
        strategy_run_id=first.run_id, evaluation_id=claim.evaluation_id, revision=0, lease_epoch=1,
        trigger_key=trigger.trigger_key, next_state={"count": 1},
        proposal=Proposal(target_kind="single_instrument", payload={
            "exchange": "NSE", "tradingsymbol": "TEST", "instrument_token": 100,
            "product": "MIS", "target_quantity": 2,
        }),
    ))
    accepted = []

    def submit(frozen):
        if case == "conflict":
            frozen.payload["target_quantity"] = 3
        result = _submit_envelope(ProposalStore(factory), frozen, {
            "strategy_id": first.strategy_id, "account_id": first.account_scope,
        }, first.id)
        assert result.status == "validated", result
        accepted.append(result)
        if case != "delivered":
            raise TimeoutError("proposal committed but the acknowledgement was lost")
        return result

    if case in ("lost_ack", "conflict"):
        with pytest.raises(TimeoutError):
            ledger.deliver(claim.evaluation_id, submit)
    elif case == "delivered":
        ledger.deliver(claim.evaluation_id, submit)
    drill = None
    exit_code = 1
    if os.getenv("KITE_TEST_COMPOSE_RUNNER_IMAGE"):
        from tests.support.compose_recovery import ComposeRecovery

        drill = ComposeRecovery(app, request)
        exit_code = drill.run(launch)
    if case != "unproven":
        assert repo.report_process_cleanup(seed.id, state="confirmed", actor="sup-A", expected_attempt=1)
    result = asyncio.run(hosted_lifecycle.release(**auth, completion="exited", exit_code=exit_code))
    with factory() as db:
        data = dict(strategy=first.strategy_id)
        row = db.execute(text("SELECT * FROM hosted_session_decisions WHERE strategy_id=:strategy"), data).mappings().one()
        assert row.decision_hash == saved.decision_hash and row.evaluation_id == claim.evaluation_id
        assert db.scalar(text("SELECT count(*) FROM hosted_execution_requests WHERE strategy_id=:strategy"), data) == 0
        count = db.scalar(text("SELECT count(*) FROM strategy_plans WHERE strategy_id=:strategy"), data)
        if case in ("conflict", "unproven"):
            assert row.status == "pending" and count == len(accepted)
            assert result["reason"] in ("session_restart_evidence_unavailable", "session_restart_death_unverified")
            return
        assert result["reason"] == "paper_session_restart_queued", result
        assert count == 1 and row.status == "delivered"
        if accepted:
            assert row.proposal_result["proposal_id"] == accepted[0].proposal_id
            assert row.proposal_result["plan"]["plan_id"] == accepted[0].plan.plan_id
            assert row.proposal_result["retired_without_execution"] is True
        else:
            assert row.proposal_result["status"] == "refused" and row.proposal_result["plan"] is None
            assert db.scalar(text("SELECT reason_code FROM strategy_proposal_journal WHERE strategy_id=:strategy "
                                  "AND event='validation_refused'"), data) == "SESSION_ATTEMPT_RETIRED"

    assert repo.claim_job(seed.id, lease_owner="sup-B", expected_attempt=2, expected_lease_epoch=1,
                          lease_until=now + timedelta(minutes=10))
    retry = asyncio.run(hosted_lifecycle.prepare_launch(web_request, **dict(auth, attempt=2, lease_epoch=2, lease_owner="sup-B")))
    second = repo.get_job_by_id(seed.id)
    resumed = SessionDecisions(factory, second, second.token_id, retry["session_nonce"])
    assert second.token_id != first.token_id and retry["session_nonce"] != launch["session_nonce"]
    if drill:
        drill.check_retired(launch)
        assert drill.run(retry) == 0
    # A delayed delivery from the dead worker cannot acknowledge, submit or
    # re-open a decision after credential rotation, even with the exact ID.
    with pytest.raises(HTTPException) as stale:
        ledger.deliver(claim.evaluation_id, lambda _: pytest.fail("retired attempt submitted again"))
    assert stale.value.detail["rejection_reason"] == "DECISION_AUTHORITY_LOST"
    with pytest.raises(HTTPException):
        ledger.checkpoint()
    checkpoint = resumed.checkpoint()
    assert checkpoint["state"] == {"count": 1} and checkpoint["pending_trigger"] is None
    with pytest.raises(HTTPException) as duplicate:
        resumed.begin(trigger)
    assert duplicate.value.detail["rejection_reason"] == "DECISION_PREDECESSOR_COMPLETED"
    if accepted:
        with factory() as db, pytest.raises(ExecutionRequestConflict) as blocked:
            ExecutionRequestService._check_session_request(db, second, SimpleNamespace(
                execution_environment="paper", plan_id=accepted[0].plan.plan_id,
            ))
        assert blocked.value.detail["rejection_reason"] == "PLAN_ATTEMPT_MISMATCH"
    following = resumed.begin(Begin(strategy_run_id=second.run_id, trigger_key="tick:2",
                                    snapshot={}, watermark={"slot": 2}))
    assert following.revision == 1 and following.sequence == 1
