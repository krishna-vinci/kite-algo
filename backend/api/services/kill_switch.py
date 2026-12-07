"""Owner kill switch over durable account close and paper Flatten."""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import partial
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import select

from backend.api.services.owner_actions import (
    LIVE_UNRESOLVED_STATES,
    OwnerActionRefusal,
    owner_action_scope,
)
from backend.execution.reduction.recovery import lock_operation
from backend.platform.owner_alerts import alert_owner_nowait
from backend.platform.settings import LIVE_LANE_KEYS, read_live_settings, update_live_settings
from backend.strategies.attribution_models import (
    LivePlanSubmission,
    StrategyPositionProjection,
    StrategyProposalJournal,
)
from backend.strategies.market_session import IST
from backend.strategies.models import HostedStrategy, StrategyJob

logger = logging.getLogger(__name__)

__all__ = [
    "KILL_SWITCH_CONFIRM",
    "KILL_SWITCH_CONFIRM_REQUIRED",
    "KillSwitchRefusal",
    "KillSwitchService",
    "KillSwitchStore",
    "strategy_exposure_targets",
]

#: The exact body the operator must send; a call without it moves nothing.
KILL_SWITCH_CONFIRM = "FLATTEN ALL"
KILL_SWITCH_CONFIRM_REQUIRED = "KILL_SWITCH_CONFIRM_REQUIRED"

#: The journal vocabulary the operation is recorded under. ``owner_action`` is
#: the existing event for an operator action; the reason code names the operation.
KILL_SWITCH_REASON_CODE = "kill_switch"
KILL_SWITCH_EVENT = "owner_action"
KILL_SWITCH_HEADER_KIND = "kill_switch"
KILL_SWITCH_TARGET_KIND = "kill_switch_target"
KILL_SWITCH_LINK = "kill_switch_account_close"
KILL_SWITCH_CHECKPOINT = "kill_switch_checkpoint"
MAX_ACCOUNT_CLOSES = 3
#: The header row's ``strategy_id``. Empty on purpose: the header is a
#: platform-scoped record, and no real strategy id equals the empty string.
KILL_SWITCH_HEADER_STRATEGY = ""

STATUS_COMPLETE = "complete"
STATUS_IN_PROGRESS = "in_progress"
STATUS_BLOCKED = "blocked"

#: The hosted job statuses this action stops.
ACTIVE_JOB_STATUSES = ("queued", "starting", "running")
#: The environments whose exposure the kill switch flattens.
EXPOSURE_ENVIRONMENTS = ("live", "paper")

# Serialize requests within one loop. The PostgreSQL lock also covers restarts
# and overlapping finance-app processes.
_START_LOCKS: Dict[Any, asyncio.Lock] = {}
_START_TASKS: set[asyncio.Task] = set()


async def drain_kill_switch(timeout=10):
    tasks = {task for task in _START_TASKS if task.get_loop() is asyncio.get_running_loop()}
    if tasks:
        _, pending = await asyncio.wait(tasks, timeout=timeout)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


def _start_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _START_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _START_LOCKS[loop] = lock
    return lock


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class KillSwitchRefusal(RuntimeError):
    """A named kill-switch refusal, mapped by the router to an HTTP error."""

    def __init__(
        self,
        reason_code: str,
        detail: Optional[Mapping[str, Any]] = None,
        *,
        status_code: int = 409,
    ) -> None:
        super().__init__(str(reason_code))
        self.reason_code = str(reason_code)
        self.detail = dict(detail or {})
        self.status_code = int(status_code)

    def as_detail(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"rejection_reason": self.reason_code}
        payload.update(self.detail)
        return payload


