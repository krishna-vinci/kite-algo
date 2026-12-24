"""Same-run recovery after confirmed child death. Unknown exposure stays fenced."""

import os
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select, text

from backend.strategies.models import StrategyJob, StrategyJobReconciliation
from backend.strategies.service import new_reconciliation_id

QUEUED = "paper_session_restart_queued"
LIVE_QUEUED = "live_session_restart_queued"
WAITING = "session_restart_awaiting_restoration"
OUTAGE_DELAYED = "session_restart_restoration_delayed"
_DEPENDENCIES_RESTORED = "session_restart_dependencies_restored"
_ACTOR = "host:paper_session_restart"
_LIVE_ACTOR = "host:live_session_restart"
_BACKOFF = (1, 3, 7)
_OUTAGE_ALERT_AFTER = timedelta(seconds=60)
# Leave ten seconds of the 60-second target for detecting restoration.
_RESTORE_LIMIT = timedelta(seconds=50)


def _enabled(job):
    from backend.strategies.live_settings import hosted_live_enabled

    if job.execution_mode == "paper":
        return os.getenv("HOSTED_PAPER_SESSION_RESTART") == "1"
    allowed = os.getenv("HOSTED_LIVE_SESSION_RESTART_STRATEGIES", "").split(",")
    return (job.execution_mode == "live" and hosted_live_enabled()
            and os.getenv("HOSTED_LIVE_SESSION_RESTART") == "1"
            and job.strategy_id in {key.strip() for key in allowed if key.strip()})


def _live_window(db, job):
    """Compare the original occurrence against the current verified calendar."""
    from backend.strategies.models import HostedStrategySchedule
    from backend.strategies.scheduling import _session_occurrence

    bound = job.identity_json
    schedule = db.get(HostedStrategySchedule, bound["schedule_id"])
    occ = _session_occurrence(
        {name: getattr(schedule, name) for name in ("id", "exchange", "start_offset_min", "stop_offset_min")},
        date.fromisoformat(bound["session_date"]),
    )
    return (not occ.session_skip and occ.occurrence_key == job.occurrence_key
            and occ.calendar_version is not None and occ.calendar_version == bound.get("calendar_version")
            and all(datetime.fromisoformat(bound[k]) == getattr(occ, k)
                    for k in ("due_at", "stop_at", "opens_at", "closes_at")))


def _live_ready(db, job, retired_at):
    from backend.broker_api.session.token_recovery import session_restart_ready
    from backend.strategies.settlement import broker_snapshot_max_age_seconds

    # Check a cycle that STARTED after the fence. An old cycle that happened
    # to finish after release cannot settle a just-lost broker reply.
    return session_restart_ready(job.account_scope, db=db) and db.scalar(text("""
        SELECT 1 FROM public.account_ingest_state
        WHERE account_id=:account AND status='idle' AND ingest_generation>0
          AND last_orders_fetch_at >= :retired AND last_orders_fetch_at <= last_complete_ingest_at
          AND last_complete_ingest_at BETWEEN clock_timestamp() - make_interval(secs => :age)
                                          AND clock_timestamp()
        FOR SHARE
    """), dict(account=job.account_scope, retired=retired_at, age=min(30, broker_snapshot_max_age_seconds())))


def authorized(repo, db, strategy, job):
    """Live recovery always requires a current autonomous grant predating the job."""
    from backend.strategies.execution_authorization import ExecutionAuthorizationService
    from backend.strategies.models import HostedStrategyVersion

    if not _enabled(job):
        return False
    auth = ExecutionAuthorizationService(repo.session_factory)
    if strategy.authorization_mode == "approval_based":
        return job.execution_mode == "paper" and auth._latest_grant(db, strategy.id, None) is None
    version = db.get(HostedStrategyVersion, job.version_id)
    active = auth._active_grant_view(
        db, strategy.id, account_id=job.account_scope, environment=job.execution_mode,
    )
    if active is None or version is None:
        return False
    snapshot = auth.policy_snapshot(db, strategy, grant_id=active["grant_id"])
    check = auth.evaluate(
        strategy_id=strategy.id, mode=strategy.authorization_mode, account_id=job.account_scope,
        environment=job.execution_mode, version_id=job.version_id, source_sha256=version.source_sha256,
        policy_hash=auth.policy_hash_for(snapshot), grant_id=active["grant_id"], session=db,
    )
    grant = check["grant"]
    return (
        check["authorized"] and grant["owner_id"] == job.owner_id
        and grant["canonical_strategy_id"] == job.strategy_id
        and grant["issued_at"] <= job.created_at and grant["created_at"] <= job.created_at
        and (snapshot["admission"] or {}).get("account_id") == job.account_scope
        and not ({"shared_options_funding", "setup_loss_stop", "uncovered_option_scope"} & snapshot.keys())
    )


