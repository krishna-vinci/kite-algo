"""Read-only owner API for a strategy's option runs (B2.6a).

Three GET routes and no mutation:

* ``GET /api/strategies/{strategy_id}/option-runs`` - the strategy's own option
  runs for its derived ``(account, environment)`` scope, with an explicit
  coverage verdict so an incomplete read is never rendered as "no structures".
* ``GET /api/strategies/{strategy_id}/option-runs/{option_run_id}`` - the same
  run object plus its binding edges, frozen policies, named refusals, and the
  greeks / P&L this phase can honestly answer.
* ``GET .../option-runs/{option_run_id}/insight`` - the run's recent P&L change
  from recorded marks, and its current greeks. Read on demand.

What this router deliberately does NOT do:

* It never takes the owning account or environment from the caller. The account
  is the canonical strategy's own ``account_scope`` and the environment is the
  strategy's own default execution mode (an explicit ``environment`` query is
  validated and can only narrow, never widen, the read).
* It does not re-derive run state. The run set comes from the platform's own
  scope-derived discovery (``OwnedWorkSnapshotService.option_runs_for_scope``),
  a leg's open quantity from the durable run's own confirmed fills
  (``StagedStructureExit.own_open_by_leg``), and refusals from the durable
  execution-request rows. Nothing here places an order or moves a run.
* It reports a value it cannot prove as ``null`` plus a named reason - never as
  a zero, an empty list, or an invented aggregate.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Mapping, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select

from backend.api.routers.strategies import require_strategy_owner
from backend.api.schemas.strategy_option_runs import (
    OptionBackupProtectionResponse,
    OptionRunDetailResponse,
    OptionRunEdgeResponse,
    OptionRunFrozenResponse,
    OptionRunGreeksResponse,
    OptionRunInsightResponse,
    OptionRunLegResponse,
    OptionRunListResponse,
    OptionRunPnlResponse,
    OptionRunRefusalResponse,
    OptionRunResponse,
    OptionRunTrailingResponse,
)
from backend.api.services.hosted_strategy_authz import authorize_account_scope
from backend.api.services.option_run_change import recent_change
from backend.options.api.market_router import get_options_session_manager
from backend.options.execution.plan_binding import _leg_identity, _run_leg_identity
from backend.options.execution.repair import REPAIRABLE_RUN_STATUSES
from backend.options.market.greeks import aggregate_run_greeks
from backend.options.market.service import OptionsMarketService
from backend.strategies.attribution import EXECUTION_ENVIRONMENTS
from backend.strategies.attribution_models import StrategyPlan, StrategyPlanOptionRun
from backend.strategies.repository import SqlAlchemyStrategyRepository

router = APIRouter(prefix="/strategies", tags=["Hosted strategies (operator)"])

logger = logging.getLogger(__name__)

__all__ = ["router"]

#: Coverage vocabulary. ``unknown`` means the list is NOT complete.
COVERAGE_KNOWN = "known"
COVERAGE_UNKNOWN = "unknown"

#: Named reasons a derived value is unavailable. "no_reusable_read" is the
#: honest answer when the platform has no read that already computes the value
#: for an option run; the route refuses to invent one.
NO_REUSABLE_READ = "no_reusable_read"
OPTION_RUN_UNREADABLE = "option_run_unreadable"
#: Run-level greeks specific reasons - see ``_greeks``.
NO_OPEN_LEGS = "no_open_legs"
NO_OPTION_SESSION = "no_option_session"
OPTION_GREEKS_STALE = "option_greeks_stale"
OPTION_GREEKS_MISSING = "option_greeks_missing"
#: A per-contract Greek older than this is refused, never averaged in stale.
GREEKS_MAX_AGE_SECONDS = 10.0

#: A leg's own state, derived from the run's own confirmed fills first.
LEG_OPEN = "open"
LEG_PENDING = "pending"
LEG_FAILED = "failed"
LEG_FLAT = "flat"

#: The statuses the governed repair path can act on. Imported, not restated, so
#: this read can never disagree with the repair route about what "repairable"
#: means.
REPAIRABLE_STATUSES = frozenset(str(value) for value in REPAIRABLE_RUN_STATUSES)

#: The refusal window: the detail response carries at most this many, newest
#: first, scanned from a bounded slice of the strategy's recent requests.
REFUSAL_LIMIT = 20
REFUSAL_SCAN_LIMIT = 200


def _option_runs_db(request: Request):
    """Sessionmaker for the hosted-strategy tables (injectable for tests)."""
    factory = getattr(request.app.state, "strategies_session_factory", None)
    if factory is not None:
        return factory
    from backend.app.database import SessionLocal

    return SessionLocal


def _repository(
    request: Request, session_factory: Any = Depends(_option_runs_db)
) -> SqlAlchemyStrategyRepository:
    return SqlAlchemyStrategyRepository(session_factory)


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _owner_row_out(row: Mapping[str, Any]) -> Dict[str, Any]:
    """A readable protection-owner row as the §5 contract's five fields.

    A row that is present but cannot be READ in full is reported as
    ``{"state": "unknown"}`` rather than with nulls an owner could mistake for a
    real (empty) owner: an unreadable owner means new exposure is blocked, so the
    response has to say so.
    """
    state = str(row.get("state") or "")
    epoch = _as_int(row.get("owner_epoch"))
    policy_version = str(row.get("policy_version") or "")
    action_state = str(row.get("action_state") or "")
    if not state or epoch is None or not policy_version or not action_state:
        return {"state": "unknown"}
    owner_run_id = row.get("owner_run_id")
    return {
        "owner_run_id": None if owner_run_id in (None, "") else str(owner_run_id),
        "owner_epoch": epoch,
        "state": state,
        "policy_version": policy_version,
        "action_state": action_state,
    }


def _owned_strategy(repo: SqlAlchemyStrategyRepository, owner: str, strategy_id: str):
    row = repo.get_strategy(owner, strategy_id)
    if row is None:
        # Foreign and missing are indistinguishable on purpose.
        raise HTTPException(status_code=404, detail="Strategy not found")
    return row


def _environment_for(hosted: Any, requested: Optional[str]) -> str:
    """The environment for this read, derived from the strategy itself.

    An explicit ``environment`` is validated and honoured; omitted, the
    strategy's own default execution mode decides. Both use the same vocabulary
    (``live`` / ``paper`` / ``dry_run``), so the read can never be widened to a
    scope the strategy does not act in.
    """
    wanted = str(requested or "").strip().lower()
    if wanted:
        if wanted not in EXECUTION_ENVIRONMENTS:
            raise HTTPException(
                status_code=422,
                detail=f"environment must be one of {', '.join(EXECUTION_ENVIRONMENTS)}",
            )
        return wanted
    mode = str(getattr(hosted, "default_execution_mode", "") or "").strip().lower()
    return mode if mode in EXECUTION_ENVIRONMENTS else "live"


def _option_run_scope(
    repo: SqlAlchemyStrategyRepository,
    owner: str,
    strategy_id: str,
    requested_environment: Optional[str],
) -> tuple:
    """The strategy's own ``(account_id, environment)``, never a caller's claim."""
    hosted = _owned_strategy(repo, owner, strategy_id)
    canonical = repo.get_canonical_strategy(owner, strategy_id) or hosted
    account_id = str(
        getattr(canonical, "account_scope", "")
        or getattr(hosted, "default_account_scope", "")
    ).strip()
    if not account_id:
        raise HTTPException(status_code=404, detail="Strategy not found")
    authorize_account_scope(account_id)
    return account_id, _environment_for(hosted, requested_environment)


def _snapshot_service(request: Request, session_factory: Any):
    injected = getattr(request.app.state, "owned_work_snapshot_service", None)
    if injected is not None:
        return injected
    from backend.strategies.execution_snapshot import OwnedWorkSnapshotService

    return OwnedWorkSnapshotService(session_factory=session_factory)


def _run_store(request: Request, session_factory: Any):
    """The durable option-run store the own-fill evidence is read through."""
    injected = getattr(request.app.state, "option_run_store", None)
    if injected is not None:
        return injected
    from backend.options.execution.durable_store import DurableOptionRunStore

    return DurableOptionRunStore(session_factory=session_factory)


def _protection_owner_store(request: Request, session_factory: Any):
    """The durable protection-owner store (B2.4) this read resolves owners from.

    A run's protection owner is what decides whether a staged exit may release a
    hedge, so it is read through the SAME store the ownership rule writes: the
    read and the rule cannot disagree about who owns the run.
    """
    injected = getattr(request.app.state, "option_protection_owner_store", None)
    if injected is not None:
        return injected
    from backend.options.protection.ownership import OptionProtectionOwnerStore

    return OptionProtectionOwnerStore(session_factory=session_factory)


def _plan_order(plan: Any) -> tuple:
    """A stable "newest first" key for a plan row.

    Compared as text so a naive/aware timestamp mix (SQLite vs PostgreSQL) can
    never raise here: ISO-8601 strings sort chronologically.
    """
    return (
        str(getattr(plan, "created_at", None) or ""),
        str(getattr(plan, "plan_id", "")),
    )


class _RunReads:
    """Lazy, cached reads of the evidence the run list needs per run."""

    def __init__(
        self, session_factory: Any, run_store: Any, owner_store: Any = None
    ) -> None:
        self._session_factory = session_factory
        self._run_store = run_store
        self._owner_store = owner_store
        self._plans_by_run: Dict[str, List[Any]] = {}
        self._runs: Dict[str, Any] = {}
        self._own_open: Dict[str, Optional[Dict[str, int]]] = {}
        self._owners: Dict[str, Optional[Dict[str, Any]]] = {}
        self._owner_rows: Dict[str, Dict[str, Any]] = {}

    def plans(self, row: Mapping[str, Any]) -> List[Any]:
        run_id = str(row.get("option_run_id") or "")
        if run_id in self._plans_by_run:
            return self._plans_by_run[run_id]
        plan_ids = [
            str(value) for value in (row.get("plan_ids") or []) if str(value or "")
        ]
        plans: List[Any] = []
        if plan_ids:
            try:
                with self._session_factory() as session:
                    plans = list(
                        session.execute(
                            select(StrategyPlan).where(
                                StrategyPlan.plan_id.in_(plan_ids)
                            )
                        )
                        .scalars()
                        .all()
                    )
            except Exception:  # noqa: BLE001 - an unreadable plan block is not fatal here
                logger.exception(
                    "option_run_plans_read_failed", extra={"option_run_id": run_id}
                )
                plans = []
        self._plans_by_run[run_id] = plans
        return plans

    def _run(self, option_run_id: str) -> Any:
        """The durable run, or ``None`` when it cannot be read.

        ``None`` is "unreadable", never "empty": every caller turns it into a
        named unavailability rather than a zero.
        """
        if option_run_id in self._runs:
            return self._runs[option_run_id]
        try:
            run = self._run_store.get_run(str(option_run_id))
        except Exception:  # noqa: BLE001 - missing and unreadable are both "unknown"
            run = None
        self._runs[option_run_id] = run
        return run

    def own_open(self, option_run_id: str) -> Optional[Dict[str, int]]:
        """Signed open quantity per leg from the run's OWN confirmed fills."""
        if option_run_id in self._own_open:
            return self._own_open[option_run_id]
        from backend.options.protection.staged_exit import StagedStructureExit

        run = self._run(option_run_id)
        value: Optional[Dict[str, int]] = None
        if run is not None:
            try:
                value = dict(StagedStructureExit.own_open_by_leg(run))
            except Exception:  # noqa: BLE001 - unreadable fills are not "flat"
                logger.exception(
                    "option_run_own_fills_read_failed",
                    extra={"option_run_id": option_run_id},
                )
                value = None
        self._own_open[option_run_id] = value
        return value

    def durable_run(self, option_run_id: str) -> Any:
        return self._run(option_run_id)

    def protection_owner(self, option_run_id: str) -> Optional[Dict[str, Any]]:
        """The run's protection owner row, ``None``, or ``{"state": "unknown"}``.

        Three honest answers, and the difference matters: a row is the owner, a
        MISSING row means no protective stage owns the run (neutral), and an
        unreadable store is ``{"state": "unknown"}`` - never ``None``, which the
        UI would render as "no owner" for a run the platform simply cannot read.
        """
        if option_run_id in self._owners:
            return self._owners[option_run_id]
        row: Any = None
        unreadable = self._owner_store is None
        if not unreadable:
            try:
                row = self._owner_store.read(str(option_run_id))
            except Exception:  # noqa: BLE001 - an unreadable row is NOT "no owner"
                logger.exception(
                    "option_run_protection_owner_read_failed",
                    extra={"option_run_id": option_run_id},
                )
                unreadable = True
        if unreadable:
            value: Optional[Dict[str, Any]] = {"state": "unknown"}
        elif not isinstance(row, Mapping):
            value = None
        else:
            self._owner_rows[option_run_id] = dict(row)
            value = _owner_row_out(row)
        self._owners[option_run_id] = value
        return value

    def owner_row(self, option_run_id: str) -> Dict[str, Any]:
        self.protection_owner(option_run_id)
        return self._owner_rows.get(option_run_id, {})