def strategy_exposure_targets(
    session_factory: Any, strategy_ids: Sequence[str]
) -> List[Dict[str, Any]]:
    """Every ``(strategy, account, environment)`` with a NON-ZERO attributed book
    or an unresolved (possibly working) live order.

    The projection is the platform's own attributed truth, so a strategy with no
    live or paper exposure is simply not a flatten target. A read that fails
    raises rather than reporting an empty platform: the caller must not conclude
    "nothing to do" from an unreadable book.
    """
    wanted = sorted({str(value) for value in strategy_ids if str(value or "")})
    if not wanted:
        return []
    with session_factory() as session:
        rows = session.execute(
            select(
                StrategyPositionProjection.strategy_id,
                StrategyPositionProjection.account_id,
                StrategyPositionProjection.execution_environment,
                StrategyPositionProjection.identity_kind,
                StrategyPositionProjection.identity_key,
                StrategyPositionProjection.product,
                StrategyPositionProjection.net_quantity,
            ).where(
                StrategyPositionProjection.strategy_id.in_(wanted),
                StrategyPositionProjection.execution_environment.in_(
                    EXPOSURE_ENVIRONMENTS
                ),
            )
        ).all()
        # A live order can be working at the broker before anything has filled:
        # the book is still flat, but the order can fill after the switch. Those
        # strategies appear in the status report while account close settles
        # the unfilled remainder.
        working = session.execute(
            select(
                LivePlanSubmission.strategy_id,
                LivePlanSubmission.account_id,
                LivePlanSubmission.execution_environment,
            )
            .where(
                LivePlanSubmission.strategy_id.in_(wanted),
                LivePlanSubmission.execution_environment == "live",
                LivePlanSubmission.state.in_(sorted(LIVE_UNRESOLVED_STATES)),
            )
            .distinct()
        ).all()
    exposed: set[tuple] = set()
    for strategy_id, account_id, environment, _kind, _key, _product, quantity in rows:
        if int(quantity or 0) != 0:
            exposed.add((str(strategy_id), str(account_id), str(environment)))
    for strategy_id, account_id, environment in working:
        exposed.add((str(strategy_id), str(account_id), str(environment)))
    return [
        {
            "strategy_id": strategy_id,
            "account_id": account_id,
            "execution_environment": environment,
        }
        for strategy_id, account_id, environment in sorted(exposed)
    ]


