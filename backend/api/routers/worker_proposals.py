"""Worker-facing proposal submission (G5).

Authorization ordering is identical to every other worker mutation route, and
deliberately so:

    token -> action scope -> run -> _assert_run_access -> hosted attempt ->
    session freshness -> authority checks -> work

The authority check is the G1 binding, and it **fails closed** (D-8). A run with
no binding cannot open authority at all — a legacy run is not a special case to
be papered over, it is a run whose attribution is unknown, and an unknown
attribution must never be able to create a plan. The payload's ``strategy_id``
and ``account_scope`` are claims to be confirmed against that binding, never
identity: a mismatch is refused ``AUTHORITY_MISMATCH`` rather than silently
rebinding the run to whatever the caller sent.

For a **hosted** run the persisted ``strategy_jobs`` record is the authority for
strategy, account and — when the job came from a schedule occurrence — the
bound evaluation id. The caller's ``job_id`` is a claim to confirm (never
identity), and an evaluation that does not match the job's binding is refused
``EVALUATION_IDENTITY_MISMATCH``.

What the pre-persistence fence actually enforces, exactly:

* ``enforce_hosted_attempt_authority`` is the freshness/authority check for a
  hosted attempt: the run must be the job's ``run_id``, the token must be that
  job's ``token_id``, the template must match, the pinned config must agree, and
  the attempt must be live (``starting``/``running``, ``desired_state=started``,
  unexpired lease). A fenced, stopped, unknown or expired attempt is refused
  here, before anything is written.
* ``require_active_worker_run_session`` enforces session **nonce equality** when
  the run has claimed one (``WORKER_SESSION_REQUIRED``/``WORKER_SESSION_CONFLICT``).
  A run that has claimed no nonce has nothing to compare and is a no-op, which is
  the established external-worker behavior; freshness for a hosted attempt is
  carried by the job's lease above, not by this header.

Submission creates a durable envelope and, on success, a frozen plan. It places
nothing: no admission, no reservation, no execution. Nothing in this phase reads
the plan back for trading.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import date
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from backend.api.services.hosted_attempt import enforce_hosted_attempt_authority
from backend.api.routers.worker_shared import (
    _assert_run_access,
    _require_action,
    _repo,
    require_active_worker_run_session,
    require_worker_token,
)
from backend.api.schemas.proposals import PlanResponse, ProposalSubmitRequest, ProposalSubmitResponse
from backend.options.api.market_router import ensure_option_session
from backend.options.market.service import OptionsMarketService
from backend.strategies.proposals import ProposalConflict, ProposalStore, ProposalStoreError
from backend.strategies.proposals import ProposalSubmission
from backend.strategies.session_decisions import Begin, Checkpoint, Commit, SessionDecisions, legacy_session_guard

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/algo-workers", tags=["Algo Workers"])

# A guarded delivery holds its ledger connection while the proposal store
# reads and writes using a second connection. Leave room in the app's
# ten-connection pool for protection, ingestion and operator requests.
_PROPOSAL_DB_CONCURRENCY = 2
_DECISION_QUEUE_SECONDS = 1.0


async def _proposal_db(request: Request, operation, *args, starting_decision=False, **kwargs):
    state = request.app.state
    slots = getattr(state, "proposal_db_slots", None)
    if slots is None:
        slots = state.proposal_db_slots = asyncio.BoundedSemaphore(_PROPOSAL_DB_CONCURRENCY)
    # Shed an unstarted claim under sustained load. Never time out a
    # dispatched write, receipt lookup or delivery of committed work here.
    if starting_decision:
        try:
            async with asyncio.timeout(_DECISION_QUEUE_SECONDS):
                await slots.acquire()
        except TimeoutError:
            raise HTTPException(status_code=503, detail={"rejection_reason": "DECISION_QUEUE_FULL"}) from None
    else:
        await slots.acquire()
    try:
        task = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
    except BaseException:
        slots.release()
        raise

    def released(finished):
        slots.release()
        # Retrieve an exception even if the HTTP caller disconnected.
        if not finished.cancelled():
            finished.exception()

    task.add_done_callback(released)
    # A cancelled caller does not stop a synchronous operation. Retain its
    # permit until the thread finishes and returns all connections.
    return await asyncio.shield(task)


def _strategies_session_factory(request: Request):
    """The hosted-strategy session factory, as the owner routes resolve it.

    ``ProposalStore``'s own default import was broken (it named a ``SessionLocal``
    that does not exist), so the route must inject the factory explicitly.
    """
    factory = getattr(request.app.state, "strategies_session_factory", None)
    if factory is not None:
        return factory
    from backend.app.database import SessionLocal

    return SessionLocal


def _store(request: Request, *, with_option_market: bool = True) -> ProposalStore:
    store = getattr(request.app.state, "proposal_store", None)
    manager = (
        getattr(request.app.state, "options_session_manager", None)
        if with_option_market
        else None
    )
    if manager is not None:
        return ProposalStore(
            session_factory=_strategies_session_factory(request),
            option_market_reader=lambda: OptionsMarketService(manager),
        )
    if store is None:
        store = ProposalStore(session_factory=_strategies_session_factory(request))
        request.app.state.proposal_store = store
    return store


def _require_option_market_source(
    request: Request, *, target_kind: str, account_scope: str
) -> None:
    """Live options cannot freeze without the canonical session source."""
    from backend.algo_runtime.account_scope import parse_account_scope

    if target_kind != "option_structure" or (
        getattr(request.app.state, "options_session_manager", None) is not None
    ):
        return
    try:
        parsed = parse_account_scope(account_scope)
    except ValueError:
        return
    if parsed.mode == "live":
        raise HTTPException(
            status_code=422,
            detail={
                "rejection_reason": "OPTION_CHAIN_SNAPSHOT_UNAVAILABLE",
                "message": "No active option market session source is configured",
            },
        )


async def _start_option_session_before_admission(
    request: Request, *, payload: ProposalSubmitRequest, target_kind: str
) -> None:
    """ONE best-effort session start before a live/paper option admission refuses.

    A relative or delta option structure is admitted only against a live chain;
    when no session exists for the underlying, the freeze refuses
    ``OPTION_CHAIN_SNAPSHOT_UNAVAILABLE``. Starting it here (once, idempotently,
    bounded to known underlyings) turns that into a normal admission on the first
    try. A start that does not happen leaves the existing refusal path intact.
    """
    if str(target_kind or "") != "option_structure":
        return
    underlying = str((payload.payload or {}).get("underlying") or "").strip()
    if not underlying:
        return
    manager = getattr(request.app.state, "options_session_manager", None)
    if manager is None:
        return
    await ensure_option_session(manager, underlying)


def _authority_for(
    request: Request,
    run: Dict[str, Any],
    payload: ProposalSubmitRequest,
    hosted_job: Any = None,
) -> Dict[str, str]:
    """The run's durable binding, or a refusal. Never payload metadata."""
    from backend.strategies.attribution import SqlAttributionStore

    store = getattr(request.app.state, "attribution_store", None)
    if store is None:
        # Same injected factory as the envelope store: two different databases
        # would make the binding that authorizes a submission unreadable to the
        # writer that persists it.
        store = SqlAttributionStore(session_factory=_strategies_session_factory(request))
    binding = store.run_binding(strategy_run_id=payload.strategy_run_id)
    if binding is None:
        raise HTTPException(
            status_code=403,
            detail={
                "rejection_reason": "AUTHORITY_MISMATCH",
                "message": (
                    "This run has no strategy binding, so it cannot open proposal authority."
                ),
                "strategy_run_id": payload.strategy_run_id,
            },
        )
    if (
        str(binding.get("strategy_id") or "") != payload.strategy_id
        or str(binding.get("account_id") or "") != payload.account_scope
    ):
        raise HTTPException(
            status_code=403,
            detail={
                "rejection_reason": "AUTHORITY_MISMATCH",
                "strategy_run_id": payload.strategy_run_id,
                "bound_strategy_id": str(binding.get("strategy_id") or ""),
                "bound_account_id": str(binding.get("account_id") or ""),
            },
        )
    if str(binding.get("account_id") or "") != str(run.get("account_scope") or ""):
        raise HTTPException(
            status_code=403,
            detail={
                "rejection_reason": "AUTHORITY_MISMATCH",
                "message": "The run's account scope and its strategy binding disagree",
            },
        )
    if hosted_job is not None:
        # The persisted job is the other half of a hosted run's authority. The
        # binding and the job must agree; if they do not, the run's provenance is
        # ambiguous and no plan may be created from it.
        if (
            str(hosted_job.strategy_id or "") != str(binding.get("strategy_id") or "")
            or str(hosted_job.account_scope or "") != str(binding.get("account_id") or "")
        ):
            raise HTTPException(
                status_code=403,
                detail={
                    "rejection_reason": "AUTHORITY_MISMATCH",
                    "message": "The run's binding and its hosted job disagree",
                    "strategy_run_id": payload.strategy_run_id,
                },
            )
    return {
        "strategy_id": str(binding["strategy_id"]),
        "account_id": str(binding["account_id"]),
    }


