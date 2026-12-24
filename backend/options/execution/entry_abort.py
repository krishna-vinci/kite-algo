"""Fence the unsent remainder of a hosted live option entry."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from sqlalchemy import String, cast, select, text

from backend.strategies.attribution_models import OptionProtectionOwner, OrderRequestStep, StrategyPlanOptionRun
from backend.strategies.live_sequence import RULE_HEDGE_FILL_GATE, STEP_TERMINAL, LivePlanSequence
from backend.strategies.models import StrategyJob

from .lifecycle import mark_closed
from .repair import _repair_closed, _repair_exiting

ENTRY_STATUSES = ("entering", "partial_entry")
UNSENT_ENTRY_STATES = ("pending", "withheld", "releasing")
OWNER_LOST = "OPTION_ENTRY_OWNER_LOST"
OWNER_EXIT = "OPTION_ENTRY_CANCELLED_BY_OWNER"
PROTECTION_EXIT = "OPTION_RUN_EXITING"
KILL_SWITCH_EXIT = "OPTION_ENTRY_CANCELLED_BY_KILL_SWITCH"
HEDGE_GONE = "OPTION_HEDGE_NO_LONGER_HELD"
HEDGE_UNVERIFIED = "OPTION_HEDGE_UNVERIFIED"
STALE_ENTRY_QUOTE = "OPTION_ENTRY_QUOTE_STALE"
SHORT_RELEASE_EXPIRED = "OPTION_SHORT_RELEASE_DEADLINE_EXCEEDED"
ENTRY_RELEASE_ABORT_REASONS = (HEDGE_GONE, HEDGE_UNVERIFIED, STALE_ENTRY_QUOTE, PROTECTION_EXIT, SHORT_RELEASE_EXPIRED)
EXIT_MARKER = "interrupted_entry_exit"


def is_dependent_entry_short(spec):
    return (spec.release_rule == RULE_HEDGE_FILL_GATE and spec.increases_exposure
            and spec.side == "SELL" and (spec.detail.get("option") or {}).get("phase") == "entry")


def protection_exit_started(session, option_run_id):
    state = session.scalar(select(OptionProtectionOwner.action_state).where(
        OptionProtectionOwner.option_run_id == option_run_id,
        OptionProtectionOwner.state == "active",
    ))
    return state in ("claimed", "staging", "unresolved")


def entry_short_stop_reason(run, parent, spec, *, now, session, require_confirmed=False):
    """Check current holdings after the parent proves each required hedge filled."""
    from backend.options.protection.hedge_gate import short_release_deadline_seconds
    from backend.options.protection.staged_exit import StagedStructureExit

    steps = {step.step_no: step for step in parent.get("step_spec") or []}
    legs = (parent.get("detail") or {}).get("legs") or {}
    hedges = [steps.get(step_no) for step_no in spec.depends_on]
    outcomes = [legs.get(str(step_no), {}) for step_no in spec.depends_on]
    hedges_confirmed = bool(hedges) and all(outcome.get("outcome") == "filled" for outcome in outcomes)
    if require_confirmed and not hedges_confirmed:
        return HEDGE_GONE
    if hedges_confirmed:
        held = StagedStructureExit.own_open_by_leg(run)
        for hedge in hedges:
            leg_id = (hedge.detail.get("option") or {}).get("run_leg_id") if hedge else None
            if not leg_id or held.get(leg_id, 0) < hedge.quantity:
                return HEDGE_GONE
    if (run.status != "entering" or run.metadata.get(EXIT_MARKER)
            or any(record.get("state") != "observed" for record in StagedStructureExit.stage_records(run))
            or protection_exit_started(session, run.strategy_run_id)):
        return PROTECTION_EXIT
    if hedges_confirmed:
        fill_times = [outcome.get("filled_at") or outcome.get("at") for outcome in outcomes]
        if all(fill_times):
            filled_at = max(datetime.fromisoformat(value) for value in fill_times)
            if now - filled_at >= timedelta(seconds=short_release_deadline_seconds()):
                return SHORT_RELEASE_EXPIRED
    return None


def broker_hedge_stop_reason(session, account, parent, spec, positions, orders):
    """A confirmed fill may already have been sold or have a sell queued in Kite."""
    from backend.broker_api.core.timestamps import parse_kite_timestamp
    from backend.broker_api.orders.admission import TERMINAL_ORDER_STATUSES, open_claims

    if not isinstance(orders, list) or any(not isinstance(row, dict) or not row.get("tradingsymbol") for row in orders):
        return HEDGE_UNVERIFIED
    steps = {step.step_no: step for step in parent["step_spec"]}
    for number in spec.depends_on:
        hedge = steps[number]
        option = hedge.detail["option"]
        key = hedge.broker_exchange or hedge.exchange, hedge.broker_symbol or hedge.tradingsymbol, hedge.product
        token = option.get("broker_token")
        fill = parent["detail"]["legs"][str(number)]
        if (hedge.side != "BUY" or hedge.quantity <= 0 or option.get("phase") != "entry"
                or option.get("option_run_id") != spec.detail["option"]["option_run_id"]
                or type(token) is not int or token <= 0 or not (fill.get("filled_at") or fill.get("at"))):
            return HEDGE_UNVERIFIED
        held = positions.get(key)
        if not held or held.instrument_token != token or held.quantity != hedge.current_quantity + hedge.quantity:
            return HEDGE_GONE
        sold = 0
        for order in orders:
            if order["tradingsymbol"] != key[1]:
                continue
            if not order.get("exchange") or not order.get("product"):
                return HEDGE_UNVERIFIED
            if (order["exchange"], order["product"]) != (key[0], key[2]):
                continue
            if order.get("status") not in TERMINAL_ORDER_STATUSES or order.get("instrument_token") != token:
                return HEDGE_UNVERIFIED
            if order.get("transaction_type") == "SELL":
                # A manual sell plus repurchase can leave the same net. Only
                # sales conclusively predating this hedge belong to a prior cycle.
                if type(order.get("filled_quantity")) is not int or order["filled_quantity"] < 0:
                    return HEDGE_UNVERIFIED
                if order["filled_quantity"]:
                    sale = parse_kite_timestamp(order.get("exchange_update_timestamp"))
                    bought = parse_kite_timestamp(fill.get("filled_at"))
                    if sale is None or bought is None or sale >= bought.replace(microsecond=0):
                        return HEDGE_UNVERIFIED
                sold += order["filled_quantity"]
            elif order.get("transaction_type") != "BUY":
                return HEDGE_UNVERIFIED
        # A just-filled manual sell may lead the positions snapshot.
        if sold != held.day_sell_quantity or any(claim["side"] != "BUY" for claim in open_claims(
            session, account_id=account, exchange=key[0], tradingsymbol=key[1], product=key[2],
        )):
            return HEDGE_UNVERIFIED
    return None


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


def cancel_unsent_steps(session, sequence, steps, *, reason):
    """Record terminal no-send evidence for steps locked on the release book."""
    from backend.api.services.flatten_fence import intent_not_sent, write_evidence

    cancelled = 0
    for step in steps:
        if step.state not in UNSENT_ENTRY_STATES or step.broker_order_ids:
            continue
        detail = step.detail or {}
        linked = detail.get("kite_write_claim_id")
        intents, claims = write_evidence(session, step.account_id, step.step_ref, [], linked)
        if ((linked and not claims) or any(claim["state"] != "not_sent" for claim in claims)
                or any(not intent_not_sent(intent) for intent in intents)):
            continue
        step.state = "rejected"
        step.detail = {**detail, "not_sent": True, "reason_code": reason}
        step.consumer_token = None
        step.consumer_until = None
        sequence.barrier.record_work_event_once(
            account_id=step.account_id, strategy_id=step.strategy_id, execution_environment="live",
            event="work_resolved", ref=step.step_ref, dedupe_key=str(step.plan_id), db=session,
            detail={"plan_id": str(step.plan_id), "outcome": "not_sent", "reason_code": reason},
        )
        sequence.record_leg_outcome(
            plan_id=step.plan_id, step_no=step.step_no, outcome="rejected",
            filled=0, ordered=abs(int((step.delta_snapshot or {}).get("quantity") or 0)), db=session,
        )
        cancelled += 1
    return cancelled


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
        SELECT r.strategy_run_id, b.strategy_id, b.account_id, b.worker_run_id, j.owner_id, entry.terminal
        FROM public.option_run_states r
        JOIN public.strategy_plan_option_runs b ON b.option_run_id = r.strategy_run_id
        JOIN public.strategy_jobs j ON j.run_id = b.worker_run_id
            AND j.strategy_id = b.strategy_id AND j.account_scope = b.account_id
        CROSS JOIN LATERAL (
            SELECT count(*) > 0 AND bool_and(s.state = ANY(:terminal_states)) AS terminal
            FROM public.order_request_steps s WHERE s.plan_id = b.plan_id
        ) entry
        WHERE b.phase = 'entry' AND b.execution_environment = 'live' AND j.execution_mode = 'live'
          AND (
            (r.status IN ('entering', 'partial_entry') AND jsonb_array_length(r.trades) > 0
             AND (j.status IN ('fencing', 'recovery_required', 'stopped', 'failed', 'hung')
                  OR (j.status IN ('starting', 'running') AND j.lease_until < :expired_before)))
            OR (r.status = 'exiting' AND r.metadata ? 'interrupted_entry_exit')
            OR (r.status IN ('entering', 'partial_entry') AND entry.terminal)
          )
        ORDER BY r.updated_at
    """), {"expired_before": now - timedelta(seconds=30), "terminal_states": list(STEP_TERMINAL)}).mappings().all()