def _source_plan(row: Mapping[str, Any], plans: List[Any]) -> Any:
    """The plan whose frozen legs describe the structure the run HOLDS now.

    The run's held ``structure_digest`` decides it when a plan froze the same
    shape (an adjust rewrites the run's legs and freezes the new digest); the
    originating entry plan is the fallback, and the newest plan the last.
    """
    if not plans:
        return None
    held = str(row.get("structure_digest") or "")
    if held:
        matching = [
            plan
            for plan in plans
            if str(
                (getattr(plan, "resolved_plan", None) or {}).get("structure_digest")
                or ""
            )
            == held
        ]
        if matching:
            return max(matching, key=_plan_order)
    by_id = {str(getattr(plan, "plan_id", "")): plan for plan in plans}
    origin = by_id.get(str(row.get("originating_plan_id") or ""))
    if origin is not None:
        return origin
    return max(plans, key=_plan_order)


def _frozen(row: Mapping[str, Any], plans: List[Any]) -> OptionRunFrozenResponse:
    """The frozen policies/limits, originating plan first and latest as fallback."""
    by_id = {str(getattr(plan, "plan_id", "")): plan for plan in plans}
    ordered = [by_id.get(str(row.get("originating_plan_id") or ""))]
    if plans:
        ordered.append(max(plans, key=_plan_order))

    def pick(field: str) -> Any:
        for plan in ordered:
            if plan is None:
                continue
            resolved = getattr(plan, "resolved_plan", None) or {}
            value = resolved.get(field)
            if value:
                return value
        return None

    policy = pick("protection_policy")
    max_loss = pick("max_loss")
    expiry_policy = pick("expiry_policy")
    return OptionRunFrozenResponse(
        protection_policy=dict(policy) if isinstance(policy, Mapping) else None,
        max_loss=dict(max_loss) if isinstance(max_loss, Mapping) else None,
        expiry_policy=None if expiry_policy in (None, "") else str(expiry_policy),
    )