def _eligibility_block(repo, db, strategy, job):
    if not _enabled(job):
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
    if job.execution_mode == "live" and not _live_window(db, job):
        return "session_restart_calendar_changed"
    return None


def _eligible(repo, db, strategy, job, old_token, *, proof=None, handoff=False):
    from backend.broker_api.orders.admission import has_open_claims
    from backend.options.protection.backup_stop import backup_increase_blocker
    from backend.strategies.attribution import SqlAttributionStore, StrategyAttributionService
    from backend.strategies.continuation import ContinuationCollector, interval_paper_work_pending
    from backend.strategies.interval_protection import has_exit
    from backend.strategies.settlement import ExecutionBarrier, enumerate_inflight_work

    blocked = _eligibility_block(repo, db, strategy, job)
    if blocked:
        return blocked
    live = job.execution_mode == "live"
    params = dict(strategy=job.strategy_id, account=job.account_scope, run=job.run_id,
                  token=old_token, job=job.id, owner=job.owner_id, template=strategy.template_id,
                  mode=job.execution_mode, attempt=str(job.attempt - int(proof is not None)),
                  current=job.token_id if handoff else old_token, handoff=handoff)
    runtime = db.scalar(text("""
        SELECT r.runtime_state_json FROM public.algo_worker_runs r
        JOIN public.algo_worker_tokens t ON t.token_id=:token
        JOIN public.strategy_run_bindings b ON b.strategy_run_id=r.strategy_run_id
        WHERE r.strategy_run_id=:run AND r.status='open' AND r.template_id=:template
          AND r.execution_mode=:mode AND r.account_scope=:account AND r.token_id=:current
          AND (r.worker_session_nonce IS NOT NULL)=:handoff
          AND (r.worker_session_claimed_at IS NOT NULL)=:handoff
          AND t.status='revoked' AND t.account_scope=:account
          AND t.metadata_json->>'source'='hosted_supervisor'
          AND t.metadata_json->>'hosted_job_id'=:job AND t.metadata_json->>'hosted_attempt'=:attempt
          AND t.metadata_json->>'hosted_strategy_id'=:strategy AND t.expires_at>clock_timestamp()
          AND b.strategy_id=:strategy AND b.owner_id=:owner AND b.account_id=:account
          AND b.execution_environment=:mode AND b.binding_source='hosted_job'
        FOR NO KEY UPDATE OF r,t,b
    """), params)
    if runtime is None:
        return "session_restart_retirement_unverified"
    if has_exit(runtime.get("backend_protection_state") or {}) or (
        runtime.get("runtime_recovery") or {}
    ).get("action_required"):
        return "session_restart_protection_pending"
    if handoff and not db.scalar(text("""
        SELECT 1 FROM public.algo_worker_tokens
        WHERE token_id=:current AND status='active' AND account_scope=:account
          AND expires_at>clock_timestamp() AND metadata_json->>'hosted_job_id'=:job
          AND metadata_json->>'hosted_attempt'=:new_attempt FOR NO KEY UPDATE
    """), {**params, "new_attempt": str(job.attempt)}):
        return "session_restart_credential_mismatch"
    if live:
        retired = datetime.fromisoformat(proof["recovery_required_at"]) if proof else job.recovery_required_at
        if not _live_ready(db, job, retired):
            return WAITING
    coords = dict(account_id=job.account_scope, strategy_id=job.strategy_id)
    book = dict(**coords, execution_environment=job.execution_mode)
    ExecutionBarrier(repo.session_factory).lock_book(db, **book)
    # A finished run can still have broker-side liability and be absent
    # from the bounded option-run view used below.
    if live and backup_increase_blocker(db, **coords):
        return "session_restart_backup_unresolved"
    scope = dict(**coords, environment=job.execution_mode)
    collector = ContinuationCollector(session_factory=repo.session_factory)
    # The ordinary ingestion/recovery workers may still be settling an
    # accepted send. Wait behind their evidence, never resubmit it here.
    if has_open_claims(db, job.account_scope) or enumerate_inflight_work(db=db, **book):
        return WAITING if live and not proof else "session_restart_work_pending"
    if (
        (not live and interval_paper_work_pending(db, **coords))
        or collector.option_run_work(session=db, **scope)["state"] != "none"
        or db.scalar(text("""
            SELECT EXISTS (SELECT FROM public.algo_worker_intents WHERE strategy_run_id=:run)
                OR EXISTS (SELECT FROM public.hosted_execution_requests WHERE strategy_id=:strategy
                           AND execution_environment=:mode AND (status NOT IN ('executed','refused','rejected')
                           OR hold_status IN ('active','renewed','action_required')
                           OR (live_state IS NOT NULL AND live_state <> 'settled')))
        """), params)
    ):
        return "session_restart_work_pending"
    if proof is None:
        from backend.strategies.session_decisions import resolve_retired_delivery

        resolve_retired_delivery(db, job)
    if db.scalar(text("""
            SELECT EXISTS (SELECT FROM public.hosted_session_decisions
                           WHERE strategy_id=:strategy AND execution_environment=:mode
                             AND status IN ('claimed','pending'))
                OR EXISTS (
                    SELECT FROM public.hosted_session_decisions d
                    WHERE d.run_id=:run AND d.status='delivered' AND NOT EXISTS (
                        SELECT FROM public.strategy_plans p
                        WHERE p.strategy_id=:strategy AND p.strategy_run_id=:run AND p.job_id=:job
                          AND p.evaluation_id=d.evaluation_id AND p.account_id=:account
                          AND p.evaluation_kind='session_occurrence'
                          AND p.target_kind=d.proposal->>'target_kind' AND p.payload=d.proposal->'payload'
                          AND p.proposal_id::text=d.proposal_result->>'proposal_id'
                          AND p.proposal_status=d.proposal_result->>'status'
                          AND p.plan_id::text IS NOT DISTINCT FROM d.proposal_result#>>'{plan,plan_id}'))
                OR EXISTS (
                    SELECT FROM public.strategy_plans p
                    LEFT JOIN public.hosted_session_decisions d ON d.strategy_id=p.strategy_id
                      AND d.evaluation_id=p.evaluation_id AND d.run_id=:run AND d.job_id=:job
                      AND d.status='delivered'
                    WHERE p.strategy_run_id=:run AND (
                      d.evaluation_id IS NULL OR p.proposal_status='received'
                      OR (p.proposal_status='validated' AND NOT (
                        coalesce(d.proposal_result->>'retired_without_execution','')='true'
                        AND NOT EXISTS (SELECT FROM public.hosted_execution_requests WHERE plan_id=p.plan_id)
                      ) AND NOT EXISTS (
                        SELECT FROM public.hosted_execution_requests x WHERE x.plan_id=p.plan_id
                          AND x.strategy_run_id=:run AND x.job_id=:job AND x.execution_environment=:mode
                          AND x.status IN ('executed','refused','rejected')))))
        """), params):
        return "session_restart_work_pending"
    # The replacement can restore the last committed state, never an old
    # decision or a legacy process-local evaluation counter.
    if live and not db.scalar(text("""
        SELECT 1 FROM public.hosted_session_decisions
        WHERE strategy_id=:strategy AND run_id=:run AND job_id=:job AND owner_id=:owner
          AND account_id=:account AND execution_environment=:mode AND attempt=CAST(:attempt AS int)
          AND version_id=:version AND occurrence_key=:occurrence AND lease_epoch=:epoch
          AND schema_version=1 AND status IN ('noop','delivered') LIMIT 1
    """), {**params, "version": job.version_id, "occurrence": job.occurrence_key,
           "epoch": job.lease_epoch - int(proof is not None)}):
        return "session_restart_checkpoint_missing"
    # The broker can report a late partial fill for a locally terminal order.
    # The attribution fold below only consumes local order_trade_fills.
    if live and db.scalar(text("""
        WITH owned AS (
            SELECT broker_order_id, strategy_run_id FROM public.worker_live_execution_links
            WHERE account_id=:account
            UNION ALL
            SELECT broker_order_id, strategy_run_id FROM public.live_order_intents
            WHERE account_id=:account
        )
        SELECT 1 FROM owned o
        JOIN public.strategy_run_bindings b USING (strategy_run_id)
        JOIN public.broker_trade_facts f ON f.account_id=:account AND f.broker_order_id=o.broker_order_id
        WHERE b.account_id=:account AND b.strategy_id=:strategy AND b.execution_environment='live'
          AND NOT EXISTS (
            SELECT FROM public.order_trade_fills t
            WHERE t.account_id=f.account_id AND t.order_id=f.broker_order_id AND t.trade_id=f.trade_id
              AND t.instrument_token=f.instrument_token AND t.quantity=f.quantity
              AND t.transaction_type=f.transaction_type AND t.product=f.product
              AND t.exchange=f.exchange AND t.tradingsymbol=f.tradingsymbol
          ) LIMIT 1
    """), params):
        return "session_restart_unsettled_fill"
    prior = collector._book_state(db, **scope)
    if prior.get("book_state") != "not_published" and (
        prior.get("book_state") != "published" or prior.get("exposure_state") != "flat"
    ):
        return "session_restart_book_unverified"
    store = SqlAttributionStore(session_factory=repo.session_factory)
    fold, details = StrategyAttributionService(store)._snapshot_pipeline(**book)
    store.recompute_publish(**book, resolve_and_fold=fold, db=db, commit=False)
    if details["anomalies"] or details["unresolved"]:
        return "session_restart_prior_trades"
    state = collector._book_state(db, **scope)
    if (state.get("book_state") != "published" or state.get("exposure_state") != "flat"
            or collector._divergence_state(db, **scope) != "none"):
        return "session_restart_book_unverified"
    return None


