"""Fence the unsent remainder of a hosted live option entry."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta, timezone

from sqlalchemy import select, text

from backend.strategies.attribution_models import OrderRequestStep, StrategyPlanOptionRun
from backend.strategies.live_sequence import STEP_TERMINAL, LivePlanSequence
from backend.strategies.models import StrategyJob

from .lifecycle import mark_closed
from .repair import _repair_exiting

ENTRY_STATUSES = ("entering", "partial_entry")
OWNER_LOST = "OPTION_ENTRY_OWNER_LOST"
OWNER_EXIT = "OPTION_ENTRY_CANCELLED_BY_OWNER"
EXIT_MARKER = "interrupted_entry_exit"


def entry_steps(session, plan_id, *, lock=False):
    statement = select(OrderRequestStep).where(OrderRequestStep.plan_id == plan_id)
    if lock:
        statement = statement.order_by(OrderRequestStep.step_no).with_for_update()
    return session.scalars(statement).all()


def step_proven_unsent(step):
    detail = step.detail or {}
    return not step.broker_order_ids and (
        (step.state in ("withheld", "no_op") and not detail.get("kite_write_claim_id"))
        or (step.state == "rejected" and detail.get("not_sent") is True
            and detail.get("broker_rejection") is not True)
    )


def cancel_withheld_steps(session, sequence, steps, *, reason):
    """Record terminal no-send evidence for steps locked on the release book."""
    for step in steps:
        if step.state != "withheld":
            continue
        step.state = "rejected"
        step.detail = {**(step.detail or {}), "not_sent": True, "reason_code": reason}
        sequence.barrier.record_work_event_once(
            account_id=step.account_id, strategy_id=step.strategy_id, execution_environment="live",
            event="work_resolved", ref=step.step_ref, dedupe_key=str(step.plan_id), db=session,
            detail={"plan_id": str(step.plan_id), "outcome": "not_sent", "reason_code": reason},
        )
        sequence.record_leg_outcome(
            plan_id=step.plan_id, step_no=step.step_no, outcome="rejected",
            filled=0, ordered=abs(int((step.delta_snapshot or {}).get("quantity") or 0)), db=session,
        )


def _owner_is_dead(job, now):
    if job.status in ("fencing", "recovery_required", "stopped", "failed", "hung"):
        return True
    lease = job.lease_until
    if job.status not in ("starting", "running") or lease is None:
        return False
    if lease.tzinfo is None:
        lease = lease.replace(tzinfo=timezone.utc)
    return lease < now - timedelta(seconds=30)


def interrupted_entry_candidates(session, *, now):
    """Find option runs regardless of the worker run's heartbeat or protection policy."""
    return session.execute(text("""
        SELECT r.strategy_run_id, b.strategy_id, b.account_id, b.worker_run_id, j.owner_id
        FROM public.option_run_states r
        JOIN public.strategy_plan_option_runs b ON b.option_run_id = r.strategy_run_id
        JOIN public.strategy_jobs j ON j.run_id = b.worker_run_id
            AND j.strategy_id = b.strategy_id AND j.account_scope = b.account_id
        WHERE b.phase = 'entry' AND b.execution_environment = 'live' AND j.execution_mode = 'live'
          AND (
            (r.status IN ('entering', 'partial_entry') AND jsonb_array_length(r.trades) > 0
             AND (j.status IN ('fencing', 'recovery_required', 'stopped', 'failed', 'hung')
                  OR (j.status IN ('starting', 'running') AND j.lease_until < :expired_before)))
            OR (r.status = 'exiting' AND r.metadata ? 'interrupted_entry_exit')
          )
        ORDER BY r.updated_at
    """), {"expired_before": now - timedelta(seconds=30)}).mappings().all()


