from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Dict, List, Optional


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_tz(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _runtime_recovery_patch(
    run: Dict[str, Any],
    *,
    recovery_status: str,
    action_required: bool = False,
    reason: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    runtime_state = dict(run.get("runtime_state") or {})
    payload = {
        "recovery_status": recovery_status,
        "action_required": bool(action_required),
        "checked_at": _utcnow().isoformat(),
    }
    if reason:
        payload["reason"] = reason
    if details:
        payload["details"] = details
    runtime_state["runtime_recovery"] = payload
    return runtime_state


async def load_live_run_flatness(request: Any, run: Dict[str, Any]) -> Dict[str, Any]:
    repo = getattr(request.app.state, "algo_worker_repository", None)
    if repo is None:
        return {"is_flat": False, "remaining_legs": [], "broker_positions": [], "reason": "repository unavailable"}

    strategy_run_id = str(run.get("strategy_run_id") or "")
    account_id = str(run.get("account_scope") or "")
    if not strategy_run_id or not account_id:
        return {"is_flat": False, "remaining_legs": [], "broker_positions": [], "reason": "missing run identity"}

    # A strategy-bound run is measured on ITS OWN book (R3 §10, D-5): the account
    # net is the one-sided exit guard, never a flatness gate — otherwise a
    # strategy would never look flat while another strategy held the same line.
    get_book = getattr(repo, "get_strategy_book_for_run", None)
    if get_book is not None:
        book = await get_book(strategy_run_id=strategy_run_id)
        if book is not None:
            remaining_legs = list(book.get("legs") or [])
            is_flat = not remaining_legs
            return {
                "is_flat": is_flat,
                "remaining_legs": remaining_legs,
                "broker_positions": [],
                "strategy_book": {
                    "strategy_id": book.get("strategy_id"),
                    "execution_environment": book.get("execution_environment"),
                },
                "refresh": {},
                "reason": "flat" if is_flat else "strategy book exposure remains",
            }

    # Unbound (legacy) runs keep the run-scoped behavior exactly.
    remaining_legs = await repo.list_live_strategy_open_legs(strategy_run_id=strategy_run_id, account_id=account_id)
    broker_positions = await repo.list_live_strategy_broker_positions(strategy_run_id=strategy_run_id, account_id=account_id)

    refresh: Dict[str, Any] = {}
    if not remaining_legs and broker_positions:
        from backend.api.routers.worker_shared import _load_live_kite_for_account, _live_broker_positions_for_attribution, _refresh_live_account_state, _worker_run_live_attribution_refs

        kite = await asyncio.to_thread(_load_live_kite_for_account, account_id)
        corr_id = f"worker-runtime-recovery-{strategy_run_id}"
        refs = await _worker_run_live_attribution_refs(request, run)
        fallback_positions = await _live_broker_positions_for_attribution(request, kite=kite, corr_id=corr_id, refs=refs)
        if fallback_positions:
            broker_positions = fallback_positions
        if broker_positions:
            refresh = await _refresh_live_account_state(kite=kite, account_id=account_id, corr_id=corr_id)

    is_flat = not remaining_legs and not broker_positions
    reason = "flat" if is_flat else "broker exposure remains"
    return {
        "is_flat": is_flat,
        "remaining_legs": remaining_legs,
        "broker_positions": broker_positions,
        "refresh": refresh,
        "reason": reason,
    }


async def evaluate_worker_run_settlement_status(
    *,
    run: Dict[str, Any],
    repo: Any,
    broker_flatness_loader: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]],
    active_basket_loader: Optional[Callable[[str], bool]] = None,
) -> Dict[str, Any]:
    strategy_run_id = str(run.get("strategy_run_id") or "")
    account_id = str(run.get("account_scope") or "")

    # Phase 1 DB guards are additive safety for modern worker runs.
    # If identity fields are missing (legacy run), skip guards and
    # fall through to broker flatness so existing recovery behavior
    # does not regress.
    have_identity = bool(strategy_run_id and account_id)

    if have_identity and (active_basket_loader and active_basket_loader(strategy_run_id)):
        return {
            "closable": False,
            "reason": "active_basket_execution",
            "details": {"active_basket_execution": True},
        }

    if have_identity:
        has_active_bracket_intent = getattr(repo, "has_active_bracket_intent", None)
        if has_active_bracket_intent and await has_active_bracket_intent(strategy_run_id=strategy_run_id):
            return {
                "closable": False,
                "reason": "active_bracket_intent",
                "details": {"active_bracket_intent": True},
            }

        has_pending_bracket_actions = getattr(repo, "has_pending_bracket_actions", None)
        if has_pending_bracket_actions and await has_pending_bracket_actions(strategy_run_id=strategy_run_id):
            return {
                "closable": False,
                "reason": "pending_bracket_action",
                "details": {"pending_bracket_action": True},
            }

    has_links = False
    if have_identity:
        has_worker_execution_links = getattr(repo, "has_worker_execution_links", None)
        has_unresolved_worker_execution = getattr(repo, "has_unresolved_worker_execution", None)
        has_links = (
            await has_worker_execution_links(strategy_run_id=strategy_run_id, account_id=account_id)
            if has_worker_execution_links
            else False
        )
        if has_links and has_unresolved_worker_execution and await has_unresolved_worker_execution(strategy_run_id=strategy_run_id, account_id=account_id):
            return {
                "closable": False,
                "reason": "unresolved_execution_links",
                "details": {"unresolved_execution_links": True, "exact_mode": True},
            }

    # Phase 2: broker/account flatness check once DB guards clear
    flatness = await broker_flatness_loader(run)
    is_flat = bool((flatness or {}).get("is_flat"))
    return {
        "closable": is_flat,
        "reason": "flat" if is_flat else str((flatness or {}).get("reason") or "live_exposure_not_flat"),
        "details": dict(flatness or {}),
        "exact_mode": has_links,
    }