def _plan_legs(plan: Any) -> List[Dict[str, Any]]:
    if plan is None:
        return []
    resolved = getattr(plan, "resolved_plan", None) or {}
    legs = resolved.get("legs")
    return [dict(leg) for leg in legs] if isinstance(legs, list) else []


def _leg_state(
    leg_id: str,
    own_open: Optional[int],
    *,
    completed: set,
    failed: set,
    pending: set,
) -> str:
    """One leg's state from the run's own evidence, never a guess at "flat"."""
    if own_open is not None and int(own_open) != 0:
        return LEG_OPEN
    if leg_id and leg_id in failed:
        return LEG_FAILED
    if leg_id and leg_id in pending:
        return LEG_PENDING
    if own_open is not None:
        return LEG_FLAT
    # The run's own fills were unreadable: a completed leg reads open and
    # anything else reads pending - "flat" would be a claim without evidence.
    if leg_id and leg_id in completed:
        return LEG_OPEN
    return LEG_PENDING


def _leg_out(
    *,
    leg_id: str,
    run_leg: Mapping[str, Any],
    frozen: Mapping[str, Any],
    own_open: Optional[int],
    completed: set,
    failed: set,
    pending: set,
) -> OptionRunLegResponse:
    role_raw = frozen.get("role")
    role = str(role_raw).strip().lower() if role_raw not in (None, "") else None
    ratio = _as_int(frozen.get("ratio")) or 1
    if ratio <= 0:
        ratio = 1
    quantity = _as_int(run_leg.get("quantity"))
    if quantity is None:
        quantity = _as_int(frozen.get("quantity")) or 0
    return OptionRunLegResponse(
        leg_id=leg_id,
        tradingsymbol=str(
            run_leg.get("tradingsymbol")
            or frozen.get("broker_symbol")
            or frozen.get("tradingsymbol")
            or ""
        ),
        side=str(run_leg.get("transaction_type") or frozen.get("side") or "").upper(),
        role=role,
        ratio=ratio,
        quantity=quantity,
        own_open_quantity=own_open,
        state=_leg_state(
            leg_id, own_open, completed=completed, failed=failed, pending=pending
        ),
    )


