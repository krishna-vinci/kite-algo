"""The ONE shared authoritative path from a frozen plan to execution.

Before Phase 2 this logic lived in the operator router: admission, reservation,
approval and execution each had a route that re-implemented its own share of the
sequence (and the reservation route accepted a caller-supplied environment). The
sequence now lives here; the execution-request dispatcher is the production
caller, and Flatten reuses the same pipeline through the owner-action surface.

Two invariants are the reason this module exists rather than a second copy:

* **The environment is DERIVED.** ``plan -> proposal envelope.strategy_run_id ->
  strategy_run_bindings`` decides paper/live/dry-run. There is no parameter, in
  this module or in any caller, that can switch it.
* **Nothing here decides *whether* to authorise.** Admission, reservation and
  approval are the same services the request dispatcher and owner actions use;
  the caller supplies the actor, and the recorded evidence travels with it.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Mapping, Optional


class OptionMarginEvidenceRefusal(Exception):
    """An option margin read that must not collapse into generic unavailable."""

    def __init__(self, reason_code: str, detail: Optional[Mapping[str, Any]] = None) -> None:
        super().__init__(reason_code)
        self.reason_code = str(reason_code)
        self.detail = dict(detail or {})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PipelineRefusal(Exception):
    """A named refusal from the shared pipeline (nothing was executed)."""

    def __init__(self, reason_code: str, detail: Optional[Mapping[str, Any]] = None) -> None:
        self.reason_code = str(reason_code)
        self.detail = dict(detail or {})
        super().__init__(self.reason_code)

    def as_detail(self) -> Dict[str, Any]:
        return {"rejection_reason": self.reason_code, **self.detail}


def _live_kite_for_account(account_scope: str, session_factory: Optional[Callable[[], Any]] = None):
    """The authoritative broker client for an owner's live account binding.

    A supplied ``session_factory`` is honoured (the pipeline owns one), and the
    caller-less path falls back to the worker router's own loader. Both read the
    same persisted ``public.kite_sessions`` row and never issue a mutation.
    """
    if session_factory is None:
        from backend.api.routers.worker_shared import _load_live_kite_for_account

        return _load_live_kite_for_account(account_scope)
    from backend.strategies.live_readers import live_kite_for_account

    return live_kite_for_account(account_scope, session_factory=session_factory)


def _leg_margin_required_inr(
    kite: Any,
    account_scope: str,
    plan: Mapping[str, Any],
    legs: Any,
) -> Optional[float]:
    """The broker's own order margin for the plan's exact frozen legs, or unknown.

    The frozen sizing is retained verbatim from the pre-C1.1 reader: a weight is
    a FRACTION of the frozen capital basis (not a share count), and an unsized
    weighted leg or incompletely priced response is unknown evidence, not zero.
    """
    from backend.broker_api.orders.models import OrderMarginInput
    from backend.broker_api.orders.service import OrdersService

    resolved = dict(plan.get("resolved_plan") or {})
    logical = dict(plan.get("logical_plan") or {})
    try:
        capital_basis = resolved.get("capital_basis_inr", logical.get("capital_basis_inr"))
        capital_basis = None if capital_basis is None else float(capital_basis)
    except (TypeError, ValueError):
        capital_basis = None
    try:
        buffer_pct = resolved.get("cash_buffer_pct", logical.get("cash_buffer_pct"))
        buffer_pct = 0.0 if buffer_pct is None else float(buffer_pct)
    except (TypeError, ValueError):
        buffer_pct = 0.0
    items = []
    for leg in legs:
        if leg.get("signed_quantity") is None and leg.get("target_weight") is not None:
            weight = abs(float(leg["target_weight"]))
            if weight == 0:
                continue
            price = float(leg.get("reference_price") or 0)
            if capital_basis is None or price <= 0:
                return None
            quantity = (
                weight
                * capital_basis
                * max(0.0, 1.0 - buffer_pct)
                / price
            )
            side = "BUY"
        else:
            quantity = abs(float(leg.get("signed_quantity") or 0.0))
            side = "BUY" if float(leg.get("signed_quantity") or 0) >= 0 else "SELL"
        if quantity <= 0:
            continue
        items.append(
            OrderMarginInput(
                exchange=str(leg.get("broker_exchange") or leg.get("exchange") or "NSE"),
                tradingsymbol=str(leg.get("broker_symbol") or leg.get("tradingsymbol") or ""),
                transaction_type=side,
                variety="regular",
                product=str(leg.get("product") or "CNC"),
                order_type="MARKET",
                quantity=quantity,
                price=float(leg.get("reference_price") or 0),
            )
        )
    if not items:
        # A plan with no increasing leg (a pure reduction) needs no order margin;
        # it still needs FUNDS evidence, so this is zero and not "unknown".
        return 0.0
    quotes = list(
        OrdersService().order_margins(kite, items, f"admission-{account_scope}", None) or []
    )
    if len(quotes) != len(items):
        return None
    if any(getattr(quote, "total", None) is None for quote in quotes):
        return None
    return float(sum(float(getattr(quote, "total", 0.0) or 0.0) for quote in quotes))


def _live_balance(equity: Any) -> Optional[float]:
    """Kite's current equity balance, excluding collateral, or unknown.

    ``available.cash`` is the day's opening figure: it misses today's deposits
    and does not fall as funds are used, so it is never a substitute.
    """
    available = dict(equity).get("available") if isinstance(equity, Mapping) else None
    balance = dict(available).get("live_balance") if isinstance(available, Mapping) else None
    if balance is None or isinstance(balance, bool):
        return None
    try:
        return float(balance)
    except (TypeError, ValueError):
        return None


def _cnc_available_cash(kite: Any, account_scope: str) -> Optional[float]:
    """``funds.equity.available.live_balance`` from the read-only portfolio snapshot.

    Collateral is not credited. An absent or non-numeric figure is UNKNOWN
    (``None``), never zero: "we did not read it" and "there is none" must not
    look alike.
    """
    from backend.broker_api.account.portfolio_snapshot import build_portfolio_snapshot

    snapshot = dict(build_portfolio_snapshot(kite, account_scope) or {})
    funds = snapshot.get("funds")
    equity = dict(funds).get("equity") if isinstance(funds, Mapping) else None
    return _live_balance(equity)


def live_margin_evidence(
    account_scope: str,
    plan: Mapping[str, Any],
    *,
    session_factory: Optional[Callable[[], Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Authoritative live CNC funding evidence for the plan's legs, or ``None``.

    The ONE evidence reader carries two facts together:

    * ``required_inr`` - the broker's own order margin for the exact frozen legs;
    * ``usable`` - authoritative account FUNDS (``equity.available.live_balance``) read
      through the read-only portfolio snapshot boundary.

    ``None`` is a real answer: admission refuses MARGIN_UNAVAILABLE rather than
    assuming headroom, which is the fail-closed behaviour D-9 requires. The
    observation instant travels with it so admission can refuse a stale one.

    A PROGRAMMING error (TypeError/AttributeError/NameError) is deliberately not
    caught: a bug in this reader must surface, never masquerade as "no evidence".
    Only a genuine read failure becomes unavailable evidence.
    """
    try:
        legs = list((plan.get("resolved_plan") or {}).get("legs") or [])
        if not legs:
            return None
        # The oldest read bounds the age of the whole funding snapshot.
        observed_at = _utcnow()
        kite = _live_kite_for_account(account_scope, session_factory)
        required_inr = _leg_margin_required_inr(kite, account_scope, plan, legs)
        if required_inr is None:
            return None
        resolved = plan.get("resolved_plan") or {}
        overlap = {}
        if resolved.get("target_kind") == "target_futures" and (resolved.get("roll") or {}).get("role") == "open_new":
            # Price each side standalone. Discounting across contracts could
            # rely on a hedge that disappears during a partial roll.
            overlap["old_contract_margin_inr"] = _leg_margin_required_inr(
                kite, account_scope, plan, resolved.get("old_legs") or [],
            )
        usable = _cnc_available_cash(kite, account_scope)
        if usable is None:
            return None
        return {
            **overlap,
            "usable": usable,
            "required_inr": required_inr,
            "required_margin_inr": required_inr,
            "as_of": observed_at,
            "source": "portfolio_snapshot:funds.equity.available.live_balance",
            "account_scope": str(account_scope or ""),
            "legs": [
                str(leg.get("instrument_id") or leg.get("tradingsymbol") or "")
                for leg in legs
            ],
        }
    except (TypeError, AttributeError, NameError):
        # A programming error is a bug to surface, not "unavailable evidence".
        raise
    except Exception:  # noqa: BLE001 - a genuine read failure is not headroom
        return None