def claim_entry_exit(session_factory, store, observed, *, reason, now=None, on_claim=None):
    """Fence entries before closing. A releaser that already won keeps its claim."""
    return _fence_entry(session_factory, store, observed.strategy_run_id,
                        reason=reason, observed=observed, now=now, on_claim=on_claim)


def request_entry_exit(session_factory, store, option_run_id, *, reason):
    """Persist an exit request and return the run when entry orders are settled."""
    return _fence_entry(session_factory, store, option_run_id, reason=reason)


def _fence_entry(session_factory, store, option_run_id, *, reason, observed=None, now=None, on_claim=None):
    sequence = LivePlanSequence(session_factory=session_factory)
    with session_factory() as session:
        binding = session.scalar(select(StrategyPlanOptionRun).where(
            StrategyPlanOptionRun.option_run_id == option_run_id,
            StrategyPlanOptionRun.phase == "entry",
            StrategyPlanOptionRun.execution_environment == "live",
        ))
        if binding is None:
            return store.get_run_in_session(session, option_run_id) if observed is None else None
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
        if not steps:
            return None
        run = store.get_run_in_session(session, option_run_id, for_update=True)
        if observed is not None and (run.status not in ENTRY_STATUSES or run != observed):
            return None
        if now is not None and (not run.trades or not any(
            step.delta_snapshot.get("quantity") and step_proven_unsent(step) for step in steps
        )):
            return None
        marker = run.metadata.get(EXIT_MARKER) or {"reason": reason, "plan_id": str(binding.plan_id)}
        cancelled = cancel_unsent_steps(session, sequence, steps, reason=reason)
        ready = all(step.state in STEP_TERMINAL for step in steps)
        next_run = run
        if run.status in ENTRY_STATUSES:
            from backend.options.protection.staged_exit import StagedStructureExit

            staged = StagedStructureExit(session_factory=session_factory, run_store=store)
            if ready and not staged.unresolved_stage(run) and not any(staged.own_open_by_leg(run).values()):
                next_run = _repair_closed(run)
            else:
                next_run = _repair_exiting(run, pending_legs=[])
            next_run = replace(next_run, metadata={**run.metadata, EXIT_MARKER: marker})
            if not store.save_run_if_status(next_run, allowed_from=(run.status,), db=session):
                return None
            if on_claim is not None:
                on_claim(session, next_run)
        session.commit()
    if ready and (cancelled or marker["reason"] == OWNER_EXIT):
        sequence.settle_parent_if_complete(plan_id=marker["plan_id"], actor_id="option-entry-exit")
    return next_run if ready or on_claim is not None else None