def _legs_out(
    row: Mapping[str, Any],
    *,
    plan_legs: List[Dict[str, Any]],
    plan_id: str,
    own_open_by_leg: Optional[Mapping[str, int]],
) -> List[OptionRunLegResponse]:
    """The run's legs: what it holds now, with the frozen leg as coverage.

    The durable run is the authority for which legs exist and how much they
    target; the run's plan supplies ``role`` / ``ratio`` (the durable leg model
    does not carry the coverage role). When the run's own state could not be
    read the frozen legs describe the intended structure and every own quantity
    stays ``None``.
    """
    run_legs = [
        dict(leg) for leg in (row.get("legs") or []) if isinstance(leg, Mapping)
    ]
    completed = {str(value) for value in (row.get("completed_legs") or [])}
    failed = {str(value) for value in (row.get("failed_legs") or [])}
    pending = {str(value) for value in (row.get("pending_legs") or [])}

    frozen_by_identity: Dict[str, Mapping[str, Any]] = {}
    for leg in plan_legs:
        identity = _leg_identity(leg)
        if identity and identity not in frozen_by_identity:
            frozen_by_identity[identity] = leg

    readable_fills = own_open_by_leg is not None
    out: List[OptionRunLegResponse] = []
    if run_legs:
        for index, leg in enumerate(run_legs):
            leg_id = str(
                leg.get("leg_id") or (f"{plan_id}:{index + 1}" if plan_id else "")
            )
            identity = _run_leg_identity(leg)
            out.append(
                _leg_out(
                    leg_id=leg_id,
                    run_leg=leg,
                    frozen=frozen_by_identity.get(identity) or {},
                    own_open=own_open_by_leg.get(leg_id) if readable_fills else None,
                    completed=completed,
                    failed=failed,
                    pending=pending,
                )
            )
        return out
    for index, leg in enumerate(plan_legs):
        leg_id = f"{plan_id}:{index + 1}" if plan_id else f"leg_{index + 1}"
        out.append(
            _leg_out(
                leg_id=leg_id,
                run_leg={},
                frozen=leg,
                own_open=own_open_by_leg.get(leg_id) if readable_fills else None,
                completed=completed,
                failed=failed,
                pending=pending,
            )
        )
    return out


def _run_tag(run: Any, entry_plan: Any) -> Optional[str]:
    tag = (getattr(run, "metadata", None) or {}).get("tag")
    if tag not in ("plan", "intuition"):
        tag = (getattr(entry_plan, "resolved_plan", None) or {}).get("tag")
    return str(tag) if tag in ("plan", "intuition") else None