# A stage already claimed or sent must be resolved by the staged exit itself, never re-sent by a raw close.
_STAGE_IN_FLIGHT_REASONS = {"stage_send_unknown", "stage_claimed_by_other", "stage_not_sent"}


class WorkerRuntimeRecoveryService:
    def __init__(
        self,
        *,
        repo: Any,
        now_fn: Callable[[], datetime] = _utcnow,
        stale_action_seconds: int,
        claimed_without_heartbeat_seconds: int,
        paper_exit_submitter: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]],
        live_flatness_loader: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]],
        active_basket_loader: Optional[Callable[[str], bool]] = None,
        live_exit_retry: Optional[Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None,
        structure_exit_submitter: Optional[Callable[[Dict[str, Any]], Awaitable[Optional[Dict[str, Any]]]]] = None,
        notify_option_run: Optional[Callable[..., Awaitable[Any]]] = None,
        interrupted_option_exit: Optional[Callable[[datetime], Awaitable[Dict[str, int]]]] = None,
    ) -> None:
        self.repo = repo
        self.now_fn = now_fn
        self.stale_action_seconds = max(1, int(stale_action_seconds))
        self.claimed_without_heartbeat_seconds = max(1, int(claimed_without_heartbeat_seconds))
        self.paper_exit_submitter = paper_exit_submitter
        self.live_flatness_loader = live_flatness_loader
        self.active_basket_loader = active_basket_loader
        self.live_exit_retry = live_exit_retry
        self.structure_exit_submitter = structure_exit_submitter
        self.notify_option_run = notify_option_run
        self.interrupted_option_exit = interrupted_option_exit

    async def _alert_structure_fallback(self, run: Dict[str, Any], *, reason: str, error: Optional[str]) -> None:
        if self.notify_option_run is None:
            return
        strategy_run_id = str(run.get("strategy_run_id") or "")
        try:
            await self.notify_option_run(
                run=run,
                text=(
                    f"Option structure {strategy_run_id} went stale and its staged exit could not start "
                    f"({reason}{': ' + error if error else ''}). Its positions were closed directly, short legs "
                    "first. Check the book."
                ),
                subject="Option stale exit used the fallback",
                idempotency_key=f"stale-structure-fallback:{strategy_run_id}",
            )
        except Exception:  # noqa: BLE001 - notification failure never blocks recovery
            pass

    async def recover_stale_runs_once(self) -> Dict[str, int]:
        rows = await self.repo.list_stale_recovery_runs()
        result = {
            "scanned": len(rows),
            "stale_detected": 0,
            "closed": 0,
            "action_required": 0,
            "errored": 0,
        }
        now = _ensure_tz(self.now_fn()) or _utcnow()

        for run in rows:
            last_heartbeat = _ensure_tz(run.get("last_heartbeat_at"))
            claimed_at = _ensure_tz(run.get("worker_session_claimed_at"))

            stale = False
            if last_heartbeat is not None:
                stale = (now - last_heartbeat).total_seconds() >= self.stale_action_seconds
            elif claimed_at is not None:
                stale = (now - claimed_at).total_seconds() >= self.claimed_without_heartbeat_seconds

            if not stale:
                continue

            result["stale_detected"] += 1
            mode = str(run.get("execution_mode") or "paper").lower()
            strategy_run_id = str(run.get("strategy_run_id") or "")

            try:
                if mode == "dry_run":
                    await self.repo.update_run_status(
                        strategy_run_id,
                        "closed",
                        state_patch=_runtime_recovery_patch(run, recovery_status="closed", reason="dry_run_stale_auto_closed"),
                    )
                    result["closed"] += 1
                    continue

                if mode == "paper":
                    # An open option structure exits through the staged structure exit
                    # (shorts first), never as a raw close of every position.
                    structure_error = None
                    try:
                        structure = (
                            await self.structure_exit_submitter(run)
                            if self.structure_exit_submitter is not None
                            else None
                        )
                    except Exception as exc:  # noqa: BLE001 - an unstartable staged exit falls back below
                        structure = {"submitted": False, "complete": False, "reason": "structure_exit_error"}
                        structure_error = str(exc)
                    if (
                        structure is not None
                        and not structure.get("submitted")
                        and str(structure.get("reason") or "") not in _STAGE_IN_FLIGHT_REASONS
                    ):
                        # The staged exit could not start. Close the book anyway, shorts first
                        # (paper_exit_submitter orders them), and tell the owner.
                        await self._alert_structure_fallback(run, reason=str(structure.get("reason") or "no_stage"), error=structure_error)
                        structure = None
                    if structure is not None:
                        if structure.get("submitted") and structure.get("complete"):
                            await self.repo.update_run_status(
                                strategy_run_id,
                                "closed",
                                state_patch=_runtime_recovery_patch(
                                    run,
                                    recovery_status="closed",
                                    reason="paper_stale_structure_exit_closed",
                                    details={"structure_exit": structure},
                                ),
                            )
                            result["closed"] += 1
                        else:
                            # The staged exit resumes on the next pass; the run stays open meanwhile.
                            blocked = not structure.get("submitted")
                            await self.repo.update_run_runtime_state(
                                strategy_run_id,
                                _runtime_recovery_patch(
                                    run,
                                    recovery_status="stalled",
                                    action_required=blocked,
                                    reason=(
                                        "paper_stale_structure_exit_blocked"
                                        if blocked
                                        else "paper_stale_structure_exit_in_progress"
                                    ),
                                    details={"structure_exit": structure},
                                ),
                            )
                            result["action_required"] += int(blocked)
                        continue
                    exit_result = await self.paper_exit_submitter(run)
                    status = str((exit_result or {}).get("status") or "").lower()
                    if status in {"success", "closed", "noop"}:
                        await self.repo.update_run_status(
                            strategy_run_id,
                            "closed",
                            state_patch=_runtime_recovery_patch(
                                run,
                                recovery_status="closed",
                                reason="paper_stale_exit_closed",
                                details={"paper_exit": exit_result},
                            ),
                        )
                        result["closed"] += 1
                    else:
                        await self.repo.update_run_runtime_state(
                            strategy_run_id,
                            _runtime_recovery_patch(
                                run,
                                recovery_status="stalled",
                                action_required=True,
                                reason="paper_stale_exit_blocked",
                                details={"paper_exit": exit_result},
                            ),
                        )
                        result["action_required"] += 1
                    continue

                if mode == "live":
                    runtime_state = dict(run.get("runtime_state") or {})
                    protection = dict(runtime_state.get("backend_protection") or {})
                    operations = dict(protection.get("operations") or {})
                    stale_owned = bool(protection.get("enabled") and operations.get("exit_on_worker_stale"))
                    if stale_owned:
                        await self.repo.update_run_runtime_state(
                            strategy_run_id,
                            _runtime_recovery_patch(run, recovery_status="classified", reason="live_stale_owned_by_protection_runtime"),
                        )
                        continue
                    await self.repo.update_run_runtime_state(
                        strategy_run_id,
                        _runtime_recovery_patch(
                            run,
                            recovery_status="action_required",
                            action_required=True,
                            reason="live_stale_unprotected",
                        ),
                    )
                    result["action_required"] += 1
                    continue
            except Exception as exc:
                result["errored"] += 1
                await self.repo.update_run_runtime_state(
                    strategy_run_id,
                    _runtime_recovery_patch(
                        run,
                        recovery_status="error",
                        action_required=True,
                        reason="recovery_exception",
                        details={"error": str(exc)},
                    ),
                )
        return result

    async def recover_exiting_runs_once(self) -> Dict[str, int]:
        rows = await self.repo.list_exiting_recovery_runs()
        result = {"scanned": len(rows), "closed": 0, "stalled": 0, "errored": 0}
        if self.interrupted_option_exit is not None:
            option_result = await self.interrupted_option_exit(_ensure_tz(self.now_fn()) or _utcnow())
            for key, count in option_result.items():
                result[key] += count

        for run in rows:
            strategy_run_id = str(run.get("strategy_run_id") or "")
            mode = str(run.get("execution_mode") or "paper").lower()
            try:
                if mode in {"dry_run", "paper"}:
                    await self.repo.update_run_status(
                        strategy_run_id,
                        "closed",
                        state_patch=_runtime_recovery_patch(run, recovery_status="closed", reason="exiting_non_live_auto_closed"),
                    )
                    result["closed"] += 1
                    continue

                live_exit = ((run.get("runtime_state") or {}).get("live_exit") or {})
                if mode == "live" and self.live_exit_retry and live_exit.get("attempt_id"):
                    outcome = await self.live_exit_retry(run)
                    result["closed" if outcome.get("status") == "closed" else "stalled"] += 1
                    continue

                settlement = await evaluate_worker_run_settlement_status(
                    run=run,
                    repo=self.repo,
                    broker_flatness_loader=self.live_flatness_loader,
                    active_basket_loader=self.active_basket_loader,
                )
                if bool(settlement.get("closable")):
                    await self.repo.update_run_status(
                        strategy_run_id,
                        "closed",
                        state_patch={"runtime_recovery": _runtime_recovery_patch(
                            run,
                            recovery_status="closed",
                            reason="exiting_live_flat_confirmed",
                            details=dict(settlement.get("details") or {}),
                        )["runtime_recovery"]},
                    )
                    result["closed"] += 1
                else:
                    await self.repo.update_run_status(
                        strategy_run_id,
                        "exiting",
                        state_patch={"runtime_recovery": _runtime_recovery_patch(
                            run,
                            recovery_status="stalled",
                            action_required=True,
                            reason=str(settlement.get("reason") or "live_exposure_not_flat"),
                            details=dict(settlement.get("details") or {}),
                        )["runtime_recovery"]},
                    )
                    result["stalled"] += 1
            except Exception as exc:
                result["errored"] += 1
                await self.repo.update_run_runtime_state(
                    strategy_run_id,
                    _runtime_recovery_patch(
                        run,
                        recovery_status="error",
                        action_required=True,
                        reason="exiting_recovery_exception",
                        details={"error": str(exc)},
                    ),
                )

        return result