def fence_live_entries_for_kill_switch(session_factory):
    from .durable_store import DurableOptionRunStore

    store = DurableOptionRunStore(session_factory=session_factory)
    with session_factory() as session:
        run_ids = session.scalars(select(StrategyPlanOptionRun.option_run_id).join(
            OrderRequestStep, OrderRequestStep.plan_id == StrategyPlanOptionRun.plan_id,
        ).where(
            StrategyPlanOptionRun.phase == "entry",
            StrategyPlanOptionRun.execution_environment == "live",
            OrderRequestStep.state.in_(UNSENT_ENTRY_STATES),
            cast(OrderRequestStep.broker_order_ids, String) == "[]",
        ).distinct().order_by(StrategyPlanOptionRun.option_run_id)).all()
    for run_id in run_ids:
        request_entry_exit(session_factory, store, run_id, reason=KILL_SWITCH_EXIT)


def finish_entry_exit(session_factory, store, option_run_id):
    from backend.options.protection.staged_exit import StagedStructureExit

    with session_factory() as session:
        run = store.get_run_in_session(session, option_run_id, for_update=True)
        if run.status == "exited" and run.metadata.get(EXIT_MARKER):
            return True
        if run.status != "exiting" or not run.metadata.get(EXIT_MARKER):
            return False
        staged = StagedStructureExit(session_factory=session_factory, run_store=store)
        steps = entry_steps(session, run.metadata[EXIT_MARKER]["plan_id"])
        if (not steps or any(step.state not in STEP_TERMINAL for step in steps)
                or staged.unresolved_stage(run) or any(staged.own_open_by_leg(run).values())):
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
