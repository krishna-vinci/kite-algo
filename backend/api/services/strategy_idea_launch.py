"""Atomically configure a ready-made setup and queue or schedule its governed evaluation."""

import json
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from backend.api.services.strategy_ideas import builder_setups, lock_owner, next_run_at, setup_label
from backend.strategies import service
from backend.strategies.admission import AdmissionService
from backend.strategies.attribution_models import Strategy, StrategyIdea, StrategyPositionProjection
from backend.strategies.continuation import ContinuationCollector, interval_paper_work_pending
from backend.strategies.execution_authorization import AuthorizationError, ExecutionAuthorizationService
from backend.strategies.models import (
    HostedStrategy, HostedStrategySchedule, HostedStrategyVersion, StrategyIdeaLaunch, StrategyJob,
)
from backend.strategies.repository import (
    SqlAlchemyStrategyRepository, StrategyConflict, StrategyDisabled, StrategyFenceError, StrategyIdentityError,
)
from backend.strategies.settlement import ExecutionBarrier, SettlementEvidenceUnavailable, enumerate_inflight_work


# The builder shipped these immutable example revisions before launch became a backend endpoint.
LEGACY_BUILDER_HASHES = ("f5dbb5b711e5", "00dc4a3a2aa4", "4e019275543f")


def request_digest(payload):
    return sha256(json.dumps(payload.model_dump(mode="json", exclude_unset=True), sort_keys=True).encode()).hexdigest()


def launch_replay(db, owner, key, digest):
    receipt = db.get(StrategyIdeaLaunch, (owner, key))
    if receipt is None:
        return None
    if receipt.request_digest != digest:
        raise HTTPException(status_code=409, detail="IDEMPOTENCY_CONFLICT")
    return {**receipt.result, "idempotent": True}


@lru_cache(maxsize=1)
def _builder_version():
    examples = Path(__file__).resolve().parents[3] / "examples" / "hosted_platform"
    source, digest = service.validate_source((examples / "options_ready_made.py").read_text())
    schema = service.validate_parameters_schema(json.loads((examples / "options_ready_made.schema.json").read_text()))
    capabilities = service.validate_capabilities({"data": True, "trade": True, "notify": False})
    return source, digest, schema, capabilities


def _get_idea(db, owner, payload):
    if payload.idea_id:
        idea = db.scalar(select(StrategyIdea).where(StrategyIdea.id == payload.idea_id, StrategyIdea.owner_id == owner))
        if idea is None:
            raise HTTPException(status_code=404, detail="Strategy idea not found")
        if idea.status != "active" or idea.kind != "options" or (
            idea.structure and idea.structure != payload.params.structure
        ):
            raise HTTPException(status_code=409, detail="This idea cannot use the requested builder structure")
        if not idea.structure:
            idea.structure = payload.params.structure
            idea.updated_at = datetime.now(timezone.utc)
        return idea
    idea = StrategyIdea(
        id=f"si_{uuid4().hex}", owner_id=owner, status="active", kind="options",
        structure=payload.params.structure, name=payload.new_idea_name,
    )
    db.add(idea)
    db.flush()
    return idea


def _available_label(db, owner, label):
    names = set(db.scalars(select(Strategy.name).where(Strategy.owner_id == owner)))
    base = label[:service.MAX_NAME_LENGTH]
    candidate = base
    number = 2
    while candidate in names:
        suffix = f" ({number})"
        candidate = base[:service.MAX_NAME_LENGTH - len(suffix)] + suffix
        number += 1
    return candidate


def _check_flat(db, factory, setup):
    sid = setup.id
    unfinished = select(StrategyJob.id).where(
        StrategyJob.strategy_id == sid,
        or_(
            StrategyJob.status.in_(("queued", "starting", "running", "fencing")),
            and_(StrategyJob.status == "recovery_required", StrategyJob.reconciled_at.is_(None)),
        ),
    ).limit(1)
    if db.scalar(unfinished):
        raise StrategyFenceError("A setup evaluation is active or needs reconciliation")
    mode, account = setup.default_execution_mode, setup.default_account_scope
    scope = dict(account_id=account, strategy_id=sid, execution_environment=mode)
    ExecutionBarrier(factory).lock_book(db, **scope)
    if enumerate_inflight_work(db=db, **scope) or (
        mode == "paper" and interval_paper_work_pending(db, account_id=account, strategy_id=sid)
    ):
        raise StrategyFenceError("Setup execution is still settling")
    open_position = db.scalar(select(StrategyPositionProjection.strategy_id).where(
        StrategyPositionProjection.strategy_id == sid, StrategyPositionProjection.execution_environment == mode,
        StrategyPositionProjection.net_quantity != 0,
    ).limit(1))
    option_work = ContinuationCollector(session_factory=factory).option_run_work(
        account_id=account, strategy_id=sid, environment=mode, session=db,
    )
    if open_position or option_work["state"] != "none":
        raise StrategyFenceError("The setup must have a known, flat book before a new entry")