def probe_allowed(job):
    if not (_enabled(job) and job.desired_state == "started"
            and not job.stop_requested_at and job.recovery_required_at):
        return False
    try:
        return datetime.now(timezone.utc) < datetime.fromisoformat(job.identity_json["stop_at"])
    except (KeyError, TypeError, ValueError):
        return False


def waiting_jobs(repo):
    """Persist the wait across API outages. No broker work under DB locks."""
    with repo.session_factory() as db:
        return list(db.scalars(select(StrategyJob).where(
            StrategyJob.execution_mode == "live", StrategyJob.status == "recovery_required",
            StrategyJob.last_error == WAITING, StrategyJob.reconciled_at.is_(None),
            select(StrategyJobReconciliation.id).where(
                StrategyJobReconciliation.job_id == StrategyJob.id,
                StrategyJobReconciliation.attempt == StrategyJob.attempt,
                StrategyJobReconciliation.actor_id == _LIVE_ACTOR,
                StrategyJobReconciliation.reason_code == WAITING,
            ).exists(),
        ).order_by(StrategyJob.recovery_required_at).limit(20)))


def consider_restart(repo, released, *, sweep=False, restored=False, child_isolation=None):
    """After release, compare and audit the failed attempt before requeueing."""
    try:
        return _record_restart(repo, released, sweep=sweep, restored=restored, child_isolation=child_isolation)
    except Exception:
        # A failed book publication can roll the transaction back. Never retry
        # the decision after losing evidence. Only persist the refusal.
        return _record_restart(repo, released, sweep=sweep, unavailable=True)


