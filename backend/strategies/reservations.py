"""The durable reservation ledger: atomic capacity claims and a real lifecycle.

Two properties carry the whole design (R3 §8):

* **First durable reservation wins.** The capacity check and the reservation
  insert happen in ONE transaction holding a PostgreSQL advisory lock keyed on the
  account, so two concurrent plans cannot both spend the same capacity. The loser
  is refused ``CAPACITY_EXCEEDED`` — never queued and never resized, because
  deterministic resizing is a non-goal and a queued claim would mean a plan whose
  authority was granted before its capacity existed.

* **Capital backing an open position is never released because its evaluation
  expired.** ``consumed`` is a terminal state that no expiry, release or owner
  action touches, and the owner cannot steal capacity from active execution: once
  a reservation has recorded verified progress it can only move forward.

The hold is stored on the execution request that claimed it (the "holder": its
``hold_*`` columns), one holder per plan, and its ``reservation_id`` is that request's
id. It is mutable (it has a lifecycle) and separate from the request's own status. The
append-only event log beside it records every transition with the actor who caused it,
but no code reads the log for state: ``hold_advanced_at``, ``hold_consumed_at`` and
``hold_staged_increases`` carry those facts.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import uuid
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional

from sqlalchemy import func, select, text

from backend.strategies.attribution_models import (
    OrderRequestStep,
    StrategyPlan,
    StrategyPlanExecutionEvent,
)
from backend.strategies.models import (
    HostedExecutionRequest as _Hold,
    HostedExecutionRequestHoldEvent,
)

logger = logging.getLogger(__name__)

#: Statuses that still hold capacity against the allocation.
HOLDING_STATUSES = ("active", "renewed", "action_required")

#: Statuses from which a reservation may still authorize work (a staged increase,
#: an execution preconditions check). ``action_required`` is deliberately NOT
#: here: an unproven disposition must not release money.
EXECUTABLE_STATUSES = ("active", "renewed")

#: Terminal states. ``consumed`` is terminal in the strongest sense: it represents
#: real exposure, so nothing may release it.
TERMINAL_STATUSES = ("consumed", "released", "expired")

#: The plan's step has not begun. Only these may be released outright.
UNSTARTED_STATUSES = ("active", "renewed")

RESERVATION_EVENTS = (
    "created",
    "renewed",
    "advanced",
    "consumed",
    "released",
    "expired",
    "action_required",
    "disposition_confirmed",
    "staged_increase_authorized",
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _json_safe(value: Any) -> Any:
    """Make evidence JSON-storable: the quote's timestamp becomes an ISO string.

    ``margin_as_of`` is the typed column; the JSON blob keeps the full quote
    verbatim but must not carry a raw datetime, which SQLite cannot serialize.
    """
    if isinstance(value, datetime):
        parsed = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return parsed.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _as_datetime(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


class ReservationError(Exception):
    """A refusal from the ledger, always carrying a named reason."""

    reason_code = "RESERVATION_ERROR"

    def __init__(self, detail: Optional[Mapping[str, Any]] = None) -> None:
        self.detail = dict(detail or {})
        super().__init__(self.reason_code)

    def as_detail(self) -> Dict[str, Any]:
        return {"rejection_reason": self.reason_code, **self.detail}


class CapacityExceeded(ReservationError):
    reason_code = "CAPACITY_EXCEEDED"


class OptionDirectionConflict(ReservationError):
    reason_code = "OPTION_DIRECTION_CONFLICT"


class ReservationNotFound(ReservationError):
    reason_code = "RESERVATION_NOT_FOUND"


class ReservationStateError(ReservationError):
    reason_code = "RESERVATION_STATE_INVALID"


class HolderRequired(ReservationError):
    """The plan has no execution request that can hold its money."""

    reason_code = "RESERVATION_HOLDER_REQUIRED"


class ReleaseForbidden(ReservationError):
    """No API may release capacity backing active or consumed exposure."""

    reason_code = "RELEASE_FORBIDDEN"




@dataclass(frozen=True)
class ClaimRequest:
    plan_id: str
    strategy_id: str
    account_id: str
    evaluation_id: str
    execution_environment: str
    requirement_inr: float
    valid_until: datetime
    allocation_inr: Optional[float] = None
    #: The ACCOUNT's actual available funds/margin, when the caller has
    #: authoritative evidence. It is a separate constraint from the strategy's
    #: own ``allocation_inr``: two strategies must not reserve the same account
    #: funds, and one strategy's budget must never be measured against another's
    #: reservations. ``None`` means "no account-funds evidence", never zero.
    account_capacity_inr: Optional[float] = None
    #: Set for a STAGED CNC claim: this part of ``requirement_inr`` is funded by
    #: the plan's OWN reductions, so no account cash is needed at claim time.
    #: The increases may only spend afterwards, and each one must be authorized
    #: against CONFIRMED account money by :meth:`ReservationLedger.authorize_staged_increase`
    #: before it is submitted. ``None`` means "not staged": the whole
    #: requirement must be fundable from the account's free cash right now.
    staged_increase_inr: Optional[float] = None
    margin_evidence: Optional[Dict[str, Any]] = None
    margin_as_of: Optional[datetime] = None
    actor_id: Optional[str] = None
    #: The execution request that will hold the plan's money. ``None`` picks the
    #: plan's newest request; a plan with no request at all cannot be held.
    execution_request_id: Optional[str] = None


class ReservationLedger:
    """Claims, transitions and reads. Every transition writes an event."""

    def __init__(self, session_factory: Optional[Callable[[], Any]] = None) -> None:
        if session_factory is None:
            from backend.app.database import SessionLocal

            session_factory = SessionLocal
        self.session_factory = session_factory

    # -- locking ------------------------------------------------------------

    @staticmethod
    def _lock_account(session: Any, account_id: str) -> None:
        """Serialize capacity claims for one account. PostgreSQL only; SQLite no-op.

        ``pg_advisory_xact_lock`` is transaction-scoped, so the lock is held from
        here until commit — strictly before the capacity sum is read, which is what
        makes the claim atomic rather than merely optimistic.
        """
        if session.bind.dialect.name != "postgresql":
            return
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"admission:{account_id}"},
        )

    # -- capacity -----------------------------------------------------------

    def held_notional(self, *, account_id: str, db: Optional[Any] = None) -> float:
        """Capacity currently held on the account, including consumed exposure."""
        owns_db = db is None
        session = db or self.session_factory()
        try:
            rows = session.execute(
                select(_Hold.hold_notional_inr).where(
                    _Hold.account_id == str(account_id),
                    _Hold.hold_status.in_(HOLDING_STATUSES + ("consumed",)),
                )
            ).scalars().all()
            return float(sum(float(value or 0) for value in rows))
        finally:
            if owns_db:
                session.close()


    # -- claim --------------------------------------------------------------

    def claim(self, request: ClaimRequest, *, now: Optional[datetime] = None) -> Dict[str, Any]:
        """Admit-and-claim in ONE transaction. First durable reservation wins."""
        moment = now or _utcnow()
        session = self.session_factory()
        try:
            self._lock_account(session, request.account_id)

            existing = self._hold_for_plan(session, str(request.plan_id))
            if existing is not None:
                # One plan claims capacity once, ever: a retry returns the original
                # claim rather than extending or duplicating it.
                return self._view(existing)

            # TWO separate constraints, measured the same way admission measures
            # them (one shared rule in ``backend.strategies.financing``):
            #   1. this STRATEGY's own budget, in THIS environment;
            #   2. the ACCOUNT's actual funds, across strategies, when the caller
            #      has authoritative evidence for them.
            from backend.strategies.attribution import SqlAttributionStore
            from backend.strategies.financing import (
                account_capacity_held_inr,
                capacity_held,
                increases_exposure,
                option_direction_conflict,
                plan_exposure,
            )

            SqlAttributionStore._lock_projection(
                session, request.account_id, request.strategy_id,
                request.execution_environment, shared=True,
            )
            capacity = capacity_held(
                session, account_id=request.account_id, strategy_id=request.strategy_id,
                execution_environment=request.execution_environment,
            )
            held = float(capacity["held_inr"])
            requirement_inr = float(request.requirement_inr)
            staged_increase_inr = request.staged_increase_inr

            # DURABLE BUDGET REVALIDATION, under the account lock and against the
            # PERSISTED plan + the CURRENT book - never the detached admission
            # verdict. Testing only "held commitments + this requirement" let two
            # individually-admitted plans both pass (current 80, budget 100, two
            # buys of 15: 0+15 and 15+15 both fit) and overspend the budget by 10.
            # The gate is the DESIRED POST-PLAN book plus the OTHER unfilled
            # commitments. Derive the new commitment from that same book so a
            # fill published between admission and claim cannot leave it stale.
            post_plan_inr: Optional[float] = None
            check_capacity = True
            plan_row = session.execute(
                select(StrategyPlan).where(StrategyPlan.plan_id == str(request.plan_id))
            ).scalar_one_or_none()
            # A plan without resolved legs carries no portfolio to revalue.
            from backend.strategies.execution import CNC_REBALANCE_PLAN_KINDS

            declared_legs = (
                list((plan_row.resolved_plan or {}).get("legs") or [])
                if plan_row is not None
                else []
            )
            portfolio_kind = (
                plan_row is not None
                and str(plan_row.plan_kind) in CNC_REBALANCE_PLAN_KINDS
            )
            cnc_portfolio = portfolio_kind and all(leg.get("product") == "CNC" for leg in declared_legs)
            option_kind = plan_row is not None and plan_row.plan_kind == "option_structure"
            if plan_row is not None and declared_legs:
                persisted_plan = {
                    "plan_id": str(plan_row.plan_id),
                    "strategy_id": str(plan_row.strategy_id),
                    "account_id": str(plan_row.account_id),
                    "plan_kind": str(plan_row.plan_kind),
                    "logical_plan": dict(plan_row.logical_plan or {}),
                    "resolved_plan": dict(plan_row.resolved_plan or {}),
                }
            if declared_legs and (portfolio_kind or option_kind or request.requirement_inr == 0):
                exposure = plan_exposure(session, persisted_plan, execution_environment=request.execution_environment)
                if option_kind and increases_exposure(exposure):
                    if plan_row.account_id != request.account_id or plan_row.strategy_id != request.strategy_id:
                        raise HolderRequired({"plan_id": request.plan_id})
                    conflict = option_direction_conflict(
                        session, persisted_plan, execution_environment=request.execution_environment,
                    )
                    if conflict:
                        raise OptionDirectionConflict(conflict)
                    if request.execution_environment == "live" and request.account_capacity_inr is not None:
                        from backend.strategies.admission import margin_max_age_seconds

                        observed = _as_datetime(request.margin_as_of)
                        age = ((now or _utcnow()) - observed).total_seconds() if observed else None
                        if age is None or not 0 <= age <= margin_max_age_seconds():
                            raise CapacityExceeded({"scope": "account_funds", "reason": "margin_quote_stale"})
                        requirement_inr = max(requirement_inr, float(exposure["incremental_funding_inr"]))

                # A coordinate the strategy HOLDS but cannot price, or a raw
                # (unattributed) projection fact, is unknown evidence about the
                # strategy's own book; refusing is the only honest answer. A plan
                # leg that carries no sizeable target is NOT this ledger's
                # business: sizing is the executor's contract (it owns
                # PLAN_CAPITAL_BASIS_UNPINNED / PLAN_UNITS_UNPINNED), and refusing
                # here would mask that named refusal.
                blocking_unvalued = [
                    entry
                    for entry in exposure["unvalued"]
                    if str(entry.get("reason"))
                    in ("no_valid_price", "unresolved_projection_fact")
                ]
                check_capacity = increases_exposure(exposure)
                if portfolio_kind and blocking_unvalued and check_capacity:
                    raise CapacityExceeded(
                        {
                            "account_id": request.account_id,
                            "strategy_id": request.strategy_id,
                            "execution_environment": request.execution_environment,
                            "scope": "strategy_post_plan",
                            "unvalued": blocking_unvalued,
                            "message": (
                                "The strategy's post-plan book cannot be valued, so the "
                                "budget cannot be revalidated under the lock."
                            ),
                        }
                    )
                if portfolio_kind:
                    post_plan_inr = exposure["desired_exposure_inr"]
                if cnc_portfolio and post_plan_inr is not None and not exposure["unvalued"]:
                    requirement_inr = float(exposure["incremental_funding_inr"])
                    if staged_increase_inr is not None:
                        orders = [item["order_quantity"] for item in exposure["per_instrument"]]
                        staged_increase_inr = (
                            min(float(staged_increase_inr), requirement_inr)
                            if min(orders, default=0) < 0 < max(orders, default=0)
                            else 0.0
                        )

            # A sized CNC portfolio uses the same book and commitments as
            # admission. Other lanes retain their existing capacity tests.
            projected = held + requirement_inr
            scope = "strategy_budget_held"
            if post_plan_inr is not None:
                post_plan_total = post_plan_inr + (held if cnc_portfolio else capacity["unfilled_commitments_inr"])
                if cnc_portfolio or post_plan_total > projected:
                    projected = post_plan_total
                    scope = "strategy_post_plan"
            if (
                request.allocation_inr is not None
                and check_capacity
                and projected > float(request.allocation_inr)
            ):
                raise CapacityExceeded(
                    {
                        "account_id": request.account_id,
                        "strategy_id": request.strategy_id,
                        "execution_environment": request.execution_environment,
                        "scope": scope,
                        "allocation_inr": float(request.allocation_inr),
                        "post_plan_inr": post_plan_inr,
                        "other_unfilled_inr": capacity["unfilled_commitments_inr"],
                        "held_inr": held,
                        "capacity_evidence": {
                            key: str(value) for key, value in capacity.items()
                        },
                        "requested_inr": requirement_inr,
                        "message": (
                            "This strategy's post-plan book, together with the commitments "
                            "other plans already hold, exceeds its allocation."
                        ),
                    }
                )
            from .shared_options import ACCOUNT_KEY, KEY, funding_grants, grant_matches_plan, headroom, investing

            margin = dict(request.margin_evidence or {})
            grants = funding_grants(session, request.account_id, request.execution_environment) if check_capacity else {}
            own_grant = grants.get(request.strategy_id)
            shared = own_grant is not None and KEY in own_grant.policy_snapshot
            if KEY in margin and not shared:
                raise CapacityExceeded({"scope": KEY, "reason": "shared_grant_changed"})
            if grants:
                policies = [g.policy_snapshot.get(KEY) or g.policy_snapshot[ACCOUNT_KEY] for g in grants.values()]
                pool = policies[0]
                if any(policy != pool for policy in policies[1:]):
                    raise CapacityExceeded({"scope": ACCOUNT_KEY, "reason": "funding_policies_conflict"})
                if own_grant is not None:
                    holder = self._holder_request(session, request)
                    if (not declared_legs or not grant_matches_plan(session, own_grant, persisted_plan, moment)
                            or holder.authorization_mode != "autonomous"
                            or holder.grant_id != own_grant.grant_id or holder.policy_hash != own_grant.policy_hash
                            or holder.version_id != own_grant.version_id):
                        raise CapacityExceeded({"scope": KEY if shared else ACCOUNT_KEY,
                                                "reason": "shared_grant_changed" if shared else "account_grant_changed"})
                    if shared:
                        if not option_kind or any((margin.get(KEY) or {}).get(k) != v for k, v in pool.items()):
                            raise CapacityExceeded({"scope": KEY, "reason": "shared_grant_changed"})
                    else:
                        pinned = (own_grant.policy_snapshot.get("admission") or {}).get("allocation_inr")
                        if (pinned is None or not math.isfinite(float(pinned)) or float(pinned) <= 0
                                or request.allocation_inr != pinned):
                            raise CapacityExceeded({"scope": ACCOUNT_KEY, "reason": "allocation_changed"})
                    if shared and request.execution_environment == "live":
                        peak = margin.get("required_margin_inr")
                        if (peak is None or not math.isfinite(float(peak)) or float(peak) < 0
                                or margin.get("usable") != request.account_capacity_inr):
                            raise CapacityExceeded({"scope": KEY, "reason": "margin_unavailable"})
                        requirement_inr = max(requirement_inr, float(peak))
                # The buffer applies to every setup. Only delivery investments
                # can draw on the protected investing reserve.
                needed = max(0.0, requirement_inr - float(staged_increase_inr or 0))
                usable = request.account_capacity_inr
                if request.execution_environment != "live":
                    from .shared_options import paper_cash

                    current_cash = paper_cash(session, request.account_id)
                    usable = min(current_cash, usable) if current_cash is not None and usable is not None else current_cash
                funding = headroom(
                    session, pool, usable=usable, required=needed,
                    is_investing=investing(plan_row.resolved_plan if plan_row else None),
                    enforce_trading_budget=own_grant is not None,
                )
                if (funding["available_inr"] is None or not math.isfinite(requirement_inr)
                        or (shared and requirement_inr <= 0)
                        or needed > funding["available_inr"]):
                    if shared:
                        raise CapacityExceeded({"scope": "shared_trading_budget", KEY: funding})
                    raise CapacityExceeded({"scope": "account_funds", ACCOUNT_KEY: funding})
                if own_grant is not None:
                    margin[KEY if shared else ACCOUNT_KEY] = funding
            if request.account_capacity_inr is not None and check_capacity:
                account_held = account_capacity_held_inr(
                    session,
                    account_id=request.account_id,
                    execution_environment=request.execution_environment,
                )
                # PHASE-SCOPED cash. A staged CNC rebalance funds part of its
                # requirement from its OWN reductions, so the cash it must be
                # able to spend BEFORE anything happens is only the part the
                # account's free funds already cover. The sale-funded part is
                # NOT credited here as a projection: it is deferred, and each
                # dependent increase must be authorized later against CONFIRMED
                # money (``authorize_staged_increase``) under the same lock.
                deferred = float(staged_increase_inr or 0.0)
                immediate_cash = max(0.0, requirement_inr - deferred)
                if account_held + immediate_cash > float(request.account_capacity_inr):
                    raise CapacityExceeded(
                        {
                            "account_id": request.account_id,
                            "strategy_id": request.strategy_id,
                            "execution_environment": request.execution_environment,
                            "scope": "account_funds",
                            "account_capacity_inr": float(request.account_capacity_inr),
                            "account_held_inr": account_held,
                            "requested_inr": immediate_cash,
                            "deferred_increase_inr": deferred,
                            "message": (
                                "The account's own available funds are already committed by "
                                "another strategy's unfilled reservations."
                            ),
                        }
                    )

            row = self._holder_request(session, request)
            reservation_id = str(row.request_id)
            if row.evaluation_id is None:
                row.evaluation_id = str(request.evaluation_id)
            row.hold_status = "active"
            row.hold_notional_inr = requirement_inr
            row.hold_margin_evidence = _json_safe(margin) or None
            row.hold_margin_as_of = request.margin_as_of
            row.hold_valid_until = request.valid_until
            row.hold_created_at = moment
            session.flush()
            self._record(
                session,
                request_id=reservation_id,
                event="created",
                actor_id=request.actor_id,
                detail={
                    "reserved_notional_inr": requirement_inr,
                    "valid_until": request.valid_until.isoformat(),
                    # Durable proof of the DEFERRED phase: this reservation does
                    # not authorize its own increases to spend. Each one is
                    # authorized separately, later, against confirmed money.
                    "staged_increase_inr": staged_increase_inr,
                },
                at=moment,
            )
            session.commit()
            return self._view(row)
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    # -- lifecycle ----------------------------------------------------------

    def authorize_staged_increase(
        self,
        *,
        plan_id: str,
        step_no: int,
        requirement_inr: float,
        account_capacity_inr: float,
        quote: Optional[Mapping[str, Any]] = None,
        funds_evidence: Optional[Mapping[str, Any]] = None,
        evidence: Optional[Mapping[str, Any]] = None,
        actor_id: Optional[str] = None,
        now: Optional[datetime] = None,
        db: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Authorize the INCREASE phase of a staged CNC claim to spend real money.

        A staged reservation deliberately does NOT authorize its own increases at
        claim time (there is no cash yet). This is the second half of the
        contract: immediately before an increase is submitted, the executor
        supplies the account's CURRENT authoritative available funds and this
        method re-derives, under the same account lock the claim used, whether
        the money is really there.

        Nothing projected is credited. ``account_capacity_inr`` is the broker /
        paper runtime's own figure, which already reflects the plan's confirmed
        sales and is reduced by every order that has already consumed cash.

        Idempotent by ``plan_id:step_no``: the key (not a reservation-wide
        total) decides whether this buy is already covered, so two equal-sized
        buys always require two distinct authorizations. When ``db`` is
        supplied, the caller owns transaction ownership and lock ordering; this
        method takes only the reservation account lock and leaves commit to the
        caller.
        """
        moment = now or _utcnow()
        owns = db is None
        session = db or self.session_factory()
        try:
            row = self._hold_for_plan(session, str(plan_id))
            if row is None:
                raise ReservationNotFound({"plan_id": str(plan_id)})
            self._lock_account(session, str(row.account_id))
            # The advisory lock serializes writers; reread after taking it so the
            # authorization scans current lifecycle, capacity rows and the
            # authorizations already recorded on the hold.
            row = self._hold_for_plan(session, str(plan_id), refresh=True)
            if row is None:
                raise ReservationNotFound({"plan_id": str(plan_id)})
            from backend.strategies.financing import account_capacity_held_inr

            if str(row.hold_status) not in EXECUTABLE_STATUSES:
                raise ReservationStateError(
                    {
                        "plan_id": str(plan_id),
                        "reservation_id": str(row.request_id),
                        "status": str(row.hold_status),
                        "message": "only an executable reservation may authorize an increase",
                    }
                )
            authorization_key = f"{str(plan_id)}:{int(step_no)}"
            already = self._authorized_increase_inr(row, authorization_key=authorization_key)
            authorized_total = self._authorized_increase_inr(row)
            needed = max(0.0, float(requirement_inr) - already)
            if needed <= 0.0:
                return {
                    "authorized": True,
                    "already_authorized": True,
                    "authorization_key": authorization_key,
                    "authorized_increase_inr": already,
                    "reservation_id": str(row.request_id),
                }
            # Competing commitments are every OTHER unfilled reservation on this
            # account in this environment. This plan's OWN reservation is not a
            # competitor for the money it is about to spend.
            competing = account_capacity_held_inr(
                session,
                account_id=str(row.account_id),
                execution_environment=str(row.execution_environment),
            ) - float(row.hold_notional_inr or 0.0)
            competing = max(0.0, competing)
            # The broker figure is account-wide. This plan's prior keyed
            # authorizations are not other plans' commitments, but they do spend
            # the same cash until real fills/dispositions replace them.
            from .shared_options import cash_buffer

            protected = cash_buffer(session, row.account_id, row.execution_environment)
            if competing + authorized_total + needed + protected > float(account_capacity_inr):
                raise CapacityExceeded(
                    {
                        "account_id": str(row.account_id),
                        "strategy_id": str(row.strategy_id),
                        "execution_environment": str(row.execution_environment),
                        "scope": "account_funds_increase",
                        "cash_buffer_inr": protected,
                        "reservation_id": str(row.request_id),
                        "account_capacity_inr": float(account_capacity_inr),
                        "competing_commitments_inr": competing,
                        "already_authorized_inr": authorized_total,
                        "authorization_key": authorization_key,
                        "requested_increase_inr": float(requirement_inr),
                        "message": (
                            "This staged increase would spend account money that is not "
                            "available once every other unfilled commitment is counted."
                        ),
                    }
                )
            row.hold_staged_increases = {
                **dict(row.hold_staged_increases or {}),
                authorization_key: already + needed,
            }
            self._record(
                session,
                request_id=str(row.request_id),
                event="staged_increase_authorized",
                actor_id=actor_id,
                detail={
                    "authorization_key": authorization_key,
                    "increase_inr": needed,
                    "cumulative_authorized_inr": already + needed,
                    "quote": _json_safe(dict(quote or {})),
                    "funds_evidence_sha256": self._evidence_digest(funds_evidence),
                    "account_capacity_inr": float(account_capacity_inr),
                    "competing_commitments_inr": competing,
                    **dict(evidence or {}),
                },
                at=moment,
            )
            if owns:
                session.commit()
            return {
                "authorized": True,
                "already_authorized": False,
                "authorization_key": authorization_key,
                "authorized_increase_inr": already + needed,
                "reservation_id": str(row.request_id),
            }
        except Exception:
            if owns:
                session.rollback()
            raise
        finally:
            if owns:
                session.close()


    @staticmethod
    def _authorized_increase_inr(row: Any, *, authorization_key: Optional[str] = None) -> float:
        """Cumulative increase already authorized on this hold (per key, or in total)."""
        authorized = dict(row.hold_staged_increases or {})
        if authorization_key is not None:
            return float(authorized.get(str(authorization_key)) or 0.0)
        return float(sum(float(value or 0.0) for value in authorized.values()))

    @staticmethod
    def _evidence_digest(evidence: Optional[Mapping[str, Any]]) -> str:
        payload = json.dumps(
            _json_safe(dict(evidence or {})), sort_keys=True, separators=(",", ":")
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def renew(
        self,
        reservation_id: str,
        *,
        actor_id: Optional[str] = None,
        extend_seconds: Optional[int] = None,
        detail: Optional[Mapping[str, Any]] = None,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Extend an active reservation's validity and record the event.

        Renewal happens only on verified progress (R3 §8). In Phase 4 the plan's
        execution state does not exist yet, so the caller supplies the progress
        evidence and the ledger records the transition; the verification itself
        arrives with the execution phases.
        """
        moment = now or _utcnow()
        with self._transition(
            reservation_id,
            allowed=UNSTARTED_STATUSES,
            event="renewed",
            now=moment,
            actor_id=actor_id,
            detail=detail,
        ) as row:
            row.hold_status = "renewed"
            row.hold_renewed_at = moment
            base = _as_datetime(row.hold_valid_until) or moment
            window = int(extend_seconds if extend_seconds is not None else 900)
            row.hold_valid_until = max(base, moment) + timedelta(seconds=window)
        return self.get(reservation_id)

    def advance(
        self, reservation_id: str, *, actor_id: Optional[str] = None, now: Optional[datetime] = None
    ) -> Dict[str, Any]:
        """Record verified progress. From here the reservation is NOT unstarted.

        This is the boundary that makes "the owner cannot steal capacity from
        active execution" enforceable: after progress, release is forbidden and
        the only forward path is consumption.
        """
        moment = now or _utcnow()
        with self._transition(
            reservation_id,
            allowed=UNSTARTED_STATUSES,
            event="advanced",
            now=moment,
            actor_id=actor_id,
        ) as row:
            row.hold_status = "renewed"
            row.hold_renewed_at = moment
        return self.get(reservation_id)

    def consume(
        self,
        reservation_id: str,
        *,
        actor_id: Optional[str] = None,
        now: Optional[datetime] = None,
        detail: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Filled exposure stops being a reservation and becomes attributed exposure.

        ``consumed`` is terminal: no expiry, release or owner action may take the
        capacity back, because it now backs a real position. The executor (G10's
        consumer) supplies the evidence — the plan and the paper order ids the
        fill facts live behind — so the trail names what consumed the capacity.
        """
        moment = now or _utcnow()
        with self._transition(
            reservation_id,
            allowed=("active", "renewed", "action_required"),
            event="consumed",
            now=moment,
            actor_id=actor_id,
            detail=detail,
        ) as row:
            row.hold_status = "consumed"
        return self.get(reservation_id)

    def release(
        self,
        reservation_id: str,
        *,
        reason: str = "terminal_unfilled",
        actor_id: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Release a terminal-unfilled reservation's unused capacity.

        Refused once the reservation has recorded verified progress or been
        consumed: capacity backing active execution is not the owner's to reclaim.
        """
        moment = now or _utcnow()
        session = self.session_factory()
        try:
            self._lock_account(session, str(self._required(session, reservation_id).account_id))
            row = self._required(session, reservation_id, refresh=True)
            if str(row.hold_status) == "consumed" or row.hold_advanced_at is not None:
                raise ReleaseForbidden(
                    {
                        "reservation_id": str(reservation_id),
                        "status": str(row.hold_status),
                        "message": (
                            "This reservation backs active or consumed exposure; no API may "
                            "release that capacity."
                        ),
                    }
                )
            if str(row.hold_status) not in UNSTARTED_STATUSES:
                raise ReservationStateError(
                    {"reservation_id": str(reservation_id), "status": str(row.hold_status)}
                )
            row.hold_status = "released"
            row.hold_released_at = moment
            row.hold_release_reason = str(reason)
            self._record(
                session,
                request_id=str(reservation_id),
                event="released",
                actor_id=actor_id,
                detail={"reason": str(reason)},
                at=moment,
            )
            session.commit()
            return self._view(row)
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def expire(
        self, reservation_id: str, *, actor_id: Optional[str] = None, now: Optional[datetime] = None
    ) -> Dict[str, Any]:
        """Expire an unstarted reservation whose validity has lapsed.

        Consumed capacity never expires: the evaluation's authority ends, the
        position it created does not.
        """
        moment = now or _utcnow()
        session = self.session_factory()
        try:
            row = self._required(session, reservation_id)
            if str(row.hold_status) == "consumed":
                raise ReservationStateError(
                    {
                        "reservation_id": str(reservation_id),
                        "status": "consumed",
                        "message": "Consumed capacity is never released by expiry.",
                    }
                )
            if str(row.hold_status) not in UNSTARTED_STATUSES:
                raise ReservationStateError(
                    {"reservation_id": str(reservation_id), "status": str(row.hold_status)}
                )
            valid_until = _as_datetime(row.hold_valid_until)
            if valid_until is not None and moment < valid_until:
                raise ReservationStateError(
                    {
                        "reservation_id": str(reservation_id),
                        "status": str(row.hold_status),
                        "valid_until": valid_until.isoformat(),
                        "message": "Reservation validity has not lapsed.",
                    }
                )
            row.hold_status = "expired"
            row.hold_released_at = moment
            row.hold_release_reason = "validity_lapsed"
            self._record(
                session,
                request_id=str(reservation_id),
                event="expired",
                actor_id=actor_id,
                detail={},
                at=moment,
            )
            session.commit()
            return self._view(row)
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def expire_lapsed(
        self,
        *,
        account_id: str,
        strategy_id: str,
        execution_environment: str,
        now: Optional[datetime] = None,
        db: Optional[Any] = None,
    ) -> list[str]:
        """Expire lapsed unstarted reservations only when no work exists.

        A missing ``order_request_steps`` row proves no live broker claim was
        materialized. A missing submitted paper trail/runtime order proves no paper
        work began. Anything less - including verified progress recorded by an
        ``advanced`` event - keeps holding capacity.
        """
        moment = now or _utcnow()
        session = db if db is not None else self.session_factory()
        expired: list[str] = []
        try:
            self._lock_account(session, str(account_id))
            rows = (
                session.execute(
                    select(_Hold)
                    .where(
                        _Hold.account_id == str(account_id),
                        _Hold.canonical_strategy_id == str(strategy_id),
                        _Hold.execution_environment == str(execution_environment),
                        _Hold.hold_status.in_(UNSTARTED_STATUSES),
                        _Hold.hold_valid_until < moment,
                    )
                    .order_by(_Hold.hold_valid_until, _Hold.request_id)
                    .execution_options(populate_existing=True)
                )
                .scalars()
                .all()
            )
            for row in rows:
                reservation_id = str(row.request_id)
                blockers: list[str] = []
                if row.hold_advanced_at is not None:
                    blockers.append("advanced")
                if self._has_live_work(session, str(row.plan_id)):
                    blockers.append("live_plan_submission")
                if self._has_paper_work(session, str(row.plan_id)):
                    blockers.append("paper_work")
                if blockers:
                    logger.info(
                        "keeping lapsed reservation %s for plan %s: %s",
                        reservation_id,
                        row.plan_id,
                        ",".join(blockers),
                    )
                    continue
                row.hold_status = "expired"
                row.hold_released_at = moment
                row.hold_release_reason = "validity_lapsed"
                self._record(
                    session,
                    request_id=reservation_id,
                    event="expired",
                    actor_id="system",
                    detail={},
                    at=moment,
                )
                expired.append(reservation_id)
            if db is None:
                session.commit()
            return expired
        except Exception:
            if db is None:
                session.rollback()
            raise
        finally:
            if db is None:
                session.close()

    @staticmethod
    def _has_live_work(session: Any, plan_id: str) -> bool:
        return (
            session.execute(
                select(func.count())
                .select_from(OrderRequestStep)
                .where(OrderRequestStep.plan_id == str(plan_id))
            ).scalar()
            > 0
        )

    @staticmethod
    def _has_paper_work(session: Any, plan_id: str) -> bool:
        event_exists = (
            session.execute(
                select(func.count())
                .select_from(StrategyPlanExecutionEvent)
                .where(
                    StrategyPlanExecutionEvent.plan_id == str(plan_id),
                    StrategyPlanExecutionEvent.event == "submitted",
                )
            ).scalar()
            > 0
        )
        if event_exists:
            return True
        json_predicate = (
            "metadata_json->>'plan_id' = :plan_id"
            if session.bind.dialect.name == "postgresql"
            else "json_extract(metadata_json, '$.plan_id') = :plan_id"
        )
        runtime_orders = int(
            session.execute(
                text(
                    "SELECT COUNT(*) FROM paper_orders "
                    f"WHERE {json_predicate}"
                ),
                {"plan_id": str(plan_id)},
            ).scalar()
            or 0
        )
        return runtime_orders > 0

    def require_action(
        self,
        reservation_id: str,
        *,
        actor_id: Optional[str] = None,
        detail: Optional[Mapping[str, Any]] = None,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Flag an unresolved executing plan. Capacity stays held, deliberately."""
        moment = now or _utcnow()
        with self._transition(
            reservation_id,
            allowed=("active", "renewed"),
            event="action_required",
            now=moment,
            actor_id=actor_id,
            detail=detail,
        ) as row:
            row.hold_status = "action_required"
        return self.get(reservation_id)


    # -- reads --------------------------------------------------------------

    def get(self, reservation_id: str) -> Optional[Dict[str, Any]]:
        with self.session_factory() as session:
            row = session.execute(
                select(_Hold).where(
                    _Hold.request_id == str(reservation_id), _Hold.hold_status != "none"
                )
            ).scalar_one_or_none()
            return self._view(row) if row is not None else None

    def for_plan(self, plan_id: str, *, db: Optional[Any] = None) -> Optional[Dict[str, Any]]:
        with (nullcontext(db) if db is not None else self.session_factory()) as session:
            row = self._hold_for_plan(session, str(plan_id))
            return self._view(row) if row is not None else None

    def list_for_strategy(self, *, strategy_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        with self.session_factory() as session:
            rows = session.execute(
                select(_Hold)
                .where(
                    _Hold.canonical_strategy_id == str(strategy_id),
                    _Hold.hold_status != "none",
                )
                .order_by(_Hold.hold_created_at.desc())
                .limit(int(limit))
            ).scalars().all()
            return [self._view(row) for row in rows]

    def events(self, reservation_id: str) -> List[Dict[str, Any]]:
        with self.session_factory() as session:
            rows = session.execute(
                select(HostedExecutionRequestHoldEvent)
                .where(HostedExecutionRequestHoldEvent.request_id == str(reservation_id))
                .order_by(
                    HostedExecutionRequestHoldEvent.created_at,
                    HostedExecutionRequestHoldEvent.event,
                )
            ).scalars().all()
            return [
                {
                    "event": str(row.event),
                    "actor_id": row.actor_id,
                    "detail": dict(row.detail or {}),
                }
                for row in rows
            ]

    # -- internals ----------------------------------------------------------

    def _transition(
        self,
        reservation_id: str,
        *,
        allowed: tuple,
        event: str,
        now: datetime,
        actor_id: Optional[str] = None,
        detail: Optional[Mapping[str, Any]] = None,
    ):
        return _Transition(
            self,
            reservation_id,
            allowed=allowed,
            event=event,
            now=now,
            actor_id=actor_id,
            detail=detail,
        )

    @staticmethod
    def _hold_for_plan(session: Any, plan_id: str, *, refresh: bool = False) -> Optional[_Hold]:
        """The request row carrying this plan's hold, if the plan has one."""
        statement = select(_Hold).where(
            _Hold.plan_id == str(plan_id), _Hold.hold_status != "none"
        )
        if refresh:
            statement = statement.execution_options(populate_existing=True)
        return session.execute(statement).scalar_one_or_none()

    @staticmethod
    def _holder_request(session: Any, claim: ClaimRequest) -> _Hold:
        """The execution request that will carry the plan's new hold."""
        if claim.execution_request_id is not None:
            row = session.execute(
                select(_Hold).where(_Hold.request_id == str(claim.execution_request_id))
            ).scalar_one_or_none()
        else:
            row = session.execute(
                select(_Hold)
                .where(_Hold.plan_id == str(claim.plan_id))
                .order_by(_Hold.created_at.desc(), _Hold.request_id.desc())
                .limit(1)
            ).scalars().first()
        if (
            row is None
            or str(row.plan_id) != str(claim.plan_id)
            or str(row.account_id) != str(claim.account_id)
            or str(row.canonical_strategy_id) != str(claim.strategy_id)
            or str(row.execution_environment) != str(claim.execution_environment)
        ):
            raise HolderRequired(
                {
                    "plan_id": str(claim.plan_id),
                    "execution_request_id": claim.execution_request_id,
                    "message": "A plan's money is held by one of its execution requests.",
                }
            )
        return row

    def _required(self, session: Any, reservation_id: str, *, refresh: bool = False) -> _Hold:
        statement = select(_Hold).where(
            _Hold.request_id == str(reservation_id), _Hold.hold_status != "none"
        )
        if refresh:
            statement = statement.execution_options(populate_existing=True)
        row = session.execute(statement).scalar_one_or_none()
        if row is None:
            raise ReservationNotFound({"reservation_id": str(reservation_id)})
        return row

    @staticmethod
    def _record(
        session: Any,
        *,
        request_id: str,
        event: str,
        actor_id: Optional[str],
        detail: Mapping[str, Any],
        at: datetime,
    ) -> datetime:
        """Append one audit event and return its (strictly increasing) timestamp."""
        # Strictly increasing per hold: created_at is the only ordering the
        # schema carries, and a caller may legitimately supply one `now` for a
        # sequence of transitions.
        latest = session.execute(
            select(func.max(HostedExecutionRequestHoldEvent.created_at)).where(
                HostedExecutionRequestHoldEvent.request_id == str(request_id)
            )
        ).scalar()
        stamp = at
        latest_dt = _as_datetime(latest)
        if latest_dt is not None and latest_dt >= stamp:
            stamp = latest_dt + timedelta(microseconds=1)
        session.add(
            HostedExecutionRequestHoldEvent(
                id=str(uuid.uuid4()),
                request_id=str(request_id),
                event=str(event),
                actor_id=actor_id,
                detail=dict(detail or {}),
                created_at=stamp,
            )
        )
        return stamp

    @staticmethod
    def _iso(value: Any) -> Optional[str]:
        """Normalize to an offset-aware ISO string: SQLite drops tzinfo on write."""
        parsed = _as_datetime(value)
        return parsed.isoformat() if parsed is not None else None

    @classmethod
    def _view(cls, row: _Hold) -> Dict[str, Any]:
        return {
            "reservation_id": str(row.request_id),
            "plan_id": str(row.plan_id),
            "strategy_id": str(row.canonical_strategy_id),
            "account_id": str(row.account_id),
            "evaluation_id": str(row.evaluation_id or row.plan_id),
            "execution_environment": str(row.execution_environment),
            "status": str(row.hold_status),
            "reserved_notional_inr": float(row.hold_notional_inr or 0),
            "margin_evidence": dict(row.hold_margin_evidence or {}),
            "margin_as_of": cls._iso(row.hold_margin_as_of),
            "valid_until": cls._iso(row.hold_valid_until),
            "renewed_at": cls._iso(row.hold_renewed_at),
            "released_at": cls._iso(row.hold_released_at),
            "release_reason": row.hold_release_reason,
        }


class _Transition:
    """A single guarded state change that always lands its event."""

    def __init__(
        self,
        ledger: ReservationLedger,
        reservation_id: str,
        *,
        allowed: tuple,
        event: str,
        now: datetime,
        actor_id: Optional[str] = None,
        detail: Optional[Mapping[str, Any]] = None,
    ):
        self.ledger = ledger
        self.reservation_id = str(reservation_id)
        self.allowed = allowed
        self.event = event
        self.now = now
        self.actor_id = actor_id
        self.detail = dict(detail or {})
        self.session = None
        self.row = None

    def __enter__(self) -> _Hold:
        self.session = self.ledger.session_factory()
        self.row = self.ledger._required(self.session, self.reservation_id)
        if str(self.row.hold_status) not in self.allowed:
            status = str(self.row.hold_status)
            self.session.close()
            raise ReservationStateError(
                {"reservation_id": self.reservation_id, "status": status, "allowed": list(self.allowed)}
            )
        return self.row

    def __exit__(self, exc_type, exc, tb) -> bool:
        try:
            if exc_type is not None:
                self.session.rollback()
                return False
            stamp = self.ledger._record(
                self.session,
                request_id=self.reservation_id,
                event=self.event,
                actor_id=self.actor_id,
                detail=self.detail,
                at=self.now,
            )
            # The hold's own facts, written in the same transaction as the event.
            if self.event == "advanced" and self.row.hold_advanced_at is None:
                self.row.hold_advanced_at = stamp
            elif self.event == "consumed":
                self.row.hold_consumed_at = stamp
            self.session.commit()
            return False
        finally:
            self.session.close()