def _backup_protection(
    run: Any, account_id: str, environment: str, row: Mapping[str, Any],
) -> OptionBackupProtectionResponse:
    """Report recorded evidence without reading Kite or certifying an armed alert."""
    from backend.options.protection.ownership import TERMINAL_RUN_STATUSES

    metadata = getattr(run, "metadata", None)
    unknown = OptionBackupProtectionResponse(state="unverified", reason="inventory_unknown")
    if (row.get("coverage") != "known" or not isinstance(metadata, dict)
            or metadata.get("account_id", account_id) != account_id
            or metadata.get("execution_environment", environment) != environment):
        return unknown
    stops = metadata.get("backup_stops", {})
    if not isinstance(stops, dict):
        return unknown
    if not stops:
        return OptionBackupProtectionResponse(
            state="server_only", reason="kite_unqualified" if environment == "live" else "paper_run",
        )
    now = datetime.now(timezone.utc)

    def observed(value):
        if isinstance(value, str):
            try:
                stamp = datetime.fromisoformat(value)
                if stamp.tzinfo and stamp <= now:
                    return stamp.astimezone(timezone.utc).isoformat()
            except (ValueError, OverflowError):
                pass
        return None

    pending, retired = [], []
    for stop in stops.values():
        if not isinstance(stop, dict) or stop.get("account_id", account_id) != account_id:
            return unknown
        closed = observed(stop.get("verified_retired_at"))
        if stop.get("triggered") or (stop.get("triggered_at") and not closed):
            return OptionBackupProtectionResponse(
                state="triggered", reason="trigger_pending", observed_at=observed(stop.get("triggered_at")),
            )
        if closed:
            retired.append(closed)
        else:
            pending.append(stop)
    if not pending:
        reason = "retired"
        if any(stop.get("triggered_at") for stop in stops.values()):
            # Retiring an alert does not close residual shorts or long hedges.
            if (run.status not in TERMINAL_RUN_STATUSES or row.get("status") != run.status
                    or row.get("protective_exit_unresolved") is not False):
                return OptionBackupProtectionResponse(
                    state="triggered", reason="residual_exit_pending", observed_at=max(retired),
                )
            reason = "trigger_reconciled"
        elif all(stop.get("state") == "not_sent" for stop in stops.values()):
            reason = "not_sent"
        return OptionBackupProtectionResponse(state="server_only", reason=reason, observed_at=max(retired))
    if metadata.get("backup_stop_exit_started") or any(
        stop.get("cancelled") or stop.get("deletion_checked_at") for stop in pending
    ):
        return OptionBackupProtectionResponse(state="retiring", reason="retirement_unconfirmed")
    if len(pending) != 1 or pending[0].get("state") != "armed":
        return unknown
    stamp = observed(pending[0].get("verified_at"))
    overdue = not stamp or (now - datetime.fromisoformat(stamp)).total_seconds() > 60
    return OptionBackupProtectionResponse(
        state="unverified", reason="readback_overdue" if overdue else "broker_unverified", observed_at=stamp,
    )


def _option_run_out(row: Mapping[str, Any], reads: _RunReads, account_id: str, environment: str) -> OptionRunResponse:
    run_id = str(row.get("option_run_id") or "")
    plans = reads.plans(row)
    source = _source_plan(row, plans)
    origin_id = str(row.get("originating_plan_id") or "")
    entry_plan = next((plan for plan in plans if str(plan.plan_id) == origin_id), None)
    if row.get("originating_phase") not in (None, "entry"):
        entry_plan = None
    plan_legs = _plan_legs(source)
    plan_id = str(
        getattr(source, "plan_id", "") or row.get("originating_plan_id") or ""
    )
    status = str(row.get("status") or "unknown")
    owner = reads.protection_owner(run_id)
    return OptionRunResponse(
        option_run_id=run_id,
        status=status,
        structure_generation=_as_int(row.get("structure_generation")) or 1,
        structure_digest=str(row.get("structure_digest") or ""),
        underlying=str(row.get("underlying") or ""),
        expiry=str(row.get("expiry") or ""),
        product=str(row.get("product") or ""),
        protective_exit_unresolved=bool(row.get("protective_exit_unresolved")),
        tag=_run_tag(reads.durable_run(run_id), entry_plan),
        backup_protection=_backup_protection(reads.durable_run(run_id), account_id, environment, row),
        coverage=str(row.get("coverage") or COVERAGE_UNKNOWN),
        legs=_legs_out(
            row,
            plan_legs=plan_legs,
            plan_id=plan_id,
            own_open_by_leg=reads.own_open(run_id),
        ),
        repairable=status in REPAIRABLE_STATUSES,
        # The two shapes are exclusive (see ``_owner_row_out`` /
        # ``OptionRunProtectionOwnerUnknown``): a readable row is the five-field
        # object, an unreadable one is exactly ``{"state": "unknown"}``, and no row
        # at all is ``None``.
        protection_owner=owner,
    )


def _owned_run_binding(
    session_factory: Any,
    *,
    strategy_id: str,
    account_id: str,
    environment: str,
    option_run_id: str,
) -> List[Any]:
    """This strategy's binding edges to one run, oldest first (possibly empty)."""
    with session_factory() as session:
        return list(
            session.execute(
                select(StrategyPlanOptionRun)
                .where(
                    StrategyPlanOptionRun.option_run_id == str(option_run_id),
                    StrategyPlanOptionRun.strategy_id == str(strategy_id),
                    StrategyPlanOptionRun.account_id == str(account_id),
                    StrategyPlanOptionRun.execution_environment == str(environment),
                )
                .order_by(
                    StrategyPlanOptionRun.created_at,
                    StrategyPlanOptionRun.plan_id,
                )
            )
            .scalars()
            .all()
        )


def _degraded_row(option_run_id: str, edges: List[Any]) -> Dict[str, Any]:
    """A run this strategy owns whose own state could not be read.

    The binding edge proves ownership; the run's state does not exist as far as
    this read can tell, so the object is reported with ``unknown`` status and
    ``unknown`` coverage rather than a 404 the UI would misread as "not yours".
    """
    plan_ids = [str(edge.plan_id) for edge in edges]
    entry = next(
        (edge for edge in edges if str(edge.phase) == "entry"),
        edges[0] if edges else None,
    )
    return {
        "option_run_id": str(option_run_id),
        "plan_ids": plan_ids,
        "originating_plan_id": None if entry is None else str(entry.plan_id),
        "originating_phase": None if entry is None else str(entry.phase),
        "phase": None if entry is None else str(entry.phase),
        "worker_run_id": None,
        "underlying": "",
        "expiry": "",
        "structure_id": "",
        "structure_digest": "",
        "structure_generation": 1,
        "expiry_policy": "",
        "product": "",
        "status": "unknown",
        "legs": [],
        "completed_legs": [],
        "pending_legs": [],
        "failed_legs": [],
        "protective_exit_unresolved": False,
        "coverage": COVERAGE_UNKNOWN,
    }


