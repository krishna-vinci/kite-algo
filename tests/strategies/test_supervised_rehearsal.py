"""Synthetic rehearsal of supervised CNC requests through the real request service.

The request rows, attempt fence, claim and finish transitions are real (SQLite).
The plan pipeline is a recorder: nothing here can reach a broker or a notifier.
SQLite ignores ``FOR UPDATE``, so these prove state guards, not lock ordering.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import backend.strategies.attribution_models  # noqa: F401,E402  (table registration)
from backend.strategies import execution_requests  # noqa: E402
from backend.strategies.execution_dispatcher import HostedExecutionDispatcher  # noqa: E402
from backend.strategies.execution_requests import (  # noqa: E402
    ExecutionRequestService,
    ExecutionRequestStateError,
)
from backend.strategies.models import HostedExecutionAudit, StrategyJob  # noqa: E402
from backend.strategies.repository import SqlAlchemyStrategyRepository  # noqa: E402
from backend.workflows.repository import Base  # noqa: E402

OWNER = "app:admin"
ACCOUNT = "kite:synthetic"
RUN = "run-rehearsal"
NOW = datetime(2026, 9, 23, 9, 0, tzinfo=timezone.utc)


class RecordingPipeline:
    """Stands in for admission and execution; records every attempted send."""

    def __init__(self) -> None:
        self.plans: dict = {}
        self.sent: list = []
        self.result: object = {"status": "submitted"}

    def plan(self, plan_id):
        return self.plans.get(plan_id)

    def binding(self, plan):
        return {"execution_environment": plan["environment"], "strategy_run_id": RUN}

    def reservation_for_plan(self, plan_id):
        return {"reservation_id": f"res-{plan_id}", "status": "active"}

    def approve(self, plan, **_):
        return {"approval_id": f"approval-{plan['plan_id']}"}

    async def execute(self, plan, **_):
        self.sent.append(plan["plan_id"])
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class World:
    def __init__(self, factory) -> None:
        self.factory = factory
        repo = SqlAlchemyStrategyRepository(factory)
        self.strategy = repo.create_strategy(
            owner_id=OWNER,
            name="supervised-cnc",
            description=None,
            execution_mode="paper",
            job_kind="finite",
            account_scope=ACCOUNT,
            max_duration_s=21600,
            progress_deadline_s=600,
            stale_exit_policy="exit_on_worker_stale",
        )
        version = repo.create_version(
            strategy_id=self.strategy.id,
            source="print('v1')",
            source_sha256="a" * 64,
            parameters_schema={"type": "object"},
            capabilities_snapshot={"schema_version": 1},
            created_by=OWNER,
        )
        self.version_id = version.id
        self._add_job("job-1", created_at=NOW - timedelta(minutes=1), status="running")
        with factory() as session:
            self.job = session.get(StrategyJob, "job-1")
        self.pipeline = RecordingPipeline()
        self.service = ExecutionRequestService(factory, pipeline=self.pipeline, clock=lambda: NOW)

    def _add_job(self, job_id, *, created_at, status):
        with self.factory() as session:
            session.add(
                StrategyJob(
                    id=job_id,
                    strategy_id=self.strategy.id,
                    version_id=self.version_id,
                    owner_id=OWNER,
                    account_scope=ACCOUNT,
                    job_kind="finite",
                    execution_mode="paper",
                    desired_state="started",
                    run_id=RUN,
                    token_id="token-1",
                    lease_epoch=1,
                    lease_until=NOW + timedelta(hours=1),
                    attempt=1,
                    status=status,
                    max_duration_s=21600,
                    progress_deadline_s=600,
                    created_at=created_at,
                )
            )
            session.commit()

    def request(self, plan_id, environment="live", *, target_quantity=10):
        self.pipeline.plans[plan_id] = {
            "plan_id": plan_id,
            "plan_hash": f"hash-{plan_id}",
            "plan_kind": "single_instrument",
            "strategy_id": self.strategy.id,
            "account_id": ACCOUNT,
            "environment": environment,
            "resolved_plan": {
                "target_kind": "single_instrument",
                "legs": [{"product": "CNC", "signed_quantity": target_quantity}],
            },
        }
        return self.service.create_for_job(job=self.job, plan_id=plan_id, idempotency_key=f"key-{plan_id}")

    def approve(self, request_id):
        return self.service.approve(request_id, owner_id=OWNER, strategy_id=self.strategy.id, actor=OWNER)

    def audit(self, request_id):
        with self.factory() as session:
            return list(
                session.scalars(
                    select(HostedExecutionAudit.event)
                    .where(HostedExecutionAudit.subject_id == request_id)
                    .order_by(HostedExecutionAudit.audit_id)
                )
            )


@pytest.fixture()
def alerts(monkeypatch):
    sent: list = []
    monkeypatch.setattr(execution_requests, "alert_owner_nowait", lambda **alert: sent.append(alert["key"]))
    return sent


@pytest.fixture()
def world(alerts):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    try:
        yield World(sessionmaker(bind=engine, expire_on_commit=False))
    finally:
        engine.dispose()


def test_duplicate_approval_sends_once_and_practice_only_claimant_skips_live(world, monkeypatch):
    live = world.request("plan-live")["request"]["request_id"]
    paper = world.request("plan-paper", "paper")["request"]["request_id"]
    assert world.service.claim_next(now=NOW) == []  # supervised: nothing runs unapproved

    world.approve(live)
    world.approve(paper)
    with pytest.raises(ExecutionRequestStateError):
        world.approve(live)

    monkeypatch.setattr(world.service, "recover_abandoned_claims", lambda **_: {})

    def poll(*, writer):
        dispatcher = HostedExecutionDispatcher(
            service=world.service, owns_writer=lambda: writer, enabled=lambda: True, clock=lambda: NOW
        )
        return asyncio.run(dispatcher.poll_once())

    assert poll(writer=False)["executed"] == 1
    assert world.pipeline.sent == ["plan-paper"]
    assert world.service.get(live)["status"] == "queued"

    assert poll(writer=True)["executed"] == 1
    assert poll(writer=True)["claimed"] == 0
    with pytest.raises(ExecutionRequestStateError):
        world.approve(live)
    assert world.pipeline.sent == ["plan-paper", "plan-live"]
    assert world.audit(live) == ["requested", "approved", "claimed", "executed"]


@pytest.mark.parametrize(
    "result, code",
    [
        (TimeoutError("reply lost after send"), "EXECUTION_OUTCOME_UNKNOWN"),
        ({"status": "uncertain", "steps": [{"state": "uncertain"}]}, "TRANSPORT_UNCERTAIN"),
    ],
    ids=["raised", "reported"],
)
def test_lost_acknowledgement_is_never_resent(world, alerts, result, code):
    request_id = world.request("plan-exit", target_quantity=0)["request"]["request_id"]
    world.approve(request_id)
    [claim] = world.service.claim_next(now=NOW)
    world.pipeline.result = result

    def dispatch():
        return asyncio.run(
            world.service.dispatch(request_id, claim_id=claim["dispatch_claim_id"], now=NOW)
        )

    outcome = dispatch()
    assert (outcome["status"], outcome["refusal_code"]) == ("dispatch_unresolved", code)
    assert f"dispatch:{request_id}" in alerts

    with pytest.raises(ExecutionRequestStateError):
        dispatch()
    with pytest.raises(ExecutionRequestStateError):
        world.approve(request_id)
    assert world.service.recover_abandoned_claims(now=NOW + timedelta(days=1))["scanned"] == 0
    assert world.service.claim_next(now=NOW) == []
    replay = world.request("plan-exit", target_quantity=0)
    assert replay["idempotent"] is True
    assert replay["request"]["status"] == "dispatch_unresolved"
    assert world.pipeline.sent == ["plan-exit"]


@pytest.mark.parametrize(
    "change, code",
    [
        (
            dict(
                status="stopped",
                lease_until=None,
                completion_state="exited",
                completion_at=NOW,
                exit_code=0,
                process_cleanup_state="confirmed",
                reconciled_at=NOW,
            ),
            None,
        ),
        (dict(desired_state="stopped"), "HOSTED_ATTEMPT_STOPPED"),
        (dict(lease_epoch=2), "HOSTED_ATTEMPT_EPOCH_REPLACED"),
        (dict(token_id="token-2"), "HOSTED_ATTEMPT_TOKEN_REPLACED"),
        ("newer_job", "HOSTED_ATTEMPT_REPLACED"),
    ],
    ids=["clean_exit", "stopped", "new_epoch", "new_token", "newer_job"],
)
def test_claimed_cnc_exit_is_sent_only_while_its_attempt_owns_it(world, change, code):
    request_id = world.request("plan-exit", target_quantity=0)["request"]["request_id"]
    world.approve(request_id)
    [claim] = world.service.claim_next(now=NOW)

    # Ownership moves AFTER the claim, so only the dispatch-boundary fence is left.
    if change == "newer_job":
        world._add_job("job-2", created_at=NOW, status="queued")
    else:
        with world.factory() as session:
            job = session.get(StrategyJob, "job-1")
            for name, value in change.items():
                setattr(job, name, value)
            session.commit()

    outcome = asyncio.run(
        world.service.dispatch(request_id, claim_id=claim["dispatch_claim_id"], now=NOW)
    )

    assert outcome["refusal_code"] == code
    assert outcome["status"] == ("executed" if code is None else "refused")
    assert world.pipeline.sent == (["plan-exit"] if code is None else [])