def _bound_job_id(payload: ProposalSubmitRequest, hosted_job: Any) -> Any:
    """The job id the envelope records: derived from authority, never the caller.

    External (non-hosted) submissions are unchanged: there is no persisted job,
    so the caller's ``job_id`` is the provenance it always was.
    """
    if hosted_job is None:
        return payload.job_id
    job_id = str(hosted_job.id or "")
    if payload.job_id and str(payload.job_id) != job_id:
        raise HTTPException(
            status_code=409,
            detail={
                "rejection_reason": "JOB_IDENTITY_MISMATCH",
                "message": "This run's job was created by the platform; the payload's job_id is not it",
                "strategy_run_id": payload.strategy_run_id,
                "bound_job_id": job_id,
            },
        )
    return job_id or None


def _bound_evaluation_id(hosted_job: Any) -> Any:
    if hosted_job is None:
        return None
    identity = dict(getattr(hosted_job, "identity_json", None) or {})
    value = str(identity.get("evaluation_id") or "").strip()
    return value or None


def _require_bound_evaluation(payload: ProposalSubmitRequest, hosted_job: Any) -> None:
    """A scheduled job answers one evaluation; a session job owns many."""
    identity = dict(getattr(hosted_job, "identity_json", None) or {})
    bound_evaluation_id = str(identity.get("evaluation_id") or "").strip()
    submitted_id = str(payload.evaluation_id)
    submitted_kind = str(payload.evaluation_kind)

    if submitted_kind == "session_occurrence":
        if str(identity.get("evaluation_kind") or "") != "session_occurrence":
            raise HTTPException(
                status_code=409,
                detail={
                    "rejection_reason": "EVALUATION_IDENTITY_MISMATCH",
                    "message": "This run is not bound to a market session",
                    "strategy_run_id": payload.strategy_run_id,
                    "submitted_evaluation_id": submitted_id,
                },
            )
        match = re.fullmatch(
            r"session:(?P<schedule_id>[^:]+):(?P<session_date>\d{4}-\d{2}-\d{2}):"
            r"(?P<seq>\d+)",
            submitted_id,
        )
        session_date = str(identity.get("session_date") or "")
        if (
            match is None
            or match.group("schedule_id") != str(identity.get("schedule_id") or "")
            or match.group("session_date") != session_date
        ):
            raise HTTPException(
                status_code=409,
                detail={
                    "rejection_reason": "EVALUATION_IDENTITY_MISMATCH",
                    "message": "This evaluation does not belong to the job's session",
                    "strategy_run_id": payload.strategy_run_id,
                    "bound_session_date": session_date,
                    "submitted_evaluation_id": submitted_id,
                },
            )
        try:
            date.fromisoformat(match.group("session_date"))
        except ValueError:
            raise HTTPException(
                status_code=409,
                detail={
                    "rejection_reason": "EVALUATION_IDENTITY_MISMATCH",
                    "message": "This evaluation does not belong to the job's session",
                    "submitted_evaluation_id": submitted_id,
                },
            )
        return

    if (
        submitted_id != bound_evaluation_id
        or submitted_kind != "scheduled_occurrence"
        or identity.get("evaluation_kind") != "scheduled_occurrence"
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "rejection_reason": "EVALUATION_IDENTITY_MISMATCH",
                "message": "This run is bound to a scheduled occurrence evaluation",
                "strategy_run_id": payload.strategy_run_id,
                "bound_evaluation_id": bound_evaluation_id,
                "submitted_evaluation_id": str(payload.evaluation_id),
            },
        )