def _option_structure_plan_ids(session_factory: Any, plan_ids: List[str]) -> set:
    """Which of ``plan_ids`` are frozen ``option_structure`` plans."""
    wanted = [str(value) for value in plan_ids if str(value or "")]
    if not wanted:
        return set()
    with session_factory() as session:
        rows = session.execute(
            select(
                StrategyPlan.plan_id,
                StrategyPlan.plan_kind,
                StrategyPlan.resolved_plan,
            ).where(StrategyPlan.plan_id.in_(wanted))
        ).all()
    found = set()
    for plan_id, plan_kind, resolved_plan in rows:
        target_kind = str((resolved_plan or {}).get("target_kind") or "")
        if (
            target_kind == "option_structure"
            or str(plan_kind or "") == "option_structure"
        ):
            found.add(str(plan_id))
    return found


def _refusal_stage(row: Mapping[str, Any]) -> Optional[str]:
    for key in ("refusal_detail", "execution_detail"):
        detail = row.get(key)
        if isinstance(detail, Mapping) and detail.get("stage") not in (None, ""):
            return str(detail.get("stage"))
    return None


def _refusals(
    session_factory: Any, *, strategy_id: str
) -> List[OptionRunRefusalResponse]:
    """Named refusals of this strategy's option-structure plans, newest first.

    Scope is the STRATEGY (as the API contract states), filtered to plans that
    are frozen ``option_structure`` plans and to requests that actually carry a
    refusal code, so an approved or executed request is never shown as refused.
    """
    from backend.strategies.execution_requests import ExecutionRequestService

    try:
        rows = ExecutionRequestService(session_factory).list_for_strategy(
            str(strategy_id), limit=REFUSAL_SCAN_LIMIT
        )
    except Exception:  # noqa: BLE001 - a refusal read is evidence, not the run itself
        logger.exception(
            "option_run_refusals_read_failed", extra={"strategy_id": str(strategy_id)}
        )
        return []
    option_plans = _option_structure_plan_ids(
        session_factory, [str(row.get("plan_id") or "") for row in rows]
    )
    out: List[OptionRunRefusalResponse] = []
    for row in rows:  # already newest first
        plan_id = str(row.get("plan_id") or "")
        refusal_code = str(row.get("refusal_code") or "")
        if not refusal_code or plan_id not in option_plans:
            continue
        out.append(
            OptionRunRefusalResponse(
                request_id=str(row.get("request_id") or ""),
                plan_id=plan_id,
                refusal_code=refusal_code,
                stage=_refusal_stage(row),
                detail=dict(row.get("refusal_detail") or {}),
                at=_iso(row.get("created_at")),
            )
        )
        if len(out) >= REFUSAL_LIMIT:
            break
    return out


def _greeks(
    row: Mapping[str, Any],
    legs: List[OptionRunLegResponse],
    request: Request,
    run: Any,
) -> OptionRunGreeksResponse:
    """Run-level net delta/gamma/theta/vega, or the named reason they are not.

    Summed over the run's OWN open legs (state ``open`` with a readable signed
    ``own_open_quantity``), each weighted by ``OptionsMarketService.get_greeks``'s
    per-CONTRACT snapshot for this run's ``(underlying, expiry)``. A stale
    (>``GREEKS_MAX_AGE_SECONDS``) or missing per-contract Greek fails the whole
    aggregate rather than silently dropping one leg's contribution - a partial
    sum would be a guess, not a value.
    """
    if str(row.get("coverage") or "") == COVERAGE_UNKNOWN:
        return OptionRunGreeksResponse(available=False, reason=OPTION_RUN_UNREADABLE)

    open_legs = [
        (leg.tradingsymbol, float(leg.own_open_quantity))
        for leg in legs
        if leg.state == LEG_OPEN
        and leg.own_open_quantity is not None
        and leg.own_open_quantity != 0
    ]
    if not open_legs:
        return OptionRunGreeksResponse(available=False, reason=NO_OPEN_LEGS)

    from backend.options.protection.live_metrics import open_option_positions

    positions = open_option_positions(run, require_confirmed=True) if run else []
    owned = {p["leg_id"]: (p["symbol"], -p["exposure_sign"] * p["quantity"]) for p in positions}
    if not owned or owned != {
        leg.leg_id: (leg.tradingsymbol, leg.own_open_quantity) for leg in legs if leg.state == LEG_OPEN
    }:
        return OptionRunGreeksResponse(available=False, reason=OPTION_RUN_UNREADABLE)

    underlying = str(row.get("underlying") or "")
    expiry = str(row.get("expiry") or "")
    if not underlying or not expiry:
        return OptionRunGreeksResponse(available=False, reason=NO_OPTION_SESSION)

    try:
        manager = get_options_session_manager(request)
        chain_greeks = OptionsMarketService(manager).get_greeks(underlying, expiry)
    except HTTPException:
        return OptionRunGreeksResponse(available=False, reason=NO_OPTION_SESSION)
    except Exception:  # noqa: BLE001 - an unreadable session is not a value
        logger.exception(
            "option_run_greeks_session_read_failed",
            extra={"underlying": underlying, "expiry": expiry},
        )
        return OptionRunGreeksResponse(available=False, reason=NO_OPTION_SESSION)

    result = aggregate_run_greeks(
        open_legs,
        chain_greeks.get("contracts") or [],
        now=datetime.now(timezone.utc),
        max_age_seconds=GREEKS_MAX_AGE_SECONDS,
        expected_tokens={p["symbol"].upper(): p["instrument_token"] for p in positions},
    )
    if not result["available"]:
        reason = OPTION_GREEKS_STALE if result["reason"] == "stale" else OPTION_GREEKS_MISSING
        return OptionRunGreeksResponse(available=False, reason=reason)
    return OptionRunGreeksResponse(
        available=True,
        reason="",
        delta=result["delta"],
        gamma=result["gamma"],
        theta=result["theta"],
        vega=result["vega"],
    )