class KillSwitchStore:
    """Durable, resumable kill-switch operations over ``strategy_proposal_journal``.

    One header row plus one row per target strategy, all sharing
    ``evaluation_id = operation_id``. The journal is append-only, so the
    operation identity is written once, along with sequenced checkpoints and
    account-close links. Status reads the linked close and paper Flatten records.
    """

    def __init__(self, *, session_factory: Any) -> None:
        self.session_factory = session_factory

    def record(
        self,
        *,
        operation_id: str,
        actor_id: str,
        reason: str,
        confirm: str,
        targets: Sequence[Mapping[str, Any]],
        created_at: Optional[datetime] = None,
    ) -> None:
        moment = created_at or _utcnow()
        rows = [
            StrategyProposalJournal(
                id=str(uuid.uuid4()),
                strategy_id=KILL_SWITCH_HEADER_STRATEGY,
                evaluation_id=str(operation_id),
                proposal_id=None,
                event=KILL_SWITCH_EVENT,
                reason_code=KILL_SWITCH_REASON_CODE,
                detail={
                    "kind": KILL_SWITCH_HEADER_KIND,
                    "actor_id": str(actor_id),
                    "reason": str(reason or ""),
                    "confirm": str(confirm),
                    "account_close_enabled": True,
                    "target_count": len(list(targets)),
                },
                created_at=moment,
            )
        ]
        for target in targets:
            rows.append(
                StrategyProposalJournal(
                    id=str(uuid.uuid4()),
                    strategy_id=str(target["strategy_id"]),
                    evaluation_id=str(operation_id),
                    proposal_id=None,
                    event=KILL_SWITCH_EVENT,
                    reason_code=KILL_SWITCH_REASON_CODE,
                    detail={
                        "kind": KILL_SWITCH_TARGET_KIND,
                        "owner_id": str(target.get("owner_id") or ""),
                        "account_id": str(target.get("account_id") or ""),
                        "execution_environment": str(
                            target.get("execution_environment") or ""
                        ),
                    },
                    created_at=moment,
                )
            )
        with self.session_factory() as session:
            session.add_all(rows)
            session.commit()

    def add_targets(self, operation_id, targets):
        with self.session_factory.begin() as db:
            for target in targets:
                db.add(StrategyProposalJournal(
                    id=str(uuid.uuid4()), strategy_id=target["strategy_id"], evaluation_id=operation_id,
                    proposal_id=None, event=KILL_SWITCH_EVENT, reason_code=KILL_SWITCH_REASON_CODE,
                    detail={**target, "kind": KILL_SWITCH_TARGET_KIND}, created_at=_utcnow(),
                ))

    def _append(self, operation_id, reason_code, detail, db):
        row = StrategyProposalJournal(
            id=str(uuid.uuid4()), strategy_id=KILL_SWITCH_HEADER_STRATEGY, evaluation_id=str(operation_id),
            proposal_id=None, event=KILL_SWITCH_EVENT, reason_code=reason_code, detail=detail, created_at=_utcnow(),
        )
        if db is not None:
            db.add(row)
        else:
            with self.session_factory.begin() as session:
                session.add(row)

    def link_close(self, operation_id, attempt, db, close_id, account_id):
        self._append(operation_id, KILL_SWITCH_LINK, {
            "attempt": attempt, "operation_id": close_id, "account_id": account_id,
        }, db)

    def checkpoint(self, operation, changes):
        sequence = operation.get("sequence", 0) + 1
        progress = {**operation.get("progress", {}), **changes}
        self._append(operation["header"]["operation_id"], KILL_SWITCH_CHECKPOINT,
                     {"sequence": sequence, "progress": progress}, None)
        operation.update(sequence=sequence, progress=progress)

    def latest(self) -> Optional[Dict[str, Any]]:
        """The most recent kill-switch operation, header + targets, or ``None``."""
        with self.session_factory() as session:
            operation_id = session.execute(
                select(StrategyProposalJournal.evaluation_id)
                .where(
                    StrategyProposalJournal.reason_code == KILL_SWITCH_REASON_CODE
                )
                .order_by(
                    StrategyProposalJournal.created_at.desc(),
                    StrategyProposalJournal.id.desc(),
                )
                .limit(1)
            ).scalars().first()
            if operation_id is None:
                return None
            rows = session.execute(
                select(
                    StrategyProposalJournal.strategy_id,
                    StrategyProposalJournal.detail,
                    StrategyProposalJournal.created_at,
                    StrategyProposalJournal.reason_code,
                ).where(
                    StrategyProposalJournal.reason_code.in_((KILL_SWITCH_REASON_CODE, KILL_SWITCH_LINK, KILL_SWITCH_CHECKPOINT)),
                    StrategyProposalJournal.evaluation_id == str(operation_id),
                )
            ).all()
        header: Optional[Dict[str, Any]] = None
        targets: List[Dict[str, Any]] = []
        links = []
        checkpoint = {}
        for strategy_id, detail, created_at, reason_code in rows:
            payload = dict(detail or {})
            if reason_code == KILL_SWITCH_LINK:
                links.append(payload)
                continue
            if reason_code == KILL_SWITCH_CHECKPOINT:
                if payload["sequence"] > checkpoint.get("sequence", 0):
                    checkpoint = payload
                continue
            kind = str(payload.get("kind") or "")
            if kind == KILL_SWITCH_HEADER_KIND and header is None:
                header = {
                    "operation_id": str(operation_id),
                    "actor_id": str(payload.get("actor_id") or ""),
                    "reason": str(payload.get("reason") or ""),
                    "confirm": str(payload.get("confirm") or ""),
                    "account_close_enabled": payload.get("account_close_enabled") is True,
                    "created_at": (
                        created_at.isoformat()
                        if hasattr(created_at, "isoformat")
                        else None
                    ),
                }
            elif kind == KILL_SWITCH_TARGET_KIND:
                targets.append(
                    {
                        "strategy_id": str(strategy_id),
                        "owner_id": str(payload.get("owner_id") or ""),
                        "account_id": str(payload.get("account_id") or ""),
                        "execution_environment": str(
                            payload.get("execution_environment") or ""
                        ),
                    }
                )
        if header is None:
            return None
        targets.sort(
            key=lambda row: (
                row["strategy_id"],
                row["account_id"],
                row["execution_environment"],
            )
        )
        return {"header": header, "targets": targets, "links": sorted(links, key=lambda row: row["attempt"]),
                **checkpoint}


