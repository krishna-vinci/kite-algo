"""Deterministic admission: ordered checks, named refusals, fail-closed (G9).

Admission is the first gate an exposure-increasing plan passes (R3 §6 flow:
frozen plan → admission verdict → durable reservation → owner approval). Two
properties matter more than any individual control:

* **Determinism.** The checks run in a fixed order and the FIRST refusal wins, so
  the same plan and the same evidence always produce the same verdict and the
  same reason. An operator debugging a refusal never has to guess which control
  fired first.
* **Fail-closed honesty (D-9).** Where the platform cannot prove something — an
  unreadable daily-loss source, a missing margin quote, a reference price —
  admission refuses with a named reason instead of silently treating the axis as
  satisfied. An unenforced control that looks enforced is worse than a refusal.

A NULL limit means "not enforced" and is deliberately distinguishable from a
limit of zero. Nothing here places orders or sizes anything: deterministic
resizing is a non-goal, and this phase's verdict is consumed by nothing yet.
"""

from __future__ import annotations

import logging
import math
import os
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from backend.strategies import market_session
from backend.strategies.attribution_models import (
    AccountReconciliationVersion,
    StrategyAdmissionPolicy,
    effective_allocation,
)
from backend.strategies.reservations import ReservationLedger

logger = logging.getLogger(__name__)

#: Refusal vocabulary, in evaluation order (D-2). The plan's list is verbatim
#: except REFERENCE_PRICE_UNAVAILABLE, which names the case where the notional
#: axes are configured but the arithmetic has no price to work with — refusing is
#: the honest behaviour, and inventing the name is better than under-enforcing.
ADMISSION_REFUSALS = (
    "ADMISSION_POLICY_MISSING",
    "OPTION_DIRECTION_CONFLICT",
    "SHARED_OPTIONS_POLICY_MISMATCH",
    "SHARED_TRADING_FUNDS_UNAVAILABLE",
    "SHARED_TRADING_BUDGET_EXCEEDED",
    "OPTION_MANUAL_INTERVENTION",
    "MARKET_CLOSED",
    "MARKET_CALENDAR_UNAVAILABLE",
    "ALLOCATION_EXCEEDED",
    "REFERENCE_PRICE_UNAVAILABLE",
    "POSITION_VALUATION_UNAVAILABLE",
    "DAILY_LOSS_BUDGET_UNAVAILABLE",
    "DAILY_LOSS_BUDGET_EXCEEDED",
    "ACCOUNT_DAILY_LOSS_CAP_REACHED",
    "STRATEGY_RISK_POLICY_MISSING",
    "OPTION_STRUCTURE_FAMILY_NOT_ALLOWED",
    "OPTION_EXPIRY_POLICY_NOT_ALLOWED",
    "READY_MADE_LIVE_ONE_LOT_REQUIRED",
    "OPTION_NAKED_NOT_PERMITTED",
    "OPTION_NAKED_REQUIRES_STOP",
    "OPTION_MAX_LOSS_EXCEEDED",
    "STRATEGY_NOTIONAL_LIMIT_EXCEEDED",
    "CATALOG_INVALID",
    "SESSION_PRODUCT_INVALID",
    "PORTFOLIO_TURNOVER_LIMIT",
    "STAGED_CNC_SHORT_UNSUPPORTED",
    "MCX_TENDER_WINDOW_UNVERIFIED",
    "FUTURES_CONTRACT_UNVERIFIED",
    "FUTURES_CONTRACT_EXPIRED",
    "FUTURES_EXPIRY_CUTOFF_UNVERIFIED",
    "MARGIN_UNAVAILABLE",
    "MARGIN_QUOTE_STALE",
    "MARGIN_INSUFFICIENT",
)

#: Statuses that hold capacity. ``consumed`` is included deliberately: capital
#: backing an open position is never released because its evaluation expired.
CAPACITY_HOLDING_STATUSES = ("active", "renewed", "consumed", "action_required")

#: Statuses that hold capacity as an UNFILLED commitment. ``consumed`` is NOT
#: here: a consumed reservation became a published position, and counting both
#: would double-charge the same exposure. Consumed history stays auditable in the
#: ledger (``consumed_history_inr``), it is just no longer capacity.
PENDING_COMMITMENT_STATUSES = ("active", "renewed", "action_required")

DEFAULT_MARGIN_MAX_AGE_SECONDS = 60


class ActiveSharedFundingGrant(ValueError):
    """Clearing saved limits could restore a previously blocked shared grant."""


def _option_margin_refusal(generic_reason: str, plan: Mapping[str, Any]) -> str:
    """Use the option lane's named evidence vocabulary on the live option path."""
    if str(plan.get("plan_kind") or "") != "option_structure":
        return generic_reason
    return {
        "MARGIN_UNAVAILABLE": "LIVE_OPTION_MARGIN_EVIDENCE_UNAVAILABLE",
        "MARGIN_QUOTE_STALE": "LIVE_OPTION_MARGIN_EVIDENCE_STALE",
    }.get(generic_reason, generic_reason)


#: The ONE live plan kind eligible for staged CNC financing (C1.1 §1). A live
#: ``intent_bundle`` still refuses: it is not a persisted ``target_weights`` plan
#: and its own lane rule governs it (``LIVE_PLAN_KIND_UNSUPPORTED`` at the
#: adapter). Paper staging keeps accepting both kinds, exactly as before.
LIVE_STAGED_PLAN_KIND = "target_weights"