async def _proposal_access(request: Request, run_id: str):
    token = await require_worker_token(request)
    _require_action(token, "proposals:submit")
    run = await _repo(request).get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Strategy run not found")
    _assert_run_access(token, run)

    # Hosted attempt fencing and session freshness come BEFORE any persistence:
    # a fenced, expired or superseded attempt must not be able to create an
    # envelope (or spend an evaluation identity) even with a valid-looking token.
    job = await enforce_hosted_attempt_authority(request, token, run)
    nonce = await require_active_worker_run_session(request, run)
    return token, run, nonce, job


async def submit_proposal(request: Request, payload: ProposalSubmitRequest) -> ProposalSubmitResponse:
    token, run, nonce, hosted_job = await _proposal_access(request, payload.strategy_run_id)
    authority = await _proposal_db(request, _authority_for, request, run, payload, hosted_job)
    target_kind = str(payload.target_kind or "")
    _require_option_market_source(
        request,
        target_kind=target_kind,
        account_scope=authority["account_id"],
    )
    # Before this live/paper option plan can be refused for a missing chain,
    # attempt one session start for its underlying.
    await _start_option_session_before_admission(
        request, payload=payload, target_kind=target_kind
    )
    # Paper and live option plans both resolve their strikes against the chain:
    # without it a ready-made structure refuses SELECTION_POLICY_UNRESOLVABLE.
    job_id = _bound_job_id(payload, hosted_job)
    bound_evaluation_id = _bound_evaluation_id(hosted_job)
    factory = _strategies_session_factory(request)
    ledger = None
    identity = dict(getattr(hosted_job, "identity_json", None) or {})
    if bound_evaluation_id is not None or identity.get("evaluation_kind") == "session_occurrence":
        if (
            payload.evaluation_kind == "run_now"
            and identity.get("evaluation_kind") == "scheduled_occurrence"
            and (
                payload.evaluation_id == bound_evaluation_id
                or not payload.evaluation_id.startswith(("sched:", "session:"))
            )
        ):
            payload = payload.model_copy(update={
                "evaluation_id": bound_evaluation_id,
                "evaluation_kind": "scheduled_occurrence",
            })
        _require_bound_evaluation(payload, hosted_job)
        if identity.get("evaluation_kind") == "session_occurrence":
            if not nonce or not hosted_job.lease_owner or hosted_job.lease_epoch <= 0:
                raise HTTPException(status_code=409, detail={"rejection_reason": "DECISION_SESSION_REQUIRED"})
            ledger = SessionDecisions(factory, hosted_job, token.token_id, nonce)

    store = _store(request, with_option_market=target_kind == "option_structure")
    return await _proposal_db(request, _submit_guarded, factory, store, payload, authority, job_id, ledger)