def _restore_progress(db, job, now, evidence, restored):
    """Record the first verified broker and feed restoration for this attempt."""
    from backend.broker_api.session.token_recovery import session_restart_ready

    history = db.query(StrategyJobReconciliation).filter_by(
        job_id=job.id, attempt=job.attempt, actor_id=_LIVE_ACTOR,
    )
    observed = history.filter_by(reason_code=_DEPENDENCIES_RESTORED).one_or_none()
    if observed:
        return observed.created_at, WAITING

    if restored and session_restart_ready(job.account_scope, db=db):
        reason = _DEPENDENCIES_RESTORED
    elif (now - job.recovery_required_at >= _OUTAGE_ALERT_AFTER
          and not history.filter_by(reason_code=OUTAGE_DELAYED).first()):
        reason = OUTAGE_DELAYED
    else:
        return None, WAITING
    db.add(StrategyJobReconciliation(
        id=new_reconciliation_id(), job_id=job.id, strategy_id=job.strategy_id, owner_id=job.owner_id,
        attempt=job.attempt, run_id=job.run_id, outcome="blocked",
        reason_code=reason, actor_id=_LIVE_ACTOR, evidence_json=evidence, created_at=now,
    ))
    return (now, WAITING) if reason == _DEPENDENCIES_RESTORED else (None, OUTAGE_DELAYED)