def _version(db, repo, *, setup, owner, preview):
    current = db.scalar(select(HostedStrategyVersion).where(
        HostedStrategyVersion.strategy_id == setup.id,
    ).order_by(HostedStrategyVersion.version.desc()).limit(1))
    source, digest, schema, capabilities = _builder_version()
    risk = service.validate_risk_policy(preview["risk_policy"])
    if current is not None and current.risk_policy:
        configured = current.risk_policy.get("allowed_structure_families")
        if configured and not set(risk.get("allowed_structure_families") or ()) <= set(configured):
            raise HTTPException(status_code=409, detail="The trade structure differs from the setup's risk policy")
        if risk.get("naked_permitted") and current.risk_policy.get("naked_permitted") is False:
            raise HTTPException(status_code=409, detail="The setup requires a covered structure")
        risk = current.risk_policy
    if current is not None:
        if current.source_sha256 == digest:
            return current
        if not current.source_sha256.startswith(LEGACY_BUILDER_HASHES):
            raise HTTPException(status_code=409, detail="This setup uses a different hosted version")
    return repo.create_version(
        strategy_id=setup.id, source=source, source_sha256=digest, parameters_schema=schema,
        capabilities_snapshot=capabilities, risk_policy=risk, created_by=owner,
    )


def _job_params(payload):
    params = payload.params.model_dump(mode="json", exclude_unset=True)
    # Omit null selectors that have no meaning in the hosted schema. A null
    # stop/target alias and null members of exits carry preview semantics.
    params = {key: value for key, value in params.items() if value is not None or key in {"stop_inr", "target_inr"}}
    if payload.params.legs is not None:
        params["legs"] = [leg.model_dump(mode="json") for leg in payload.params.legs]
    return {**params, "builder_entry_style": payload.entry.kind}


def _configure(db, factory, owner, payload, profile, preview, digest):
    key = payload.idempotency_key
    idea = _get_idea(db, owner, payload)
    # Each existing repository/service owns its savepoint. The outer transaction
    # commits the setup, policy, version, receipt and work together.
    local = sessionmaker(bind=db.connection(), join_transaction_mode="create_savepoint", expire_on_commit=False)
    repo = SqlAlchemyStrategyRepository(local)
    schedule = None
    if payload.setup_id:
        setup = db.scalar(select(HostedStrategy).where(
            HostedStrategy.id == payload.setup_id, HostedStrategy.owner_id == owner,
        ).with_for_update())
        canonical = db.get(Strategy, payload.setup_id) if setup else None
        if canonical is None or canonical.idea_id != idea.id:
            raise HTTPException(status_code=404, detail="Setup not found in this idea")
        matches = {row.id: candidate for row, candidate in builder_setups(db, idea)}
        if matches.get(setup.id) != profile:
            raise HTTPException(status_code=409, detail="SETUP_MISMATCH")
        if profile["execution_mode"] == "live" and setup.authorization_mode != "approval_based":
            raise HTTPException(status_code=409, detail="Live builder reuse requires approval-based authorization")
        _check_flat(db, factory, setup)
        schedule = db.scalar(select(HostedStrategySchedule).where(HostedStrategySchedule.strategy_id == setup.id))
    else:
        candidates = [candidate for _, candidate in builder_setups(db, idea)]
        label = payload.setup_label or setup_label(profile, candidates)
        setup = repo.create_strategy(
            owner_id=owner, name=_available_label(db, owner, label), description=None,
            execution_mode=profile["execution_mode"], job_kind="finite", account_scope=profile["account_scope"],
            max_duration_s=900, progress_deadline_s=300, stale_exit_policy="none",
        )
        db.get(Strategy, setup.id).idea_id = idea.id
    db.flush()

    version = _version(db, repo, setup=setup, owner=owner, preview=preview)
    AdmissionService(session_factory=local).upsert_policy(
        strategy_id=setup.id, account_id=profile["account_scope"], updated_by=owner,
        allocation_inr=payload.allocation_inr, allocation_only=True,
    )
    if profile["execution_mode"] == "paper":
        auth = ExecutionAuthorizationService(session_factory=local)
        auth.set_mode(owner, setup.id, "autonomous", actor=owner, reason="ready-made options on practice")
        auth.issue_grant(
            owner, setup.id, actor=owner, idempotency_key=f"builder:{key}", version_id=version.id,
            execution_environment="paper",
        )

    launch = dict(
        strategy_id=setup.id, version_id=version.id, owner_id=owner, job_kind="finite",
        execution_mode=profile["execution_mode"], params=_job_params(payload),
    )
    job_id, next_run = None, None
    if payload.entry.kind == "one_off":
        if schedule is not None and schedule.enabled:
            repo.set_schedule_enabled(setup.id, owner_id=owner, enabled=False)
        job = repo.create_job(**launch, occurrence_key=f"idea-launch:{setup.id}:{key}", session=db)
        job_id = job.id
    else:
        schedule = repo.save_schedule(**launch, schedule_kind="daily", at_time=payload.entry.at)
        next_run = next_run_at(schedule, now=datetime.now(timezone.utc))
    result = {
        "idea_id": idea.id, "setup_id": setup.id, "setup_label": setup.name, "job_id": job_id,
        "next_run_at": next_run.isoformat() if next_run else None, "idempotent": False,
    }
    db.add(StrategyIdeaLaunch(
        owner_id=owner, idempotency_key=key, request_digest=digest, setup_id=setup.id, job_id=job_id, result=result,
    ))
    return result


def launch_builder(factory, owner, payload, profile, preview, digest):
    try:
        with factory() as db, db.begin():
            lock_owner(db, owner)
            replay = launch_replay(db, owner, payload.idempotency_key, digest)
            if replay is not None:
                return replay
            return _configure(db, factory, owner, payload, profile, preview, digest)
    except (service.StrategyValidationError, StrategyIdentityError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AuthorizationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.as_detail()) from exc
    except (IntegrityError, StrategyConflict, StrategyFenceError, StrategyDisabled, SettlementEvidenceUnavailable) as exc:
        raise HTTPException(status_code=409, detail="The setup or idea is not available for this launch") from exc
