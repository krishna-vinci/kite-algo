"""Supervisor lifecycle API (credential-authenticated, server-to-server).

Mounted at ``/api/hosted-supervisor`` and exempt from cookie auth because it
authenticates with the narrow supervisor credential
(:mod:`backend.strategies.supervisor_auth`). It is **not** a browser surface and
**not** reachable with an ordinary child worker token.

Endpoints (all require the supervisor credential first, before any job detail is
exposed):

- ``POST /jobs/{job_id}/claim``     — CAS-claim a queued job.
- ``GET  /jobs/{job_id}``           — authoritative job state.
- ``POST /jobs/{job_id}/prepare``   — launch preparation + one-time child handoff.
- ``POST /jobs/{job_id}/heartbeat`` — runner-owned lease + session heartbeat.
- ``POST /jobs/{job_id}/release``   — runner-owned stop (release + revoke).
- ``POST /jobs/{job_id}/fence``     — fence to ``recovery_required`` + revoke.

Every mutation authorizes against the persisted job ``lease_owner`` /
``lease_epoch`` / ``attempt``; the caller never selects a run id, and job
configuration is derived from the record. No supervisor secret is ever returned.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository
from backend.api.routers.worker_shared import _repo as _worker_repository
from backend.api.schemas.hosted_lifecycle import (
    ActionResponse,
    ChildLaunchConfigResponse,
    ClaimJobRequest,
    FenceRequest,
    HeartbeatRequest,
    JobListResponse,
    JobSourceResponse,
    JobStateResponse,
    OrphanCandidateListResponse,
    PrepareLaunchRequest,
    ProcessCleanupRequest,
    ProcessCleanupResponse,
    ProcessLogsRequest,
    ProcessLogsResponse,
    RecoverRequest,
    ReleaseRequest,
)
from backend.api.services import hosted_lifecycle
from backend.strategies.repository import (
    SqlAlchemyStrategyRepository,
    StrategyDisabled,
)
from backend.strategies.service import StrategyValidationError
from backend.strategies.supervisor_auth import require_supervisor

router = APIRouter(
    prefix="/hosted-supervisor",
    tags=["Hosted supervisor lifecycle"],
    dependencies=[Depends(require_supervisor)],
)

__all__ = ["router"]


def _strategies_db(request: Request):
    factory = getattr(request.app.state, "strategies_session_factory", None)
    if factory is not None:
        return factory
    from backend.app.database import SessionLocal

    return SessionLocal


def _strategies_repo(request: Request, session_factory=Depends(_strategies_db)):
    return SqlAlchemyStrategyRepository(session_factory)


def _worker_repo(request: Request) -> SqlAlchemyAlgoWorkerRepository:
    return _worker_repository(request)


def _raise(exc: hosted_lifecycle.HostedLifecycleError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


@router.post("/jobs/{job_id}/claim", response_model=JobStateResponse)
async def claim_job(
    job_id: str,
    payload: ClaimJobRequest,
    request: Request,
    strategy_repo: SqlAlchemyStrategyRepository = Depends(_strategies_repo),
):
    worker_repo = _worker_repo(request)
    try:
        claimed = strategy_repo.claim_job(
            job_id,
            lease_owner=payload.lease_owner,
            expected_lease_epoch=payload.expected_lease_epoch,
            expected_attempt=payload.expected_attempt,
            lease_until=payload.lease_until,
        )
    except StrategyValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except StrategyDisabled as exc:
        raise HTTPException(status_code=409, detail="HOSTED_STRATEGY_DISABLED") from exc
    if claimed is None:
        raise HTTPException(status_code=409, detail={"rejection_reason": "HOSTED_CLAIM_CONFLICT"})
    return await hosted_lifecycle.job_state(
        strategy_repo=strategy_repo,
        worker_repo=worker_repo,
        job_id=job_id,
        lease_owner=payload.lease_owner,
        lease_epoch=int(claimed.lease_epoch),
        attempt=payload.expected_attempt,
    )


@router.get("/jobs", response_model=JobListResponse)
async def list_jobs(
    request: Request,
    status: str = "queued",
    limit: int = 50,
    strategy_repo: SqlAlchemyStrategyRepository = Depends(_strategies_repo),
):
    """Narrow, authenticated discovery of jobs awaiting a supervisor.

    Read-only and bounded; no strategy configuration or secrets are exposed. It
    does not implement scheduling — a supervisor uses it to find work, then
    claims a specific job by id.
    """
    statuses = tuple(item.strip() for item in str(status or "queued").split(",") if item.strip()) or ("queued",)
    return JobListResponse(
        jobs=hosted_lifecycle.list_jobs(strategy_repo=strategy_repo, statuses=statuses, limit=limit)
    )


@router.post("/jobs/restore-sessions")
async def restore_sessions(request: Request, strategy_repo: SqlAlchemyStrategyRepository = Depends(_strategies_repo)):
    return await hosted_lifecycle.restore_sessions(
        strategy_repo, ingest_wakeup=getattr(request.app.state, "account_ingest_wakeup", None),
    )


@router.get("/jobs/orphan-candidates", response_model=OrphanCandidateListResponse)
def list_orphan_candidates(
    after_job_id: str = Query(default="", max_length=200),
    limit: int = Query(default=25, ge=1, le=100),
    strategy_repo: SqlAlchemyStrategyRepository = Depends(_strategies_repo),
):
    return OrphanCandidateListResponse(jobs=hosted_lifecycle.list_orphan_candidates(
        strategy_repo=strategy_repo, after_job_id=after_job_id, limit=limit,
    ))


@router.get("/jobs/{job_id}/source", response_model=JobSourceResponse)
async def get_job_source(
    job_id: str,
    request: Request,
    lease_owner: str,
    lease_epoch: int,
    attempt: int,
    strategy_repo: SqlAlchemyStrategyRepository = Depends(_strategies_repo),
):
    """Deliver the pinned source/version/hash to an authorized supervisor.

    Requires a live lease on a live attempt. The source is returned as text for
    the supervisor to persist and hash-verify; the API never imports it.
    """
    try:
        return await hosted_lifecycle.job_source(
            strategy_repo=strategy_repo,
            job_id=job_id,
            lease_owner=lease_owner,
            lease_epoch=lease_epoch,
            attempt=attempt,
        )
    except hosted_lifecycle.HostedLifecycleError as exc:
        raise _raise(exc) from exc


@router.post("/jobs/{job_id}/process-cleanup", response_model=ProcessCleanupResponse)
async def report_process_cleanup(
    job_id: str,
    payload: ProcessCleanupRequest,
    request: Request,
    strategy_repo: SqlAlchemyStrategyRepository = Depends(_strategies_repo),
):
    """Record supervisor-owned child process-cleanup evidence for this attempt.

    The child cannot reach this route (it holds only a child run token), so it
    cannot forge cleanup evidence used by operator reconciliation.
    """
    try:
        result = await hosted_lifecycle.report_process_cleanup(
            strategy_repo=strategy_repo,
            job_id=job_id,
            lease_owner=payload.lease_owner,
            lease_epoch=payload.lease_epoch,
            attempt=payload.attempt,
            state=payload.state,
            note=payload.note,
        )
    except hosted_lifecycle.HostedLifecycleError as exc:
        raise _raise(exc) from exc
    return ProcessCleanupResponse(**result)


@router.post("/jobs/{job_id}/logs", response_model=ProcessLogsResponse)
async def report_job_logs(
    job_id: str,
    payload: ProcessLogsRequest,
    request: Request,
    strategy_repo: SqlAlchemyStrategyRepository = Depends(_strategies_repo),
):
    """Accept bounded, redacted child-log chunks from the supervisor.

    The API does not read the supervisor's filesystem; chunks are size-checked
    and redacted before storage, and the total per-attempt size is capped.
    """
    try:
        result = await hosted_lifecycle.report_job_logs(
            strategy_repo=strategy_repo,
            job_id=job_id,
            lease_owner=payload.lease_owner,
            lease_epoch=payload.lease_epoch,
            attempt=payload.attempt,
            chunks=payload.chunks,
            live=payload.live,
        )
    except hosted_lifecycle.HostedLifecycleError as exc:
        raise _raise(exc) from exc
    return ProcessLogsResponse(**result)


@router.get("/jobs/{job_id}", response_model=JobStateResponse)
async def get_job_state(
    job_id: str,
    request: Request,
    lease_owner: str,
    lease_epoch: int,
    attempt: int,
    strategy_repo: SqlAlchemyStrategyRepository = Depends(_strategies_repo),
):
    try:
        return await hosted_lifecycle.job_state(
            strategy_repo=strategy_repo,
            worker_repo=_worker_repo(request),
            job_id=job_id,
            lease_owner=lease_owner,
            lease_epoch=lease_epoch,
            attempt=attempt,
        )
    except hosted_lifecycle.HostedLifecycleError as exc:
        raise _raise(exc) from exc


@router.post("/jobs/{job_id}/prepare", response_model=ChildLaunchConfigResponse)
async def prepare_launch(
    job_id: str,
    payload: PrepareLaunchRequest,
    request: Request,
    strategy_repo: SqlAlchemyStrategyRepository = Depends(_strategies_repo),
):
    try:
        config = await hosted_lifecycle.prepare_launch(
            request,
            child_isolation=payload.child_isolation,
            strategy_repo=strategy_repo,
            worker_repo=_worker_repo(request),
            job_id=job_id,
            lease_owner=payload.lease_owner,
            lease_epoch=payload.lease_epoch,
            attempt=payload.attempt,
        )
    except hosted_lifecycle.HostedLifecycleError as exc:
        raise _raise(exc) from exc
    return ChildLaunchConfigResponse(**config)


@router.post("/jobs/{job_id}/heartbeat", response_model=ActionResponse)
async def heartbeat(
    job_id: str,
    payload: HeartbeatRequest,
    request: Request,
    strategy_repo: SqlAlchemyStrategyRepository = Depends(_strategies_repo),
):
    try:
        result = await hosted_lifecycle.heartbeat(
            strategy_repo=strategy_repo,
            worker_repo=_worker_repo(request),
            job_id=job_id,
            lease_owner=payload.lease_owner,
            lease_epoch=payload.lease_epoch,
            attempt=payload.attempt,
            lease_until=payload.lease_until,
        )
    except hosted_lifecycle.HostedLifecycleError as exc:
        raise _raise(exc) from exc
    return ActionResponse(**result)


@router.post("/jobs/{job_id}/release", response_model=ActionResponse)
async def release(
    job_id: str,
    payload: ReleaseRequest,
    request: Request,
    strategy_repo: SqlAlchemyStrategyRepository = Depends(_strategies_repo),
):
    try:
        result = await hosted_lifecycle.release(
            strategy_repo=strategy_repo,
            worker_repo=_worker_repo(request),
            job_id=job_id,
            lease_owner=payload.lease_owner,
            lease_epoch=payload.lease_epoch,
            attempt=payload.attempt,
            completion=payload.completion,
            exit_code=payload.exit_code,
            child_isolation=payload.child_isolation,
            session_factory=_strategies_db(request),
        )
        if result.get("reason") == hosted_lifecycle.session_restart.WAITING:
            wakeup = getattr(request.app.state, "account_ingest_wakeup", None)
            if wakeup is not None:
                wakeup.set()
    except hosted_lifecycle.HostedLifecycleError as exc:
        raise _raise(exc) from exc
    return ActionResponse(**result)


@router.post("/jobs/{job_id}/fence", response_model=ActionResponse)
async def fence(
    job_id: str,
    payload: FenceRequest,
    request: Request,
    strategy_repo: SqlAlchemyStrategyRepository = Depends(_strategies_repo),
):
    try:
        result = await hosted_lifecycle.fence(
            strategy_repo=strategy_repo,
            worker_repo=_worker_repo(request),
            job_id=job_id,
            lease_owner=payload.lease_owner,
            lease_epoch=payload.lease_epoch,
            attempt=payload.attempt,
            reason=payload.reason or "fenced_by_supervisor",
        )
    except hosted_lifecycle.HostedLifecycleError as exc:
        raise _raise(exc) from exc
    return ActionResponse(**result)


@router.post("/jobs/{job_id}/recover", response_model=ActionResponse)
async def recover(
    job_id: str,
    payload: RecoverRequest,
    request: Request,
    strategy_repo: SqlAlchemyStrategyRepository = Depends(_strategies_repo),
):
    """Authenticated lease-loss recovery for an expired attempt.

    Normal recovery uses the lease holder's full attempt identity. A supervisor
    that has verified orphan cleanup can recover an old attempt after the grace
    period, using its epoch and attempt without adopting the old lease.
    """
    try:
        result = await hosted_lifecycle.expire(
            strategy_repo=strategy_repo,
            worker_repo=_worker_repo(request),
            job_id=job_id,
            lease_owner=payload.lease_owner,
            lease_epoch=payload.lease_epoch,
            attempt=payload.attempt,
            reason=payload.reason or "lease_expired",
            orphan_cleanup_confirmed=payload.orphan_cleanup_confirmed,
        )
    except hosted_lifecycle.HostedLifecycleError as exc:
        raise _raise(exc) from exc
    return ActionResponse(**result)