def _record_restart(repo, released, *, sweep, restored=False, unavailable=False, child_isolation=None):
    with repo.session_factory() as db, db.begin():
        db.execute(text("SET LOCAL lock_timeout = '750ms'"))
        strategy = repo._lock_strategy(db, released.strategy_id, released.owner_id)
        job = db.get(StrategyJob, released.id, with_for_update=True)
        if (not job or job.status != "recovery_required" or job.reconciled_at
                or (sweep and job.last_error != WAITING)
                or any(getattr(job, k) != getattr(released, k) for k in (
                    "attempt", "run_id", "token_id", "lease_epoch", "lease_owner"))):
            return "session_restart_attempt_changed"
        live = job.execution_mode == "live"
        restored_at = None
        actor = _LIVE_ACTOR if live else _ACTOR
        queued = LIVE_QUEUED if live else QUEUED
        now = db.scalar(text("SELECT clock_timestamp()"))
        evidence = {k: getattr(job, k) for k in (
            "lease_epoch", "lease_owner", "token_id", "exit_code", "process_cleanup_state",
            "process_cleanup_actor", "completion_state", "logs_discarded", "logs_source", "log_ref",
        )}
        for k in ("completion_at", "handoff_at", "process_cleanup_at", "recovery_required_at", "last_progress_at"):
            evidence[k] = getattr(job, k).isoformat() if getattr(job, k) else None
        if live:
            # A sweep has to reproduce the trusted release evidence below.
            evidence["child_isolation"] = "bwrap" if sweep else child_isolation
        if unavailable:
            reason = "session_restart_evidence_unavailable"
        elif live and not sweep and child_isolation != "bwrap":
            reason = "session_restart_isolation_unverified"
        elif not live and job.attempt != 1:
            reason = "session_restart_budget_exhausted"
        elif (
            job.process_cleanup_state != "confirmed" or job.process_cleanup_actor != job.lease_owner
            or job.completion_state != "exited" or not job.exit_code
            or not job.process_cleanup_at or not job.handoff_at or not job.completion_at
            or not job.handoff_at <= job.process_cleanup_at <= job.completion_at
            or (not sweep and (not released.lease_until or job.completion_at >= released.lease_until))
        ):
            reason = "session_restart_death_unverified"
        elif live:
            # Only the original release can open this window. A sweep cannot
            # create a death proof or silently change the released attempt.
            recent = db.query(StrategyJobReconciliation).filter_by(
                strategy_id=job.strategy_id, actor_id=actor, reason_code=queued,
            ).filter(StrategyJobReconciliation.created_at >= now - timedelta(minutes=15)).count()
            reason = _eligibility_block(repo, db, strategy, job)
            if not reason and recent >= len(_BACKOFF):
                reason = "session_restart_budget_exhausted"
            if not reason and not sweep:
                reason = WAITING
            if not reason:
                proof = db.query(StrategyJobReconciliation).filter_by(
                    job_id=job.id, attempt=job.attempt, actor_id=actor, reason_code=WAITING,
                ).one_or_none()
                if not proof or proof.evidence_json != evidence:
                    reason = "session_restart_retirement_unverified"
                else:
                    restored_at, waiting_reason = _restore_progress(db, job, now, evidence, restored)
                    if restored_at is None:
                        return waiting_reason
                    if now - restored_at >= _RESTORE_LIMIT:
                        reason = "session_restart_restoration_timeout"
                    elif not restored or now - job.recovery_required_at < timedelta(seconds=_BACKOFF[recent]):
                        return WAITING
                    else:
                        reason = _eligible(repo, db, strategy, job, job.token_id)
                        if db.scalar(text("SELECT clock_timestamp()")) - restored_at >= _RESTORE_LIMIT:
                            reason = "session_restart_restoration_timeout"
                        if reason == WAITING:
                            return WAITING
        else:
            reason = _eligible(repo, db, strategy, job, job.token_id)
        db.add(StrategyJobReconciliation(
            id=new_reconciliation_id(), job_id=job.id, strategy_id=job.strategy_id, owner_id=job.owner_id,
            attempt=job.attempt, run_id=job.run_id, outcome="blocked" if reason else "continuation",
            reason_code=reason or queued, actor_id=actor,
            evidence_json=({**evidence, "dependency_restored_at": restored_at.isoformat()}
                           if restored_at else evidence),
        ))
        job.last_error = reason
        job.updated_at = now
        if not reason:
            job.status = "queued"
            job.attempt += 1
            for key in evidence.keys() - {"lease_epoch", "logs_discarded", "child_isolation"}:
                setattr(job, key, None)
            job.logs_discarded = False
        return reason or queued


