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
from sqlalchemy import or_, select

from backend.broker_api.orders.admission import has_open_claims
from backend.broker_api.orders.writer import IDEMPOTENCY_PROCESSING_TTL_SECONDS
from backend.api.services.owner_actions import (
    LIVE_UNRESOLVED_STATES,
    OwnerActionRefusal,
    _job_stop_view,
    owner_action_scope,
)
from backend.execution.reduction.executor import ReductionBlocked
from backend.execution.reduction.recovery import lock_operation
from backend.platform.owner_alerts import alert_owner_nowait
from backend.platform.settings import LIVE_LANE_KEYS, owner_lane_change, read_live_settings, update_live_settings
from backend.strategies.attribution_models import (
    OrderRequestStep,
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
POST_WAIT_SECONDS = 10
_OWNER_CLOSE_REASONS = {
    "ACCOUNT_NOT_RECONCILED", "ACCOUNT_CLOSE_UNAVAILABLE", "ACCOUNT_CLOSE_LINK_UNREADABLE",
    "BROKER_OUTCOME_UNKNOWN", "INSTRUMENT_METADATA_MISSING", "KITE_SESSION_UNAVAILABLE",
    "KITE_SESSION_INVALID", "STRATEGY_BOOK_UNAVAILABLE", "UNKNOWN_HEDGE", "UNKNOWN_ORDER_STATUS",
    "SUB_LOT", "CNC_NEGATIVE_IS_HOLDING_SALE", "EXCHANGE_NOT_SUPPORTED",
}
#: The header row's ``strategy_id``. Empty on purpose: the header is a
#: platform-scoped record, and no real strategy id equals the empty string.
KILL_SWITCH_HEADER_STRATEGY = ""

STATUS_COMPLETE = "complete"
STATUS_IN_PROGRESS = "in_progress"
STATUS_BLOCKED = "blocked"

#: The hosted job statuses this action stops.
ACTIVE_JOB_STATUSES = ("queued", "starting", "running")
# A send that passed its lease check reaches Kite within the write-claim window
# or never; past it, an expired-lease job with no open claim cannot send.
DEAD_LEASE_GRACE_S = IDEMPOTENCY_PROCESSING_TTL_SECONDS + 30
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


def _started_at(operation):
    started = datetime.fromisoformat(operation["header"]["created_at"])
    return started if started.tzinfo is not None else started.replace(tzinfo=timezone.utc)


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
                OrderRequestStep.strategy_id,
                OrderRequestStep.account_id,
                OrderRequestStep.execution_environment,
            )
            .where(
                OrderRequestStep.strategy_id.in_(wanted),
                OrderRequestStep.execution_environment == "live",
                OrderRequestStep.state.in_(sorted(LIVE_UNRESOLVED_STATES)),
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
                    StrategyProposalJournal.reason_code == KILL_SWITCH_REASON_CODE,
                    StrategyProposalJournal.strategy_id == KILL_SWITCH_HEADER_STRATEGY,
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
                "progress": {}, **checkpoint}

    def owner_override(self, operation, db=None):
        since = _started_at(operation)
        if db is not None:
            return owner_lane_change(db, since)
        with self.session_factory() as session:
            return owner_lane_change(session, since)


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

    def _default_close_lanes(self, reason, actor, session_factory, *, on_write) -> Dict[str, bool]:
        settings = update_live_settings(
            {lane: False for lane in LIVE_LANE_KEYS},
            actor_id=f"kill-switch:{actor}",
            reason=str(reason or ""),
            session_factory=session_factory,
            on_write=on_write,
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

    def _unproven_jobs(
        self, known: Mapping[Any, Mapping[str, Any]], outcomes: Sequence[Mapping[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Jobs whose stop is not PROVEN, by the rule Flatten uses.

        A launched job is unproven until the supervisor confirms process cleanup;
        an unreadable ledger or a failed stop request is unproven too. Every job
        stopped by this operation, plus any job active right now, is re-read.
        """
        waiting = [
            {"strategy_id": str(row.get("strategy_id") or ""), "job_id": row.get("job_id"),
             "state": str(row.get("outcome"))}
            for row in outcomes if not row.get("job_id") or row.get("outcome") == "failed"
        ]
        ids = {str(row["job_id"]) for row in known.values() if row.get("job_id")}
        try:
            with self.session_factory() as db:
                rows = db.execute(select(StrategyJob).where(
                    or_(StrategyJob.id.in_(ids), StrategyJob.status.in_(ACTIVE_JOB_STATUSES))
                )).scalars().all()
                views = [(str(getattr(job, "strategy_id", "") or ""), _job_stop_view(job)) for job in rows]
                dead = {str(job.id): self._dead_lease_reason(db, job) for job in rows}
        except Exception as exc:  # noqa: BLE001 - an unreadable ledger is unproven
            return [{"strategy_id": "", "job_id": None, "state": "unreadable", "error": type(exc).__name__}]
        seen = {row["job_id"] for row in waiting}
        waiting.extend({"strategy_id": strategy_id, "job_id": view["job_id"],
                        "state": dead.get(view["job_id"]) or view["state"]}
                       for strategy_id, view in views
                       if not view["proven_stopped"] and dead.get(view["job_id"]) != "lease_expired"
                       and view["job_id"] not in seen)
        return waiting

    @staticmethod
    def _dead_lease_reason(db, job) -> Optional[str]:
        """``lease_expired`` when a stop-requested job can no longer send orders.

        Every order path needs an unexpired lease when it is requested, and a
        request that passed that check sends within the Kite write-claim window
        or not at all. So a job whose lease ended more than that window ago, on
        an account with no open write claim, cannot reach Kite again, even when
        its supervisor never confirmed process cleanup (for example after a
        finance-app restart fenced it).
        """
        if str(getattr(job, "status", "") or "") not in ACTIVE_JOB_STATUSES:
            return None
        requested = (getattr(job, "stop_requested_at", None) is not None
                     or str(getattr(job, "desired_state", "") or "") == "stopped")
        lease_until = getattr(job, "lease_until", None)
        if not requested or lease_until is None:
            return None
        if lease_until.tzinfo is None:
            lease_until = lease_until.replace(tzinfo=timezone.utc)
        if (datetime.now(timezone.utc) - lease_until).total_seconds() <= DEAD_LEASE_GRACE_S:
            return None
        account = str(getattr(job, "account_scope", "") or "")
        try:
            open_claim = not account or has_open_claims(db, account)
        except Exception:  # noqa: BLE001 - unreadable claims are never proof
            logger.exception("Kill switch could not read write claims for job %s", getattr(job, "id", ""))
            return "write_claim_unreadable"
        return "write_claim_open" if open_claim else "lease_expired"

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
        live_state = progress.get("live_state")
        if live_state and live_state not in {"active", "complete"}:
            return STATUS_BLOCKED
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
        if saved.get("waiting_on_jobs"):
            statuses.add(STATUS_IN_PROGRESS)
        if not saved.get("completed") and not self._jobs_stopped():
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
            "strategies": progress, "jobs": saved.get("jobs", []),
            "waiting_on_jobs": saved.get("waiting_on_jobs", []), "lanes_closed": saved.get("lanes_closed"),
            "live_state": saved.get("live_state", "active"), "ended_by_owner": saved.get("ended_by_owner"),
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

        loop = asyncio.get_running_loop()
        deadline = loop.time() + POST_WAIT_SECONDS
        accepted = {}

        async def locked():
            if _start_lock().locked():
                result = await asyncio.to_thread(self.latest)
                if result is not None:
                    return {**result, "idempotent": True}
                raise KillSwitchRefusal("KILL_SWITCH_START_IN_PROGRESS")
            async with self._lock() as acquired:
                if acquired:
                    return await self._start(owner, reason, accepted)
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
        # Leave a small portion of the budget for a read-only progress snapshot.
        done, _ = await asyncio.wait((task,), timeout=max(0, POST_WAIT_SECONDS - 0.2))
        if done:
            return task.result()
        try:
            result = await asyncio.wait_for(asyncio.to_thread(self.latest), max(0, deadline - loop.time()))
        except TimeoutError:
            result = None
        if task.done():
            return task.result()
        if not accepted and result is None:
            raise KillSwitchRefusal("KILL_SWITCH_START_IN_PROGRESS", status_code=503)
        return {**(result or accepted), "status": STATUS_IN_PROGRESS}

    async def recover(self):
        if _start_lock().locked():
            return
        async with self._lock() as acquired:
            if not acquired:
                return
            operation = await asyncio.to_thread(self.store.latest)
            if operation is None or not (operation["header"]["account_close_enabled"]
                                         or operation["progress"].get("confirmed")):
                return
            if await self._check_final(operation, inspect_link=True):
                if self._paper_pending(operation):
                    await self._finish_operation(operation, idempotent=True)
                else:
                    await self._release_live_close(operation)
            else:
                await self._resume(operation, idempotent=True, recovering=True)

    async def _ensure_closed_lanes(self, operation):
        lanes = await asyncio.to_thread(read_live_settings, self.session_factory)
        if not lanes or any(lanes.lanes.values()):
            def check_owner(db):
                if self.store.owner_override(operation, db):
                    raise KillSwitchRefusal("KILL_SWITCH_ENDED_BY_OWNER")

            header = operation["header"]
            return await asyncio.to_thread(self._close_lanes, header["reason"], header["actor_id"],
                                           self.session_factory, on_write=check_owner)
        return lanes.lanes

    async def _start(self, owner, reason, accepted):
        operation = await asyncio.to_thread(self.store.latest)
        if operation and await self._check_final(operation, inspect_link=True):
            await self._release_live_close(operation)
            operation = None
        idempotent = operation is not None
        if operation is None:
            # Persist confirmation before any slow exposure discovery.
            await asyncio.to_thread(
                self.store.record, operation_id=str(uuid.uuid4()), actor_id=owner, reason=reason,
                confirm=KILL_SWITCH_CONFIRM, targets=[], created_at=self._clock(),
            )
            operation = await asyncio.to_thread(self.store.latest)
        accepted.update(operation["header"], idempotent=idempotent)
        return await self._resume(operation, idempotent=idempotent)

    def _same_day(self, operation):
        return _started_at(operation).astimezone(IST).date() == self._clock().astimezone(IST).date()

    async def _check_final(self, operation, *, inspect_link=False):
        progress = operation["progress"]
        state = progress.get("live_state")
        if state == "ended_by_owner":
            return True
        override = await asyncio.to_thread(self.store.owner_override, operation)
        if override:
            await asyncio.to_thread(self.store.checkpoint, operation,
                                    {"live_state": "ended_by_owner", "ended_by_owner": override})
            return True
        if state and state != "active":
            return True
        close = await asyncio.to_thread(self._live_status, operation) if inspect_link and operation["links"] else None
        if progress.get("live_verified") or progress.get("completed"):
            final = "complete"
        elif progress.get("live_error") == "ACCOUNT_CLOSE_ATTEMPT_LIMIT":
            final = "attempt_limit"
        elif progress.get("market_closed_alert") or (close and self._market_closed(close)):
            final = "market_closed"
        elif not self._same_day(operation):
            final = "day_changed"
        elif close and self._close_needs_owner(close):
            final = "owner_action_required"
        else:
            return False
        await asyncio.to_thread(self.store.checkpoint, operation, {"live_state": final})
        if final == "market_closed" and close:
            await asyncio.to_thread(self._alert_blocked, operation, close, market_closed=True)
        return True

    async def _release_live_close(self, operation):
        close = await asyncio.to_thread(self._live_status, operation)
        if close and close["state"] in {"open", "working"}:
            await self.account_close.retire_internal(close["operation_id"])
            return await asyncio.to_thread(self._live_status, operation)
        return close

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
        owner = header["actor_id"]
        if not header["account_close_enabled"] and not operation["progress"].get("confirmed"):
            # A new owner confirmation can resume a record written by the
            # pre-A1 switch, which never included manual account positions.
            await asyncio.to_thread(self.store.checkpoint, operation, {"confirmed": True})
        try:
            closed = await self._ensure_closed_lanes(operation)
        except KillSwitchRefusal:
            if await self._check_final(operation):
                return await self._finish_operation(operation, idempotent=idempotent)
            raise
        if await self._check_final(operation):
            return await self._finish_operation(operation, idempotent=idempotent)
        if set(closed) != set(LIVE_LANE_KEYS) or any(closed.values()):
            raise KillSwitchRefusal("LIVE_LANES_NOT_CLOSED")
        await asyncio.to_thread(self.store.checkpoint, operation, {"lanes_closed": closed})
        from backend.options.execution.entry_abort import fence_live_entries_for_kill_switch

        await asyncio.to_thread(fence_live_entries_for_kill_switch, self.session_factory)
        jobs = {row.get("job_id") or row["strategy_id"]: row for row in operation["progress"].get("jobs", [])}
        try:
            strategies = await asyncio.to_thread(self._all_strategies)
            outcomes = await asyncio.to_thread(self._stop_jobs, strategies, actor=owner)
        except Exception as exc:
            logger.exception("Kill switch could not stop jobs")
            outcomes = [{"strategy_id": "", "outcome": "unreadable", "error": type(exc).__name__}]
        jobs = {key: row for key, row in jobs.items() if row.get("job_id")}
        jobs.update({row.get("job_id") or row["strategy_id"]: row for row in outcomes})
        await asyncio.to_thread(self.store.checkpoint, operation, {"jobs": list(jobs.values())})
        # The live close must not start until every job is proven stopped. Until
        # then the operation waits in this named state; the recovery loop retries.
        waiting = await asyncio.to_thread(self._unproven_jobs, jobs, outcomes)
        await asyncio.to_thread(self.store.checkpoint, operation, {"waiting_on_jobs": waiting})
        if waiting:
            close = await asyncio.to_thread(self._live_status, operation)
            reports = await asyncio.to_thread(self._target_progress, operation, close)
            return await asyncio.to_thread(self._snapshot, operation, reports, idempotent=idempotent, close=close)

        try:
            close = await self._close_account(operation, recovering)
        except Exception as exc:
            logger.exception("Kill switch live close could not advance")
            error = str(exc) if isinstance(exc, (ReductionBlocked, KillSwitchRefusal)) else str(
                getattr(exc, "detail", type(exc).__name__)
            )
            await asyncio.to_thread(self.store.checkpoint, operation, {
                "live_verified": False, "live_error": error,
                "live_state": "owner_action_required" if error in _OWNER_CLOSE_REASONS else "active",
            })
            close = await asyncio.to_thread(self._live_status, operation)

        if await self._check_final(operation):
            return await self._finish_operation(operation, idempotent=idempotent)
        reports = await asyncio.to_thread(self._target_progress, operation, close)
        return await asyncio.to_thread(self._snapshot, operation, reports, idempotent=idempotent, close=close)

    def _paper_pending(self, operation):
        progress = operation["progress"]
        return (self._same_day(operation) and not (progress.get("paper_finished") or progress.get("completed"))
                and progress["live_state"] not in {"day_changed", "ended_by_owner"})

    async def _finish_operation(self, operation, *, idempotent):
        close = await self._release_live_close(operation)
        if not self._paper_pending(operation):
            reports = await asyncio.to_thread(self._target_progress, operation, close)
            return await asyncio.to_thread(self._snapshot, operation, reports, idempotent=idempotent, close=close)

        header = operation["header"]
        owner, reason = header["actor_id"], header["reason"]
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
        attempted = set(operation["progress"].get("paper_attempted", []))
        for target in operation["targets"]:
            if target["execution_environment"] == "paper":
                key = f"{target['strategy_id']}:{target['account_id']}"
                if key in attempted:
                    seen = await asyncio.to_thread(self._progress, target)
                    # A crash between the checkpoint and the Flatten leaves the key
                    # attempted with no operation, or one still running: resume it.
                    if seen["operation_id"] and seen["status"] != STATUS_IN_PROGRESS:
                        reports.append(seen)
                        continue
                    if not self._same_day(operation) or await asyncio.to_thread(self.store.owner_override, operation):
                        break
                    reports.append(await self._run(target, owner, reason))
                    continue
                if not self._same_day(operation) or await asyncio.to_thread(self.store.owner_override, operation):
                    break
                # Resume unattempted books after a crash. A book already handed
                # to Flatten keeps its recorded outcome for the owner to review.
                attempted.add(key)
                await asyncio.to_thread(self.store.checkpoint, operation, {"paper_attempted": sorted(attempted)})
                reports.append(await self._run(target, owner, reason))
        reported = {(row["strategy_id"], row["account_id"], row["execution_environment"]) for row in reports}
        reports.extend(row for row in await asyncio.to_thread(self._target_progress, operation, close)
                       if (row["strategy_id"], row["account_id"], row["execution_environment"]) not in reported)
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
        await asyncio.to_thread(self.store.checkpoint, operation, {
            "paper_finished": True, "completed": result["status"] == STATUS_COMPLETE,
        })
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
        if await self._check_final(operation):
            return close
        if close and close["state"] in {"open", "working"} and not self._close_needs_owner(close):
            close = await self.account_close.continue_internal(close["operation_id"], recovering=recovering)
        while True:
            if await self._check_final(operation):
                return close
            if close:
                if self._market_closed(close):
                    await asyncio.to_thread(self.store.checkpoint, operation, {"live_state": "market_closed"})
                    await asyncio.to_thread(self._alert_blocked, operation, close, market_closed=True)
                    return close
                if self._close_needs_owner(close):
                    await asyncio.to_thread(self.store.checkpoint, operation, {"live_state": "owner_action_required"})
                    return close
                if close["state"] in {"open", "working"}:
                    await asyncio.to_thread(self.store.checkpoint, operation, {"live_error": None, "live_verified": False})
                    return close
                fresh = await self._remainder(account)
                verified = close["complete"] and not (fresh["positions"] or fresh["orders"] or fresh["unsettled"])
                await asyncio.to_thread(self.store.checkpoint, operation,
                                        {"live_error": None, "live_verified": verified, "remainder": fresh,
                                         "live_state": "complete" if verified else "active"})
                if verified:
                    return close
                if fresh["unsettled"]:
                    await asyncio.to_thread(self.store.checkpoint, operation, {"live_state": "owner_action_required"})
                    return close
                if len(links) >= MAX_ACCOUNT_CLOSES:
                    await asyncio.to_thread(self.store.checkpoint, operation, {
                        "live_state": "attempt_limit", "live_error": "ACCOUNT_CLOSE_ATTEMPT_LIMIT",
                    })
                    await asyncio.to_thread(self._alert_blocked, operation, close)
                    return close
            # The link is inserted inside the account-close manifest transaction.
            link = partial(self.store.link_close, header["operation_id"], len(links) + 1)
            close = await self.account_close.start_internal(header["actor_id"], header["reason"],
                                                            link=link, expected_account=account)
            account = close["account_id"]
            links.append({"operation_id": close["operation_id"], "account_id": account})

    @staticmethod
    def _market_closed(close):
        return any(row.get("reason_code") == "MARKET_CLOSED" for row in close["rows"])

    @staticmethod
    def _close_needs_owner(close):
        if close.get("reason_code") in _OWNER_CLOSE_REASONS or close.get("awaiting_settlement") or any(
            row["state"] == "uncertain" or row.get("reason_code") == "BROKER_OUTCOME_UNKNOWN" for row in close["rows"]
        ):
            return True
        remaining = [row for row in close["rows"] if row["state"] not in {"closed", "noop"}]
        return bool(remaining and all(row.get("reason_code") in _OWNER_CLOSE_REASONS for row in remaining))