async def recover_interrupted_option_entries(request, session_factory, *, now, notify_option_run):
    from backend.api.services.option_run_repair import (
        build_option_run_repair_service, option_run_store, require_owner_exit_boundary,
        submit_owner_exit_stage,
    )
    from backend.options.execution.entry_abort import (
        ENTRY_STATUSES, EXIT_MARKER, KILL_SWITCH_EXIT, OWNER_LOST, PROTECTION_EXIT, claim_entry_exit,
        finish_entry_exit, interrupted_entry_candidates, record_entry_exit_notification,
        request_entry_exit,
    )
    from backend.options.execution.durable_store import OWNER_EXIT_ACTION
    from backend.options.execution.repair import STATE_RESIDUAL
    from backend.options.protection.staged_exit import StagedStructureExit
    from backend.strategies.live_sequence import LivePlanSequence
    from backend.strategies.service import template_id_for

    def candidates():
        with session_factory() as session:
            return interrupted_entry_candidates(session, now=now)

    rows = await asyncio.to_thread(candidates)
    result = {"scanned": len(rows), "closed": 0, "stalled": 0, "errored": 0}
    store = option_run_store(request, session_factory)
    service = build_option_run_repair_service(request, session_factory)
    sequence = LivePlanSequence(session_factory=session_factory)
    for row in rows:
        option_run_id = row["strategy_run_id"]
        try:
            run = await asyncio.to_thread(store.get_run, option_run_id)
            if run.metadata.get(OWNER_EXIT_ACTION):
                continue
            if run.status in ENTRY_STATUSES:
                if row["terminal"] and not any(StagedStructureExit.own_open_by_leg(run).values()):
                    run = await asyncio.to_thread(
                        claim_entry_exit, session_factory, store, run, reason=PROTECTION_EXIT,
                    )
                    result["closed" if run is not None and run.status == "exited" else "stalled"] += 1
                    continue
                assessment = await asyncio.to_thread(service.assessment, option_run_id, owner_exit=True)
                if assessment["state"] != STATE_RESIDUAL:
                    continue
                run = await asyncio.to_thread(
                    claim_entry_exit, session_factory, store, run, reason=OWNER_LOST, now=now,
                )
                if run is None:
                    continue
            marker = run.metadata.get(EXIT_MARKER)
            if run.status != "exiting" or not marker:
                continue
            if marker["reason"] == KILL_SWITCH_EXIT:
                closed = await asyncio.to_thread(finish_entry_exit, session_factory, store, option_run_id)
                result["closed" if closed else "stalled"] += 1
                continue
            run = await asyncio.to_thread(
                request_entry_exit, session_factory, store, option_run_id, reason=marker["reason"],
            )
            if run is None:
                result["stalled"] += 1
                continue
            if marker["reason"] == OWNER_LOST and not marker.get("notified"):
                notified = await notify_option_run(
                    run={
                        "strategy_run_id": row["worker_run_id"],
                        "account_scope": row["account_id"],
                        "template_id": template_id_for(row["strategy_id"]),
                    },
                    text=(f"Option run {option_run_id} lost its hosted job during entry. "
                          "Unsent legs were cancelled and recovery is closing confirmed fills, shorts first."),
                    subject="Interrupted live option entry",
                    idempotency_key=f"interrupted-option-entry:{option_run_id}",
                )
                if notified:
                    await asyncio.to_thread(record_entry_exit_notification, session_factory, store, option_run_id)
            await asyncio.to_thread(
                sequence.settle_parent_if_complete, plan_id=marker["plan_id"], actor_id="option-entry-exit",
            )
            scope = {**row, "execution_environment": "live"}
            boundary = await require_owner_exit_boundary(request, scope=scope, run=run)
            stage = await submit_owner_exit_stage(
                request, session_factory, run=run, scope=scope, boundary=boundary,
            )
            closed = stage.get("complete") and await asyncio.to_thread(
                finish_entry_exit, session_factory, store, option_run_id,
            )
            result["closed" if closed else "stalled"] += 1
        except Exception:
            logging.exception("Could not recover interrupted option entry %s", option_run_id)
            result["errored"] += 1
    return result


