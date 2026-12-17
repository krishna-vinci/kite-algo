"""One optional same-run retry for confirmed, work-free paper session failures."""

import os
from datetime import datetime, timezone

from sqlalchemy import text

from backend.strategies.models import StrategyJob, StrategyJobReconciliation
from backend.strategies.service import new_reconciliation_id

QUEUED = "paper_session_restart_queued"
_ACTOR = "host:paper_session_restart"


def authorized(repo, db, strategy, job):
    """No grant history, or the same immutable paper grant predating this job."""
    from backend.strategies.execution_authorization import ExecutionAuthorizationService
    from backend.strategies.models import HostedStrategyVersion

    if job.execution_mode != "paper" or os.getenv("HOSTED_PAPER_SESSION_RESTART") != "1":
        return False
    auth = ExecutionAuthorizationService(repo.session_factory)
    if strategy.authorization_mode == "approval_based":
        return auth._latest_grant(db, strategy.id, None) is None
    version = db.get(HostedStrategyVersion, job.version_id)
    snapshot = auth.policy_snapshot(db, strategy)
    check = auth.evaluate(
        strategy_id=strategy.id, mode=strategy.authorization_mode, account_id=job.account_scope,
        environment="paper", version_id=job.version_id, source_sha256=version.source_sha256,
        policy_hash=auth.policy_hash_for(snapshot), session=db,
    )
    grant = check["grant"]
    return (
        check["authorized"] and grant["owner_id"] == job.owner_id
        and grant["canonical_strategy_id"] == job.strategy_id
        and grant["issued_at"] <= job.created_at and grant["created_at"] <= job.created_at
        and snapshot["admission"]["account_id"] == job.account_scope
        and not ({"shared_options_funding", "setup_loss_stop"} & snapshot.keys())
    )


def _eligible(repo, db, strategy, job, old_token):
    from backend.broker_api.orders.admission import has_open_claims
    from backend.strategies.attribution import SqlAttributionStore, StrategyAttributionService
    from backend.strategies.continuation import ContinuationCollector, interval_paper_work_pending
    from backend.strategies.settlement import ExecutionBarrier, enumerate_inflight_work

    if job.execution_mode != "paper" or os.getenv("HOSTED_PAPER_SESSION_RESTART") != "1":
        return "session_restart_disabled"
    if (
        strategy.status != "active" or not authorized(repo, db, strategy, job)
        or job.desired_state != "started" or job.stop_requested_at or job.reconciled_at
        or job.account_scope != strategy.default_account_scope or job.job_kind != "continuous"
        or job.identity_json.get("evaluation_kind") != "session_occurrence"
        or job.occurrence_key != job.identity_json.get("occurrence_key")
        or job.identity_json.get("evaluation_id") != f"session:{job.occurrence_key}:0"
    ):
        return "session_restart_authority_changed"
    blocked = repo._session_job_block(db, strategy, job)
    if blocked:
        return blocked
    params = dict(strategy=job.strategy_id, account=job.account_scope, run=job.run_id,
                  token=old_token, job=job.id, owner=job.owner_id, template=strategy.template_id)
    if not db.scalar(text("""
        SELECT 1 FROM public.algo_worker_runs r
        JOIN public.algo_worker_tokens t ON t.token_id=r.token_id
        JOIN public.strategy_run_bindings b ON b.strategy_run_id=r.strategy_run_id
        WHERE r.strategy_run_id=:run AND r.status='open' AND r.template_id=:template
          AND r.execution_mode='paper' AND r.account_scope=:account
          AND r.worker_session_nonce IS NULL AND r.worker_session_claimed_at IS NULL
          AND t.token_id=:token AND t.status='revoked' AND t.account_scope=:account
          AND t.metadata_json->>'source'='hosted_supervisor'
          AND t.metadata_json->>'hosted_job_id'=:job AND t.metadata_json->>'hosted_attempt'='1'
          AND t.metadata_json->>'hosted_strategy_id'=:strategy AND t.expires_at>clock_timestamp()
          AND b.strategy_id=:strategy AND b.owner_id=:owner AND b.account_id=:account
          AND b.execution_environment='paper' AND b.binding_source='hosted_job'
        FOR NO KEY UPDATE OF r,t
    """), params):
        return "session_restart_retirement_unverified"

    coords = dict(account_id=job.account_scope, strategy_id=job.strategy_id)
    book = dict(**coords, execution_environment="paper")
    ExecutionBarrier(repo.session_factory).lock_book(db, **book)
    scope = dict(**coords, environment="paper")
    collector = ContinuationCollector(session_factory=repo.session_factory)
    if (
        has_open_claims(db, job.account_scope)
        or enumerate_inflight_work(db=db, **book)
        or interval_paper_work_pending(db, **coords)
        or collector.option_run_work(session=db, **scope)["state"] != "none"
        or db.scalar(text("""
            SELECT EXISTS (SELECT FROM public.hosted_session_decisions
                           WHERE strategy_id=:strategy AND status <> 'noop')
                OR EXISTS (SELECT FROM public.algo_worker_intents WHERE strategy_run_id=:run)
                OR EXISTS (SELECT FROM public.strategy_plans WHERE strategy_id=:strategy)
                OR EXISTS (SELECT FROM public.hosted_execution_requests WHERE strategy_id=:strategy)
        """), params)
    ):
        return "session_restart_work_pending"
    # Rebuild under the book lock. A stale or previously absent publication
    # cannot count as evidence of a clean attempt.
    prior = collector._book_state(db, **scope)
    if prior.get("book_state") != "not_published" and (
        prior.get("book_state") != "published" or prior.get("exposure_state") != "flat"
    ):
        return "session_restart_book_unverified"
    store = SqlAttributionStore(session_factory=repo.session_factory)
    fold, details = StrategyAttributionService(store)._snapshot_pipeline(**book)
    store.recompute_publish(**book, resolve_and_fold=fold, db=db, commit=False)
    if details["anomalies"] or details["unresolved"] or details["folded_facts"]:
        return "session_restart_prior_trades"
    state = collector._book_state(db, **scope)
    if (state.get("book_state") != "published" or state.get("exposure_state") != "flat"
            or collector._divergence_state(db, **scope) != "none"):
        return "session_restart_book_unverified"
    return None