#: Products admission accepts, per the existing platform vocabulary.
VALID_PRODUCTS = frozenset({"CNC", "MIS", "NRML"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _finite_evidence(value: Any) -> Optional[float]:
    number = _as_float(value)
    return number if number is not None and math.isfinite(number) else None


def _min_optional(*values: Optional[float]) -> Optional[float]:
    """The smallest value a level states, ignoring the levels that state none."""
    present = [float(value) for value in values if value is not None]
    return min(present) if present else None


@dataclass(frozen=True)
class AdmissionVerdict:
    """A verdict is a value, not an action. Nothing consumes it for orders yet."""

    admitted: bool
    refusal_reason: Optional[str] = None
    detail: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"admitted": self.admitted, "detail": dict(self.detail)}
        if self.refusal_reason:
            payload["rejection_reason"] = self.refusal_reason
        return payload


def margin_max_age_seconds() -> float:
    """The configured freshness bound (D-7); the age itself is policy, not code."""
    raw = os.environ.get("ADMISSION_MARGIN_MAX_AGE_SECONDS")
    if raw is None:
        return float(DEFAULT_MARGIN_MAX_AGE_SECONDS)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return float(DEFAULT_MARGIN_MAX_AGE_SECONDS)


class AdmissionService:
    """Reads policies and evidence; produces verdicts.

    It also expires proof-gated lapsed reservations at the start of evaluation;
    otherwise this service writes only policies.
    """

    def __init__(
        self,
        session_factory: Optional[Callable[[], Any]] = None,
        *,
        margin_engine: Any = None,
        option_run_store: Any = None,
        market_session_provider: Optional[Callable[[str, datetime], Mapping[str, Any]]] = None,
        ledger: Any = None,
    ) -> None:
        if session_factory is None:
            from backend.app.database import SessionLocal

            session_factory = SessionLocal
        self.session_factory = session_factory
        self._margin_engine = margin_engine
        self._option_run_store = option_run_store
        self._reservation_ledger = ledger or ReservationLedger(session_factory=session_factory)
        # Evidence is passed in, not fetched: the same plan and the same session
        # state must always produce the same verdict. The default is the real
        # imported-calendar read, which fails CLOSED when the calendar is
        # unreadable - a test (or a caller that already read the clock) injects
        # its own provider instead.
        self._market_session_provider = market_session_provider or market_session.session_state

    # -- policy -------------------------------------------------------------

    def policy_for(self, strategy_id: str) -> Optional[Dict[str, Any]]:
        with self.session_factory() as session:
            row = session.execute(
                select(StrategyAdmissionPolicy).where(
                    StrategyAdmissionPolicy.strategy_id == str(strategy_id)
                )
            ).scalar_one_or_none()
            return self._policy_view(row) if row is not None else None

    @staticmethod
    def _policy_view(row: StrategyAdmissionPolicy) -> Dict[str, Any]:
        return {
            "strategy_id": str(row.strategy_id),
            "account_id": str(row.account_id),
            "allocation_inr": effective_allocation(row.allocation_inr, row.gross_notional_inr),
            "daily_loss_budget_inr": _as_float(row.daily_loss_budget_inr),
            "has_legacy_gross_limit": row.gross_notional_inr is not None,
            "updated_by": str(row.updated_by),
        }

    def upsert_policy(
        self,
        *,
        strategy_id: str,
        account_id: str,
        updated_by: str,
        allocation_inr: Optional[float] = None,
        daily_loss_budget_inr: Optional[float] = None,
        allocation_only: bool = False,
        updated_fields: Optional[set[str]] = None,
    ) -> Dict[str, Any]:
        session = self.session_factory()
        try:
            clearing_allocation = updated_fields is not None and "allocation_inr" in updated_fields and allocation_inr is None
            clearing_daily_loss = (not allocation_only and updated_fields is not None
                                   and "daily_loss_budget_inr" in updated_fields and daily_loss_budget_inr is None)
            if clearing_allocation or clearing_daily_loss:
                from backend.strategies.models import HostedStrategy

                # Serialize limit removals with grant issuance, revocation and dispatch claims.
                session.scalar(select(HostedStrategy.id).where(HostedStrategy.id == strategy_id).with_for_update())
            row = session.execute(
                select(StrategyAdmissionPolicy).where(
                    StrategyAdmissionPolicy.strategy_id == str(strategy_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if row is not None and ((clearing_allocation and row.allocation_inr is not None)
                                    or (clearing_daily_loss and row.daily_loss_budget_inr is not None)):
                from backend.strategies.models import HostedExecutionGrant

                active_snapshots = session.scalars(select(HostedExecutionGrant.policy_snapshot).where(
                    HostedExecutionGrant.strategy_id == strategy_id, HostedExecutionGrant.status == "active",
                ))
                if any((snapshot or {}).get("shared_options_funding") for snapshot in active_snapshots):
                    raise ActiveSharedFundingGrant("Stop the current shared permission before clearing individual limits.")
            if row is None:
                row = StrategyAdmissionPolicy(
                    strategy_id=str(strategy_id), account_id=str(account_id)
                )
                session.add(row)
            row.account_id = str(account_id)
            # Owner edits preserve omitted limits, including a legacy gross
            # ceiling. Explicit zero and explicit null remain distinct.
            if updated_fields is None or "allocation_inr" in updated_fields:
                row.allocation_inr = allocation_inr
            if updated_fields is None and not allocation_only:
                row.per_instrument_notional_inr = None
                row.gross_notional_inr = None
                row.max_open_instruments = None
                row.admissions_per_window = None
                row.admission_window_seconds = None
            if not allocation_only and (updated_fields is None or "daily_loss_budget_inr" in updated_fields):
                row.daily_loss_budget_inr = daily_loss_budget_inr
            row.updated_by = str(updated_by)
            row.updated_at = _utcnow()
            session.commit()
            return self._policy_view(row)
        except SQLAlchemyError:
            session.rollback()
            raise
        finally:
            session.close()

    # -- evidence -----------------------------------------------------------

    def plan_notional(self, plan: Mapping[str, Any]) -> Dict[str, Any]:
        """The plan's own notional requirement, from its resolved representation.

        A leg that carries a ``signed_quantity`` is |quantity| x reference price.

        A leg that carries a full-snapshot ``target_weight`` is sized against the
        capital basis FROZEN with the plan - ``|weight| x basis x (1 - buffer)`` -
        because a weight is a FRACTION, not a share count. Reading the weight as a
        quantity would under-state the requirement by orders of magnitude and let a
        portfolio plan claim a reservation far smaller than the legs it will place.

        The price comes from the plan itself - no new market-data dependency. When a
        priced leg carries no price, or a weighted leg carries no frozen basis, the
        requirement is **unknown**, not zero, and the caller refuses rather than
        under-enforcing a configured limit.
        """
        legs = list((plan.get("resolved_plan") or {}).get("legs") or [])
        logical = dict(plan.get("logical_plan") or {})
        resolved = dict(plan.get("resolved_plan") or {})
        basis_raw = resolved.get("capital_basis_inr", logical.get("capital_basis_inr"))
        try:
            capital_basis = None if basis_raw is None else float(basis_raw)
        except (TypeError, ValueError):
            capital_basis = None
        buffer_raw = resolved.get("cash_buffer_pct", logical.get("cash_buffer_pct"))
        try:
            buffer_pct = 0.0 if buffer_raw is None else float(buffer_raw)
        except (TypeError, ValueError):
            buffer_pct = 0.0
        per_leg: List[Dict[str, Any]] = []
        total = 0.0
        missing: List[str] = []
        missing_basis: List[str] = []
        for leg in legs:
            symbol = str(leg.get("tradingsymbol") or leg.get("broker_symbol") or "")
            price = _as_float(leg.get("reference_price"))
            weight = leg.get("target_weight")
            if leg.get("signed_quantity") is not None or weight is None:
                quantity = abs(float(leg.get("signed_quantity") or 0.0))
                if price is None:
                    if quantity:
                        missing.append(symbol)
                    notional = 0.0
                else:
                    notional = quantity * abs(price)
            else:
                weight_value = abs(float(weight or 0.0))
                if capital_basis is None:
                    if weight_value:
                        missing_basis.append(symbol)
                    notional = 0.0
                else:
                    notional = weight_value * capital_basis * max(0.0, 1.0 - buffer_pct)
                quantity = (
                    notional / abs(price) if (price is not None and abs(price) > 0) else 0.0
                )
            total += notional
            per_leg.append({"tradingsymbol": symbol, "quantity": quantity, "notional_inr": notional})
        return {
            "total_notional_inr": total,
            "per_leg": per_leg,
            "reference_price_missing": sorted(set(missing)),
            "capital_basis_missing": sorted(set(missing_basis)),
            "instrument_count": len({row["tradingsymbol"] for row in per_leg if row["tradingsymbol"]}),
        }

    # -- post-plan exposure (per instrument, canonical coordinates) ---------


    def plan_exposure(
        self,
        plan: Mapping[str, Any],
        *,
        execution_environment: str,
    ) -> Dict[str, Any]:
        """Post-plan exposure, from the ONE shared rule in ``financing``.

        The ledger revalidates with exactly this function under its own lock, so
        admission cannot drift from the gate that actually claims capacity.
        """
        from backend.strategies.financing import plan_exposure

        with self.session_factory() as session:
            return plan_exposure(
                session, plan, execution_environment=execution_environment
            )



    def reconciliation_version(self, *, account_id: str) -> int:
        with self.session_factory() as session:
            row = session.execute(
                select(AccountReconciliationVersion).where(
                    AccountReconciliationVersion.account_id == str(account_id)
                )
            ).scalar_one_or_none()
            return int(row.version) if row is not None else 0

    # -- per-strategy risk policy (B2.5) ------------------------------------

    def declared_risk_policy(self, plan: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        """The risk policy the plan's OWN frozen version declared, or ``None``.

        Resolution walks only PERSISTED authority - the plan's proposal, the
        hosted job that produced it and the immutable version that job pinned -
        so a plan is never judged against a policy the strategy adopted later.
        An unreadable chain (an external run with no hosted job, or a store that
        cannot answer) is treated as "no declaration"; the options lane then
        refuses by name, which is the fail-closed reading.
        """
        plan_id = str(plan.get("plan_id") or "")
        if not plan_id:
            return None
        from sqlalchemy import or_

        from backend.strategies.attribution_models import StrategyPlan
        from backend.strategies.models import HostedStrategyVersion, StrategyJob

        try:
            with self.session_factory() as session:
                row = session.execute(
                    select(HostedStrategyVersion.risk_policy)
                    .join(
                        StrategyJob,
                        StrategyJob.version_id == HostedStrategyVersion.id,
                    )
                    .join(
                        StrategyPlan,
                        or_(
                            StrategyPlan.job_id == StrategyJob.id,
                            StrategyPlan.job_id.is_(None) & (StrategyPlan.strategy_run_id == StrategyJob.run_id),
                        ),
                    )
                    .where(
                        StrategyPlan.plan_id == plan_id,
                        StrategyPlan.strategy_id == StrategyJob.strategy_id,
                        StrategyPlan.account_id == StrategyJob.account_scope,
                        HostedStrategyVersion.strategy_id == StrategyJob.strategy_id,
                    )
                    .order_by(StrategyJob.created_at.desc())
                    .limit(1)
                ).scalar_one_or_none()
        except SQLAlchemyError:
            return None
        return dict(row) if isinstance(row, Mapping) else None

    def _risk_policy_gate(
        self,
        plan: Mapping[str, Any],
        *,
        policy: Optional[Mapping[str, Any]],
        exposure: Mapping[str, Any],
        notional: Mapping[str, Any],
        detail: Dict[str, Any],
        margin_evidence: Optional[Mapping[str, Any]],
        execution_environment: str,
    ) -> Optional[AdmissionVerdict]:
        """Enforce the effective per-strategy risk policy (B2.5).

        The options lane (an ENTRY, or an ADJUST that increases exposure) is
        gated on the whole policy; every other lane is only tightened by the
        notional limit, which composes with the allocation check
        rather than replacing them. EXITS and risk-REDUCING adjustments are never
        blocked: closing risk is not a decision this policy gets to refuse.
        """
        from backend.options.execution.plan_binding import (
            is_option_adjust_plan,
            is_option_entry_plan,
        )
        from backend.strategies.risk_policy import (
            classify_structure_family,
            effective_risk_policy,
            frozen_protection_stop,
            operator_risk_policy,
            platform_risk_ceiling,
            uncovered_ready_made_shorts,
            unhedged_target,
            worst_case_loss_inr,
        )

        is_adjust = is_option_adjust_plan(plan)
        is_option = is_adjust or is_option_entry_plan(plan)
        declared = self.declared_risk_policy(plan)
        ceiling = platform_risk_ceiling()
        operator = operator_risk_policy(policy) if is_option else {}
        if not is_option and declared is None and not ceiling:
            return None

        resolved = dict(plan.get("resolved_plan") or {})
        legs = [
            dict(leg)
            for leg in (resolved.get("legs") or [])
            if isinstance(leg, Mapping)
        ]
        if execution_environment == "live" and is_option_entry_plan(plan):
            from backend.options.strategy.ready_made import READY_MADE_STRUCTURES

            if resolved.get("structure_id") in READY_MADE_STRUCTURES:
                contracts = {(leg["expiry"], leg["option_type"], leg["strike"]) for leg in legs}
                if len(contracts) != len(legs) or any(not 0 < leg["quantity"] == leg["lot_size"] for leg in legs):
                    return AdmissionVerdict(False, "READY_MADE_LIVE_ONE_LOT_REQUIRED", detail)
                uncovered = uncovered_ready_made_shorts(legs)
                if uncovered:
                    return AdmissionVerdict(
                        False, "OPTION_NAKED_NOT_PERMITTED",
                        {**detail, "uncovered_expiry_types": sorted(uncovered)},
                    )
        if is_option and declared is None:
            return AdmissionVerdict(
                False,
                "STRATEGY_RISK_POLICY_MISSING",
                {
                    **detail,
                    "plan_id": str(plan.get("plan_id") or ""),
                    "message": (
                        "this strategy version declares no risk policy, so it may "
                        "not enter options exposure"
                    ),
                },
            )

        effective = effective_risk_policy(declared, operator, ceiling)
        detail["risk_policy_applies"] = True
        detail["risk_policy"] = {"declared": declared, "effective": effective}

        notional_limit = effective.get("notional_limit_inr")
        if notional_limit is not None:
            released_valuations = self._value_released_legs(
                plan, exposure=exposure, execution_environment=execution_environment
            )
            sources = [
                {
                    "coordinate": list(key),
                    "valuation_source": released_valuations.get(
                        key, ("", "unavailable")
                    )[1],
                }
                for key in self._released_leg_keys(exposure)
            ]
            target_notional, peak_notional, peak_unknown = self._risk_notionals(
                exposure=exposure,
                notional=notional,
                released_valuations=released_valuations,
            )
            enforced_notional = (
                target_notional
                if peak_notional is None
                else max(target_notional, peak_notional)
            )
            detail.update(
                {
                    "strategy_notional_limit_inr": notional_limit,
                    "strategy_target_notional_inr": target_notional,
                    "strategy_roll_peak_notional_inr": peak_notional,
                    "strategy_roll_peak_unavailable": peak_unknown,
                    "strategy_enforced_notional_inr": enforced_notional,
                    "released_leg_valuation_sources": sources,
                }
            )

        if not is_option:
            if notional_limit is not None:
                if notional["reference_price_missing"] or notional["capital_basis_missing"]:
                    return AdmissionVerdict(
                        False,
                        "REFERENCE_PRICE_UNAVAILABLE",
                        {
                            **detail,
                            "missing_for": notional["reference_price_missing"],
                            "capital_basis_missing_for": notional["capital_basis_missing"],
                            "message": (
                                "a strategy notional limit is declared but the plan "
                                "carries no reference price (or no frozen capital basis)"
                            ),
                        },
                    )
                if detail["strategy_enforced_notional_inr"] > float(notional_limit):
                    return AdmissionVerdict(
                        False, "STRATEGY_NOTIONAL_LIMIT_EXCEEDED", detail
                    )
            return None

        family = classify_structure_family(legs)
        detail["structure_family"] = family
        allowed_families = effective.get("allowed_structure_families")
        if allowed_families is not None and family not in set(allowed_families):
            return AdmissionVerdict(
                False,
                "OPTION_STRUCTURE_FAMILY_NOT_ALLOWED",
                {**detail, "allowed_structure_families": list(allowed_families)},
            )

        allowed_expiry = effective.get("expiry_policy")
        frozen_expiry_policy = str(resolved.get("expiry_policy") or "")
        if allowed_expiry is not None and frozen_expiry_policy:
            detail["expiry_policy"] = frozen_expiry_policy
            if frozen_expiry_policy not in set(allowed_expiry):
                return AdmissionVerdict(
                    False,
                    "OPTION_EXPIRY_POLICY_NOT_ALLOWED",
                    {
                        **detail,
                        "allowed_expiry_policies": list(allowed_expiry),
                        "message": (
                            "the frozen expiry policy is not one this version permits"
                        ),
                    },
                )

        protection_policy = resolved.get("protection_policy")
        frozen_naked = bool(
            isinstance(protection_policy, Mapping)
            and protection_policy.get("naked") is True
        )

        # A leg without a strategy-supplied reference price takes its entry
        # premium from the chain LTP frozen with the plan (the same evidence the
        # freeze validated), so relative/delta legs are priced, never guessed.
        chain_evidence = resolved.get("option_chain_evidence")
        evidence_legs = (
            chain_evidence.get("legs")
            if isinstance(chain_evidence, Mapping)
            and isinstance(chain_evidence.get("legs"), Mapping)
            else {}
        )
        priced_legs = []
        for leg in legs:
            if leg.get("reference_price") is None:
                frozen = evidence_legs.get(str(leg.get("instrument_id") or ""))
                if isinstance(frozen, Mapping) and frozen.get("ltp") is not None:
                    leg = {**leg, "reference_price": frozen.get("ltp")}
            priced_legs.append(leg)
        legs = priced_legs

        missing_reference_prices = []
        for leg in legs:
            try:
                reference_price = float(leg.get("reference_price"))
            except (TypeError, ValueError):
                reference_price = None
            if reference_price is None or not math.isfinite(reference_price):
                missing_reference_prices.append(
                    str(
                        leg.get("tradingsymbol")
                        or leg.get("broker_symbol")
                        or leg.get("instrument_id")
                        or "<unknown>"
                    )
                )
        if missing_reference_prices:
            return AdmissionVerdict(
                False,
                "REFERENCE_PRICE_UNAVAILABLE",
                {
                    **detail,
                    "reference_price_missing": sorted(set(missing_reference_prices)),
                    "message": (
                        "the option loss calculation requires a frozen entry premium "
                        "for every leg; no premium is guessed"
                    ),
                },
            )

        unhedged = unhedged_target(plan)
        naked_permitted = effective.get("naked_permitted")
        detail["naked_permitted"] = naked_permitted
        if unhedged is not None and naked_permitted is False:
            return AdmissionVerdict(
                False,
                "OPTION_NAKED_NOT_PERMITTED",
                {
                    **detail,
                    "frozen_naked": frozen_naked,
                    "message": (
                        "the target leaves a short leg uncovered and the effective "
                        "policy explicitly denies naked exposure"
                    ),
                    **unhedged,
                },
            )
        if unhedged is not None and not frozen_protection_stop(protection_policy):
            return AdmissionVerdict(
                False,
                "OPTION_NAKED_REQUIRES_STOP",
                {
                    **detail,
                    "frozen_naked": frozen_naked,
                    "reason": "naked_exposure_requires_protective_exit_rule",
                    "message": (
                        "a naked option structure requires at least one frozen option "
                        "protection exit rule on an enforceable safety metric"
                    ),
                    **unhedged,
                },
            )

        if unhedged is not None and (
            declared.get("naked_permitted") is not True or naked_permitted is not True or not frozen_naked
        ):
            return AdmissionVerdict(
                False, "OPTION_NAKED_NOT_PERMITTED",
                {**detail, **unhedged, "frozen_naked": frozen_naked,
                 "reason": "uncovered_target_requires_version_permission_and_frozen_intent"},
            )

        worst_loss = worst_case_loss_inr(legs)
        frozen_max_loss = self._frozen_max_loss(resolved)
        loss_ceiling = _min_optional(effective.get("max_loss_inr"), frozen_max_loss)
        detail.update(
            {
                "worst_case_loss_inr": worst_loss,
                "frozen_max_loss_inr": frozen_max_loss,
                "effective_max_loss_inr": loss_ceiling,
            }
        )
        if worst_loss is None:
            # An unbounded structure has no numeric ceiling to check. Explicit
            # denial still wins; otherwise the option protection engine is the
            # safety boundary and must carry an exit rule.
            if naked_permitted is False or not frozen_protection_stop(protection_policy):
                return AdmissionVerdict(
                    False,
                    "OPTION_NAKED_NOT_PERMITTED"
                    if naked_permitted is False
                    else "OPTION_NAKED_REQUIRES_STOP",
                    {
                        **detail,
                        "reason": (
                            "naked_permission_explicitly_denied"
                            if naked_permitted is False
                            else "unbounded_loss_requires_protective_exit_rule"
                        ),
                        "message": (
                            "an unbounded structure is only admitted when the frozen "
                            "option protection policy carries a protective exit rule"
                        ),
                    },
                )
        elif loss_ceiling is not None and worst_loss > float(loss_ceiling):
            return AdmissionVerdict(
                False,
                "OPTION_MAX_LOSS_EXCEEDED",
                {**detail, "max_loss_inr": loss_ceiling},
            )

        if notional_limit is not None:
            if (
                notional["reference_price_missing"]
                or exposure["unvalued"]
                or peak_unknown
            ):
                return AdmissionVerdict(
                    False,
                    "REFERENCE_PRICE_UNAVAILABLE",
                    {
                        **detail,
                        "missing_for": notional["reference_price_missing"],
                        "unvalued": exposure["unvalued"],
                        "reason": (
                            "held_book_unpriceable" if peak_unknown else None
                        ),
                        "message": (
                            "a strategy notional limit is declared but the frozen "
                            "target or the held book carries no usable price; an "
                            "adjust's overlap cannot be bounded against the "
                            "post-plan book, so the limit refuses instead"
                        ),
                    },
                )
            if detail["strategy_enforced_notional_inr"] > float(notional_limit):
                return AdmissionVerdict(False, "STRATEGY_NOTIONAL_LIMIT_EXCEEDED", detail)

        margin_limit = effective.get("margin_limit_inr")
        if margin_limit is not None:
            required_margin = None
            if isinstance(margin_evidence, Mapping):
                required_margin = _as_float(margin_evidence.get("required_margin_inr"))
            if required_margin is None or not math.isfinite(required_margin) or required_margin < 0:
                # No margin source is invented here: without evidence the limit
                detail["margin_check"] = "unavailable"
                return AdmissionVerdict(
                    False,
                    _option_margin_refusal("MARGIN_UNAVAILABLE", plan),
                    {**detail, "message": "No authoritative margin evidence is available"},
                )
            else:
                detail.update(
                    {
                        "margin_check": "enforced",
                        "margin_required_inr": required_margin,
                        "margin_limit_inr": float(margin_limit),
                    }
                )
                if margin_evidence.get("margin_basis") is not None:
                    detail["margin_basis"] = str(margin_evidence["margin_basis"])
                if required_margin > float(margin_limit):
                    return AdmissionVerdict(
                        False,
                        "MARGIN_INSUFFICIENT",
                        {**detail, "reason": "strategy_margin_limit"},
                    )
        return None

    @staticmethod
    def _released_leg_keys(exposure: Mapping[str, Any]) -> Set[Tuple[str, str]]:
        return {
            tuple(row.get("coordinate") or ())
            for row in exposure.get("per_instrument") or []
            if int(row.get("current_quantity") or 0) != 0
            and int(row.get("target_quantity") or 0) == 0
        }

    def _value_released_legs(
        self,
        plan: Mapping[str, Any],
        *,
        exposure: Mapping[str, Any],
        execution_environment: str,
    ) -> Dict[Tuple[str, str], Tuple[float, str]]:
        """Price released roll legs from the platform's own durable evidence.

        Confirmed fills win; the unique binding to the entry plan is the fallback.
        Absent keys remain unknown and fail closed at the notional check.
        """
        released_keys = self._released_leg_keys(exposure)
        if not released_keys:
            return {}
        strategy_id = str(plan.get("strategy_id") or "")
        account_id = str(plan.get("account_id") or "")
        resolved = plan.get("resolved_plan")
        option_run = (
            dict(resolved.get("option_run") or {})
            if isinstance(resolved, Mapping) and isinstance(resolved.get("option_run"), Mapping)
            else {}
        )
        option_run_id = str(option_run.get("option_run_id") or "")
        if not strategy_id or not account_id or not option_run_id:
            return {}

        from backend.strategies.attribution_models import (
            StrategyPlan,
            StrategyPlanOptionRun,
        )

        own_prices = self._own_fill_prices(option_run_id, released_keys=released_keys)
        with self.session_factory() as session:
            opening_row = session.execute(
                select(StrategyPlan.resolved_plan)
                .join(
                    StrategyPlanOptionRun,
                    StrategyPlanOptionRun.plan_id == StrategyPlan.plan_id,
                )
                .where(
                    StrategyPlanOptionRun.option_run_id == option_run_id,
                    StrategyPlanOptionRun.phase == "entry",
                    StrategyPlanOptionRun.strategy_id == strategy_id,
                    StrategyPlanOptionRun.account_id == account_id,
                    StrategyPlanOptionRun.execution_environment
                    == str(execution_environment),
                )
                .order_by(StrategyPlanOptionRun.created_at, StrategyPlanOptionRun.plan_id)
                .limit(1)
            ).first()

        opening_legs: List[Mapping[str, Any]] = []
        if opening_row is not None and isinstance(opening_row[0], Mapping):
            opening_legs = [
                leg
                for leg in (opening_row[0].get("legs") or [])
                if isinstance(leg, Mapping)
            ]
        opening_prices = self._opening_plan_prices(opening_legs, released_keys)

        valuations: Dict[Tuple[str, str], Tuple[float, str]] = {}
        for key in released_keys:
            if key in own_prices:
                valuations[key] = (own_prices[key], "own_fills")
            elif key in opening_prices:
                valuations[key] = (opening_prices[key], "opening_plan")
        return valuations

    def _own_fill_prices(
        self,
        option_run_id: str,
        *,
        released_keys: Set[Tuple[str, str]],
    ) -> Dict[Tuple[str, str], float]:
        """The volume-weighted average of each named leg's confirmed fills."""
        store = self._option_run_store
        if store is None:
            from backend.options.execution.durable_store import DurableOptionRunStore

            store = DurableOptionRunStore(session_factory=self.session_factory)
        try:
            with self.session_factory() as session:
                run = store.get_run_in_session(session, option_run_id)
        except (KeyError, SQLAlchemyError, TypeError, ValueError):
            return {}

        leg_keys: Dict[str, Tuple[str, str]] = {}
        symbols: Dict[str, Tuple[str, str]] = {}
        for leg in getattr(run, "legs", []) or []:
            if not isinstance(leg, Mapping):
                continue
            metadata = (
                leg.get("metadata")
                if isinstance(leg.get("metadata"), Mapping)
                else {}
            )
            identity = str(
                metadata.get("instrument_id")
                or leg.get("instrument_id")
                or leg.get("tradingsymbol")
                or ""
            )
            key = (identity, str(leg.get("product") or "").upper())
            leg_id = str(leg.get("leg_id") or "")
            symbol = str(leg.get("tradingsymbol") or "").upper()
            if leg_id:
                leg_keys[leg_id] = key
            if symbol:
                symbols[symbol] = key

        totals: Dict[Tuple[str, str], Tuple[float, float]] = {}
        for trade in getattr(run, "trades", []) or []:
            if not isinstance(trade, Mapping):
                continue
            key = leg_keys.get(str(trade.get("leg_id") or ""))
            if key is None:
                key = symbols.get(str(trade.get("tradingsymbol") or "").upper())
            if key not in released_keys:
                continue
            quantity = _as_float(trade.get("quantity") or trade.get("filled_quantity"))
            price = _as_float(
                trade.get("price")
                or trade.get("fill_price")
                or trade.get("average_price")
            )
            if quantity is None or price is None or quantity <= 0 or price <= 0:
                continue
            value, filled = totals.get(key, (0.0, 0.0))
            totals[key] = (
                value + abs(quantity) * abs(price),
                filled + abs(quantity),
            )
        return {
            key: value / filled for key, (value, filled) in totals.items() if filled > 0
        }

    @staticmethod
    def _opening_plan_prices(
        legs: Sequence[Mapping[str, Any]],
        released_keys: Set[Tuple[str, str]],
    ) -> Dict[Tuple[str, str], float]:
        prices: Dict[Tuple[str, str], float] = {}
        for leg in legs:
            identity = str(
                leg.get("instrument_id")
                or leg.get("canonical_instrument_id")
                or leg.get("tradingsymbol")
                or ""
            )
            key = (identity, str(leg.get("product") or "").upper())
            if key not in released_keys:
                continue
            price = _as_float(leg.get("reference_price"))
            if price is not None and price > 0:
                prices[key] = abs(price)
        return prices

    @staticmethod
    def _valued_current_held(
        exposure: Mapping[str, Any],
        released_prices: Mapping[Tuple[str, str], float],
    ) -> Tuple[float, bool]:
        """Value the pre-plan book; released legs may come from durable evidence."""
        total = 0.0
        unknown = False
        for row in exposure.get("per_instrument") or []:
            quantity = int(row.get("current_quantity") or 0)
            if quantity == 0:
                continue
            target = int(row.get("target_quantity") or 0)
            notional = _as_float(row.get("notional_inr"))
            if target != 0 and notional is not None:
                total += abs(quantity) * float(notional) / abs(target)
                continue
            price = released_prices.get(tuple(row.get("coordinate") or ()))
            if price is None:
                unknown = True
            else:
                total += abs(quantity) * float(price)
        return total, unknown

    def _risk_notionals(
        self,
        *,
        exposure: Mapping[str, Any],
        notional: Mapping[str, Any],
        released_valuations: Optional[Mapping[Tuple[str, str], Tuple[float, str]]] = None,
    ) -> Tuple[float, Optional[float], bool]:
        """The frozen target's notional and the overlap peak held during a roll.

        The peak is the pre-plan book plus coordinates the target opens fresh.
        A released leg absent from the roll plan is valued only from the run's
        confirmed fills or its opening plan; without one of those, the peak is
        UNKNOWN rather than zero.
        """
        target_notional = float(notional["total_notional_inr"] or 0.0)
        released_prices = {
            key: value[0] for key, value in (released_valuations or {}).items()
        }
        held, held_unknown = self._valued_current_held(exposure, released_prices)
        opens_new = any(
            row.get("increases_exposure") and int(row.get("current_quantity") or 0) == 0
            for row in exposure["per_instrument"]
        )
        if held_unknown:
            return target_notional, None, opens_new
        opening = 0.0
        for row in exposure["per_instrument"]:
            if not row.get("increases_exposure"):
                continue
            if int(row.get("current_quantity") or 0) != 0:
                continue
            if row.get("notional_inr") is None:
                return target_notional, None, True
            opening += float(row["notional_inr"])
        return target_notional, held + opening, False

    @staticmethod
    def _frozen_max_loss(resolved: Mapping[str, Any]) -> Optional[float]:
        """The strategy-supplied ``max_loss`` the frozen plan carries, if any."""
        block = resolved.get("max_loss")
        if not isinstance(block, Mapping):
            return None
        return _as_float(block.get("max_loss_inr"))

    # -- the verdict --------------------------------------------------------

    @staticmethod
    def _turnover_refusal(plan, exposure):
        """Both buys and sales count at the frozen price, after lot rounding."""
        resolved = plan.get("resolved_plan") or {}
        if plan.get("plan_kind") != "target_weights" or "max_turnover_inr" not in resolved:
            return None
        limit = _finite_evidence(resolved["max_turnover_inr"])
        prices = {(str(leg["instrument_id"]), leg["product"]): _finite_evidence(leg.get("reference_price"))
                  for leg in resolved["legs"]}
        total = 0.0
        for row in exposure["per_instrument"]:
            if row["order_quantity"]:
                price = prices.get(tuple(row["coordinate"]))
                if price is None or price <= 0:
                    return AdmissionVerdict(False, "REFERENCE_PRICE_UNAVAILABLE", {"coordinate": row["coordinate"]})
                total += abs(row["order_quantity"]) * price
        if limit is None or total > limit:
            return AdmissionVerdict(False, "PORTFOLIO_TURNOVER_LIMIT", {"turnover_inr": total, "max_turnover_inr": limit})
        return None

    def evaluate(
        self,
        plan: Mapping[str, Any],
        *,
        execution_environment: str = "live",
        now: Optional[datetime] = None,
        margin_evidence: Optional[Mapping[str, Any]] = None,
        paper_funds: Optional[Mapping[str, Any]] = None,
        peak_capacity_inr: Optional[float] = None,
        realized_loss_inr: Optional[float] = None,
        account_day_pnl_inr: Optional[float] = None,
        account_daily_loss_cap_inr: Optional[float] = None,
        account_loss_settings_unavailable: bool = False,
        catalog_state: Optional[Mapping[str, Any]] = None,
        exclude_plan_id: Optional[str] = None,
        db: Optional[Any] = None,
    ) -> AdmissionVerdict:
        """Evaluate every control in order; the first refusal wins (D-2).

        Evidence is passed in rather than fetched: the same plan and the same
        evidence must always produce the same verdict, and a caller that cannot
        obtain evidence passes ``None`` (which fails closed where it matters)
        rather than having admission reach for the network.

        ``realized_loss_inr`` is today's realized LOSS for this strategy as a
        non-negative magnitude (0 when flat or in profit), and
        ``account_daily_loss_cap_inr``/``account_day_pnl_inr`` are the
        account-wide cap and the broker's own day P&L. Both controls refuse only
        an exposure-INCREASING plan; a reduction is never blocked by a loss.

        ``exclude_plan_id`` is set by the SEND-TIME live re-evaluation, where the
        plan has already claimed its own reservation: its own claim is not
        capacity held BESIDE the plan, and the requirement is added separately.
        Reserve-time admission (and every other caller) passes nothing, so every
        existing reservation still counts.

        Staged live release passes the transaction already holding the account
        lock so both the expiry sweep and capacity read can reuse it.
        """
        moment = now or _utcnow()
        environment = str(execution_environment or "live").lower()
        strategy_id = str(plan.get("strategy_id") or "")
        account_id = str(plan.get("account_id") or "")
        is_live = environment == "live"

        try:
            with (db.begin_nested() if db is not None else nullcontext()):
                self._reservation_ledger.expire_lapsed(
                    account_id=account_id,
                    strategy_id=strategy_id,
                    execution_environment=environment,
                    now=moment,
                    db=db,
                )
        except Exception:  # noqa: BLE001 - a sweep fault must not change admission
            logger.warning(
                "lapsed reservation sweep failed for strategy %s in %s",
                strategy_id,
                environment,
                exc_info=True,
            )

        from backend.strategies.attribution import SqlAttributionStore
        from backend.strategies.financing import (
            capacity_held, increases_exposure, option_direction_conflict, plan_exposure,
        )
        from backend.options.protection.backup_stop import backup_increase_blocker
        from backend.strategies.manual_intervention import manual_intervention_blocker

        notional = self.plan_notional(plan)
        # The book and the reservation offsets must come from the same publication.
        with (nullcontext(db) if db is not None else self.session_factory()) as session:
            SqlAttributionStore._lock_projection(session, account_id, strategy_id, environment, shared=True)
            exposure = plan_exposure(session, plan, execution_environment=environment)
            increasing = increases_exposure(exposure)
            turnover_refusal = self._turnover_refusal(plan, exposure)
            if turnover_refusal:
                return turnover_refusal
            if increasing:
                conflict = option_direction_conflict(session, plan, execution_environment=environment)
                if conflict:
                    return AdmissionVerdict(False, "OPTION_DIRECTION_CONFLICT", conflict)
                if is_live:
                    for blocker in (manual_intervention_blocker, backup_increase_blocker):
                        incident = blocker(session, strategy_id=strategy_id, account_id=account_id)
                        if incident:
                            return AdmissionVerdict(False, incident["reason"], incident)
            capacity = capacity_held(
                session, account_id=account_id, strategy_id=strategy_id,
                execution_environment=environment, exclude_plan_id=exclude_plan_id,
            )
        from .shared_options import ACCOUNT_KEY, KEY, funding_grants, grant_matches_plan, headroom, investing

        policy = self.policy_for(strategy_id)
        shared = None
        allocated_pool = None
        if increasing:
            with (nullcontext(db) if db is not None else self.session_factory()) as session:
                grant = funding_grants(session, account_id, environment).get(strategy_id)
                if grant is not None and ACCOUNT_KEY in grant.policy_snapshot:
                    allocation = (grant.policy_snapshot.get("admission") or {}).get("allocation_inr")
                    if (not grant_matches_plan(session, grant, plan, moment) or allocation is None
                            or (policy or {}).get("allocation_inr") != allocation):
                        return AdmissionVerdict(False, "ACCOUNT_FUNDING_POLICY_MISMATCH", {"strategy_id": strategy_id})
                    allocated_pool = grant.policy_snapshot[ACCOUNT_KEY]
                elif grant is not None:
                    if (not grant_matches_plan(session, grant, plan, moment)
                            or (policy or {}).get("allocation_inr") is not None
                            or (policy or {}).get("daily_loss_budget_inr") is not None):
                        return AdmissionVerdict(False, "SHARED_OPTIONS_POLICY_MISMATCH", {"strategy_id": strategy_id})
                    shared = grant.policy_snapshot[KEY]
        if is_live and increasing and shared is None and (
            policy is None or policy.get("account_id") != account_id
            or _finite_evidence(policy.get("allocation_inr")) is None
        ):
            return AdmissionVerdict(
                False, "ADMISSION_POLICY_MISSING",
                {"strategy_id": strategy_id, "execution_environment": environment,
                 "message": "A live increase requires a recorded allocation or explicit shared options grant"},
            )

        resolved_for_roll = plan.get("resolved_plan") or {}
        roll_role = str((resolved_for_roll.get("roll") or {}).get("role") or "")
        if exposure.get("roll_peer_mismatches") and roll_role == "open_new":
            return AdmissionVerdict(
                False,
                "ROLL_PEER_MISMATCH",
                {
                    "roll_peer_mismatches": exposure["roll_peer_mismatches"],
                    "message": (
                        "The frozen roll peer does not match the strategy's current "
                        "attributed book; re-freeze the roll from attributed evidence."
                    ),
                },
            )
        if is_live:
            market_refusal = self._market_session_refusal(plan, moment=moment)
            if market_refusal is not None:
                return market_refusal
        # The enforced requirement is the INCREMENTAL funding the plan needs, not
        # the whole target book: re-applying an unchanged target costs nothing,
        # and a sell leg funds nothing until it actually fills.
        requirement = float(exposure["incremental_funding_inr"])
        # The book already carries published fills. Add only other commitments
        # that still sit outside it.
        pending = float(capacity["held_inr"])
        # STAGED FINANCING (CNC portfolio lane only): a rebalance that both
        # REDUCES and INCREASES exposure places its reductions first and releases
        # each dependent increase only against a CONFIRMED reduction
        # (``execution.PaperPlanExecutor``), with the paper runtime's own
        # per-order cash check enforcing the actual money. Such a plan must
        # therefore not be refused merely because the account's cash is short of
        # the whole incremental requirement BEFORE the reductions execute - the
        # shortfall is funded by the plan's own confirmed releases, never by a
        # projected sale. Futures rolls (acquire-first) and option structures own
        # their own sequencing and are deliberately excluded, exactly as in the
        # executor.
        from backend.strategies.execution import CNC_REBALANCE_PLAN_KINDS

        resolved_plan = dict(plan.get("resolved_plan") or {})
        # The product must be the CNC cash segment on EVERY leg. An
        # ``intent_bundle`` also carries futures (NRML) and MIS shapes, and those
        # are margined differently and sequenced by their own domain rules; the
        # generic portfolio sell-before-buy staging must never adopt them.
        leg_products = {
            str(leg.get("product") or "").upper()
            for leg in (resolved_plan.get("legs") or [])
        }
        cnc_lane = (
            str(plan.get("plan_kind") or "") in CNC_REBALANCE_PLAN_KINDS
            and not resolved_plan.get("roll")
            and bool(leg_products)
            and leg_products == {"CNC"}
        )
        order_quantities = [
            int(row.get("order_quantity") or 0)
            for row in exposure["per_instrument"]
            if int(row.get("order_quantity") or 0) != 0
        ]
        staged_plan = bool(
            cnc_lane
            and any(quantity < 0 for quantity in order_quantities)
            and any(quantity > 0 for quantity in order_quantities)
        )
        # A frozen CNC target below zero is a SHORT: either an explicit short
        # target, or a reduction that crosses flat into one. The live lane
        # refuses it by name below (``STAGED_CNC_SHORT_UNSUPPORTED``).
        cnc_short = bool(
            cnc_lane
            and any(
                int(row.get("target_quantity") or 0) < 0
                for row in exposure["per_instrument"]
            )
        )
        detail: Dict[str, Any] = {
            "execution_environment": environment,
            "plan_requirement_inr": requirement,
            "incremental_funding_inr": requirement,
            "staged_financing_lane": staged_plan,
            "cnc_short": cnc_short,
            # The part of the requirement a staged plan funds from its OWN
            # reductions, and therefore must NOT be reserved against free cash at
            # claim time. It is authorized later, per increase, against confirmed
            # account money.
            "staged_increase_inr": (float(requirement) if staged_plan else None),
            "current_exposure_inr": exposure["current_exposure_inr"],
            "desired_exposure_inr": exposure["desired_exposure_inr"],
            "pending_commitments_inr": pending,
            "unfilled_commitments_inr": capacity["unfilled_commitments_inr"],
            "consumed_unpublished_inr": capacity["consumed_unpublished_inr"],
            "consumed_published_inr": capacity["consumed_published_inr"],
            # ISO string, not a ``datetime``: this detail is persisted verbatim
            # into the execution request's JSON columns, and a raw datetime
            # cannot be serialized by the durable write.
            "projection_published_at": (
                None
                if capacity["projection_published_at"] is None
                else capacity["projection_published_at"].isoformat()
            ),
            "consumed_history_inr": (
                capacity["consumed_published_inr"] + capacity["consumed_unpublished_inr"]
            ),
            "post_instruments": exposure["post_instruments"],
            "per_instrument": exposure["per_instrument"],
            "unresolved_projection_facts": exposure["unresolved_projection_facts"],
            "per_leg": notional["per_leg"],
        }

        if increasing and policy is not None and policy.get("allocation_inr") is not None:
            if notional["reference_price_missing"] or notional["capital_basis_missing"]:
                # A configured notional limit with no price - or a weighted leg with
                # no frozen capital basis - is unknown evidence, and unknown evidence
                # never admits.
                return AdmissionVerdict(
                    False,
                    "REFERENCE_PRICE_UNAVAILABLE",
                    {
                        **detail,
                        "missing_for": notional["reference_price_missing"],
                        "capital_basis_missing_for": notional["capital_basis_missing"],
                        "message": (
                            "A notional limit is configured but the plan carries no "
                            "reference price (or no frozen capital basis for a weighted leg)"
                        ),
                    },
                )
            if exposure["unvalued"]:
                # An unchanged HELD coordinate the plan does not price is unknown
                # evidence about this strategy's own book: refusing by name is the
                # honest behaviour, and valuing it as zero would under-state the
                # projection.
                return AdmissionVerdict(
                    False,
                    "POSITION_VALUATION_UNAVAILABLE",
                    {
                        **detail,
                        "unvalued": exposure["unvalued"],
                        "message": (
                            "A notional limit is configured but a coordinate in this "
                            "strategy's post-plan book carries no valid price or size"
                        ),
                    },
                )

            current = float(exposure["current_exposure_inr"] or 0.0)
            desired = float(exposure["desired_exposure_inr"] or 0.0)
            # The budget test is on the DESIRED POST-PLAN book: what the strategy
            # will hold once the plan is done. Testing the pre-plan book plus the
            # whole plan (the old shape) charged a full-target rebalance twice and
            # refused a fully-allocated sell-A/buy-B even when the post-plan book
            # fits the budget.
            projected = desired + pending
            from backend.strategies.financing import staged_funding

            staging = staged_funding(
                allocation_inr=policy["allocation_inr"],
                current_exposure_inr=current,
                pending_commitments_inr=pending,
                incremental_funding_inr=requirement,
            )
            detail.update(
                {
                    "allocation_inr": policy["allocation_inr"],
                    "attributed_consumption_inr": current,
                    "active_reserved_inr": pending,
                    "projected_inr": projected,
                    "post_plan_projected_inr": projected,
                    "pre_plan_projected_inr": current + pending + requirement,
                    **staging,
                }
            )
            if projected > float(policy["allocation_inr"]):
                return AdmissionVerdict(False, "ALLOCATION_EXCEEDED", detail)

        net_stop = False
        if is_live and increasing:
            from .setup_loss import admission_check

            stop = admission_check(self.session_factory, account_id, strategy_id, moment)
            if stop.refusal:
                return AdmissionVerdict(False, stop.refusal, {**detail, "setup_loss_stop": True})
            net_stop = stop.active

        if increasing and not net_stop and policy is not None and policy.get("daily_loss_budget_inr") is not None:
            budget = float(policy["daily_loss_budget_inr"])
            detail.update(
                {
                    "daily_loss_budget_inr": budget if math.isfinite(budget) else None,
                    "realized_loss_inr": _finite_evidence(realized_loss_inr),
                }
            )
            if detail["realized_loss_inr"] is None or not math.isfinite(budget):
                # An unreadable attributed realized-loss source must not read as
                # "the budget is satisfied". The caller passes None only when it
                # could not obtain today's realized P&L for this strategy.
                return AdmissionVerdict(
                    False,
                    "DAILY_LOSS_BUDGET_UNAVAILABLE",
                    {
                        **detail,
                        "message": (
                            "A daily-loss budget is configured but today's attributed "
                            "realized P&L could not be read; refusing rather than "
                            "silently not enforcing it."
                        ),
                    },
                )
            if float(realized_loss_inr) >= budget:
                return AdmissionVerdict(
                    False,
                    "DAILY_LOSS_BUDGET_EXCEEDED",
                    {
                        **detail,
                        "message": (
                            "Today's realized loss for this strategy has reached its "
                            "daily_loss_budget_inr; only risk-reducing plans are allowed."
                        ),
                    },
                )

        if is_live and increasing and account_loss_settings_unavailable:
            return AdmissionVerdict(
                False,
                "ACCOUNT_LOSS_SETTINGS_UNAVAILABLE",
                {**detail, "message": "Account loss settings unavailable. Only reductions are allowed."},
            )

        if is_live and increasing and account_daily_loss_cap_inr is not None:
            cap = float(account_daily_loss_cap_inr)
            detail.update(
                {
                    "account_daily_loss_cap_inr": cap if math.isfinite(cap) else None,
                    "account_day_pnl_inr": _finite_evidence(account_day_pnl_inr),
                }
            )
            # Unknown evidence fails closed: with a cap configured, a broker day
            # P&L that cannot be read refuses new exposure like a reached cap.
            evidence_unavailable = detail["account_day_pnl_inr"] is None or not math.isfinite(cap)
            cap_reached = evidence_unavailable or float(account_day_pnl_inr) <= -cap
            if cap_reached:
                return AdmissionVerdict(
                    False,
                    "ACCOUNT_DAILY_LOSS_CAP_REACHED",
                    {
                        **detail,
                        "evidence": (
                            "unavailable" if evidence_unavailable else "read"
                        ),
                        "message": (
                            "The account-wide daily loss cap is configured and the "
                            "broker's day P&L is at or below it (or could not be read); "
                            "only risk-reducing plans are allowed."
                        ),
                    },
                )

        # The strategy's OWN declared risk policy (B2.5), resolved from the
        # immutable version the plan was produced under and enforced here so
        # request creation, approval and paper/live admission all see one answer.
        risk_refusal = self._risk_policy_gate(
            plan,
            policy=policy,
            exposure=exposure,
            notional=notional,
            detail=detail,
            margin_evidence=margin_evidence,
            execution_environment=environment,
        ) if increasing else None
        if risk_refusal is not None:
            return risk_refusal

        state = dict(catalog_state or {})
        if not state:
            state = self._catalog_state(plan)
        detail["catalog_state"] = state.get("state")
        if str(state.get("state") or "valid") != "valid":
            # Reuses the Phase 3 derived invalidation: only a change RELEVANT to a
            # pinned instrument refuses, so an unrelated catalog update does not.
            return AdmissionVerdict(False, "CATALOG_INVALID", detail)

        product_refusal = self._product_refusal(plan, environment=environment)
        if product_refusal is not None:
            return AdmissionVerdict(False, "SESSION_PRODUCT_INVALID", {**detail, **product_refusal})

        if is_live and increasing and any(
            "MCX" in (leg.get("broker_exchange"), leg.get("exchange"))
            for leg in resolved_plan.get("legs") or ()
        ):
            # The contract catalog does not pin tender dates or separate MCX
            # authority. A calendar alone cannot authorize physical exposure.
            return AdmissionVerdict(False, "MCX_TENDER_WINDOW_UNVERIFIED", detail)

        # Futures precheck the PEAK, not a leg: a roll holds the old contract while
        # the replacement is acquired, and discovering that shortfall at the broker
        # is how a roll ends up half executed.
        futures_legs = [
            leg
            for leg in (plan.get("resolved_plan") or {}).get("legs") or []
            if str(leg.get("instrument_type") or "").upper() == "FUT"
        ]
        if futures_legs and increasing:
            from backend.strategies.futures_margin import (
                contract_refusal,
                futures_peak_refusal,
                peak_margin_evidence,
            )

            old_legs = list((plan.get("resolved_plan") or {}).get("old_legs") or [])
            if is_live:
                refusal = contract_refusal(futures_legs, old_legs, now=moment, acquiring=roll_role == "open_new")
                if refusal:
                    return AdmissionVerdict(False, refusal, detail)
            peak = peak_margin_evidence(
                new_legs=futures_legs, old_legs=old_legs, margin_engine=self._margin_engine
            )
            detail["peak_margin"] = peak
            # Compared against a MARGIN capacity the caller supplies, never against
            # the notional allocation: those measure different things, and conflating
            # them would refuse a plan the allocation permitted.
            refusal = futures_peak_refusal(peak=peak, available_inr=peak_capacity_inr)
            if refusal is not None:
                return AdmissionVerdict(False, "MARGIN_INSUFFICIENT", {**detail, **refusal})

        if is_live and increasing:
            if cnc_short:
                # A live CNC leg targets a SHORT. The cash segment is long-only,
                # so a short target - or a reduction that crosses flat into one -
                # can never enter the staged lane: its "funding" reduction would
                # be opening a liability the broker margins on its own terms.
                # Refused by NAME rather than falling through to a generic one.
                return AdmissionVerdict(
                    False,
                    "STAGED_CNC_SHORT_UNSUPPORTED",
                    {
                        **detail,
                        "message": (
                            "a live CNC leg targets a SHORT position; the staged "
                            "sell-before-buy lane is long-only and never opens or "
                            "crosses into a short"
                        ),
                    },
                )
            margin = dict(margin_evidence or {})
            if not margin or margin.get("usable") is None:
                return AdmissionVerdict(
                    False,
                    _option_margin_refusal("MARGIN_UNAVAILABLE", plan),
                    {**detail, "message": "No authoritative margin evidence is available"},
                )
            as_of = _coerce_datetime(margin.get("as_of"))
            if as_of is None:
                return AdmissionVerdict(
                    False,
                    _option_margin_refusal("MARGIN_QUOTE_STALE", plan),
                    {**detail, "message": "Margin evidence carries no as_of"},
                )
            age = (moment - as_of).total_seconds()
            detail["margin_age_seconds"] = age
            if not 0 <= age <= margin_max_age_seconds():
                return AdmissionVerdict(
                    False,
                    _option_margin_refusal("MARGIN_QUOTE_STALE", plan),
                    {**detail, "margin_age_seconds": age, "max_age_seconds": margin_max_age_seconds()},
                )
            available = _finite_evidence(margin.get("usable"))
            if available is None:
                return AdmissionVerdict(False, _option_margin_refusal("MARGIN_UNAVAILABLE", plan), detail)
            if resolved_plan.get("target_kind") == "option_structure":
                peak = _finite_evidence(margin.get("required_margin_inr"))
                if peak is None or peak < 0:
                    return AdmissionVerdict(False, _option_margin_refusal("MARGIN_UNAVAILABLE", plan), detail)
                requirement = max(requirement, peak)
                detail.update(plan_requirement_inr=requirement, margin_required_inr=peak)
                if shared is None and policy is not None and requirement + pending > policy["allocation_inr"]:
                    return AdmissionVerdict(False, "ALLOCATION_EXCEEDED", detail)
            if futures_legs:
                quoted = _finite_evidence(margin.get("required_margin_inr"))
                peer = _finite_evidence(margin.get("old_contract_margin_inr")) if old_legs else 0.0
                if quoted is None or quoted <= 0 or peer is None or (old_legs and peer <= 0):
                    return AdmissionVerdict(False, "MARGIN_UNAVAILABLE", detail)
                quoted_peak = quoted + peer
                requirement = max(requirement, quoted_peak)
                detail.update(plan_requirement_inr=requirement, broker_peak_margin_inr=quoted_peak)
                if requirement + pending > policy["allocation_inr"]:
                    return AdmissionVerdict(False, "ALLOCATION_EXCEEDED", detail)
                if quoted_peak > available:
                    return AdmissionVerdict(False, "MARGIN_INSUFFICIENT", detail)
            detail["margin_available_inr"] = available
            # The ACCOUNT's own constraint, distinct from the strategy budget: the
            # pipeline hands this to the reservation ledger so two strategies can
            # never reserve the same actual account funds.
            detail["account_available_inr"] = available
            if available is not None and available < requirement:
                if staged_plan and str(plan.get("plan_kind") or "") == LIVE_STAGED_PLAN_KIND:
                    # C1.1: a LIVE CNC ``target_weights`` rebalance may trade on
                    # its OWN confirmed reductions exactly as paper does. Whole-plan
                    # cash being short is NOT a refusal here - the shortfall is
                    # recorded, and the live sequence withholds every dependent buy
                    # behind its filled reductions (and, from S2, the release gate).
                    # A projected or partial sale never supplies money.
                    detail["staged_financing_shortfall_inr"] = float(
                        requirement - available
                    )
                    detail["staged_financing_message"] = (
                        "Live cash is short of the whole incremental requirement; "
                        "this plan's own confirmed reductions must fund the rest and "
                        "each dependent buy is withheld unless they do."
                    )
                    return AdmissionVerdict(True, None, detail)
                # Authoritative insufficiency is a refusal; the named reason is the
                # margin axis, since the broker said the money is not there. A live
                # staged shape that is NOT the target_weights lane (e.g. an
                # intent_bundle) keeps the refusal.
                return AdmissionVerdict(
                    False,
                    "MARGIN_UNAVAILABLE",
                    {**detail, "required_inr": requirement},
                )
        elif increasing and not is_live:
            funds = dict(paper_funds or {})
            if funds:
                available = _as_float(funds.get("available_funds"))
                detail["paper_available_funds"] = available
                detail["account_available_inr"] = available
                if available is not None and available < requirement:
                    if staged_plan:
                        detail["staged_financing_shortfall_inr"] = float(
                            requirement - available
                        )
                        detail["staged_financing_message"] = (
                            "Paper cash is short of the whole incremental requirement; "
                            "this plan's own confirmed reductions must fund the rest and "
                            "each dependent buy is refused unless they do."
                        )
                        return AdmissionVerdict(True, None, detail)
                    return AdmissionVerdict(
                        False, "MARGIN_UNAVAILABLE", {**detail, "required_inr": requirement}
                    )

        if allocated_pool is not None:
            # An individually allocated grant may also pin a category limit.
            # The reservation transaction repeats this check under the account lock.
            with (nullcontext(db) if db is not None else self.session_factory()) as session:
                usable = _finite_evidence(detail.get("account_available_inr"))
                if not is_live and usable is None:
                    from .shared_options import paper_cash

                    usable = paper_cash(session, account_id)
                    detail["account_available_inr"] = usable
                funding = headroom(session, allocated_pool, usable=usable, required=requirement,
                                   is_investing=investing(resolved_plan), exclude_plan_id=exclude_plan_id)
            detail[ACCOUNT_KEY] = funding
            if funding["available_inr"] is None or not math.isfinite(requirement):
                return AdmissionVerdict(False, "ACCOUNT_FUNDS_UNAVAILABLE", detail)
            if requirement > funding["available_inr"]:
                return AdmissionVerdict(False, "ACCOUNT_BUDGET_EXCEEDED", detail)

        if shared is not None:
            with (nullcontext(db) if db is not None else self.session_factory()) as session:
                usable = _finite_evidence(detail.get("account_available_inr"))
                if not is_live:
                    # Practice uses the persisted simulated account and the
                    # frozen bounded loss as a conservative margin proxy.
                    from .shared_options import paper_cash
                    if usable is None:
                        usable = paper_cash(session, account_id)
                    loss = _finite_evidence(detail.get("worst_case_loss_inr"))
                    if loss is None:
                        return AdmissionVerdict(False, "SHARED_TRADING_FUNDS_UNAVAILABLE", detail)
                    requirement = max(requirement, loss)
                    detail.update(plan_requirement_inr=requirement, account_available_inr=usable)
                funding = headroom(session, shared, usable=usable, required=requirement,
                                   exclude_plan_id=exclude_plan_id)
            detail[KEY] = funding
            if funding["available_inr"] is None or requirement <= 0 or not math.isfinite(requirement):
                return AdmissionVerdict(False, "SHARED_TRADING_FUNDS_UNAVAILABLE", detail)
            if requirement > funding["available_inr"]:
                return AdmissionVerdict(False, "SHARED_TRADING_BUDGET_EXCEEDED", detail)

        return AdmissionVerdict(True, None, detail)

    # -- helpers ------------------------------------------------------------

    def _catalog_state(self, plan: Mapping[str, Any]) -> Dict[str, Any]:
        try:
            from backend.strategies.proposals import plan_invalidation_state

            return dict(
                plan_invalidation_state(plan, session_factory=self.session_factory) or {}
            )
        except Exception:  # noqa: BLE001 - an unreadable catalog is not "valid"
            return {"state": "invalidated", "reason": "CATALOG_STATE_UNAVAILABLE"}

    def market_session_state(self, exchange: str, moment: datetime) -> Dict[str, Any]:
        return dict(self._market_session_provider(exchange, moment) or {})

    def _market_session_refusal(
        self,
        plan: Mapping[str, Any],
        *,
        moment: datetime,
    ) -> Optional[AdmissionVerdict]:
        gated = [key for key in _plan_exchanges(plan) if market_session.is_gated_exchange(key)]
        for exchange in gated:
            state = self.market_session_state(exchange, moment)
            if bool(state.get("open")):
                continue
            detail = {
                "exchange": exchange,
                "reason": str(state.get("reason") or "calendar_unavailable"),
                "session_date": state.get("session_date"),
                "next_open": state.get("next_open"),
            }
            if str(state.get("reason") or "") == "calendar_unavailable":
                return AdmissionVerdict(False, "MARKET_CALENDAR_UNAVAILABLE", detail)
            return AdmissionVerdict(False, "MARKET_CLOSED", detail)
        return None

    def _product_refusal(
        self, plan: Mapping[str, Any], *, environment: str
    ) -> Optional[Dict[str, Any]]:
        """Static product validity (D16 vocabulary), plus the recorded snapshot.

        Session-open checking is deliberately not invented here: the executed
        session state belongs to the execution phases, and fabricating a market
        clock in admission would make the verdict depend on wall time rather than
        evidence. The product set is validated now and the snapshot is recorded on
        the approval for the phases that can check it authoritatively.
        """
        unknown: List[str] = []
        products: List[str] = []
        for leg in (plan.get("resolved_plan") or {}).get("legs") or []:
            product = str(leg.get("product") or "").upper()
            if not product:
                continue
            products.append(product)
            if product not in VALID_PRODUCTS:
                unknown.append(product)
        if unknown:
            return {
                "invalid_products": sorted(set(unknown)),
                "valid_products": sorted(VALID_PRODUCTS),
            }
        return None


def _plan_exchanges(plan: Mapping[str, Any]) -> List[str]:
    """The distinct exchanges this plan trades on, in first-seen order."""
    exchanges: List[str] = []
    for leg in (plan.get("resolved_plan") or {}).get("legs") or []:
        key = str(leg.get("exchange") or leg.get("broker_exchange") or "").strip().upper()
        if key and key not in exchanges:
            exchanges.append(key)
    return exchanges


def _coerce_datetime(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        text_value = value.replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text_value)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def session_product_snapshot(products: Sequence[str]) -> Dict[str, Any]:
    """The session/product pin an approval records (validated static set)."""
    return {
        "products": sorted({str(product).upper() for product in products}),
        "valid_products": sorted(VALID_PRODUCTS),
    }
