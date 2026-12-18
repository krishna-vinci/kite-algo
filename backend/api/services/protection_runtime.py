from __future__ import annotations

from backend.broker_api.instruments.instruments_repository import options_exchange_for_symbol

import hashlib
import json
import asyncio
import logging
import os
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Iterable, Mapping, Optional

from backend.api.services.protection import evaluate_backend_protection, validate_backend_protection_payload
from backend.broker_api.core.redis_events import publish_event
from backend.broker_api.orders.autoslice import autoslice_order
from backend.options.protection.backup_stop import (
    backup_stop_exit_candidates, backup_triggered, cancel_backup_stops,
)
from backend.options.protection.expiry_policy import one_off_expiry_due
from backend.options.protection.live_metrics import (
    derive_live_option_protection_metrics,
    open_option_positions,
)
from backend.options.protection.runtime import (
    OPTION_EXIT_PRECEDENCE,
    evaluate_option_protection_state,
    normalize_protection_config as normalize_option_protection_config,
    option_exit_precedence,
    option_run_generation,
    trailing_eligible,
)
from backend.platform.owner_alerts import alert_owner_nowait
from backend.strategies.execution_snapshot import FINISHED_OPTION_RUN_STATES
from backend.strategies.market_session import IST, verified_session_window


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _heartbeat_age(last_heartbeat_at: Any, now: datetime) -> Optional[int]:
    if last_heartbeat_at is None:
        return None
    if isinstance(last_heartbeat_at, str):
        parsed = datetime.fromisoformat(last_heartbeat_at.replace("Z", "+00:00"))
    else:
        parsed = last_heartbeat_at
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return max(0, int((now.astimezone(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds()))


#: An armed option run whose metrics stay unavailable/stale this long raises an
#: owner alert (once per outage). The run never auto-exits on missing data.
METRIC_UNAVAILABLE_ALERT_SECONDS = 60.0
#: A rejected exit stage with unchanged evidence is retried at most this often by protection.
PROTECTION_STAGE_RETRY_BACKOFF_S = 30.0


def _claim_inflight_seconds() -> float:
    return max(
        0.0, float(os.getenv("PROTECTION_CLAIM_INFLIGHT_SECONDS", "2.0"))
    )


def _metrics_persist_seconds() -> float:
    return max(
        0.0, float(os.getenv("PROTECTION_METRICS_PERSIST_SECONDS", "5"))
    )


def run_key(run: Mapping[str, Any]) -> str:
    """Return the durable worker-run identity used by protection deduplication."""

    return str(run.get("strategy_run_id") or "")


def _interval_mis_run(run):
    runtime = run.get("runtime_state") or {}
    state = runtime.get("backend_protection_state") or {}
    return (runtime.get("interval_protection") and not run.get("protection_owner")
            and not (runtime.get("backend_protection") or {}).get("structure")
            and (state.get("interval_exit") or not (state.get("exit_claim_id") or state.get("exit_submitted"))))


def _price_extrema(state):
    return {key: (leg.get("side"), leg.get("best_price"))
            for key, leg in (state.get("position_states") or {}).items()}


class WorkerProtectionRuntime:
    def __init__(
        self,
        repo: Any,
        pnl_loader: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]],
       exit_submitter: Callable[[Dict[str, Any], Dict[str, Any]], Awaitable[Dict[str, Any]]],
        now_fn: Callable[[], datetime] = _utcnow,
        squareoff_schedule: Optional[Dict[str, Any]] = None,
        structure_exit_submitter: Optional[
            Callable[[Dict[str, Any], Dict[str, Any]], Awaitable[Dict[str, Any]]]
        ] = None,
        owner_store: Any = None,
        option_run_store: Any = None,
        index_tick_loader: Optional[Callable[[int], Awaitable[Dict[str, Any] | None]]] = None,
        option_tick_loader: Optional[Callable[[int], Awaitable[Dict[str, Any] | None]]] = None,
        index_token_resolver: Optional[Callable[[str, str], Awaitable[int | None]]] = None,
        option_token_resolver: Optional[Callable[[str, str], Awaitable[int | None]]] = None,
        option_greeks_loader: Optional[
            Callable[[str, str], Awaitable[Dict[str, Any] | None]]
        ] = None,
        exit_reconciler: Optional[
            Callable[[Dict[str, Any], Dict[str, Any]], Awaitable[Dict[str, Any]]]
        ] = None,
    ) -> None:
        self.repo = repo
        self.pnl_loader = pnl_loader
        self.exit_submitter = exit_submitter
        self.exit_reconciler = exit_reconciler
        self.now_fn = now_fn
        self.squareoff_schedule = squareoff_schedule or {}
        #: The STRUCTURE-aware exit. A hedged structure may not be liquidated as a
        #: whole book: its short's liability is bounded by its long, so the
        #: platform derives bounded stages from the run's own evidence instead
        #: (shorts first, hedges only against PROVEN short closure). ``None`` keeps
        #: the generic path, which is what every non-structure run uses.
        self.structure_exit_submitter = structure_exit_submitter
        #: Where a protective action is MIRRORED, so the owner row and this loop
        #: cannot disagree about an exit that is in flight (B2.4 S2a). Injected in
        #: tests; the production default is the durable owner store.
        self.owner_store = owner_store
        #: Durable option-run evidence and market reads. They are lazy in
        #: production so tests and non-option deployments never construct the
        #: options machinery merely to evaluate a flat equity run.
        self.option_run_store = option_run_store
        self.index_tick_loader = index_tick_loader
        self.option_tick_loader = option_tick_loader
        self.index_token_resolver = index_token_resolver
        self.option_token_resolver = option_token_resolver
        #: ``(underlying, expiry_key) -> OptionsMarketService.get_greeks()``'s
        #: payload, or ``None`` when no session covers it. ``None`` here (the
        #: default) means the feature is off: ``net_delta``/``net_vega`` are
        #: simply never derived, never a guess.
        self.option_greeks_loader = option_greeks_loader
        self._locks: Dict[str, asyncio.Lock] = {}
        self._scheduled_discovery: asyncio.Task | None = None
        self._timeline_rows: deque[Dict[str, Any]] = deque(maxlen=128)
        self._timeline_task: asyncio.Task | None = None
        concurrency = max(1, int(os.getenv("PROTECTION_MAX_CONCURRENCY", "8")))
        self._semaphore = asyncio.BoundedSemaphore(concurrency)
        self._evaluating: set[str] = set()
        # The writer prepares at most three requests at once. Don't hold
        # evaluation slots while those requests wait for a paced broker send.
        self._structure_submissions = asyncio.Semaphore(min(3, concurrency))
        self._last_evaluated_states: Dict[str, Dict[str, Any]] = {}
        self.last_evaluation_outcome: Dict[str, bool] = {}
        self._last_persist: Dict[str, tuple[datetime, tuple[Any, ...]]] = {}
        self._last_metric_persist: Dict[str, datetime] = {}

    async def evaluate_once(self) -> Dict[str, int]:
        try:
            result = await self.evaluate_runs(None)
        except Exception:
            await self._sweep_backups()
            raise
        result["errors"] += await self._sweep_backups()
        return result

    async def _sweep_backups(self) -> int:
        factory = getattr(self.repo, "session_factory", None)
        if factory is None:
            return 0
        failures = 0
        try:
            run_ids = await asyncio.to_thread(backup_stop_exit_candidates, factory)
            for run_id in run_ids:
                if not await asyncio.to_thread(cancel_backup_stops, run_id, session_factory=factory, monitor_only=True):
                    failures += 1
        except Exception:
            logging.warning("Could not sweep option backup stops")
            failures += 1
        return failures

    async def pending_runs(self) -> list[Dict[str, Any]]:
        """Return the deduplicated runs currently eligible for protection."""

        # OPTION STRUCTURES are enumerated by OWNER ROW, not by the worker run's
        # status: a structure whose worker run has closed is still protected until
        # the option run itself reaches a terminal status and releases the row.
        owner_runs = await self._protection_owner_runs()
        owned_worker_run_ids = {
            str(run.get("strategy_run_id") or "")
            for run in owner_runs
            if str(run.get("strategy_run_id") or "")
        }
        runs = await self.repo.list_protection_enabled_runs()
        pending: list[Dict[str, Any]] = []
        for run in owner_runs:
            # The owner row survives the worker run's STATUS; it does not turn
            # protection on. A run whose own protection config is off has no rule
            # to fire and no structure identity to exit, so evaluating it would
            # only write state every pass. Those runs stay on exactly the path
            # they had before this slice.
            if not self._protection_enabled(run) and not self._has_option_metric_rules(run) and not (
                (run.get("protection_owner") or {}).get("builder_one_off")
            ):
                continue
            pending.append(dict(run))
        for run in list(runs or []):
            # ONE evaluation per structure: the OWNER ROW WINS for a worker run
            # that has one, so the generic per-run list cannot add a second pass
            # that would claim - and could submit - the same exit twice.
            if str(run.get("strategy_run_id") or "") in owned_worker_run_ids:
                continue
            pending.append(dict(run))
        return pending

    def _lock_for(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock

    def _finish_evaluation(self, key: str) -> None:
        # Only the holder of the per-run lock can own this slot. A staged
        # submission releases it early but retains that lock through persistence.
        if key in self._evaluating:
            self._evaluating.remove(key)
            self._semaphore.release()

    async def _discover_scheduled(self) -> list[Dict[str, Any]]:
        # Share only across keys queued before discovery starts. Later ticks
        # (including dirty passes) must read fresh owner and protection state.
        self._scheduled_discovery = None
        return await self.pending_runs()

    async def evaluate_runs(
        self, keys: Optional[Iterable[str]] = None
    ) -> Dict[str, int]:
        requested = None if keys is None else {str(key) for key in keys}
        if requested is None:
            pending = await self.pending_runs()  # watchdog always discovers independently
        else:
            if self._scheduled_discovery is None:
                self._scheduled_discovery = asyncio.create_task(self._discover_scheduled())
            # Cancellation of one scheduled run must not cancel its siblings.
            runs = await asyncio.shield(self._scheduled_discovery)
            pending = [run for run in runs if run_key(run) in requested]

        async def evaluate(run: Dict[str, Any]) -> tuple[bool, bool]:
            key = run_key(run)
            async with self._lock_for(key):
                await self._semaphore.acquire()
                self._evaluating.add(key)
                try:
                    did_trigger = await self._evaluate_run(dict(run))
                    self.last_evaluation_outcome[key] = bool(did_trigger)
                    return bool(did_trigger), False
                except Exception as exc:
                    self.last_evaluation_outcome[key] = False
                    await self._persist_run_error(run, exc)
                    return False, True
                finally:
                    self._finish_evaluation(key)

        outcomes = await asyncio.gather(*(evaluate(run) for run in pending))
        return {
            "evaluated": len(pending),
            "triggered": sum(1 for triggered, _error in outcomes if triggered),
            "errors": sum(1 for _triggered, error in outcomes if error),
        }

    def exit_in_flight_keys(self) -> set[str]:
        """Return evaluated runs with a durable, non-terminal exit claim."""

        return {
            key
            for key, state in self._last_evaluated_states.items()
            if state.get("exit_claim_id") and not state.get("exit_submitted")
        }

    async def _protection_owner_runs(self) -> list[Dict[str, Any]]:
        """The runs an ACTIVE protection owner row names (B2.4 S2a).

        A repository that cannot enumerate owners - an older test double, or a
        deployment with no option structures - contributes nothing, which is what
        keeps the generic per-run loop byte-for-byte the behaviour it had.
        """

        lister = getattr(self.repo, "list_protection_owners", None)
        if lister is None:
            return []
        rows = await lister()
        return [dict(row) for row in (rows or [])]

    @staticmethod
    def _protection_enabled(run: Dict[str, Any]) -> bool:
        """Whether the run's own protection config is ON.

        An unreadable config is evaluated rather than skipped, so its failure is
        recorded like any other instead of disappearing.
        """

        try:
            config = validate_backend_protection_payload(
                (run.get("runtime_state") or {}).get("backend_protection")
            )
        except Exception:  # noqa: BLE001 - let the evaluation report the error
            return True
        return bool(config.enabled)

    @staticmethod
    def _has_option_metric_rules(run: Dict[str, Any]) -> bool:
        owner = run.get("protection_owner")
        if not isinstance(owner, dict):
            return False
        policies: list[Any] = []
        policy = owner.get("policy")
        if isinstance(policy, dict):
            nested = policy.get("protection_policy")
            if isinstance(nested, dict):
                policies.append(nested)
            policies.append(policy)
        for source in policies:
            rules = source.get("rules")
            if isinstance(rules, list) and any(
                isinstance(rule, dict) and "metric" in rule
                for rule in rules
            ):
                return True
        return False

    def _protection_owner_store(self) -> Any:
        if self.owner_store is None:
            from backend.options.protection.ownership import (
                OptionProtectionOwnerStore,
                get_option_protection_owner_store,
            )

            # The mirror travels the SAME database as the loop's own reads: the
            # owner row and the worker run's protection state are two records of
            # one decision, so they must not be written through two connections
            # that only happen to agree in production.
            session_factory = getattr(self.repo, "session_factory", None)
            self.owner_store = (
                OptionProtectionOwnerStore(session_factory=session_factory)
                if session_factory is not None
                else get_option_protection_owner_store()
            )
        return self.owner_store

    @staticmethod
    def _protection_owner_context(run: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The owner row this evaluation is acting for, when there is one.

        Only owner-row-driven evaluations carry it. A structure reached through a
        worker run with no owner row has no row to mirror onto, and the run's own
        ``orders`` remain its only evidence.
        """

        owner = run.get("protection_owner")
        if not isinstance(owner, dict):
            return None
        if not str(owner.get("option_run_id") or ""):
            return None
        if owner.get("owner_epoch") is None:
            return None
        return owner

    @staticmethod
    def _owner_action_state(structure_exit: Any) -> str:
        """The owner row's action state for one stage verdict (design section 3)."""

        exit_result = structure_exit if isinstance(structure_exit, dict) else {}
        if str(exit_result.get("reason") or "") == "stage_send_unknown":
            # The platform committed to a stage and cannot say whether the broker
            # took it: UNRESOLVED work, never a settled outcome.
            return "unresolved"
        if bool(exit_result.get("submitted")):
            return "none" if bool(exit_result.get("complete", True)) else "staging"
        # Not submitted: the exit claim this pass took is still held, so the row
        # stays claimed and the next pass continues the SAME staged exit.
        return "claimed"

    async def _mirror_protection_owner_action(
        self,
        owner: Optional[Dict[str, Any]],
        action_state: str,
        *,
        stage_digest: Any = None,
    ) -> None:
        """Mirror a protective action onto the owner row.

        The run's own ``orders`` stay the EVIDENCE; the row is where the action
        state lives, so the gates and this loop read one answer. Bookkeeping never
        stops a risk-reducing exit: a refusal - this caller is no longer the owner
        at that epoch - leaves the existing row untouched rather than turning a
        submitted exit into a failed evaluation.
        """

        if owner is None:
            return
        try:
            # Preserve claim-before-send ordering without blocking unrelated
            # runs on this synchronous database transaction.
            await asyncio.to_thread(
                self._protection_owner_store().record_action,
                str(owner.get("option_run_id") or ""),
                str(action_state),
                None if stage_digest is None else str(stage_digest),
                int(owner.get("owner_epoch") or 0),
            )
        except Exception:  # noqa: BLE001 - mirroring is bookkeeping, never the exit
            return

    async def _evaluate_run(self, run: Dict[str, Any]) -> bool:
        runtime_state = dict(run.get("runtime_state") or {})
        if _interval_mis_run(run):
            return await self._evaluate_interval_mis(run, runtime_state)
        config = validate_backend_protection_payload(runtime_state.get("backend_protection"), live=str(run.get("execution_mode") or "").lower() == "live")
        state = dict(runtime_state.get("backend_protection_state") or {})
        self._last_evaluated_states[run_key(run)] = dict(state)
        now = self.now_fn()
        if str(state.get("exit_submission_status") or "") == "unresolved":
            resolution = await self._reconcile_unresolved_exit(run, state)
            resolution_status = str(resolution.get("status") or "unresolved")
            if resolution_status == "accepted":
                accepted_state = {
                    **state,
                    "exit_submitted": True,
                    "exit_submission_status": "reconciled_accepted",
                    "exit_reconciliation": resolution,
                    "last_checked_at": now.isoformat(),
                }
                persisted = await self._persist_state(
                    run,
                    runtime_state,
                    state,
                    accepted_state,
                    expected_generation=state.get("generation"),
                    expected_triggered_rule=state.get("triggered_rule") or "",
                    expected_exit_claim_id=state.get("exit_claim_id") or "",
                )
                if persisted is not None:
                    self._queue_timeline_rows(
                        persisted.get("timeline_events") or []
                    )
                return False
            if resolution_status != "not_accepted":
                unresolved_state = {
                    **state,
                    "exit_submitted": False,
                    "exit_submission_status": "unresolved",
                    "exit_reconciliation": resolution,
                    "last_checked_at": now.isoformat(),
                }
                persisted_unresolved = await self._persist_state(
                    run,
                    runtime_state,
                    state,
                    unresolved_state,
                    expected_generation=state.get("generation"),
                    expected_triggered_rule=state.get("triggered_rule") or "",
                    expected_exit_claim_id=state.get("exit_claim_id") or "",
                )
                if persisted_unresolved is not None:
                    alert_owner_nowait(
                        key=f"protection:{run.get('strategy_run_id')}:unresolved:{state.get('exit_claim_id')}",
                        title="PROTECTION EXIT unresolved",
                        message=(
                            f"Run {run.get('strategy_run_id')} ({run.get('account_scope')}): exit for rule "
                            f"{state.get('triggered_rule')} is unresolved - check the broker now."
                        ),
                        tags=["rotating_light"],
                    )
                return False
            # Only an authoritative non-acceptance proof clears the claim and
            # permits the normal trigger path to submit the same idempotent exit.
            retry_state = {
                **state,
                "exit_submitted": False,
                "exit_submission_status": "not_accepted",
                "exit_reconciliation": resolution,
                "exit_claim_id": None,
                "exit_claimed_at": None,
            }
            persisted = await self._persist_state(
                run,
                runtime_state,
                state,
                retry_state,
                expected_generation=state.get("generation"),
                expected_triggered_rule=state.get("triggered_rule") or "",
                expected_exit_claim_id=state.get("exit_claim_id") or "",
            )
            if persisted is None:
                return False
            alert_owner_nowait(
                key=f"protection:{run.get('strategy_run_id')}:not_accepted:{state.get('exit_claim_id')}",
                title="PROTECTION EXIT not_accepted",
                message=(
                    f"Run {run.get('strategy_run_id')} ({run.get('account_scope')}): exit for rule "
                    f"{state.get('triggered_rule')} was not accepted - check the broker now."
                ),
                tags=["rotating_light"],
            )
            state = retry_state
            runtime_state["backend_protection_state"] = retry_state
        if self._has_recent_exit_claim(state, now):
            return False
        owner = self._protection_owner_context(run)
        if owner is not None and (self._has_option_metric_rules(run) or owner.get("builder_one_off")):
            option_result = await self._evaluate_option_owner_run(
                run, runtime_state, state, owner, now=now
            )
            if option_result is not None:
                return option_result
        structure = self._structure_identity(config)
        if structure is not None and self._exit_in_progress(state):
            # An exit is never abandoned mid-way, even if the verdict clears.
            return await self._continue_structure_exit(
                run,
                runtime_state,
                state,
                owner,
                structure,
            )
        pnl = await self.pnl_loader(run)
        positions = list(pnl.get("legs") or pnl.get("positions") or [])
        schedule = self.squareoff_schedule
        exchanges = {leg.get("exchange") for leg in positions if leg.get("product") == "MIS" and leg.get("exchange")}
        if exchanges and isinstance(schedule, dict):
            from backend.strategies.mis_squareoff import interval_squareoff_schedule

            # A missing calendar must not remove an existing protective exit.
            verified = await asyncio.to_thread(interval_squareoff_schedule, exchanges, now, schedule)
            schedule = {**schedule, **{key: due for key, due in verified.items() if due and key in schedule}}
        next_state = evaluate_backend_protection(
            config,
            state=state,
            positions=positions,
            heartbeat_age_sec=_heartbeat_age(run.get("last_heartbeat_at"), now),
            now=now,
            squareoff_schedule=schedule,
        )
        did_trigger = bool(next_state.get("status") == "triggered" and not state.get("exit_submitted"))
        if did_trigger:
            owner = self._protection_owner_context(run)
            structure = self._structure_identity(config)
            if structure is None and owner is not None:
                policy = owner.get("policy")
                digest = str((policy or {}).get("structure_digest") or "")
                if digest:
                    structure = {"structure_digest": digest}
            if owner is not None and structure is None:
                # Resolve before the durable claim: an ACTIVE option owner with
                # no structure identity is refused by name, never sent to the
                # generic whole-book submitter and never left claim-only.
                raise RuntimeError(
                    "OPTION_PROTECTION_STRUCTURE_UNKNOWN: active owner policy "
                    "does not name a structure"
                )
            claim_id = str(uuid.uuid4())
            claimed_state = {
                **next_state,
                "exit_claim_id": claim_id,
                "exit_claimed_at": now.isoformat(),
                "exit_idempotency_key": self._idempotency_key(run, next_state),
            }
            if state.get("exit_reconciliation") is not None:
                claimed_state["exit_reconciliation"] = state.get(
                    "exit_reconciliation"
                )
            claimed_result = await self._persist_state(
                run,
                runtime_state,
                state,
                claimed_state,
                expected_generation=state.get("generation"),
                expected_triggered_rule=state.get("triggered_rule") or "",
            )
            if claimed_result is None:
                return False
            alert_owner_nowait(
                key=f"protection-trigger:{run.get('strategy_run_id')}:{claimed_state.get('generation')}",
                title="Protection triggered",
                message=(
                    f"Run {run.get('strategy_run_id')} ({run.get('account_scope')}): protection rule "
                    f"{claimed_state.get('triggered_rule')} triggered; an exit is being placed."
                ),
                tags=["warning"],
            )
            self._queue_timeline_rows(claimed_result.get("timeline_events") or [])

            if structure is not None:
                # Structure-aware: the exit is derived SERVER-SIDE from the
                # durable option run's own legs and own confirmed fills, staged
                # short-first, and submitted through the platform's own
                # risk-reducing authority. An evaluator's recommended orders are
                # never trusted, and a whole-book liquidation is never used here.
                # The CLAIM is mirrored before the stage: the owner row is where
                # the action state lives, so a gate that reads it while the stage
                # is in flight must already see the claim, not "none".
                await self._mirror_protection_owner_action(owner, "claimed")
                structure_exit = await self._submit_structure_exit(
                    run, claimed_state, structure, claim_id=claim_id
                )
                await self._mirror_protection_owner_action(
                    owner,
                    self._owner_action_state(structure_exit),
                    stage_digest=(structure_exit or {}).get("stage_digest"),
                )
                structure_state = {
                    **claimed_state,
                    # "submitted" is not "done": when the staged protocol still
                    # owes a hedge release (it is waiting for the short's own
                    # confirmed fill), the run stays unprotected-but-in-sequence
                    # and the next evaluation continues the SAME staged exit.
                    "exit_submitted": bool(
                        structure_exit.get("submitted")
                        and structure_exit.get("complete", True)
                    ),
                    "structure_exit_complete": bool(structure_exit.get("complete", True)),
                    "exit_submission_status": (
                        "submitted" if structure_exit.get("submitted")
                        else str(structure_exit.get("reason") or "not_submitted")
                    ),
                    "structure_exit": structure_exit,
                }
                persisted_structure = await self._persist_state(
                    run,
                    runtime_state,
                    claimed_state,
                    structure_state,
                    expected_generation=structure_state.get("generation"),
                    expected_exit_claim_id=claim_id,
                )
                if persisted_structure is None:
                    persisted_structure = await self._persist_state(
                        run, runtime_state, claimed_state, structure_state
                    )
                if persisted_structure is not None:
                    self._queue_timeline_rows(
                        persisted_structure.get("timeline_events") or []
                    )
                return bool(structure_exit.get("submitted"))

            try:
                exit_result = await self.exit_submitter(run, claimed_state)
            except Exception as exc:
                unknown_state = {
                    **claimed_state,
                    "status": "triggered",
                    "exit_submitted": False,
                    "exit_submission_status": "unresolved",
                    "exit_error": str(exc),
                }
                persisted_unknown = await self._persist_state(
                    run,
                    runtime_state,
                    claimed_state,
                    unknown_state,
                    expected_generation=unknown_state.get("generation"),
                    expected_exit_claim_id=claim_id,
                )
                if persisted_unknown is None:
                    persisted_unknown = await self._persist_state(run, runtime_state, claimed_state, unknown_state)
                if persisted_unknown is not None:
                    alert_owner_nowait(
                        key=f"protection:{run.get('strategy_run_id')}:unresolved:{unknown_state.get('exit_claim_id')}",
                        title="PROTECTION EXIT unresolved",
                        message=(
                            f"Run {run.get('strategy_run_id')} ({run.get('account_scope')}): exit for rule "
                            f"{unknown_state.get('triggered_rule')} is unresolved - check the broker now."
                        ),
                        tags=["rotating_light"],
                    )
                    self._queue_timeline_rows(persisted_unknown.get("timeline_events") or [])
                return False
            if self._is_deferred_exit_result(exit_result):
                deferred_state = {
                    **claimed_state,
                    "exit_submitted": False,
                    "exit_submission_status": "deferred",
                    "exit_result": exit_result,
                }
                persisted_deferred = await self._persist_state(
                    run,
                    runtime_state,
                    claimed_state,
                    deferred_state,
                    expected_generation=deferred_state.get("generation"),
                    expected_exit_claim_id=claim_id,
                )
                if persisted_deferred is None:
                    persisted_deferred = await self._persist_state(run, runtime_state, claimed_state, deferred_state)
                if persisted_deferred is not None:
                    alert_owner_nowait(
                        key=f"protection:{run.get('strategy_run_id')}:deferred:{deferred_state.get('exit_claim_id')}",
                        title="PROTECTION EXIT deferred",
                        message=(
                            f"Run {run.get('strategy_run_id')} ({run.get('account_scope')}): exit for rule "
                            f"{deferred_state.get('triggered_rule')} was deferred - check the broker now."
                        ),
                        tags=["rotating_light"],
                    )
                    self._queue_timeline_rows(persisted_deferred.get("timeline_events") or [])
                return False
            next_state = {
                **claimed_state,
                "exit_submitted": True,
                "exit_result": exit_result,
            }
            persisted_terminal = await self._persist_state(
                run,
                runtime_state,
                claimed_state,
                next_state,
                expected_generation=next_state.get("generation"),
                expected_exit_claim_id=claim_id,
            )
            if persisted_terminal is None:
                persisted_terminal = await self._persist_state(run, runtime_state, claimed_state, next_state)
            if persisted_terminal is not None:
                self._queue_timeline_rows(persisted_terminal.get("timeline_events") or [])
            return True
        persisted_non_trigger = await self._persist_state(
            run,
            runtime_state,
            state,
            next_state,
            expected_generation=state.get("generation"),
            expected_triggered_rule=state.get("triggered_rule") or "",
            expected_exit_claim_id=state.get("exit_claim_id") or "",
        )
        if persisted_non_trigger is not None:
            self._queue_timeline_rows(persisted_non_trigger.get("timeline_events") or [])
        return did_trigger

    async def _evaluate_interval_mis(self, run, runtime_state):
        from backend.strategies.mis_squareoff import interval_squareoff_schedule

        state = dict(runtime_state.get("backend_protection_state") or {})
        self._last_evaluated_states[run_key(run)] = state
        now = self.now_fn()
        if not state.get("exit_claim_id"):
            positions = (await self.pnl_loader(run)).get("legs") or []
            if not positions:
                return False
            raw = dict(runtime_state.get("backend_protection") or {})
            operations = {**(raw.get("operations") or {}), "mis_squareoff_buffer_sec": 0}
            config = validate_backend_protection_payload({**raw, "enabled": True, "operations": operations})
            next_state = evaluate_backend_protection(
                config, state=state, positions=positions, now=now,
                keep_price_extrema=True,
                heartbeat_age_sec=_heartbeat_age(run.get("last_heartbeat_at") or run.get("worker_session_claimed_at"), now),
                squareoff_schedule=await asyncio.to_thread(
                    interval_squareoff_schedule, [leg["exchange"] for leg in positions], now, self.squareoff_schedule,
                ),
            )
            if next_state.get("status") != "triggered":
                await self._persist_state(
                    run, runtime_state, state, next_state, expected_generation=state.get("generation") or 0,
                    expected_exit_claim_id="", expected_triggered_rule=state.get("triggered_rule") or "",
                )
                return False
            claim_id = str(uuid.uuid4())
            claimed = {
                **next_state, "interval_exit": True, "exit_claim_id": claim_id,
                "exit_claimed_at": now.isoformat(), "exit_idempotency_key": claim_id,
            }
            persisted = await self._persist_state(
                run, runtime_state, state, claimed, expected_generation=state.get("generation") or 0,
                expected_exit_claim_id="", expected_triggered_rule=state.get("triggered_rule") or "",
            )
            if persisted is None:
                return False
            self._queue_timeline_rows(persisted.get("timeline_events") or [])
            state = claimed
            alert_owner_nowait(
                key=f"protection-trigger:{run_key(run)}:{state.get('generation')}",
                title="Protection triggered",
                message=f"An MIS exit was claimed for {state['triggered_rule']}.",
                tags=["warning"],
            )

        # The persistent claim fences new slots. Retrying the same claim is
        # safe through the paper plan trail or the live reduction operation.
        result = await self.exit_submitter(run, state)
        if result.get("status") != "closed":
            return False
        closed = await self._persist_state(
            run, runtime_state, state, {**state, "exit_submitted": True, "exit_result": result},
            expected_exit_claim_id=state["exit_claim_id"],
        )
        self._last_evaluated_states.pop(run_key(run), None)
        if closed is not None:
            self._queue_timeline_rows(closed.get("timeline_events") or [])
        return closed is not None

    async def _reconcile_unresolved_exit(
        self, run: Dict[str, Any], state: Dict[str, Any]
    ) -> Dict[str, Any]:
        if self.exit_reconciler is None:
            return {
                "status": "unresolved",
                "reason": "exit_reconciler_unavailable",
            }
        try:
            result = await self.exit_reconciler(run, state)
        except Exception as exc:  # noqa: BLE001 - unreadable evidence stays unresolved
            return {
                "status": "unresolved",
                "reason": "exit_reconcile_failed",
                "error": str(exc),
            }
        if not isinstance(result, dict):
            return {
                "status": "unresolved",
                "reason": "exit_reconcile_invalid",
            }
        status = str(result.get("status") or "unresolved")
        if status not in {"accepted", "not_accepted", "unresolved"}:
            return {
                **result,
                "status": "unresolved",
                "reason": "exit_reconcile_invalid_status",
            }
        return dict(result)

    async def _evaluate_option_owner_run(
        self,
        run: Dict[str, Any],
        runtime_state: Dict[str, Any],
        state: Dict[str, Any],
        owner: Dict[str, Any],
        *,
        now: datetime,
    ) -> Optional[bool]:
        """Evaluate fresh option metrics, then reuse the generic trigger path.

        ``None`` means the owner row has no option-metric rules and belongs to
        the generic evaluation it always used. A claimed option trigger never
        bypasses the staged-exit adapter or owner-row CAS.
        """

        option_run = await asyncio.to_thread(self._option_run_store().get_run, str(owner.get("option_run_id") or ""))
        if state.get("exit_submitted"):
            return False
        if option_run.status in FINISHED_OPTION_RUN_STATES:
            # A closed structure has nothing left to protect or measure.
            return False
        # The condition may have cleared while the service was offline.
        # A recorded trigger is a durable exit obligation, even if every
        # child rejected. The staged adapter still checks retirement first.
        if option_run.metadata.get("execution_environment") == "live" and backup_triggered(option_run):
            if self._exit_in_progress(state):
                structure = self._option_structure_identity(option_run, owner)
                if structure is None:
                    raise RuntimeError("OPTION_PROTECTION_STRUCTURE_UNKNOWN")
                return await self._continue_structure_exit(run, runtime_state, state, owner, structure)
            return await self._claim_option_exit(
                run, runtime_state, state, owner, option_run,
                triggered_rule="option:backup_ato", details={}, now=now,
            )
        if owner.get("builder_one_off"):
            existing_exit = self._exit_in_progress(state)
            expiry_exit = existing_exit and state.get("triggered_rule") == "expiry"
            can_start = not existing_exit and option_run.status in {"entered", "cleanup_required"} and (
                option_run.trades and open_option_positions(option_run)
            )
            if expiry_exit:
                # A claimed exit is never abandoned mid-way, even after the
                # session or expiry boundary that authorized starting it.
                structure = self._option_structure_identity(option_run, owner)
                if structure is None:
                    raise RuntimeError(
                        "OPTION_PROTECTION_STRUCTURE_UNKNOWN: active option-metric owner "
                        "does not name a structure"
                    )
                return await self._continue_structure_exit(
                    run, runtime_state, state, owner, structure,
                )
            if can_start and await asyncio.to_thread(
                one_off_expiry_due, option_run, owner.get("policy") or {}, now=now,
            ):
                return await self._claim_option_exit(
                    run, runtime_state, state, owner, option_run,
                    triggered_rule="expiry", details={}, now=now,
                )
        protection = self._option_rule_config(option_run, owner)
        if protection is None:
            return None
        observed_trades = option_run.trades
        is_paper = str(run.get("execution_mode") or "").lower() == "paper"
        if is_paper and option_run.metadata.get("execution_environment") == "paper":
            from backend.options.protection.paper_exit import price_paper_option_trades

            option_run = await asyncio.to_thread(
                price_paper_option_trades, self.repo.session_factory, option_run,
                account_id=str(run["account_scope"]),
            )
        metrics, metric_errors = await derive_live_option_protection_metrics(
            option_run,
            index_token_resolver=self._index_token_resolver(),
            index_tick_loader=self._index_tick_loader(),
            option_tick_loader=self._option_tick_loader(),
            option_token_resolver=self._option_token_resolver(),
            # ``None`` means Greeks are not part of this runtime's live snapshot;
            # do not manufacture an availability error for an unconfigured metric.
            option_greeks_loader=self.option_greeks_loader,
            now=now,
        )
        rule_metrics = {rule["metric"] for rule in protection["rules"]}
        if "residual_mtm" in rule_metrics and "residual_mtm" not in metrics:
            metric_errors["residual_mtm"] = metric_errors.get("strategy_mtm") or (
                "remaining P&L requires a confirmed proportional scale-out and priced entry fills"
            )
        if "max_profit_captured_pct" in rule_metrics and "max_profit_captured_pct" not in metrics:
            metric_errors.setdefault(
                "max_profit_captured_pct",
                metric_errors.get("premium_change_pct") or "maximum profit is unavailable from the filled debit spread",
            )
        if trailing_eligible(option_run) and "nse_minutes" in rule_metrics:
            local = now.astimezone(IST)
            try:
                session = await asyncio.to_thread(verified_session_window, "NSE", local.date())
            except Exception:  # Unverified calendar evidence cannot authorize a timed exit.
                metric_errors["nse_minutes"] = "NSE trading day could not be verified"
            else:
                if session is not None:
                    metrics["nse_minutes"] = local.hour * 60 + local.minute
        verdict = evaluate_option_protection_state(
            run=option_run,
            protection=protection,
            metric_snapshot=metrics,
            now=now.isoformat(),
        )
        if verdict["trailing_observed"]:
            # A concurrent evaluator may have raised the peak since our first read.
            generation = option_run_generation(option_run)
            committed = await asyncio.to_thread(
                self._option_run_store().update_trailing_stops,
                str(option_run.strategy_run_id),
                verdict["trailing_updates"],
                generation=generation,
            )
            if option_run_generation(committed) != generation or committed.status in FINISHED_OPTION_RUN_STATES:
                return False
            verdict = evaluate_option_protection_state(
                run=committed, protection=protection, metric_snapshot=metrics, now=now.isoformat(),
            )
        try:
            has_open_quantity = float(metrics.get("open_quantity") or 0) > 0
        except (TypeError, ValueError):
            has_open_quantity = False
        key = run_key(run)
        last_metric_persist = self._last_metric_persist.get(key)
        metric_persist_due = (
            last_metric_persist is None
            or (now - last_metric_persist).total_seconds()
            >= _metrics_persist_seconds()
        )
        if metric_persist_due or bool(
            has_open_quantity and verdict.get("triggered")
        ):
            observed = await asyncio.to_thread(
                self._option_run_store().update_protection_metrics,
                str(option_run.strategy_run_id),
                metrics,
                errors=metric_errors,
                observed_at=now.isoformat(),
                expected_trades=observed_trades,
            )
            if observed.trades != observed_trades or observed.status in FINISHED_OPTION_RUN_STATES:
                return False
            self._last_metric_persist[key] = now
        await self._record_option_metric_availability(
            run,
            runtime_state,
            state,
            {
                key: reason for key, reason in metric_errors.items()
                if key in rule_metrics or key not in {"premium_change_pct", "max_profit_captured_pct"}
            },
            now=now,
        )
        paper_exit = option_run.metadata.get("paper_protection_exit") if is_paper else None
        if not is_paper and not has_open_quantity:
            return False
        if self._exit_in_progress(state):
            # An exit is never abandoned mid-way, even if the verdict clears.
            structure = self._option_structure_identity(option_run, owner)
            if structure is None:
                raise RuntimeError(
                    "OPTION_PROTECTION_STRUCTURE_UNKNOWN: active option-metric owner "
                    "does not name a structure"
                )
            return await self._continue_structure_exit(
                run,
                runtime_state,
                state,
                owner,
                structure,
            )
        if not has_open_quantity and not paper_exit:
            return False
        if not verdict.get("triggered") and not paper_exit:
            return False

        rule = dict(verdict.get("matched_rule") or {})
        return await self._claim_option_exit(
            run, runtime_state, state, owner, option_run,
            triggered_rule=paper_exit or f"option:{rule.get('key') or rule.get('metric') or 'unknown'}",
            details={"option_rule": rule, "option_metrics": dict(verdict.get("metrics") or {})},
            now=now,
        )

    async def _claim_option_exit(
        self, run, runtime_state, state, owner, option_run, *, triggered_rule, details, now,
    ) -> bool:
        structure = self._option_structure_identity(option_run, owner)
        if structure is None:
            raise RuntimeError("OPTION_PROTECTION_STRUCTURE_UNKNOWN: active option owner does not name a structure")
        next_state = {
            **state,
            "status": "triggered",
            "action": "exit_strategy",
            "triggered_rule": triggered_rule,
            "details": {**details, "option_run_id": str(owner.get("option_run_id") or "")},
            "generation": int(state.get("generation") or 0) + 1,
        }
        claim_id = str(uuid.uuid4())
        claimed_state = {
            **next_state,
            "exit_claim_id": claim_id,
            "exit_claimed_at": now.isoformat(),
            "exit_idempotency_key": self._idempotency_key(run, next_state),
        }
        claimed_result = await self._persist_state(
            run,
            runtime_state,
            state,
            claimed_state,
            expected_generation=state.get("generation"),
            expected_triggered_rule=state.get("triggered_rule") or "",
        )
        if claimed_result is None:
            return False
        self._queue_timeline_rows(claimed_result.get("timeline_events") or [])

        await self._mirror_protection_owner_action(owner, "claimed")
        structure_exit = await self._submit_structure_exit(
            run, claimed_state, structure, claim_id=claim_id
        )
        await self._mirror_protection_owner_action(
            owner,
            self._owner_action_state(structure_exit),
            stage_digest=(structure_exit or {}).get("stage_digest"),
        )
        structure_state = {
            **claimed_state,
            "exit_submitted": bool(
                structure_exit.get("submitted")
                and structure_exit.get("complete", True)
            ),
            "structure_exit_complete": bool(structure_exit.get("complete", True)),
            "exit_submission_status": (
                "submitted" if structure_exit.get("submitted")
                else str(structure_exit.get("reason") or "not_submitted")
            ),
            "structure_exit": structure_exit,
        }
        persisted_structure = await self._persist_state(
            run,
            runtime_state,
            claimed_state,
            structure_state,
            expected_generation=structure_state.get("generation"),
            expected_exit_claim_id=claim_id,
        )
        if persisted_structure is None:
            persisted_structure = await self._persist_state(
                run, runtime_state, claimed_state, structure_state
            )
        if persisted_structure is not None:
            self._queue_timeline_rows(
                persisted_structure.get("timeline_events") or []
            )
        return bool(structure_exit.get("submitted"))

    async def _record_option_metric_availability(
        self,
        run: Dict[str, Any],
        runtime_state: Dict[str, Any],
        state: Dict[str, Any],
        errors: Dict[str, str],
        *,
        now: datetime,
    ) -> None:
        """Persist one metric-unavailable event per continuous outage.

        The first stale tick anchors the outage. Timeline visibility and the owner
        alert are delayed until ``METRIC_UNAVAILABLE_ALERT_SECONDS`` so a one-tick market-data gap does not create alert
        noise; the event is then written once and the marker prevents repeats.
        """

        unavailable = state.get("option_metric_unavailable")
        unavailable = dict(unavailable) if isinstance(unavailable, dict) else {}
        if not errors:
            if not unavailable:
                return
            next_state = {
                **state,
                "option_metric_unavailable": None,
            }
            await self._persist_state(
                run,
                runtime_state,
                state,
                next_state,
                expected_generation=state.get("generation"),
                expected_triggered_rule=state.get("triggered_rule") or "",
                expected_exit_claim_id=state.get("exit_claim_id") or "",
            )
            return

        missing_metrics = [
            {"metric": str(metric), "reason": str(reason)}
            for metric, reason in sorted(errors.items())
        ]
        first_seen_at = str(unavailable.get("first_seen_at") or "")
        if not first_seen_at:
            next_state = {
                **state,
                "option_metric_unavailable": {
                    "first_seen_at": now.isoformat(),
                    "metrics": missing_metrics,
                },
            }
            await self._persist_state(
                run,
                runtime_state,
                state,
                next_state,
                expected_generation=state.get("generation"),
                expected_triggered_rule=state.get("triggered_rule") or "",
                expected_exit_claim_id=state.get("exit_claim_id") or "",
            )
            return

        try:
            first_seen = datetime.fromisoformat(first_seen_at.replace("Z", "+00:00"))
        except ValueError:
            first_seen = now
        if first_seen.tzinfo is None:
            first_seen = first_seen.replace(tzinfo=timezone.utc)
        elapsed = (now.astimezone(timezone.utc) - first_seen.astimezone(timezone.utc)).total_seconds()
        event_emitted_at = str(unavailable.get("event_emitted_at") or "")
        if elapsed < METRIC_UNAVAILABLE_ALERT_SECONDS or event_emitted_at:
            return

        strategy_run_id = str(run.get("strategy_run_id") or "")
        event = {
            "event_kind": "protection",
            "event_source": "backend_protection",
            "event_type": "OPTION_PROTECTION_METRIC_UNAVAILABLE",
            "related_resource_type": "strategy_run",
            "related_resource_id": strategy_run_id,
            "summary": "Option protection metric unavailable",
            "payload": {
                "emission_mode": "mutation_driven",
                "first_seen_at": first_seen_at,
                "missing_metrics": missing_metrics,
            },
        }
        next_state = {
            **state,
            "option_metric_unavailable": {
                **unavailable,
                "metrics": missing_metrics,
                "event_emitted_at": now.isoformat(),
            },
        }
        await self._persist_state(
            run,
            runtime_state,
            state,
            next_state,
            expected_generation=state.get("generation"),
            expected_triggered_rule=state.get("triggered_rule") or "",
            expected_exit_claim_id=state.get("exit_claim_id") or "",
            timeline_events=[event],
        )
        names = ", ".join(item["metric"] for item in missing_metrics)
        alert_owner_nowait(
            key=f"protection:{strategy_run_id}:metric_unavailable:{first_seen_at}",
            title="PROTECTION metric unavailable",
            message=(
                f"Run {strategy_run_id} ({run.get('account_scope')}): protection metrics ({names}) "
                f"unavailable since {first_seen_at}. The stop cannot fire until data returns - check the position."
            ),
            tags=["warning"],
        )

    async def run_tokens(self) -> Dict[str, set[int]]:
        """Return the live metric-subscription tokens needed by each owner run.

        This is enumeration only: it reuses the same resolvers as metric reads
        and never contacts Redis or creates a market-runtime owner.
        """

        tokens_by_run: Dict[str, set[int]] = {}
        for candidate in await self._protection_owner_runs():
            run = dict(candidate)
            owner = self._protection_owner_context(run)
            if owner is None or not self._has_option_metric_rules(run):
                continue
            key = run_key(run)
            tokens = tokens_by_run.setdefault(key, set())
            try:
                option_run = await asyncio.to_thread(
                    self._option_run_store().get_run,
                    str(owner.get("option_run_id") or ""),
                )
                if self._option_rule_config(option_run, owner) is None:
                    continue
                protection = getattr(option_run, "protection", None)
                underlying = str(protection.get("underlying") or "") if isinstance(protection, dict) else ""
                if underlying:
                    index_token = await self._index_token_resolver()(underlying, "NSE")
                    if index_token is not None:
                        tokens.add(int(index_token))
                for position in open_option_positions(option_run):
                    try:
                        token = int(position.get("instrument_token"))
                    except (TypeError, ValueError):
                        token = await self._option_token_resolver()(
                            str(position.get("exchange") or options_exchange_for_symbol(position.get("symbol"))),
                            str(position.get("symbol") or ""),
                        )
                    if token is not None:
                        tokens.add(int(token))
            except Exception:  # noqa: BLE001 - one unreadable run cannot starve others
                continue
        return tokens_by_run

    async def collect_option_metric_subscription_tokens(self) -> set[int]:
        """Tokens needed by every active owner run with option-metric rules."""

        tokens_by_run = await self.run_tokens()
        return {
            token
            for tokens in tokens_by_run.values()
            for token in tokens
        }

    @staticmethod
    def _option_rule_config(option_run: Any, owner: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Normalize owner policy rules first, with the run's own rules as fallback."""

        sources: list[Any] = []
        policy = owner.get("policy")
        if isinstance(policy, dict):
            nested = policy.get("protection_policy")
            if isinstance(nested, dict):
                sources.append(nested)
            sources.append(policy)
        if getattr(option_run, "protection", None):
            sources.append(option_run.protection)

        rules: list[dict[str, Any]] = []
        precedence: list[str] = []
        canonical = False
        for source_index, source in enumerate(sources):
            raw_rules = source.get("rules") if isinstance(source, dict) else None
            if not isinstance(raw_rules, list):
                continue
            relevant = [
                rule
                for rule in raw_rules
                if isinstance(rule, dict) and "metric" in rule
            ]
            if not relevant:
                continue
            normalized = normalize_option_protection_config({"rules": relevant})
            for index, (raw, rule) in enumerate(zip(relevant, normalized["rules"])):
                if rule in rules:
                    continue
                if not raw.get("key") and any(existing["key"] == rule["key"] for existing in rules):
                    rule = {**rule, "key": f"rule_{source_index + 1}_{index + 1}"}
                rules.append(rule)
            for role in normalized["precedence"]:
                if role not in precedence:
                    precedence.append(role)
            canonical |= source.get("precedence") == list(OPTION_EXIT_PRECEDENCE)
        if not rules:
            return None
        if canonical or "trailing_stop" in precedence:
            precedence = option_exit_precedence(precedence)
        return normalize_option_protection_config({"rules": rules, "precedence": precedence})

    @staticmethod
    def _option_structure_identity(option_run: Any, owner: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        policy = owner.get("policy")
        digest = str((policy or {}).get("structure_digest") or "")
        if not digest:
            protection = getattr(option_run, "protection", None)
            digest = str((protection or {}).get("structure_digest") or "")
        return {"structure_digest": digest} if digest else None

    def _option_run_store(self) -> Any:
        if self.option_run_store is None:
            from backend.options.execution.durable_store import DurableOptionRunStore

            session_factory = getattr(self.repo, "session_factory", None)
            self.option_run_store = (
                DurableOptionRunStore(session_factory=session_factory)
                if session_factory is not None
                else DurableOptionRunStore()
            )
        return self.option_run_store

    def _index_tick_loader(self) -> Callable[[int], Awaitable[Dict[str, Any] | None]]:
        if self.index_tick_loader is not None:
            return self.index_tick_loader

        async def read_tick(token: int) -> Dict[str, Any] | None:
            from backend.broker_api.core.redis_events import get_redis

            redis = get_redis()
            raw = await redis.get(f"market:tick:{int(token)}")
            return json.loads(raw) if raw else None

        self.index_tick_loader = read_tick
        return self.index_tick_loader

    def _option_tick_loader(self) -> Callable[[int], Awaitable[Dict[str, Any] | None]]:
        if self.option_tick_loader is not None:
            return self.option_tick_loader
        self.option_tick_loader = self._index_tick_loader()
        return self.option_tick_loader

    def _index_token_resolver(self) -> Callable[[str, str], Awaitable[int | None]]:
        if self.index_token_resolver is not None:
            return self.index_token_resolver

        async def resolve(underlying: str, exchange: str) -> int | None:
            _ = exchange
            from backend.broker_api.instruments.instruments_repository import InstrumentsRepository

            def lookup() -> int | None:
                return InstrumentsRepository().get_spot_token(underlying)

            return await asyncio.to_thread(lookup)

        self.index_token_resolver = resolve
        return self.index_token_resolver

    def _option_token_resolver(self) -> Callable[[str, str], Awaitable[int | None]]:
        if self.option_token_resolver is not None:
            return self.option_token_resolver

        async def resolve(exchange: str, tradingsymbol: str) -> int | None:
            from backend.broker_api.instruments.instruments_repository import InstrumentsRepository

            def lookup() -> int | None:
                instrument = InstrumentsRepository().get_instrument_by_exchange_symbol(
                    exchange, tradingsymbol
                )
                return int(instrument.get("instrument_token")) if instrument else None

            return await asyncio.to_thread(lookup)

        self.option_token_resolver = resolve
        return self.option_token_resolver


    def _has_recent_exit_claim(self, state: Dict[str, Any], now: datetime) -> bool:
        """Hold a claim only while its broker submission may still be in flight.

        The durable claim CAS and the pre-send live-order-intent fence prevent
        duplicate sends after this short transport grace expires.
        """

        if state.get("exit_submitted") or not state.get("exit_claim_id"):
            return False
        claimed_at = state.get("exit_claimed_at")
        if not claimed_at:
            return True
        try:
            parsed = datetime.fromisoformat(str(claimed_at).replace("Z", "+00:00"))
        except Exception:
            return True
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return (
            now.astimezone(timezone.utc) - parsed.astimezone(timezone.utc)
        ).total_seconds() < _claim_inflight_seconds()

    @staticmethod
    def _exit_in_progress(state: Dict[str, Any]) -> bool:
        return bool(state.get("exit_claim_id") and not state.get("exit_submitted"))

    async def _continue_structure_exit(
        self,
        run: Dict[str, Any],
        runtime_state: Dict[str, Any],
        state: Dict[str, Any],
        owner: Optional[Dict[str, Any]],
        structure: Dict[str, Any],
    ) -> bool:
        """Continue the next stage under the existing durable exit claim."""

        claim_id = str(state.get("exit_claim_id") or "")
        await self._mirror_protection_owner_action(owner, "claimed")
        structure_exit = await self._submit_structure_exit(
            run,
            state,
            structure,
            claim_id=claim_id,
        )
        await self._mirror_protection_owner_action(
            owner,
            self._owner_action_state(structure_exit),
            stage_digest=(structure_exit or {}).get("stage_digest"),
        )
        next_state = {
            **state,
            "exit_submitted": bool(
                structure_exit.get("submitted")
                and structure_exit.get("complete", True)
            ),
            "structure_exit_complete": bool(
                structure_exit.get("complete", True)
            ),
            "exit_submission_status": (
                "submitted"
                if structure_exit.get("submitted")
                else str(structure_exit.get("reason") or "not_submitted")
            ),
            "structure_exit": structure_exit,
        }
        persisted = await self._persist_state(
            run,
            runtime_state,
            state,
            next_state,
            expected_generation=state.get("generation"),
            expected_exit_claim_id=claim_id,
        )
        if persisted is None:
            return False
        self._queue_timeline_rows(persisted.get("timeline_events") or [])
        return bool(structure_exit.get("submitted"))

    @staticmethod
    def _is_deferred_exit_result(result: Any) -> bool:
        return bool(isinstance(result, dict) and (result.get("deferred") or str(result.get("status") or "").lower() == "deferred"))

    async def _persist_state(
        self,
        run: Dict[str, Any],
        runtime_state: Dict[str, Any],
        previous_protection_state: Dict[str, Any],
        protection_state: Dict[str, Any],
        *,
        expected_generation: Any = None,
        expected_triggered_rule: Optional[str] = None,
        expected_exit_claim_id: Optional[str] = None,
        timeline_events: Optional[list[Dict[str, Any]]] = None,
    ) -> Optional[Dict[str, Any]]:
        strategy_run_id = str(run["strategy_run_id"])
        expected = int(expected_generation) if expected_generation is not None else None
        if timeline_events is None:
            timeline_events = self._build_timeline_events(
                run,
                previous_state=previous_protection_state,
                next_state=protection_state,
            )
        significant = (
            protection_state.get("status"),
            protection_state.get("generation"),
            protection_state.get("triggered_rule"),
            protection_state.get("exit_claim_id"),
            protection_state.get("exit_submitted"),
            protection_state.get("exit_submission_status"),
        )
        now = self.now_fn()
        last_persist = self._last_persist.get(strategy_run_id)
        if (
            not timeline_events
            and not (
                runtime_state.get("interval_protection")
                and (_price_extrema(previous_protection_state) != _price_extrema(protection_state)
                     or previous_protection_state.get("best_basket_pnl_pct") != protection_state.get("best_basket_pnl_pct"))
            )
            and last_persist is not None
            and significant == last_persist[1]
            and (now - last_persist[0]).total_seconds()
            < _metrics_persist_seconds()
        ):
            runtime_state["backend_protection_state"] = dict(protection_state)
            self._last_evaluated_states[strategy_run_id] = dict(protection_state)
            return {
                "run": {**run, "runtime_state": dict(runtime_state)},
                "timeline_events": [],
            }
        if hasattr(self.repo, "update_run_backend_protection_state_with_events"):
            persisted = await self.repo.update_run_backend_protection_state_with_events(
                strategy_run_id,
                protection_state,
                expected_generation=expected,
                expected_triggered_rule=expected_triggered_rule,
                expected_exit_claim_id=expected_exit_claim_id,
                timeline_events=timeline_events,
            )
            if persisted is not None:
                self._last_evaluated_states[strategy_run_id] = dict(protection_state)
                self._last_persist[strategy_run_id] = (now, significant)
            return persisted
        if hasattr(self.repo, "update_run_backend_protection_state"):
            updated = await self.repo.update_run_backend_protection_state(
                strategy_run_id,
                protection_state,
                expected_generation=expected,
                expected_triggered_rule=expected_triggered_rule,
                expected_exit_claim_id=expected_exit_claim_id,
            )
            if updated is None:
                return None
            self._last_evaluated_states[strategy_run_id] = dict(protection_state)
            self._last_persist[strategy_run_id] = (now, significant)
            return {"run": updated, "timeline_events": []}
        runtime_state["backend_protection_state"] = protection_state
        updated = await self.repo.update_run_runtime_state(strategy_run_id, runtime_state)
        if updated is None:
            return None
        self._last_evaluated_states[strategy_run_id] = dict(protection_state)
        self._last_persist[strategy_run_id] = (now, significant)
        return {"run": updated, "timeline_events": []}

    async def _persist_run_error(self, run: Dict[str, Any], exc: Exception) -> None:
        try:
            runtime_state = dict(run.get("runtime_state") or {})
            previous = dict(runtime_state.get("backend_protection_state") or {})
            if previous.get("exit_submitted"):
                return
            runtime_state["backend_protection_state"] = {
                **previous,
                "status": "error",
                "last_checked_at": self.now_fn().isoformat(),
                "error": str(exc),
            }
            persisted = await self._persist_state(
                run,
                runtime_state,
                previous,
                runtime_state["backend_protection_state"],
                expected_generation=previous.get("generation"),
                expected_triggered_rule=previous.get("triggered_rule") or "",
                expected_exit_claim_id=previous.get("exit_claim_id") or "",
            )
            if persisted is not None:
                self._queue_timeline_rows(persisted.get("timeline_events") or [])
        except Exception:
            return

    def _build_timeline_events(
        self,
        run: Dict[str, Any],
        *,
        previous_state: Dict[str, Any],
        next_state: Dict[str, Any],
    ) -> list[Dict[str, Any]]:
        events: list[Dict[str, Any]] = []
        strategy_run_id = str(run.get("strategy_run_id") or "")
        previous_status = str(previous_state.get("status") or "")
        next_status = str(next_state.get("status") or "")
        previous_exit_submitted = bool(previous_state.get("exit_submitted"))
        next_exit_submitted = bool(next_state.get("exit_submitted"))

        if next_status == "triggered" and previous_status != "triggered":
            events.append(
                {
                    "event_kind": "protection",
                    "event_source": "backend_protection",
                    "event_type": "protection.triggered",
                    "related_resource_type": "strategy_run",
                    "related_resource_id": strategy_run_id,
                    "summary": f"Backend protection triggered: {next_state.get('triggered_rule') or 'unknown_rule'}",
                    "payload": {
                        "emission_mode": "mutation_driven",
                        "status": next_status,
                        "triggered_rule": next_state.get("triggered_rule"),
                        "action": next_state.get("action"),
                        "generation": next_state.get("generation"),
                    },
                }
            )

        if next_exit_submitted and not previous_exit_submitted:
            events.append(
                {
                    "event_kind": "protection",
                    "event_source": "backend_protection",
                    "event_type": "protection.exit_submitted",
                    "related_resource_type": "strategy_run",
                    "related_resource_id": strategy_run_id,
                    "summary": f"Backend protection exit submitted: {next_state.get('triggered_rule') or 'unknown_rule'}",
                    "payload": {
                        "emission_mode": "mutation_driven",
                        "status": next_status,
                        "triggered_rule": next_state.get("triggered_rule"),
                        "exit_submission_status": next_state.get("exit_submission_status"),
                        "exit_result": next_state.get("exit_result"),
                        "generation": next_state.get("generation"),
                    },
                }
            )

        if previous_status == "error" and next_status == "active":
            events.append(
                {
                    "event_kind": "protection",
                    "event_source": "backend_protection",
                    "event_type": "protection.blocking_changed",
                    "related_resource_type": "strategy_run",
                    "related_resource_id": strategy_run_id,
                    "summary": "Backend protection recovered from error to active",
                    "payload": {
                        "emission_mode": "mutation_driven",
                        "previous_status": previous_status,
                        "status": next_status,
                        "generation": next_state.get("generation"),
                    },
                }
            )
        return events

    def _queue_timeline_rows(self, rows: list[Dict[str, Any]]) -> None:
        # The repository already committed these events with the state change.
        # Only the optional Redis notifications may be dropped under pressure.
        if not rows:
            return
        self._timeline_rows.extend(rows)
        if self._timeline_task is None or self._timeline_task.done():
            self._timeline_task = asyncio.create_task(self._publish_timeline_rows())

    async def _publish_timeline_rows(self) -> None:
        while self._timeline_rows:
            row = self._timeline_rows.popleft()
            try:
                strategy_run_id = str(row.get("strategy_run_id") or "").strip()
                if strategy_run_id:
                    async with asyncio.timeout(0.25):
                        await publish_event(f"worker.execution.events:{strategy_run_id}", dict(row))
            except Exception:
                # Do not replay an outage's worth of stale UI hints.
                self._timeline_rows.clear()
                logging.warning("Protection timeline notification failed", exc_info=True)

    @staticmethod
    def _structure_identity(config: Any) -> Optional[Dict[str, Any]]:
        """The structure this run belongs to, or ``None``.

        ``None`` on every run that is not part of an option structure, which is what
        keeps their behaviour identical: the structure-aware branch is entered only
        when a structure was actually declared.
        """
        structure = getattr(config, "structure", None)
        if structure is None:
            return None
        payload = (
            structure.model_dump() if hasattr(structure, "model_dump") else dict(structure)
        )
        if not str(payload.get("structure_digest") or ""):
            return None
        return payload

    async def _submit_structure_exit(
        self,
        run: Dict[str, Any],
        state: Dict[str, Any],
        structure: Dict[str, Any],
        *,
        claim_id: str,
    ) -> Dict[str, Any]:
        """Submit a structure's staged exit, derived server-side.

        The engine adapter (``StagedStructureExit``) is the ONLY path: it resolves
        the durable option run bound to this worker run, reads the run's OWN
        confirmed trades, and asks the existing ``build_structure_exit_orders``
        rule which bounded actions are permitted now. The short closes first; the
        hedge is released only in a LATER stage, and only for the quantity its
        short is proven to have closed.

        An evaluator's ``recommended_exit_orders`` is deliberately NOT part of this
        call: a caller's order list is not evidence, and a protective rule that
        submitted one would be trusting the layer it exists to bound.
        """
        if self.structure_exit_submitter is not None:
            try:
                if str(run.get("execution_mode") or "").lower() == "paper":
                    # Paper never enters the broker writer. Keep its original
                    # evaluation bound without taking a live submission slot.
                    return await self.structure_exit_submitter(run, state)
                self._finish_evaluation(run_key(run))
                async with self._structure_submissions:
                    return await self.structure_exit_submitter(run, state)
            except Exception as exc:  # noqa: BLE001 - a failed stage is evidence
                return {
                    "submitted": False,
                    "complete": False,
                    "reason": "staged_exit_failed",
                    "error": str(exc),
                    "claim_id": claim_id,
                    "orders": [],
                }
        # No staged-exit adapter is wired, so there is NO safe structure exit: the
        # generic whole-book path would sell the long with the short (the naked
        # window the structure exists to prevent) and the evaluator's recommended
        # orders are not evidence. Refuse, and record why.
        return {
            "submitted": False,
            "complete": False,
            "reason": "staged_exit_not_wired",
            "claim_id": claim_id,
            "structure_digest": str((structure or {}).get("structure_digest") or ""),
            "orders": [],
        }

    def _idempotency_key(self, run: Dict[str, Any], state: Dict[str, Any]) -> str:
        generation = state.get("generation") or 1
        rule = str(state.get("triggered_rule") or "unknown")
        digest = hashlib.sha1(json.dumps(state.get("details") or {}, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:10]
        return f"backend-protection:{run['strategy_run_id']}:g{generation}:{rule}:{digest}"


async def collect_worker_option_protection_subscription_tokens(
    repo: Any = None,
) -> set[int]:
    """Read the option-metric token set for the positions subscription worker."""

    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository

    if repo is None:
        repo = SqlAlchemyAlgoWorkerRepository()
    runtime = WorkerProtectionRuntime(
        repo=repo,
        pnl_loader=lambda _run: _empty_pnl(),
        exit_submitter=lambda _run, _state: _unused_exit(),
    )
    return await runtime.collect_option_metric_subscription_tokens()


async def _empty_pnl() -> Dict[str, Any]:
    return {"legs": []}


async def _unused_exit() -> Dict[str, Any]:
    raise RuntimeError("option subscription enumeration must never submit an exit")


async def load_worker_run_pnl_for_protection(request: Any, run: Dict[str, Any]) -> Dict[str, Any]:
    if _interval_mis_run(run) or (
        (run.get("runtime_state") or {}).get("mis_conversion") and not run.get("protection_owner")
    ):
        from backend.api.services.interval_protection import load_interval_pnl

        return await load_interval_pnl(request, run)
    from backend.api.routers.worker_protection import _build_worker_run_pnl_snapshot

    return await _build_worker_run_pnl_snapshot(request, run)


async def submit_worker_protection_exit(request: Any, run: Dict[str, Any], state: Dict[str, Any]) -> Dict[str, Any]:
    if state.get("interval_exit"):
        from backend.api.services.interval_protection import submit_interval_exit

        return await submit_interval_exit(request, run, state)
    if not run.get("protection_owner"):
        from backend.api.services.interval_protection import submit_interval_exit
        from backend.strategies.conversion import protection_state

        repo = getattr(getattr(getattr(request, "app", None), "state", None), "algo_worker_repository", None)
        factory = getattr(repo, "session_factory", None)
        if factory is not None:
            conversion = await asyncio.to_thread(protection_state, factory, run["strategy_run_id"])
            if conversion == "pending":
                return {"status": "deferred", "reason": "CONVERSION_IN_PROGRESS"}
            if conversion == "converted":
                return await submit_interval_exit(request, run, state)
    from backend.api.services.control_plane import exit_control_strategy
    from backend.strategies import journal_bridge

    triggered_rule = str(state.get("triggered_rule") or "unknown")
    result = await exit_control_strategy(
        request,
        str(run["strategy_run_id"]),
        account_scope=str(run.get("account_scope") or "default"),
        reason=f"backend_protection:{triggered_rule}",
        dry_run=False,
        idempotency_key=str(state.get("exit_idempotency_key") or "") or None,
    )
    journal_bridge.record_decision(
        event="protection_exit",
        environment=str(run.get("execution_mode") or "").lower(),
        strategy_run_id=str(run.get("strategy_run_id") or ""),
        account_id=str(run.get("account_scope") or ""),
        summary=f"protection exit: {triggered_rule}",
        context={
            "triggered_rule": triggered_rule,
            "exit_idempotency_key": state.get("exit_idempotency_key"),
            "result_status": (result or {}).get("status") if isinstance(result, dict) else None,
        },
    )
    return result


async def reconcile_worker_protection_exit(
    request: Any, run: Dict[str, Any], state: Dict[str, Any]
) -> Dict[str, Any]:
    """Resolve an ambiguous live protection send before any possible retry.

    An intent's broker order id or a broker order-book match proves acceptance.
    Missing rows and missing matches leave the outcome unresolved. The worker
    exit's durable per-leg refusal proof governs retries.
    """
    from sqlalchemy import text

    from backend.api.routers.worker_shared import _load_live_kite_for_account

    idempotency_key = str(state.get("exit_idempotency_key") or "")
    account_id = str(run.get("account_scope") or "")
    strategy_run_id = str(run.get("strategy_run_id") or "")
    if str(run.get("execution_mode") or "").lower() != "live":
        return {"status": "unresolved", "reason": "non_live_reconcile_unsupported"}
    if not idempotency_key or not account_id or not strategy_run_id:
        return {"status": "unresolved", "reason": "exit_identity_missing"}

    repo = getattr(request.app.state, "algo_worker_repository", None)
    session_factory = getattr(repo, "session_factory", None)
    if session_factory is None:
        return {"status": "unresolved", "reason": "intent_store_unavailable"}
    try:
        with session_factory() as session:
            rows = (
                session.execute(
                    text(
                        "SELECT client_order_ref, broker_order_id, status, idempotency_key "
                        "FROM public.live_order_intents "
                        "WHERE account_id = :account_id "
                        "AND strategy_run_id = :strategy_run_id "
                        "AND (idempotency_key = :idempotency_key "
                        "OR LEFT(idempotency_key, LENGTH(:idempotency_key) + 1) "
                        "= :idempotency_key || ':') "
                        "ORDER BY created_at, client_order_ref"
                    ),
                    {
                        "account_id": account_id,
                        "strategy_run_id": strategy_run_id,
                        "idempotency_key": idempotency_key,
                    },
                )
                .mappings()
                .all()
            )
    except Exception as exc:  # noqa: BLE001 - unreadable fence is unresolved
        return {
            "status": "unresolved",
            "reason": "intent_read_failed",
            "error": str(exc),
        }
    intents = [dict(row) for row in rows]
    live_exit = dict(((run.get("runtime_state") or {}).get("live_exit")) or {})
    expected_orders = list(live_exit.get("orders") or [])
    expected_count = len(expected_orders)
    if not intents:
        return {
            "status": "unresolved",
            "reason": "no_pre_send_record",
            "idempotency_key": idempotency_key,
        }

    broker_order_ids = sorted(
        {
            str(row.get("broker_order_id"))
            for row in intents
            if row.get("broker_order_id")
        }
    )
    if broker_order_ids and (
        expected_count <= 1 or len(broker_order_ids) >= expected_count
    ):
        return {
            "status": "accepted",
            "reason": "broker_order_recorded",
            "broker_order_ids": broker_order_ids,
            "idempotency_key": idempotency_key,
        }

    refs = [str(row.get("client_order_ref") or "") for row in intents]
    if any(not ref for ref in refs):
        return {
            "status": "unresolved",
            "reason": "client_order_ref_missing",
            "idempotency_key": idempotency_key,
        }
    try:
        kite = await asyncio.to_thread(_load_live_kite_for_account, account_id)
        broker_orders = await asyncio.to_thread(kite.orders)
    except Exception as exc:  # noqa: BLE001 - failed authoritative read is unknown
        return {
            "status": "unresolved",
            "reason": "broker_order_read_failed",
            "error": str(exc),
            "idempotency_key": idempotency_key,
        }

    matches: list[dict[str, Any]] = []
    wanted = set(refs)
    for raw in list(broker_orders or []):
        payload = (
            raw.model_dump(mode="json")
            if hasattr(raw, "model_dump")
            else dict(raw or {})
        )
        tags = {str(payload.get("tag") or "")}
        tags.update(str(tag) for tag in (payload.get("tags") or []) if tag)
        if not wanted.intersection(tags):
            continue
        matches.append(payload)
    accepted_order_ids = sorted(
        {
            *broker_order_ids,
            *(str(row.get("order_id")) for row in matches if row.get("order_id")),
        }
    )
    if accepted_order_ids and (
        expected_count <= 1 or len(accepted_order_ids) >= expected_count
    ):
        return {
            "status": "accepted",
            "reason": "broker_order_found_by_client_ref",
            "broker_order_ids": accepted_order_ids,
            "client_order_refs": sorted(wanted),
            "idempotency_key": idempotency_key,
        }
    if accepted_order_ids:
        return {
            "status": "unresolved",
            "reason": "partial_acceptance",
            "broker_order_ids": accepted_order_ids,
            "expected_order_count": expected_count,
            "client_order_refs": sorted(wanted),
            "idempotency_key": idempotency_key,
        }
    return {
        "status": "unresolved",
        "reason": "broker_has_no_client_order_ref",
        "client_order_refs": sorted(wanted),
        "idempotency_key": idempotency_key,
    }


async def submit_worker_protection_structure_exit(
    request: Any, run: Dict[str, Any], state: Dict[str, Any]
) -> Dict[str, Any]:
    """The production stage submitter for an option STRUCTURE's protection exit.

    The staged protocol itself lives in the options domain
    (``backend.options.protection.staged_exit``): it resolves the durable option
    run bound to this worker run, reads the run's OWN confirmed fills, and lets the
    existing ``build_structure_exit_orders`` rule decide which bounded actions are
    permitted now. The order boundary uses paper orders or the account's own
    broker session and server-side attribution, so a risk-reducing action stays
    available after the child's credential is gone.

    Live stages cap the run's own close quantities against fresh Kite net positions.
    The writer rechecks the claimed leg after waiting for its own rate slot.
    """
    import asyncio
    from uuid import uuid4

    from fastapi import Response

    from backend.api.routers.worker_shared import _load_live_kite_for_account
    from backend.app.database import SessionLocal
    from backend.broker_api.orders import BasketOrderRequest, OrdersService
    from backend.execution.reduction.positions import PositionsUnavailable, read_positions
    from backend.options.protection.staged_exit import StagedStructureExit

    account_id = str(run.get("account_scope") or "")
    metadata = dict(run.get("metadata") or {})
    session_factory = getattr(
        getattr(request.app.state, "algo_worker_repository", None),
        "session_factory",
        None,
    ) or SessionLocal

    if str(run.get("execution_mode") or "").lower() == "paper":
        from backend.api.services.option_run_repair import paper_structure_exit_boundary
        from backend.options.protection.paper_exit import PaperProtectionExit

        paper_service = getattr(request.app.state, "paper_runtime_service", None)
        if paper_service is None:
            return {"submitted": False, "complete": False, "reason": "paper_runtime_unavailable"}
        staged = PaperProtectionExit(
            session_factory=session_factory,
            place_orders=paper_structure_exit_boundary(
                paper_service, entry_surface="hosted_option_protection",
                source="backend_protection", strategy_name="option_structure_protection",
            ),
        )
        return await staged.submit(worker_run=run, trigger=state, retry_backoff_s=PROTECTION_STAGE_RETRY_BACKOFF_S)

    kite = None

    async def load_broker_positions(account_id):
        nonlocal kite
        try:
            kite = await asyncio.to_thread(_load_live_kite_for_account, account_id)
        except Exception as exc:
            raise PositionsUnavailable("live Kite session is unavailable") from exc
        return await read_positions(kite)

    async def load_broker_orders():
        return await asyncio.to_thread(kite.orders)

    async def cancel_backup(option_run_id):
        return await asyncio.to_thread(cancel_backup_stops, option_run_id, session_factory=session_factory)

    def notify_broker_cap(option_run_id):
        alert_owner_nowait(
            key=f"option-protection:broker-cap:{option_run_id}",
            title="Option protection sized to Kite positions",
            message=(f"Run {option_run_id}. Kite inventory differs from the run ledger. "
                     "Only verified reductions can proceed. Check positions, orders and fills."),
        )

    async def place_orders(
        *,
        account_id: str,
        worker_run_id: str,
        option_run_id: str,
        structure_digest: str,
        legs: list,
        idempotency_key: str,
    ) -> Dict[str, Any]:
        from backend.algo_runtime.execution_attribution import build_execution_attribution
        from backend.broker_api.orders.exit_preflight import check_exit_at_handoff
        from backend.broker_api.orders.writer import OrderNotSent
        from time import monotonic

        stage = idempotency_key.rsplit(":", 1)[-1][:8].upper()
        payload_orders = []
        for index, leg in enumerate(legs):
            leg = dict(leg or {})
            # The claim already froze a DETERMINISTIC client order reference per
            # leg: the same stage computed twice can never become two different
            # broker orders, and the platform keeps an authoritative correlation
            # for each one (which is what the pre-send fence reads).
            client_order_ref = str(leg.get("client_order_ref") or f"KA{stage}{index + 1:02d}")
            attribution = build_execution_attribution(
                execution_mode="live",
                strategy_run_id=worker_run_id,
                strategy_family=str(metadata.get("strategy_family") or "options_strategy"),
                strategy_name=str(metadata.get("strategy_name") or "option_structure_protection"),
                account_ref=account_id,
                entry_surface="hosted_option_protection",
                source="backend_protection",
                idempotency_key=idempotency_key,
                metadata={
                    "option_run_id": option_run_id,
                    "structure_digest": structure_digest,
                    "stage_digest": idempotency_key.rsplit(":", 1)[-1],
                    "stage_leg_index": index,
                },
            )
            attribution["client_order_ref"] = client_order_ref
            payload_orders.append(
                {
                    "exchange": str(leg.get("exchange") or options_exchange_for_symbol(leg.get("tradingsymbol"))),
                    "tradingsymbol": str(leg.get("tradingsymbol") or ""),
                    "transaction_type": str(leg.get("transaction_type") or ""),
                    "quantity": int(leg.get("quantity") or 0),
                    "variety": str(leg.get("variety") or "regular"),
                    "product": str(leg.get("product") or "NRML"),
                    "order_type": str(leg.get("order_type") or "MARKET"),
                    "market_protection": leg.get("market_protection"),
                    "autoslice": autoslice_order(str(leg.get("exchange") or ""), leg.get("tradingsymbol"), leg.get("quantity")),
                    "attribution": attribution,
                }
            )
        basket = BasketOrderRequest.model_validate(
            {"orders": payload_orders, "all_or_none": False, "dry_run": False}
        )
        service = getattr(request.app.state, "algo_worker_orders_service", None) or OrdersService()

        async def before_send(index, order):
            observed_at = monotonic()
            try:
                leg = legs[index]
                positions, orders = await check_exit_at_handoff(
                    session_factory, kite, account_id, order, instrument_token=leg["instrument_token"],
                )
                await asyncio.to_thread(
                    staged.check_leg_at_handoff, account_id=account_id, worker_run_id=worker_run_id,
                    option_run_id=option_run_id, idempotency_key=idempotency_key, leg=leg,
                    order=order, positions=positions, orders=orders, observed_at=observed_at,
                )
            except OrderNotSent:
                raise
            except Exception as exc:
                raise OrderNotSent(409, "OPTION_EXIT_EVIDENCE_UNAVAILABLE") from exc

        try:
            result = await service.place_basket(
                kite,
                basket,
                f"option-protection-{uuid4()}",
                session_id=f"backend:option-protection:{option_run_id}",
                idempotency_key=idempotency_key,
                response=Response(), purpose="other", priority="reduction", claim_source="option_protection",
                before_send=before_send,
            )
        except Exception as exc:  # noqa: BLE001 - the stage stays unresolved, never re-sent
            return {
                "legs": [
                    {"index": index, "order_id": None, "error": str(exc)}
                    for index in range(len(payload_orders))
                ]
            }
        payload = result.model_dump(mode="json")
        # The orders service answers with a ``BasketOrderResponse``: one entry per
        # requested leg under ``results``, each carrying its own ``index`` and the
        # broker's ``order_id`` ONLY when the broker accepted that leg. Matching on
        # the reported index (not the list position) keeps a partial basket aligned.
        answers: dict = {}
        for position, row in enumerate(list(payload.get("results") or [])):
            if not isinstance(row, dict):
                continue
            answers[int(row.get("index", position))] = row
        return {
            "legs": [
                {
                    "index": index,
                    "order_id": (
                        str(answers[index].get("order_id"))
                        if answers.get(index, {}).get("order_id")
                        else None
                    ),
                    "not_sent": answers.get(index, {}).get("not_sent") is True,
                    "error": (
                        None
                        if answers.get(index, {}).get("order_id")
                        else answers.get(index, {}).get("error") or "no order reference returned for this leg"
                    ),
                }
                for index in range(len(payload_orders))
            ]
        }

    staged = StagedStructureExit(
        session_factory=session_factory,
        place_orders=place_orders,
        load_broker_positions=load_broker_positions,
        load_broker_orders=load_broker_orders,
        notify_broker_cap=notify_broker_cap,
        before_exit=cancel_backup,
    )
    result = await staged.submit(worker_run=run, trigger=state, retry_backoff_s=PROTECTION_STAGE_RETRY_BACKOFF_S)
    if (result.get("reason") == "option_ownership_unverified"
            or (result.get("detail") or {}).get("reason") == "option_ownership_unverified"):
        option_run_id = result.get("option_run_id")
        alert_owner_nowait(
            key=f"option-protection:ownership:{option_run_id}",
            title="Option exit needs ownership review",
            message=f"Run {option_run_id}. Exit withheld for unverified contracts. "
                    "Reconcile positions, orders and fills across setups in Kite.",
            tags=["warning"],
        )
    elif result.get("reason") == "shared_hedge_review_required":
        option_run_id = result.get("option_run_id")
        alert_owner_nowait(
            key=f"option-protection:shared-hedge:{option_run_id}",
            title="Option hedge retained",
            message=f"Run {option_run_id}. Kite still shows a short. Check both setups, open orders and fills "
                    "before releasing the remaining hedge.",
            tags=["warning"],
        )
    return result