def _pnl(run: Any, session_factory=None) -> OptionRunPnlResponse:
    """Premium / MTM from the run's own protection metrics, or a named absence."""
    if run is None:
        return OptionRunPnlResponse(available=False, reason=OPTION_RUN_UNREADABLE)
    from backend.options.protection.live_metrics import open_option_positions
    from backend.options.protection.metrics import derive_protection_metrics, option_pnl_metrics

    try:
        has_open_legs = bool(run.trades and open_option_positions(run))
        realized = run.status in {"exited", "settled"} or bool(run.trades and not has_open_legs)
        if realized:
            if not run.trades or has_open_legs:
                return OptionRunPnlResponse(available=False, reason="option_exit_fills_incomplete")
            if session_factory is not None and run.metadata.get("execution_environment") == "paper":
                from backend.options.protection.paper_exit import price_paper_option_trades

                run = price_paper_option_trades(session_factory, run, account_id=str(run.metadata.get("account_id") or ""))
            metrics, errors = option_pnl_metrics(run, [], {}, require_fill_prices=True)
            if not metrics:
                reason = "option_fill_prices_unavailable" if "fill prices" in errors.get("strategy_mtm", "") else "option_exit_fills_incomplete"
                return OptionRunPnlResponse(available=False, reason=reason)
        else:
            metrics = derive_protection_metrics(run)
            errors = run.metadata.get("protection_metric_errors") or {}
    except Exception:  # noqa: BLE001 - an unreadable metric snapshot is not a value
        logger.exception(
            "option_run_metrics_read_failed",
            extra={"option_run_id": str(getattr(run, "strategy_run_id", "") or "")},
        )
        return OptionRunPnlResponse(available=False, reason=OPTION_RUN_UNREADABLE)
    premium = _as_float(metrics.get("combined_premium"))
    mtm = _as_float(metrics.get("strategy_mtm"))
    change = _as_float(metrics.get("premium_change_pct"))
    if change is None and not realized and "premium_change_pct" not in errors:
        legacy_change = _as_float(metrics.get("combined_premium_change_pct"))
        change = -legacy_change if legacy_change is not None else None
    values = {"premium": premium, "mtm": mtm, "premium_change_pct": change}
    if premium is None or mtm is None:
        # The run carries no recorded premium/MTM snapshot: report the absence by
        # name, keeping whichever single side WAS recorded rather than rounding
        # it to zero.
        return OptionRunPnlResponse(available=False, reason=NO_REUSABLE_READ, **values)
    return OptionRunPnlResponse(available=True, reason="", **values)


def _trailing(run: Any, owner: Dict[str, Any]) -> Optional[OptionRunTrailingResponse]:
    if run is None:
        return None
    from backend.api.services.protection_runtime import WorkerProtectionRuntime
    from backend.options.protection.evaluator import current_trailing_entry
    from backend.options.protection.runtime import option_run_generation

    try:
        config = WorkerProtectionRuntime._option_rule_config(run, owner) or {}
        generation = option_run_generation(run)
    except ValueError:
        return None
    rule = next((rule for rule in config.get("rules", []) if rule["role"] == "trailing_stop"), None)
    if rule is None:
        return None
    state = current_trailing_entry(rule, (run.metadata or {}).get("trailing_stops") or {}, generation)
    return OptionRunTrailingResponse(
        activated=bool(state.get("activated")), best=state.get("best"),
        stop_now=state.get("stop_level"), generation=generation,
    )


def _scoped_run(
    request: Request,
    session_factory: Any,
    *,
    strategy_id: str,
    account_id: str,
    environment: str,
    option_run_id: str,
) -> tuple:
    """One run's row and binding edges in the strategy's own scope, or a 404."""
    rows, _coverage = _snapshot_service(request, session_factory).option_runs_for_scope(
        account_id=account_id,
        strategy_id=str(strategy_id),
        environment=environment,
        owner_report=True,
    )
    edges = _owned_run_binding(
        session_factory,
        strategy_id=str(strategy_id),
        account_id=account_id,
        environment=environment,
        option_run_id=option_run_id,
    )
    row = next(
        (
            item
            for item in rows
            if str(item.get("option_run_id") or "") == str(option_run_id)
        ),
        None,
    )
    if row is None:
        if not edges:
            raise HTTPException(status_code=404, detail="Option run not found")
        row = _degraded_row(option_run_id, edges)
    return row, edges