def _option_margin_items(kite: Any, account_scope: str, legs: list[Any]) -> Optional[list[Any]]:
    from backend.broker_api.orders.models import OrderMarginInput

    items = []
    for leg in legs:
        quantity = abs(float(leg.get("signed_quantity") or 0.0))
        if quantity <= 0:
            continue
        reference_price = float(leg.get("reference_price") or 0.0)
        if reference_price <= 0:
            return None
        items.append(
            OrderMarginInput(
                exchange=str(leg.get("broker_exchange") or leg.get("exchange") or "NFO"),
                tradingsymbol=str(leg.get("broker_symbol") or leg.get("tradingsymbol") or ""),
                transaction_type="BUY" if float(leg.get("signed_quantity") or 0) >= 0 else "SELL",
                variety="regular",
                product=str(leg.get("product") or "NRML"),
                order_type="MARKET",
                quantity=quantity,
                price=reference_price,
            )
        )
    return items


def _basket_required_inr(
    kite: Any,
    account_scope: str,
    items: list[Any],
    *,
    consider_positions: bool = False,
) -> Optional[tuple[float, float]]:
    from backend.broker_api.orders.service import OrdersService

    basket = OrdersService().basket_margins(
        kite,
        items,
        consider_positions=consider_positions,
        corr_id=f"admission-{account_scope}",
        mode="compact",
    )
    # Do not borrow margin relief from a hedge owned by another setup.
    initial = getattr(getattr(basket, "initial", None), "total", None)
    final = getattr(getattr(basket, "final", None), "total", None)
    if any(value is None or not math.isfinite(float(value)) or float(value) < 0 for value in (initial, final)):
        return None
    return float(initial), float(final)