class KillSwitchService:
    """Orchestrate one kill switch over the platform's governed owner actions."""

    def __init__(
        self,
        *,
        session_factory: Any,
        repository: Any,
        flatten: Callable[..., Awaitable[Dict[str, Any]]],
        flatten_status: Callable[[Mapping[str, Any]], Optional[Dict[str, Any]]],
        account_close: Optional[Any] = None,
        close_lanes: Optional[Callable[..., Any]] = None,
        store: Optional[KillSwitchStore] = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.session_factory = session_factory
        self.repository = repository
        #: ``async (scope, *, reason, actor) -> dict``: the SAME governed flatten
        #: the owner-actions route runs. Absent, the platform cannot flatten.
        self._flatten = flatten
        #: ``(scope) -> dict | None``: the strategy's latest flatten operation, or
        #: ``None`` when it has none. Read-only.
        self._flatten_status = flatten_status
        self.account_close = account_close
        self._close_lanes = close_lanes or self._default_close_lanes
        self.store = store or KillSwitchStore(session_factory=session_factory)
        self._clock = clock or _utcnow

    # ------------------------------------------------------------- helpers

    def _default_close_lanes(
        self, reason: str, actor: str, session_factory: Any
    ) -> Dict[str, bool]:
        settings = update_live_settings(
            {lane: False for lane in LIVE_LANE_KEYS},
            actor_id=str(actor),
            reason=str(reason or ""),
            session_factory=session_factory,
        )
        return dict(settings.lanes)

    def _scope(
        self, target: Mapping[str, Any]
    ) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """The target's ``(account, environment)`` scope, or the refusal to name."""
        try:
            return (
                owner_action_scope(
                    self.repository,
                    str(target.get("owner_id") or ""),
                    str(target["strategy_id"]),
                    str(target["execution_environment"]),
                ),
                None,
            )
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, Mapping) else {}
            return None, {
                "rejection_reason": str(
                    detail.get("rejection_reason") or "STRATEGY_SCOPE_UNAVAILABLE"
                ),
                "status_code": int(exc.status_code),
                "message": str(
                    detail.get("message") or exc.detail or ""
                ),
            }

    def _all_strategies(self) -> List[Any]:
        """Every hosted strategy on the platform, owner included.

        The kill switch spans the whole platform (like the lane settings it also
        writes), not only the calling operator's own strategies; each strategy's
        own owner scopes its book and its job ledger.
        """
        with self.session_factory() as session:
            return list(session.execute(select(HostedStrategy)).scalars())

    def _stop_jobs(
        self, strategies: Sequence[Any], *, actor: str
    ) -> List[Dict[str, Any]]:
        """Stop every active hosted job across the platform, with evidence."""
        outcomes: List[Dict[str, Any]] = []
        for strategy in strategies:
            strategy_id = str(getattr(strategy, "id", "") or "")
            owner = str(getattr(strategy, "owner_id", "") or "")
            try:
                with self.session_factory() as db:
                    jobs = db.execute(select(StrategyJob).where(
                        StrategyJob.strategy_id == strategy_id, StrategyJob.status.in_(ACTIVE_JOB_STATUSES),
                    )).scalars().all()
            except Exception as exc:  # noqa: BLE001 - an unreadable ledger is named
                outcomes.append(
                    {
                        "strategy_id": strategy_id,
                        "job_id": None,
                        "outcome": "unreadable",
                        "error": type(exc).__name__,
                    }
                )
                continue
            for job in jobs or []:
                status = str(getattr(job, "status", "") or "")
                if status not in ACTIVE_JOB_STATUSES:
                    continue
                job_id = str(getattr(job, "id", "") or "")
                attempt = int(getattr(job, "attempt", 0) or 0)
                try:
                    if status == "queued":
                        stopped = self.repository.stop_queued_job(
                            job_id,
                            owner_id=owner,
                            expected_attempt=attempt,
                            actor=actor,
                        )
                    else:
                        stopped = self.repository.request_stop_active(
                            job_id,
                            owner_id=owner,
                            expected_attempt=attempt,
                            actor=actor,
                        )
                except Exception as exc:  # noqa: BLE001 - a failed stop is named
                    outcomes.append(
                        {
                            "strategy_id": strategy_id,
                            "job_id": job_id,
                            "attempt": attempt,
                            "status": status,
                            "outcome": "failed",
                            "error": type(exc).__name__,
                        }
                    )
                    continue
                outcomes.append(
                    {
                        "strategy_id": strategy_id,
                        "job_id": job_id,
                        "attempt": attempt,
                        "status": status,
                        "outcome": (
                            "stop_requested"
                            if status in ("starting", "running")
                            else "stopped"
                        )
                        if stopped
                        else "already_stopping",
                    }
                )
        return outcomes

    def _progress(self, target: Mapping[str, Any]) -> Dict[str, Any]:
        """One target's CURRENT progress from its own flatten operation."""
        base = {
            "strategy_id": str(target["strategy_id"]),
            "account_id": str(target.get("account_id") or ""),
            "execution_environment": str(target.get("execution_environment") or ""),
            "operation_id": None,
            "status": STATUS_BLOCKED,
            "missing": [],
            "refusal": None,
        }
        scope, refusal = self._scope(target)
        if scope is None:
            base["refusal"] = (refusal or {}).get("rejection_reason")
            base["detail"] = refusal or {}
            return base
        operation = self._flatten_status(scope)
        if operation is None:
            base["refusal"] = "FLATTEN_OPERATION_NONE"
            return base
        base["operation_id"] = str(operation.get("operation_id") or "")
        base["status"] = str(operation.get("status") or STATUS_BLOCKED)
        base["missing"] = [str(name) for name in (operation.get("missing") or [])]
        base["refusal"] = operation.get("refusal")
        return base

    async def _run(
        self, target: Mapping[str, Any], actor: str, reason: str
    ) -> Dict[str, Any]:
        """Run the governed flatten for ONE target, then report its progress."""
        scope, refusal = self._scope(target)
        if scope is None:
            return {
                "strategy_id": str(target["strategy_id"]),
                "account_id": str(target.get("account_id") or ""),
                "execution_environment": str(
                    target.get("execution_environment") or ""
                ),
                "operation_id": None,
                "status": STATUS_BLOCKED,
                "missing": [],
                "refusal": (refusal or {}).get("rejection_reason"),
                "detail": refusal or {},
            }
        try:
            await self._flatten(scope, reason=reason, actor=actor)
        except OwnerActionRefusal as exc:
            return {
                "strategy_id": str(target["strategy_id"]),
                "account_id": str(target.get("account_id") or ""),
                "execution_environment": str(
                    target.get("execution_environment") or ""
                ),
                "operation_id": None,
                "status": STATUS_BLOCKED,
                "missing": [],
                "refusal": str(exc.reason_code),
                "detail": exc.as_detail(),
            }
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, Mapping) else {}
            return {
                "strategy_id": str(target["strategy_id"]),
                "account_id": str(target.get("account_id") or ""),
                "execution_environment": str(
                    target.get("execution_environment") or ""
                ),
                "operation_id": None,
                "status": STATUS_BLOCKED,
                "missing": [],
                "refusal": str(
                    detail.get("rejection_reason") or "FLATTEN_REFUSED"
                ),
                "detail": dict(detail),
            }
        return self._progress(target)

    def _jobs_stopped(self):
        try:
            with self.session_factory() as db:
                return db.execute(select(StrategyJob.id).where(
                    StrategyJob.status.in_(ACTIVE_JOB_STATUSES)
                ).limit(1)).first() is None
        except Exception:
            return False

    def _live_status(self, operation):
        links = operation.get("links", [])
        if links and self.account_close is not None:
            return self.account_close.snapshot(links[-1]["operation_id"])
        return None

    def _target_progress(self, operation, close):
        progress = []
        for target in operation["targets"]:
            if target["execution_environment"] == "paper":
                progress.append(self._progress(target))
            else:
                matches = bool(close and close.get("account_id") == target["account_id"])
                progress.append({
                    **{key: target[key] for key in ("strategy_id", "account_id", "execution_environment")},
                    "operation_id": close["operation_id"] if matches else None,
                    "status": self._close_state(operation, close) if matches else STATUS_BLOCKED,
                    "refusal": None if matches else "ACCOUNT_NOT_RECONCILED",
                    "detail": {"scope": "account_close"},
                })
        return progress

    @staticmethod
    def _close_state(operation, close):
        progress = operation.get("progress", {})
        if progress.get("live_error") or (close and close["state"] == "blocked"):
            return STATUS_BLOCKED
        if close and close["complete"] and progress.get("live_verified"):
            return STATUS_COMPLETE
        return STATUS_IN_PROGRESS

    def _snapshot(self, operation, progress, *, idempotent, close):
        header = operation["header"]
        saved = operation.get("progress", {})
        live_state = self._close_state(operation, close)
        paper = [row for row in progress if row["execution_environment"] == "paper"]
        statuses = {live_state, *(row["status"] for row in paper)}
        if saved.get("paper_coverage_unknown"):
            statuses.add(STATUS_BLOCKED)
        if not self._jobs_stopped():
            statuses.add(STATUS_BLOCKED if any(row["outcome"] in {"failed", "unreadable"}
                                               for row in saved.get("jobs", [])) else STATUS_IN_PROGRESS)
        status = STATUS_BLOCKED if STATUS_BLOCKED in statuses else (
            STATUS_COMPLETE if statuses == {STATUS_COMPLETE} else STATUS_IN_PROGRESS
        )
        account_status = dict(close or {})
        if saved.get("live_error"):
            account_status["error"] = saved["live_error"]
        if "remainder" in saved:
            account_status["remaining"] = saved["remainder"]
        return {
            "operation_id": header["operation_id"], "status": status, "idempotent": idempotent,
            "actor_id": header.get("actor_id"), "reason": header.get("reason", ""), "created_at": header.get("created_at"),
            "strategies": progress, "jobs": saved.get("jobs", []), "lanes_closed": saved.get("lanes_closed"),
            "account_close": account_status or None,
        }

    def _alert_blocked(self, operation, close, *, market_closed=False):
        old = operation.get("progress", {})
        marker = "market_closed_alert" if market_closed else "remaining_alert"
        if old.get(marker):
            return
        remainder = old.get("remainder") or {}
        positions = remainder.get("positions", [])
        orders = remainder.get("orders", [])
        summary = ", ".join(f"{row['symbol']} {row['quantity_left']}" for row in positions[:10])
        if not summary:
            summary = ", ".join(f"{row['symbol']} {row['quantity_left']}" for row in (close or {}).get("rows", [])
                                if row.get("quantity_left"))
        explanation = ("The exchange is closed. Run the kill switch again after it opens." if market_closed else
                       "Three account closes have run. Review remaining positions and orders in Kite.")
        self.store.checkpoint(operation, {marker: True})
        alert_owner_nowait(
            key=f"killswitch:{operation['header']['operation_id']}:{marker}", title="Kill switch needs attention",
            message=f"{explanation} Positions still open: {summary or 'check Kite'}. Working orders: {len(orders)}.",
        )

    def _target_manifest(self):
        strategies = self._all_strategies()
        owners = {str(row.id): str(row.owner_id) for row in strategies}
        targets = strategy_exposure_targets(self.session_factory, list(owners))
        for target in targets:
            target["owner_id"] = owners.get(target["strategy_id"], "")
        return targets

    @asynccontextmanager
    async def _lock(self):
        def dialect():
            with self.session_factory() as db:
                return db.get_bind().dialect.name

        async with _start_lock():
            if await asyncio.to_thread(dialect) == "postgresql":
                async with lock_operation(self.session_factory, "platform-kill-switch") as lock:
                    yield lock is not None
            else:
                yield True

    def latest(self):
        operation = self.store.latest()
        if operation is None:
            return None
        close = self._live_status(operation)
        return self._snapshot(operation, self._target_progress(operation, close), idempotent=False, close=close)

    async def start(self, *, owner, reason, confirm):
        if confirm != KILL_SWITCH_CONFIRM:
            raise KillSwitchRefusal(KILL_SWITCH_CONFIRM_REQUIRED, {"expected": KILL_SWITCH_CONFIRM}, status_code=422)

        async def locked():
            async with self._lock() as acquired:
                if acquired:
                    return await self._start(owner, reason)
                result = await asyncio.to_thread(self.latest)
                if result is None:
                    raise KillSwitchRefusal("KILL_SWITCH_START_IN_PROGRESS")
                return {**result, "idempotent": True}

        task = asyncio.create_task(locked())
        _START_TASKS.add(task)

        def finished(done):
            _START_TASKS.discard(done)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def recover(self):
        async with self._lock() as acquired:
            if not acquired:
                return
            operation = await asyncio.to_thread(self.store.latest)
            if (operation is None or operation.get("progress", {}).get("completed")
                    or not (operation["header"]["account_close_enabled"] or operation["progress"].get("confirmed"))):
                return
            await self._resume(operation, idempotent=True, recovering=True)

    async def _ensure_closed_lanes(self, reason, owner):
        lanes = await asyncio.to_thread(read_live_settings, self.session_factory)
        if not lanes or any(lanes.lanes.values()):
            return await asyncio.to_thread(self._close_lanes, reason, owner, self.session_factory)
        return lanes.lanes

    async def _start(self, owner, reason):
        operation = await asyncio.to_thread(self.store.latest)
        if operation and operation.get("progress", {}).get("completed"):
            # Duplicate confirmation of a completed stop is harmless. A new
            # exposure or job requires a fresh operator-confirmed operation.
            links = operation["links"]
            try:
                remainder = await self._remainder(links[-1]["account_id"] if links else None)
                targets = await asyncio.to_thread(self._target_manifest)
                flat = not (remainder["positions"] or remainder["orders"] or remainder["unsettled"])
            except Exception:
                flat = False
            if flat and await asyncio.to_thread(self._jobs_stopped) and not any(
                target["execution_environment"] == "paper" for target in targets
            ):
                closed = await self._ensure_closed_lanes(operation["header"]["reason"], owner)
                await asyncio.to_thread(self.store.checkpoint, operation, {"lanes_closed": closed})
                return {**await asyncio.to_thread(self.latest), "idempotent": True}
            operation = None
        idempotent = operation is not None
        if operation is None:
            # Persist the command even if a strategy exposure read is unavailable.
            try:
                targets = await asyncio.to_thread(self._target_manifest)
            except Exception:
                logger.exception("Kill switch target report unavailable")
                targets = []
            await asyncio.to_thread(
                self.store.record, operation_id=str(uuid.uuid4()), actor_id=owner, reason=reason,
                confirm=KILL_SWITCH_CONFIRM, targets=targets, created_at=self._clock(),
            )
            operation = await asyncio.to_thread(self.store.latest)
        return await self._resume(operation, idempotent=idempotent)

    async def _remainder(self, account):
        if self.account_close is None:
            raise KillSwitchRefusal("ACCOUNT_CLOSE_UNAVAILABLE")
        fresh = await self.account_close.live_remainder(account)
        # Journal/display only the broker fields the operator needs.
        return {"positions": fresh["positions"], "unsettled": fresh.get("unsettled", False),
                "orders": [{"symbol": row["tradingsymbol"], "order_id": row["order_id"], "status": row["status"]}
                           for row in fresh["orders"]]}

    async def _resume(self, operation, *, idempotent, recovering=False):
        header = operation["header"]
        owner, reason = header["actor_id"], header["reason"]
        if not header["account_close_enabled"] and not operation["progress"].get("confirmed"):
            # A new owner confirmation can resume a record written by the
            # pre-A1 switch, which never included manual account positions.
            await asyncio.to_thread(self.store.checkpoint, operation, {"confirmed": True})
        closed = await self._ensure_closed_lanes(reason, owner)
        if set(closed) != set(LIVE_LANE_KEYS) or any(closed.values()):
            raise KillSwitchRefusal("LIVE_LANES_NOT_CLOSED")
        await asyncio.to_thread(self.store.checkpoint, operation, {"lanes_closed": closed})
        jobs = {row.get("job_id") or row["strategy_id"]: row for row in operation["progress"].get("jobs", [])}
        try:
            strategies = await asyncio.to_thread(self._all_strategies)
            outcomes = await asyncio.to_thread(self._stop_jobs, strategies, actor=owner)
        except Exception as exc:
            logger.exception("Kill switch could not stop jobs")
            outcomes = [{"strategy_id": "", "outcome": "unreadable", "error": type(exc).__name__}]
        jobs.update({row.get("job_id") or row["strategy_id"]: row for row in outcomes})
        await asyncio.to_thread(self.store.checkpoint, operation, {"jobs": list(jobs.values())})

        try:
            close = await self._close_account(operation, recovering)
        except Exception as exc:
            logger.exception("Kill switch live close could not advance")
            await asyncio.to_thread(self.store.checkpoint, operation,
                                    {"live_verified": False, "live_error": str(getattr(exc, "detail", type(exc).__name__))})
            close = await asyncio.to_thread(self._live_status, operation)

        try:
            current_targets = await asyncio.to_thread(self._target_manifest)
            known = {(row["strategy_id"], row["account_id"], row["execution_environment"])
                     for row in operation["targets"]}
            extra = [row for row in current_targets
                     if (row["strategy_id"], row["account_id"], row["execution_environment"]) not in known]
            if extra:
                await asyncio.to_thread(self.store.add_targets, header["operation_id"], extra)
                operation["targets"].extend(extra)
            paper_coverage_unknown = False
        except Exception:
            logger.exception("Kill switch could not verify the current paper targets")
            paper_coverage_unknown = True
        await asyncio.to_thread(self.store.checkpoint, operation, {"paper_coverage_unknown": paper_coverage_unknown})
        reports = []
        for target in operation["targets"]:
            if target["execution_environment"] == "paper":
                reports.append(await self._run(target, owner, reason))
        reports.extend(row for row in await asyncio.to_thread(self._target_progress, operation, close)
                       if row["execution_environment"] == "live")
        result = await asyncio.to_thread(self._snapshot, operation, reports, idempotent=idempotent, close=close)
        paper_blocked = [row for row in reports if row["execution_environment"] == "paper"
                         and row["status"] == STATUS_BLOCKED]
        if paper_blocked and not operation["progress"].get("paper_blocked_alert"):
            await asyncio.to_thread(self.store.checkpoint, operation, {"paper_blocked_alert": True})
            alert_owner_nowait(
                key=f"killswitch:{header['operation_id']}:paper", title="Kill switch paper Flatten blocked",
                message="Paper books still need attention for strategies "
                        + ", ".join(row["strategy_id"] for row in paper_blocked[:10]) + ".",
            )
        if result["status"] == STATUS_COMPLETE:
            await asyncio.to_thread(self.store.checkpoint, operation, {"completed": True})
        return result

    async def _close_account(self, operation, recovering):
        if self.account_close is None:
            raise KillSwitchRefusal("ACCOUNT_CLOSE_UNAVAILABLE")
        header = operation["header"]
        links = operation.setdefault("links", [])
        account = links[-1]["account_id"] if links else None
        close = await asyncio.to_thread(self._live_status, operation)
        if links and close is None:
            raise KillSwitchRefusal("ACCOUNT_CLOSE_LINK_UNREADABLE")
        if close and close["state"] in {"open", "working"}:
            close = await self.account_close.continue_internal(close["operation_id"], recovering=recovering)
        old_day = datetime.fromisoformat(header["created_at"]).astimezone(IST).date() != self._clock().astimezone(IST).date()
        while True:
            if close:
                if close["state"] in {"open", "working"} or any(row["state"] == "uncertain" for row in close["rows"]):
                    await asyncio.to_thread(self.store.checkpoint, operation, {"live_error": None, "live_verified": False})
                    return close
                fresh = await self._remainder(account)
                has_work = bool(fresh["positions"] or fresh["orders"])
                verified = close["complete"] and not has_work and not fresh["unsettled"]
                await asyncio.to_thread(self.store.checkpoint, operation,
                                        {"live_error": None, "live_verified": verified, "remainder": fresh})
                if verified or fresh["unsettled"]:
                    return close
                market_closed = any(row.get("reason_code") == "MARKET_CLOSED" for row in close["rows"])
                if market_closed and has_work and (recovering or not await self.account_close.market_reopened(close["rows"])):
                    await asyncio.to_thread(self._alert_blocked, operation, close, market_closed=True)
                    return close
                if len(links) >= MAX_ACCOUNT_CLOSES:
                    await asyncio.to_thread(self.store.checkpoint, operation, {"live_error": "ACCOUNT_CLOSE_ATTEMPT_LIMIT"})
                    await asyncio.to_thread(self._alert_blocked, operation, close)
                    return close
            if recovering and old_day:
                return close
            # The link is inserted inside the account-close manifest transaction.
            link = partial(self.store.link_close, header["operation_id"], len(links) + 1)
            close = await self.account_close.start_internal(header["actor_id"], header["reason"],
                                                            link=link, expected_account=account)
            account = close["account_id"]
            links.append({"operation_id": close["operation_id"], "account_id": account})
            if any(row.get("reason_code") == "MARKET_CLOSED" for row in close["rows"]):
                fresh = await self._remainder(account)
                await asyncio.to_thread(self.store.checkpoint, operation,
                                        {"live_error": None, "live_verified": False, "remainder": fresh})
                await asyncio.to_thread(self._alert_blocked, operation, close, market_closed=True)
                return close