def consider_restart(repo, released):
    """After release, compare and audit the failed attempt before requeueing."""
    try:
        return _record_restart(repo, released)
    except Exception:
        # A failed book publication can roll the transaction back. Never retry
        # the decision after losing evidence. Only persist the refusal.
        return _record_restart(repo, released, unavailable=True)


def _record_restart(repo, released, *, unavailable=False):
    with repo.session_factory() as db, db.begin():
        strategy = repo._lock_strategy(db, released.strategy_id, released.owner_id)
        job = db.get(StrategyJob, released.id, with_for_update=True)
        if (not job or job.status != "recovery_required" or job.reconciled_at
                or any(getattr(job, k) != getattr(released, k) for k in (
                    "attempt", "run_id", "token_id", "lease_epoch", "lease_owner"))):
            return "session_restart_attempt_changed"
        if unavailable:
            reason = "session_restart_evidence_unavailable"
        elif job.attempt != 1:
            reason = "session_restart_budget_exhausted"
        elif (
            job.process_cleanup_state != "confirmed" or job.process_cleanup_actor != job.lease_owner
            or job.completion_state != "exited" or (job.exit_code or 0) <= 0
            or not job.process_cleanup_at or not job.handoff_at or not job.completion_at
            or not job.handoff_at <= job.process_cleanup_at <= job.completion_at
            or not released.lease_until or job.completion_at >= released.lease_until
        ):
            reason = "session_restart_death_unverified"
        else:
            reason = _eligible(repo, db, strategy, job, job.token_id)
        evidence = {k: getattr(job, k) for k in (
            "lease_epoch", "lease_owner", "token_id", "exit_code", "process_cleanup_state",
            "process_cleanup_actor", "completion_state", "logs_discarded", "logs_source", "log_ref",
        )}
        for k in ("completion_at", "handoff_at", "process_cleanup_at", "recovery_required_at", "last_progress_at"):
            evidence[k] = getattr(job, k).isoformat() if getattr(job, k) else None
        db.add(StrategyJobReconciliation(
            id=new_reconciliation_id(), job_id=job.id, strategy_id=job.strategy_id, owner_id=job.owner_id,
            attempt=job.attempt, run_id=job.run_id, outcome="blocked" if reason else "continuation",
            reason_code=reason or QUEUED, actor_id=_ACTOR, evidence_json=evidence,
        ))
        job.last_error = reason
        job.updated_at = datetime.now(timezone.utc)
        if not reason:
            job.status = "queued"
            job.attempt += 1
            for key in evidence.keys() - {"lease_epoch", "logs_discarded"}:
                setattr(job, key, None)
            job.logs_discarded = False
        return reason or QUEUED


def predecessor(db, job):
    if job.attempt != 2 or job.execution_mode != "paper":
        return None
    proof = db.query(StrategyJobReconciliation).filter_by(
        job_id=job.id, strategy_id=job.strategy_id, owner_id=job.owner_id, run_id=job.run_id,
        attempt=1, actor_id=_ACTOR, reason_code=QUEUED, outcome="continuation",
    ).one_or_none()
    if proof and proof.evidence_json["lease_epoch"] + 1 == job.lease_epoch:
        return proof.evidence_json["token_id"]
    return None


def rebind(repo, claimed, token_id):
    """Rotate the run credential under the new lease. Its immutable binding stays intact."""
    with repo.session_factory() as db, db.begin():
        strategy = repo._lock_strategy(db, claimed.strategy_id, claimed.owner_id)
        job = db.get(StrategyJob, claimed.id, with_for_update=True)
        old = predecessor(db, job)
        if (
            not old or job.token_id != token_id or job.status != "starting" or job.handoff_at
            or job.lease_owner != claimed.lease_owner or job.lease_epoch != claimed.lease_epoch
            or job.run_id != claimed.run_id or job.lease_until <= datetime.now(timezone.utc)
            or _eligible(repo, db, strategy, job, old)
        ):
            raise ValueError("session_restart_recheck_failed")
        changed = db.execute(text("""
            UPDATE public.algo_worker_runs r
            SET token_id=:fresh, last_heartbeat_at=NULL, updated_at=now(),
                metadata_json=jsonb_set(r.metadata_json,'{hosted_attempt}','2'),
                runtime_state_json=jsonb_set(r.runtime_state_json,'{hosted,attempt}','2')
            FROM public.algo_worker_tokens t, public.algo_worker_tokens f
            WHERE r.strategy_run_id=:run AND r.token_id=:old AND t.token_id=:old
              AND f.token_id=:fresh AND f.status='active' AND f.account_scope=t.account_scope
              AND f.expires_at<=t.expires_at AND f.expires_at>clock_timestamp()
              AND f.allowed_modes <@ t.allowed_modes AND f.allowed_actions <@ t.allowed_actions
              AND f.allowed_templates <@ t.allowed_templates
        """), dict(old=old, fresh=token_id, run=job.run_id))
        if changed.rowcount != 1:
            raise ValueError("session_restart_credential_mismatch")