def _option_available_funds(kite: Any) -> Optional[float]:
    margins = kite.margins()
    equity = dict(margins).get("equity")
    return _live_balance(equity)


def option_live_margin_evidence(
    account_scope: str,
    plan: Mapping[str, Any],
    *,
    session_factory: Optional[Callable[[], Any]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Authoritative live option basket-margin evidence, fail-closed by name.

    A broker read failure or unusable funds becomes generic unavailable. Roll
    overlap is special: a missing overlap basket is not the final basket, so it
    raises ``LIVE_OPTION_ROLL_PEAK_UNAVAILABLE`` rather than understating risk.
    """
    try:
        resolved = dict(plan.get("resolved_plan") or {})
        legs = list(resolved.get("legs") or [])
        if not legs:
            return None
        observed_at = now or _utcnow()
        kite = _live_kite_for_account(account_scope, session_factory)
        observed_scope = getattr(kite, "account_scope", None)
        if observed_scope is not None and str(observed_scope) != str(account_scope or ""):
            raise OptionMarginEvidenceRefusal(
                "LIVE_OPTION_MARGIN_EVIDENCE_SCOPE_MISMATCH",
                {"expected_account_scope": str(account_scope or ""), "observed": str(observed_scope)},
            )
        items = _option_margin_items(kite, account_scope, legs)
        if items is None:
            return None
        if (resolved.get("option_run") or {}).get("phase") == "exit":
            required = 0.0
            initial_required = final_required = 0.0
            peak_required = 0.0
            basis = "basket_final"
        else:
            basket = _basket_required_inr(kite, account_scope, items)
            if basket is None:
                return None
            initial_required, final_required = basket
            peak_required = max(initial_required, final_required)
            old_legs = list(resolved.get("old_legs") or [])
            option_run = dict(resolved.get("option_run") or {})
            is_roll = str(option_run.get("phase") or "") == "adjust" and bool(old_legs)
            if is_roll:
                old_items = _option_margin_items(kite, account_scope, old_legs)
                if old_items is None:
                    raise OptionMarginEvidenceRefusal(
                        "LIVE_OPTION_ROLL_PEAK_UNAVAILABLE",
                        {"reason": "old_generation_items_unavailable"},
                    )
                overlap = _basket_required_inr(kite, account_scope, items + old_items)
                if overlap is None:
                    raise OptionMarginEvidenceRefusal(
                        "LIVE_OPTION_ROLL_PEAK_UNAVAILABLE",
                        {"reason": "overlap_basket_unavailable"},
                    )
                required = peak_required = max(peak_required, *overlap)
                basis = "roll_peak"
            else:
                required = peak_required
                basis = "basket_initial" if initial_required > final_required else "basket_final"
        usable = _option_available_funds(kite)
        if usable is None:
            return None
        return {
            "usable": usable,
            "required_inr": required,
            "required_margin_inr": required,
            "margin_basis": basis,
            "as_of": observed_at,
            "source": "broker_basket_margin",
            "account_scope": str(account_scope or ""),
            "legs": [
                str(leg.get("instrument_id") or leg.get("tradingsymbol") or "")
                for leg in legs
            ],
            "breakdown": {
                "initial_required_inr": initial_required,
                "final_required_inr": final_required,
                "peak_required_inr": peak_required,
            },
        }
    except OptionMarginEvidenceRefusal:
        raise
    except (TypeError, AttributeError, NameError):
        raise
    except Exception:
        return None


class PlanExecutionPipeline:
    """Authoritative plan lookup, admission, reservation, approval, execution.

    Every collaborator is injectable so the pipeline can be exercised against a
    real service with a fake broker boundary; the defaults are the production
    services the request dispatcher and owner actions already use.
    """

    def __init__(
        self,
        session_factory: Optional[Callable[[], Any]] = None,
        *,
        proposal_store: Any = None,
        admission_service: Any = None,
        reservation_ledger: Any = None,
        approval_service: Any = None,
        margin_reader: Optional[Callable[[str, Mapping[str, Any]], Optional[Dict[str, Any]]]] = None,
        paper_executor_factory: Optional[Callable[[], Any]] = None,
        live_executor_factory: Optional[Callable[[], Any]] = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        if session_factory is None:
            from backend.app.database import SessionLocal

            session_factory = SessionLocal
        self.session_factory = session_factory
        self._proposal_store = proposal_store
        self._admission = admission_service
        self._ledger = reservation_ledger
        self._approvals = approval_service
        self._margin_reader = margin_reader
        self._paper_executor_factory = paper_executor_factory
        self._live_executor_factory = live_executor_factory
        self._clock = clock or _utcnow

    # -- collaborators ------------------------------------------------------

    @property
    def proposals(self) -> Any:
        if self._proposal_store is None:
            from backend.strategies.proposals import ProposalStore

            self._proposal_store = ProposalStore(session_factory=self.session_factory)
        return self._proposal_store

    @property
    def admission(self) -> Any:
        if self._admission is None:
            from backend.strategies.admission import AdmissionService

            self._admission = AdmissionService(session_factory=self.session_factory)
        return self._admission

    @property
    def ledger(self) -> Any:
        if self._ledger is None:
            from backend.strategies.reservations import ReservationLedger

            self._ledger = ReservationLedger(session_factory=self.session_factory)
        return self._ledger

    @property
    def approvals(self) -> Any:
        if self._approvals is None:
            from backend.strategies.approvals import ApprovalService

            self._approvals = ApprovalService(session_factory=self.session_factory)
        return self._approvals

    # -- sequencing ---------------------------------------------------------

    def plan(self, plan_id: str) -> Optional[Dict[str, Any]]:
        return self.proposals.get_plan(str(plan_id))

    def environment(self, plan: Mapping[str, Any]) -> str:
        """The plan's environment, from PERSISTED binding authority."""
        from backend.strategies.live_authority import LiveAuthorityRefusal, plan_binding

        try:
            binding = plan_binding(self.session_factory, plan=plan)
        except LiveAuthorityRefusal as exc:
            raise PipelineRefusal(exc.reason_code, exc.detail) from exc
        environment = str(binding.get("execution_environment") or "")
        if environment not in ("paper", "dry_run", "live"):
            raise PipelineRefusal(
                "PLAN_ENVIRONMENT_UNRESOLVED",
                {"plan_id": str(plan.get("plan_id") or ""), "environment": environment},
            )
        return environment

    def binding(self, plan: Mapping[str, Any]) -> Dict[str, Any]:
        from backend.strategies.live_authority import LiveAuthorityRefusal, plan_binding

        try:
            return dict(plan_binding(self.session_factory, plan=plan))
        except LiveAuthorityRefusal as exc:
            raise PipelineRefusal(exc.reason_code, exc.detail) from exc

    def margin(self, plan: Mapping[str, Any], environment: str) -> Optional[Dict[str, Any]]:
        if environment != "live":
            return None
        from backend.strategies.financing import increases_exposure, plan_exposure

        with self.session_factory() as db:
            if not increases_exposure(plan_exposure(db, plan, execution_environment=environment)):
                return None
        account_scope = str(plan.get("account_id") or "")
        if self._margin_reader is not None:
            try:
                return self._margin_reader(account_scope, plan)
            except OptionMarginEvidenceRefusal as exc:
                raise PipelineRefusal(exc.reason_code, exc.detail) from exc
        if (
            str((plan.get("resolved_plan") or {}).get("target_kind") or "")
            == "option_structure"
        ):
            try:
                return option_live_margin_evidence(
                    account_scope, plan, session_factory=self.session_factory
                )
            except OptionMarginEvidenceRefusal as exc:
                raise PipelineRefusal(exc.reason_code, exc.detail) from exc
        return live_margin_evidence(account_scope, plan, session_factory=self.session_factory)

    def admit(self, plan: Mapping[str, Any], *, environment: str) -> Dict[str, Any]:
        verdict, _ = self._admit_with_margin(plan, environment=environment)
        return verdict

    def _admit_with_margin(self, plan, *, environment):
        self._assert_option_structure_admissible(plan, environment=environment)
        from backend.strategies import daily_loss

        # The two daily-loss controls read their own evidence (today's attributed
        # realized P&L for this strategy, and the account-wide day P&L behind the
        # optional cap); admission itself stays a pure function of that evidence.
        evidence = daily_loss.admission_daily_loss_evidence(
            plan=plan,
            environment=environment,
            session_factory=self.session_factory,
            now=self._clock(),
        )
        margin = self.margin(plan, environment)
        verdict = self.admission.evaluate(
            plan,
            execution_environment=environment,
            margin_evidence=margin,
            **evidence,
        )
        return (verdict.as_dict() if hasattr(verdict, "as_dict") else dict(verdict)), margin

    def _assert_option_structure_admissible(
        self, plan: Mapping[str, Any], *, environment: str
    ) -> None:
        """Refuse an option plan the strategy's own durable work already blocks.

        The rules live with the plan/run binding edge, one per frozen phase
        (``assess_option_entry_admissibility`` for an ENTRY,
        ``assess_option_adjust_admissibility`` for an ADJUST), and are the SAME
        ones the execution-time gates apply; asking them BEFORE admission means a
        plan that would be refused at submission is never admitted (or later
        approved) as if it could run. Non-option plans and option EXIT plans are
        untouched.
        """
        from backend.options.execution.plan_binding import (
            PlanBindingRefusal,
            assess_option_adjust_admissibility,
            assess_option_entry_admissibility,
            is_option_adjust_plan,
            is_option_entry_plan,
        )

        if is_option_entry_plan(plan):
            assess = assess_option_entry_admissibility
        elif is_option_adjust_plan(plan):
            assess = assess_option_adjust_admissibility
        else:
            # Every other plan kind and every option EXIT is untouched - answered
            # here so a non-option admission never opens a session for this.
            return
        try:
            with self.session_factory() as session:
                assess(
                    plan,
                    strategy_id=str(plan.get("strategy_id") or ""),
                    account_id=str(plan.get("account_id") or ""),
                    execution_environment=str(environment),
                    session=session,
                )
        except PlanBindingRefusal as exc:
            raise PipelineRefusal(exc.reason_code, exc.detail) from exc

    def reservation_for_plan(self, plan_id: str) -> Optional[Dict[str, Any]]:
        return self.ledger.for_plan(str(plan_id))

    def reserve(
        self,
        plan: Mapping[str, Any],
        *,
        environment: str,
        actor: str,
        validity_seconds: int = 900,
        execution_request_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Admit and claim capacity in one transaction; first claim wins.

        The hold is stored on ``execution_request_id`` (the plan's newest request
        when omitted).
        """
        from datetime import timedelta

        from backend.strategies.reservations import ClaimRequest, OptionDirectionConflict

        plan_id = str(plan.get("plan_id") or "")
        option = (plan.get("resolved_plan") or {}).get("target_kind") == "option_structure"
        if option or (plan.get("resolved_plan") or {}).get("target_kind") == "target_futures":
            # Preserve the exact quote that passed admission on the hold.
            verdict, margin = self._admit_with_margin(plan, environment=environment)
        else:
            verdict = self.admit(plan, environment=environment)
        if not bool(verdict.get("admitted")):
            raise PipelineRefusal(
                "ADMISSION_REFUSED",
                {"plan_id": plan_id, "admission": verdict},
            )
        policy = self.admission.policy_for(str(plan.get("strategy_id") or "")) or {}
        admission_detail = dict(verdict.get("detail") or {})
        requirement = float(admission_detail.get("plan_requirement_inr") or 0.0)
        # The account's OWN funds constraint travels with the plan, separately
        # from the strategy's allocation: the ledger enforces both, so two
        # strategies cannot reserve the same actual account funds.
        account_capacity = admission_detail.get("account_available_inr")
        if not option and (plan.get("resolved_plan") or {}).get("target_kind") != "target_futures":
            margin = self.margin(plan, environment)
        if admission_detail.get("shared_options_funding"):
            margin = {**(margin or {}), "shared_options_funding": admission_detail["shared_options_funding"]}
        claim = ClaimRequest(
            plan_id=plan_id,
            strategy_id=str(plan.get("strategy_id") or ""),
            account_id=str(plan.get("account_id") or ""),
            evaluation_id=str(plan.get("evaluation_id") or plan_id),
            execution_environment=environment,
            requirement_inr=requirement,
            valid_until=self._clock() + timedelta(seconds=int(validity_seconds)),
            allocation_inr=policy.get("allocation_inr"),
            account_capacity_inr=(
                None if account_capacity is None else float(account_capacity)
            ),
            # A staged CNC rebalance funds its increases from its own
            # confirmed reductions, so the ledger defers that part of the
            # account-funds claim instead of refusing it up front.
            staged_increase_inr=(
                None
                if admission_detail.get("staged_increase_inr") is None
                else float(admission_detail["staged_increase_inr"])
            ),
            margin_evidence=margin,
            margin_as_of=(margin or {}).get("as_of"),
            actor_id=str(actor),
            execution_request_id=(
                None if execution_request_id is None else str(execution_request_id)
            ),
        )
        try:
            return self.ledger.claim(claim)
        except OptionDirectionConflict as exc:
            raise PipelineRefusal(exc.reason_code, {"plan_id": plan_id, **exc.detail}) from exc

    def approve(
        self,
        plan: Mapping[str, Any],
        *,
        actor: str,
        reservation_id: str,
        environment: str,
        execution_request_id: str,
        actor_kind: str = "manual",
        evidence: Optional[Mapping[str, Any]] = None,
        validity_seconds: Optional[int] = None,
        reuse_existing: bool = False,
        version_binding: Optional[Mapping[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Record the authorisation for the exact plan, or ``None`` if exempt.

        Paper and dry-run are exempt (the existing low-level exemption is
        preserved) — but that exemption is NOT an approval: the caller records
        the user-request decision separately, which is why a paper request
        explicitly configured ``approval_based`` still waits for its owner.
        """
        from backend.strategies.admission import session_product_snapshot
        from backend.strategies.approvals import (
            ApprovalConflict,
            ApprovalNotRequired,
            ApprovalRequest,
            DEFAULT_APPROVAL_VALIDITY_SECONDS,
        )

        plan_id = str(plan.get("plan_id") or "")
        products = [
            str(leg.get("product") or "")
            for leg in (plan.get("resolved_plan") or {}).get("legs") or []
            if leg.get("product")
        ]
        if environment != "live":
            return None
        request = ApprovalRequest(
            plan=dict(plan),
            actor_id=str(actor),
            reservation_id=str(reservation_id),
            execution_request_id=str(execution_request_id),
            execution_environment=environment,
            validity_seconds=int(validity_seconds or DEFAULT_APPROVAL_VALIDITY_SECONDS),
            session_product_snapshot=session_product_snapshot(products),
            version_binding=(
                dict(version_binding) if version_binding else None
            ),
        )
        try:
            return self.approvals.approve(request, actor_kind=actor_kind, evidence=evidence)
        except ApprovalConflict:
            if not reuse_existing:
                raise
            existing = self.approvals.active_for_plan(plan_id)
            if existing is None:
                raise
            return existing
        except ApprovalNotRequired:
            return None

    # -- execution ----------------------------------------------------------

    def _executor(self, environment: str) -> Any:
        if environment == "live":
            if self._live_executor_factory is None:
                raise PipelineRefusal(
                    "LIVE_EXECUTOR_UNAVAILABLE",
                    {"environment": environment},
                )
            return self._live_executor_factory()
        if self._paper_executor_factory is None:
            raise PipelineRefusal("PAPER_EXECUTOR_UNAVAILABLE", {"environment": environment})
        return self._paper_executor_factory()

    async def execute(
        self, plan: Mapping[str, Any], *, actor: str, mis_reduction: Optional[int] = None,
        recovery_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Execute one admitted plan through the environment's own executor."""
        from backend.strategies.execution import ExecutionRefusal
        from backend.strategies.live_authority import LiveAuthorityRefusal

        environment = self.environment(plan)
        if mis_reduction is not None and environment != "live":
            raise PipelineRefusal("LIVE_MIS_REDUCTION_REQUIRED")
        executor = self._executor(environment)
        try:
            result = await executor.execute(
                plan, actor=str(actor),
                **({"recovery_key": recovery_key} if recovery_key else {}),
                **({"mis_reduction": mis_reduction} if mis_reduction is not None else {}),
            )
        except ExecutionRefusal as exc:
            raise PipelineRefusal(exc.reason_code, exc.detail) from exc
        except LiveAuthorityRefusal as exc:
            raise PipelineRefusal(exc.reason_code, exc.detail) from exc
        return dict(result)