@router.get("/{strategy_id}/option-runs", response_model=OptionRunListResponse)
async def list_option_runs(
    strategy_id: str,
    request: Request,
    environment: Optional[str] = Query(default=None),
    owner: str = Depends(require_strategy_owner),
    repo: SqlAlchemyStrategyRepository = Depends(_repository),
    session_factory: Any = Depends(_option_runs_db),
):
    """The strategy's own option runs, plus an explicit coverage verdict.

    An incomplete read reports ``coverage: "unknown"`` with a named reason. It
    never reports an empty list as if it were the complete set of structures the
    strategy owns.
    """
    account_id, env = _option_run_scope(repo, owner, strategy_id, environment)
    service = _snapshot_service(request, session_factory)
    rows, coverage = service.option_runs_for_scope(
        account_id=account_id,
        strategy_id=str(strategy_id),
        environment=env,
        owner_report=True,
    )
    reads = _RunReads(
        session_factory,
        _run_store(request, session_factory),
        _protection_owner_store(request, session_factory),
    )
    return OptionRunListResponse(
        strategy_id=str(strategy_id),
        coverage=str(coverage.get("coverage") or COVERAGE_UNKNOWN),
        coverage_reason=str(coverage.get("reason") or ""),
        runs=[_option_run_out(row, reads, account_id, env) for row in rows],
    )


@router.get(
    "/{strategy_id}/option-runs/{option_run_id}", response_model=OptionRunDetailResponse
)
async def get_option_run(
    strategy_id: str,
    option_run_id: str,
    request: Request,
    environment: Optional[str] = Query(default=None),
    owner: str = Depends(require_strategy_owner),
    repo: SqlAlchemyStrategyRepository = Depends(_repository),
    session_factory: Any = Depends(_option_runs_db),
):
    """One of the strategy's own option runs, with the evidence around it.

    A run that is not bound to this strategy in its own ``(account,
    environment)`` scope is a 404 - foreign runs are never revealed, not even by
    their existence. A run this strategy DOES own but whose state cannot be read
    is reported as ``coverage: "unknown"`` rather than 404.
    """
    account_id, env = _option_run_scope(repo, owner, strategy_id, environment)
    row, edges = _scoped_run(
        request,
        session_factory,
        strategy_id=strategy_id,
        account_id=account_id,
        environment=env,
        option_run_id=option_run_id,
    )

    reads = _RunReads(
        session_factory,
        _run_store(request, session_factory),
        _protection_owner_store(request, session_factory),
    )
    run_out = _option_run_out(row, reads, account_id, env)
    durable_run = reads.durable_run(str(option_run_id))
    return OptionRunDetailResponse(
        run=run_out,
        edges=[
            OptionRunEdgeResponse(
                plan_id=str(edge.plan_id),
                phase=str(edge.phase),
                created_at=_iso(edge.created_at),
            )
            for edge in edges
        ],
        frozen=_frozen(row, reads.plans(row)),
        refusals=_refusals(session_factory, strategy_id=str(strategy_id)),
        greeks=_greeks(row, run_out.legs, request, durable_run),
        pnl=_pnl(durable_run, session_factory),
        trailing=_trailing(durable_run, reads.owner_row(str(option_run_id))),
    )


@router.get(
    "/{strategy_id}/option-runs/{option_run_id}/insight",
    response_model=OptionRunInsightResponse,
)
async def get_option_run_insight(
    strategy_id: str,
    option_run_id: str,
    request: Request,
    environment: Literal["live", "paper"] = Query(),
    owner: str = Depends(require_strategy_owner),
    repo: SqlAlchemyStrategyRepository = Depends(_repository),
    session_factory: Any = Depends(_option_runs_db),
):
    """What changed this run's P&L recently, and how exposed it is now.

    The environment is required, and the run needs a binding edge in it. A run
    whose own metadata names another scope is reported as unreadable.
    """
    account_id, env = _option_run_scope(repo, owner, strategy_id, environment)
    row, edges = _scoped_run(
        request,
        session_factory,
        strategy_id=strategy_id,
        account_id=account_id,
        environment=env,
        option_run_id=option_run_id,
    )
    if not edges:
        raise HTTPException(status_code=404, detail="Option run not found")
    reads = _RunReads(session_factory, _run_store(request, session_factory))
    run = reads.durable_run(str(option_run_id))
    metadata = getattr(run, "metadata", None) or {}
    if (
        metadata.get("account_id", account_id) != account_id
        or metadata.get("execution_environment", env) != env
    ):
        run = None
    if run is None:
        greeks = OptionRunGreeksResponse(available=False, reason=OPTION_RUN_UNREADABLE)
    else:
        legs = _option_run_out(row, reads, account_id, env).legs
        greeks = _greeks(row, legs, request, run)
    now = datetime.now(timezone.utc)
    return OptionRunInsightResponse(
        option_run_id=str(option_run_id),
        environment=env,
        read_at=now,
        greeks=greeks,
        change=recent_change(session_factory, run, greeks, now=now),
    )