def _submit_guarded(factory, store, payload, authority, job_id, ledger):
    with legacy_session_guard(factory, authority["strategy_id"], payload.evaluation_id, ledger=ledger):
        return _submit_envelope(store, payload, authority, job_id)


def _submit_envelope(store, payload, authority, job_id):
    try:
        result = store.submit(
            ProposalSubmission(
                strategy_id=authority["strategy_id"],
                account_id=authority["account_id"],
                evaluation_id=payload.evaluation_id,
                evaluation_kind=payload.evaluation_kind,
                job_id=job_id,
                strategy_run_id=payload.strategy_run_id,
                target_kind=payload.target_kind,
                payload=dict(payload.payload),
            )
        )
    except ProposalConflict as exc:
        raise HTTPException(status_code=409, detail=exc.as_detail()) from exc
    except ProposalStoreError as exc:
        raise HTTPException(
            status_code=422,
            detail={"rejection_reason": "PROPOSAL_INVALID", "message": str(exc)},
        ) from exc

    return ProposalSubmitResponse(
        proposal_id=result["proposal_id"],
        status=result["status"],
        plan=PlanResponse(**result["plan"]) if result.get("plan") else None,
        idempotent=bool(result.get("idempotent")),
        refusal=result.get("refusal"),
    )


router.add_api_route(
    "/worker/proposals",
    submit_proposal,
    methods=["POST"],
    response_model=ProposalSubmitResponse,
    status_code=201,
)