def build_worker_runtime_recovery_service(app: Any, *, stale_action_seconds: int, claimed_without_heartbeat_seconds: int) -> WorkerRuntimeRecoveryService:
    repo = getattr(app.state, "algo_worker_repository", None)
    if repo is None:
        from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository

        repo = SqlAlchemyAlgoWorkerRepository()
        app.state.algo_worker_repository = repo

    request = SimpleNamespace(headers={}, app=app, is_disconnected=lambda: False)

    async def _paper_exit_submitter(run: Dict[str, Any]) -> Dict[str, Any]:
        paper_runtime = getattr(app.state, "paper_runtime_service", None)
        if paper_runtime is None:
            return {"status": "blocked", "reason": "paper runtime unavailable"}
        return await paper_runtime.exit_strategy(
            account_scope=str(run.get("account_scope") or ""),
            strategy_id=str(run.get("strategy_run_id") or ""),
        )

    async def _structure_exit_submitter(run: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        from backend.api.services.protection_runtime import submit_worker_protection_structure_exit

        strategy_run_id = str(run.get("strategy_run_id") or "")
        owners = await repo.list_protection_owners()
        owner = next((row for row in owners if str(row.get("strategy_run_id") or "") == strategy_run_id), None)
        # Without a protection owner the option run is still found through its creation binding.
        result = await submit_worker_protection_structure_exit(
            request,
            dict(owner) if owner is not None else dict(run),
            {
                "status": "triggered",
                "triggered_rule": "worker_stale",
                "exit_idempotency_key": f"worker-stale:{strategy_run_id}",
            },
        )
        if result.get("reason") == "no_bound_option_run":
            return None  # not an option strategy
        return result

    async def _notify_option_run(**kwargs: Any) -> Any:
        from backend.app.background import _notify_option_run_owner

        if getattr(app.state, "notification_repository", None) is None:
            from backend.app.database import SessionLocal
            from backend.notifications.repository import SqlAlchemyNotificationRepository

            factory = (getattr(app.state, "alerts_session_factory", None)
                       or getattr(app.state, "strategies_session_factory", None) or SessionLocal)
            app.state.notification_repository = SqlAlchemyNotificationRepository(factory)
        return await _notify_option_run_owner(request, **kwargs)

    async def _interrupted_option_exit(now: datetime) -> Dict[str, int]:
        from backend.app.database import SessionLocal

        return await recover_interrupted_option_entries(
            request, getattr(app.state, "strategies_session_factory", None) or SessionLocal,
            now=now, notify_option_run=_notify_option_run,
        )

    async def _live_flatness_loader(run: Dict[str, Any]) -> Dict[str, Any]:
        return await load_live_run_flatness(request, run)

    async def _live_exit_retry(run: Dict[str, Any]) -> Dict[str, Any]:
        from backend.api.services.control_plane import _exit_worker_control_strategy

        live_exit = run["runtime_state"]["live_exit"]
        return await _exit_worker_control_strategy(
            request, run, reason=live_exit.get("reason"), dry_run=False, automatic=True,
        )

    from backend.broker_api.orders.basket_execution import basket_execution_store

    return WorkerRuntimeRecoveryService(
        repo=repo,
        now_fn=_utcnow,
        stale_action_seconds=stale_action_seconds,
        claimed_without_heartbeat_seconds=claimed_without_heartbeat_seconds,
        paper_exit_submitter=_paper_exit_submitter,
        live_flatness_loader=_live_flatness_loader,
        active_basket_loader=basket_execution_store.has_active_basket_execution,
        live_exit_retry=_live_exit_retry,
        structure_exit_submitter=_structure_exit_submitter,
        notify_option_run=_notify_option_run,
        interrupted_option_exit=_interrupted_option_exit,
    )