def predecessor(db, job):
    if job.attempt < 2 or job.execution_mode not in ("paper", "live"):
        return None
    live = job.execution_mode == "live"
    proof = db.query(StrategyJobReconciliation).filter_by(
        job_id=job.id, strategy_id=job.strategy_id, owner_id=job.owner_id, run_id=job.run_id,
        attempt=job.attempt - 1, actor_id=_LIVE_ACTOR if live else _ACTOR,
        reason_code=LIVE_QUEUED if live else QUEUED, outcome="continuation",
    ).one_or_none()
    if (proof and proof.evidence_json["lease_epoch"] + 1 == job.lease_epoch
            and (not live or proof.evidence_json.get("child_isolation") == "bwrap")):
        return proof.evidence_json
    return None


def _before_restore_deadline(job, proof, now):
    if job.execution_mode != "live":
        return True
    restored_at = proof.get("dependency_restored_at")
    return restored_at is not None and timedelta(0) <= now - datetime.fromisoformat(restored_at) < _RESTORE_LIMIT


def handoff_allowed(repo, db, strategy, job):
    db.execute(text("SET LOCAL lock_timeout = '750ms'"))
    proof = predecessor(db, job)
    if not proof or not job.lease_until or job.lease_until <= datetime.now(timezone.utc):
        return False
    if _eligible(repo, db, strategy, job, proof["token_id"], proof=proof, handoff=True):
        return False
    # Folding a long book can cross a lease deadline or token rotation.
    now = db.scalar(text("SELECT clock_timestamp()"))
    return (job.lease_until > now and _before_restore_deadline(job, proof, now)
            and not _eligibility_block(repo, db, strategy, job)
            and (job.execution_mode != "live" or _live_ready(
                db, job, datetime.fromisoformat(proof["recovery_required_at"]),
            )))


def rebind(repo, claimed, token_id):
    """Rotate the run credential under the new lease. Its immutable binding stays intact."""
    with repo.session_factory() as db, db.begin():
        db.execute(text("SET LOCAL lock_timeout = '750ms'"))
        strategy = repo._lock_strategy(db, claimed.strategy_id, claimed.owner_id)
        job = db.get(StrategyJob, claimed.id, with_for_update=True)
        proof = predecessor(db, job)
        old = proof and proof["token_id"]
        if (
            not old or job.token_id != token_id or job.status != "starting" or job.handoff_at
            or job.lease_owner != claimed.lease_owner or job.lease_epoch != claimed.lease_epoch
            or job.run_id != claimed.run_id or job.lease_until <= datetime.now(timezone.utc)
            or _eligible(repo, db, strategy, job, old, proof=proof)
            or not _before_restore_deadline(job, proof, db.scalar(text("SELECT clock_timestamp()")))
        ):
            raise ValueError("session_restart_recheck_failed")
        changed = db.execute(text("""
            UPDATE public.algo_worker_runs r
            SET token_id=:fresh, last_heartbeat_at=NULL, updated_at=now(),
                metadata_json=jsonb_set(r.metadata_json,'{hosted_attempt}',to_jsonb(CAST(:attempt AS int))),
                runtime_state_json=jsonb_set(r.runtime_state_json,'{hosted,attempt}',to_jsonb(CAST(:attempt AS int)))
            FROM public.algo_worker_tokens t, public.algo_worker_tokens f
            WHERE r.strategy_run_id=:run AND r.token_id=:old AND t.token_id=:old
              AND f.token_id=:fresh AND f.status='active' AND f.account_scope=t.account_scope
              AND f.expires_at<=t.expires_at AND f.expires_at>clock_timestamp()
              AND f.allowed_modes <@ t.allowed_modes AND f.allowed_actions <@ t.allowed_actions
              AND f.allowed_templates <@ t.allowed_templates
        """), dict(old=old, fresh=token_id, run=job.run_id, attempt=job.attempt))
        if changed.rowcount != 1:
            raise ValueError("session_restart_credential_mismatch")