async def _ledger(request: Request, payload: Checkpoint):
    token, run, nonce, job = await _proposal_access(request, payload.strategy_run_id)
    if not nonce or not job or not job.lease_owner or job.lease_epoch <= 0:
        raise HTTPException(status_code=409, detail={"rejection_reason": "DECISION_SESSION_REQUIRED"})
    return SessionDecisions(_strategies_session_factory(request), job, token.token_id, nonce), run


async def _decision_result(request, ledger, run, row):
    if row.status == "pending":
        payload = ledger.proposal(row)
        _require_bound_evaluation(payload, ledger.job)
        authority = await _proposal_db(request, _authority_for, request, run, payload, ledger.job)
        store = _store(request, with_option_market=payload.target_kind == "option_structure")
        existing = await _proposal_db(
            request, store.find_by_evaluation, strategy_id=payload.strategy_id, evaluation_id=payload.evaluation_id,
        )
        if existing is not None:
            if any(existing[key] != value for key, value in {
                "job_id": payload.job_id, "strategy_run_id": payload.strategy_run_id,
                "account_id": payload.account_scope, "target_kind": payload.target_kind,
                "evaluation_kind": payload.evaluation_kind, "payload": payload.payload,
            }.items()):
                raise HTTPException(status_code=409, detail={"rejection_reason": "DECISION_PROPOSAL_CONFLICT"})
        else:
            _require_option_market_source(
                request, target_kind=payload.target_kind, account_scope=payload.account_scope,
            )
            await _start_option_session_before_admission(request, payload=payload, target_kind=payload.target_kind)

        row = await _proposal_db(
            request,
            ledger.deliver, row.evaluation_id,
            lambda frozen: _submit_envelope(store, frozen, authority, ledger.job.id),
        )

    result = {
        "status": row.status, "trigger_key": row.trigger_key, "evaluation_id": row.evaluation_id,
        "strategy_run_id": row.run_id, "execution_environment": row.execution_environment,
        "revision": row.revision if row.status == "claimed" else row.revision + 1,
        "decision_time": row.decision_time.isoformat(), "proposal_result": row.proposal_result,
        "decision_hash": row.decision_hash,
    }
    if row.status == "claimed":
        result.update(lease_epoch=row.lease_epoch, snapshot=row.snapshot, watermark=row.watermark, state=row.state_before)
    return result


@router.post("/worker/decisions/checkpoint")
async def decision_checkpoint(request: Request, payload: Checkpoint):
    ledger, _ = await _ledger(request, payload)
    return await _proposal_db(request, ledger.checkpoint)


@router.post("/worker/decisions/begin")
async def begin_decision(request: Request, payload: Begin):
    ledger, run = await _ledger(request, payload)
    row = await _proposal_db(request, ledger.begin, payload, starting_decision=True)
    return await _decision_result(request, ledger, run, row)


@router.post("/worker/decisions/commit")
async def commit_decision(request: Request, payload: Commit):
    ledger, run = await _ledger(request, payload)
    row = await _proposal_db(request, ledger.commit, payload)
    return await _decision_result(request, ledger, run, row)
