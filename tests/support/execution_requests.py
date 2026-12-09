"""Drive a frozen plan through the governed execution-request path in tests."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Dict, Optional


@dataclass
class PlanExecution:
    """The request row, its dispatch outcome and the reservation it used."""

    request: Dict[str, Any]
    outcome: Optional[Dict[str, Any]] = None
    reservation: Optional[Dict[str, Any]] = None

    @property
    def terminal(self) -> Dict[str, Any]:
        return dict(self.outcome or self.request)

    @property
    def status(self) -> str:
        return str(self.terminal.get("status") or "")

    @property
    def refusal_code(self) -> Optional[str]:
        return self.terminal.get("refusal_code")

    @property
    def result(self) -> Dict[str, Any]:
        return dict(
            dict(self.terminal.get("execution_detail") or {}).get("result") or {}
        )

    @property
    def status_code(self) -> int:
        return 200 if self.status in ("executed", "dispatch_unresolved") else 409

    @property
    def text(self) -> str:
        return json.dumps(self.json())

    def json(self) -> Dict[str, Any]:
        if self.status in ("executed", "dispatch_unresolved") and self.result:
            return dict(self.result)
        rejection = {
            "rejection_reason": str(
                self.refusal_code
                or (self.request.get("refusal_code") if self.outcome is None else "")
                or "EXECUTION_REQUEST_REFUSED"
            ),
            **dict(self.terminal.get("refusal_detail") or {}),
        }
        return {"detail": rejection}


def execution_service_for_app(app: Any, session_factory: Any):
    """Build the dispatcher's service with the app's real executors wired in."""
    from backend.api.routers import strategies as strategies_router
    from backend.strategies.execution_requests import ExecutionRequestService

    request = SimpleNamespace(app=app, headers={})
    pipeline = strategies_router._plan_pipeline(request, session_factory)
    return ExecutionRequestService(session_factory, pipeline=pipeline)


def create_plan_request(
    service: Any,
    plan_id: str,
    *,
    job: Any = None,
    run_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    now: Any = None,
) -> Dict[str, Any]:
    """Create the worker-authorized request for one plan and return its service result."""
    from backend.strategies.repository import SqlAlchemyStrategyRepository

    if job is None:
        repo = SqlAlchemyStrategyRepository(service.session_factory)
        if run_id is None:
            plan = service.pipeline.plan(plan_id)
            binding = service.pipeline.binding(plan)
            run_id = str(binding.get("strategy_run_id") or "")
        if not run_id:
            raise RuntimeError(f"plan {plan_id} has no bound strategy run")
        job = repo.get_job_by_run_id(str(run_id))
        if job is None:
            raise RuntimeError(f"run {run_id} has no strategy job")
    return service.create_for_job(
        job=job,
        plan_id=str(plan_id),
        idempotency_key=idempotency_key or f"test-{uuid.uuid4().hex}",
        now=now,
    )


async def execute_plan_request(
    service: Any,
    plan_id: str,
    *,
    job: Any = None,
    run_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    now: Any = None,
) -> PlanExecution:
    """Create, approve, claim and dispatch one plan without bypassing any gate."""
    created = create_plan_request(
        service,
        plan_id,
        job=job,
        run_id=run_id,
        idempotency_key=idempotency_key,
        now=now,
    )
    request = dict(created["request"])
    if str(request.get("status") or "") == "awaiting_approval":
        approved = service.approve(
            str(request["request_id"]),
            owner_id=str(request["owner_id"]),
            strategy_id=str(request["strategy_id"]),
            actor=str(request["owner_id"]),
            now=now,
        )
        request = dict(approved["request"])
    if str(request.get("status") or "") != "queued":
        return PlanExecution(
            request=request,
            reservation=service.pipeline.reservation_for_plan(str(plan_id)),
        )

    claims = service.claim_next(limit=100, now=now)
    target = next(
        (row for row in claims if str(row.get("request_id")) == str(request["request_id"])),
        None,
    )
    if target is None:
        latest = service.get(str(request["request_id"])) or request
        return PlanExecution(
            request=latest,
            reservation=service.pipeline.reservation_for_plan(str(plan_id)),
        )

    outcome = None
    for claim in claims:
        result = await service.dispatch(
            str(claim["request_id"]),
            claim_id=str(claim.get("dispatch_claim_id") or "") or None,
            now=now,
        )
        if str(claim["request_id"]) == str(request["request_id"]):
            outcome = result
    return PlanExecution(
        request=dict(outcome or service.get(str(request["request_id"])) or request),
        outcome=dict(outcome) if outcome is not None else None,
        reservation=service.pipeline.reservation_for_plan(str(plan_id)),
    )


async def execute_plan_request_for_app(
    app: Any,
    session_factory: Any,
    plan_id: str,
    *,
    job: Any = None,
    run_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    now: Any = None,
) -> PlanExecution:
    service = execution_service_for_app(app, session_factory)
    return await execute_plan_request(
        service,
        plan_id,
        job=job,
        run_id=run_id,
        idempotency_key=idempotency_key,
        now=now,
    )