def claim_entry_exit(session_factory, store, observed, *, reason, now=None):
    """Fence entries before closing. A releaser that already won keeps its claim."""
    sequence = LivePlanSequence(session_factory=session_factory)
    with session_factory() as session:
        binding = session.scalar(select(StrategyPlanOptionRun).where(
            StrategyPlanOptionRun.option_run_id == observed.strategy_run_id,
            StrategyPlanOptionRun.phase == "entry",
            StrategyPlanOptionRun.execution_environment == "live",
        ))
        if binding is None:
            return None
        sequence.barrier.lock_book(
            session, account_id=binding.account_id, strategy_id=binding.strategy_id,
            execution_environment="live",
        )
        if now is not None:
            job = session.scalar(select(StrategyJob).where(
                StrategyJob.run_id == binding.worker_run_id,
                StrategyJob.strategy_id == binding.strategy_id,
                StrategyJob.account_scope == binding.account_id,
                StrategyJob.execution_mode == "live",
            ).with_for_update())
            if job is None or not _owner_is_dead(job, now):
                return None
        steps = entry_steps(session, binding.plan_id, lock=True)
        if not steps or any(
            step.state not in STEP_TERMINAL and not step_proven_unsent(step) for step in steps
        ):
            return None
        run = store.get_run_in_session(session, observed.strategy_run_id, for_update=True)
        if run.status not in ENTRY_STATUSES or run != observed or not run.trades:
            return None
        if now is not None and not any(
            step.delta_snapshot.get("quantity") and step_proven_unsent(step) for step in steps
        ):
            return None
        # The consumer writes run trades before marking a step terminal. A step
        # still finalizing must stay with ingestion, even if its fill is visible.
        cancel_withheld_steps(session, sequence, steps, reason=reason)
        next_run = _repair_exiting(run, pending_legs=[])
        next_run = replace(next_run, metadata={
            **run.metadata, EXIT_MARKER: {"reason": reason, "plan_id": str(binding.plan_id)},
        })
        if not store.save_run_if_status(next_run, allowed_from=(run.status,), db=session):
            return None
        session.commit()
    return next_run


def finish_entry_exit(session_factory, store, option_run_id):
    from backend.options.protection.staged_exit import StagedStructureExit

    with session_factory() as session:
        run = store.get_run_in_session(session, option_run_id, for_update=True)
        if run.status != "exiting" or not run.metadata.get(EXIT_MARKER):
            return False
        staged = StagedStructureExit(session_factory=session_factory, run_store=store)
        if staged.unresolved_stage(run) or not staged.run_is_flat(run):
            return False
        closed = store.save_run_if_status(mark_closed(run), allowed_from=("exiting",), db=session)
        session.commit()
        return closed


def record_entry_exit_notification(session_factory, store, option_run_id):
    with session_factory() as session:
        run = store.get_run_in_session(session, option_run_id, for_update=True)
        marker = run.metadata[EXIT_MARKER]
        if not marker.get("notified"):
            run.metadata = {**run.metadata, EXIT_MARKER: {**marker, "notified": True}}
            store.save_run_if_status(run, allowed_from=(run.status,), db=session)
            session.commit()


def close_unsent_entry_runs(session_factory, plan_id):
    """Close the entry option runs of a plan refused before any order existed.

    A refusal before submission leaves the run ``created`` with no orders or
    fills. Left open it counts as outstanding option work, so the job that
    proposed it cannot finish and the strategy stays blocked.
    """
    from .durable_store import DurableOptionRunStore
    from .lifecycle import mark_unsent_entry_closed

    store = DurableOptionRunStore(session_factory=session_factory)
    closed = []
    with session_factory() as session:
        if session.scalar(select(OrderRequestStep.step_no).where(OrderRequestStep.plan_id == plan_id).limit(1)):
            return closed
        bindings = session.scalars(select(StrategyPlanOptionRun).where(
            StrategyPlanOptionRun.plan_id == plan_id,
            StrategyPlanOptionRun.phase == "entry",
        )).all()
        for binding in bindings:
            run = store.get_run_in_session(session, binding.option_run_id, for_update=True)
            if run.status not in ("created", "entry_previewed", "entering") or run.trades or run.orders:
                continue
            if store.save_run_if_status(mark_unsent_entry_closed(run), allowed_from=(run.status,), db=session):
                closed.append(run.strategy_run_id)
        session.commit()
    return closed
