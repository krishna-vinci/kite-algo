"""The proposal store: evaluation identity, idempotency, conflict, frozen plan.

One evaluation identity creates **at most one** immutable envelope (D-1). Three
outcomes are possible for a submission, and each is journalled:

* **exact retry** — the same ``(strategy_id, evaluation_id)`` with an identical
  payload hash returns the existing envelope (``idempotent_retry``);
* **conflict** — the same identity with a *different* payload hash is refused
  (``PROPOSAL_EVALUATION_CONFLICT``) because the evaluation already decided
  something else;
* **new** — a fresh envelope, validated into a frozen plan or refused.

A validation refusal is terminal: the envelope is stored ``refused``, the
evaluation identity is spent, and a corrected submission needs a new
``evaluation_id``. The platform never invents one. Nothing here is a scheduler or
an admission decision — a frozen plan is inert in this phase and nothing consumes
it for trading.

Ordering inside :meth:`ProposalStore.submit` matters. Validation and compilation
run **before** the envelope insert, because the envelope is insert-only (D-2):
its ``status`` must be its final value the first time it is written, so there is
no "insert received, then update to validated" path. Everything the submission
produces — envelope, plan, journal trail — is written in ONE transaction, so a
compile failure leaves a refusal and no plan rather than a half-written decision.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Mapping, Optional

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from backend.strategies.attribution_models import (
    StrategyPlan,
    StrategyProposalJournal,
    StrategyRunBinding,
)
from backend.strategies.compiler import (
    PinnedCatalogRead,
    ValidationRefusal,
    compile_resolved_plan,
    compute_plan_hash,
    plan_pin,
)
from backend.strategies.compiler.chain_resolver import (
    build_production_chain_resolver,
    resolve_structure_expiry,
)
from backend.options.market.freshness import (
    OptionChainEvidenceRefusal,
    option_chain_freeze_evidence,
)

#: Evaluation kinds a client may assert (mirrors ``ck_plans_evaluation_kind``).
EVALUATION_KINDS = ("scheduled_occurrence", "session_occurrence", "run_now")


class ProposalStoreError(Exception):
    """A malformed submission (nothing was written)."""


class ProposalConflict(Exception):
    """The evaluation identity was already spent on a different decision."""

    reason_code = "PROPOSAL_EVALUATION_CONFLICT"

    def __init__(self, detail: Optional[Mapping[str, Any]] = None) -> None:
        self.detail = dict(detail or {})
        super().__init__(self.reason_code)

    def as_detail(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"rejection_reason": self.reason_code}
        payload.update(self.detail)
        return payload


def payload_sha256(payload: Mapping[str, Any]) -> str:
    """Verbatim-payload hash: what makes "same evaluation, different decision"
    decidable after the fact."""
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


@dataclass(frozen=True)
class ProposalSubmission:
    """One evaluation's proposal, as the caller asserts it."""

    strategy_id: str
    account_id: str
    evaluation_id: str
    evaluation_kind: str
    strategy_run_id: str
    target_kind: str
    payload: Dict[str, Any] = field(default_factory=dict)
    job_id: Optional[str] = None


class ProposalStore:
    """Validation flow from a submission to a frozen plan."""

    def __init__(
        self,
        session_factory: Optional[Callable[[], Any]] = None,
        *,
        catalog: Optional[PinnedCatalogRead] = None,
        compiler: Any = None,
        option_market_reader: Optional[Callable[[], Any]] = None,
    ) -> None:
        if session_factory is None:
            from backend.app.database import SessionLocal

            session_factory = SessionLocal
        self.session_factory = session_factory
        self._catalog = catalog
        self._compiler = compiler
        self._option_market_reader = option_market_reader

    # -- reads --------------------------------------------------------------

    def get_proposal(self, proposal_id: str) -> Optional[Dict[str, Any]]:
        with self.session_factory() as session:
            row = session.execute(
                select(StrategyPlan).where(StrategyPlan.proposal_id == str(proposal_id))
            ).scalar_one_or_none()
            return self._proposal_view(row) if row is not None else None

    def find_by_evaluation(self, *, strategy_id: str, evaluation_id: str) -> Optional[Dict[str, Any]]:
        with self.session_factory() as session:
            row = session.execute(
                select(StrategyPlan).where(
                    StrategyPlan.strategy_id == str(strategy_id),
                    StrategyPlan.evaluation_id == str(evaluation_id),
                )
            ).scalar_one_or_none()
            return self._proposal_view(row) if row is not None else None

    def plan_for_proposal(self, proposal_id: str) -> Optional[Dict[str, Any]]:
        with self.session_factory() as session:
            row = session.execute(
                select(StrategyPlan).where(
                    StrategyPlan.proposal_id == str(proposal_id),
                    StrategyPlan.plan_id.is_not(None),
                )
            ).scalar_one_or_none()
            return self._plan_view(row) if row is not None else None

    def get_plan(self, plan_id: str) -> Optional[Dict[str, Any]]:
        """One frozen plan by its own id (the admission/approval entry point)."""
        with self.session_factory() as session:
            row = session.execute(
                select(StrategyPlan).where(StrategyPlan.plan_id == str(plan_id))
            ).scalar_one_or_none()
            return self._plan_view(row) if row is not None else None

    def list_proposals(self, *, strategy_id: str, limit: int = 50) -> list:
        with self.session_factory() as session:
            rows = session.execute(
                select(StrategyPlan)
                .where(StrategyPlan.strategy_id == str(strategy_id))
                .order_by(StrategyPlan.created_at.desc())
                .limit(int(limit))
            ).scalars().all()
            return [self._proposal_view(row) for row in rows]

    def journal(self, *, strategy_id: str, limit: int = 200) -> list:
        with self.session_factory() as session:
            rows = session.execute(
                select(StrategyProposalJournal)
                .where(StrategyProposalJournal.strategy_id == str(strategy_id))
                .order_by(StrategyProposalJournal.created_at, StrategyProposalJournal.event)
                .limit(int(limit))
            ).scalars().all()
            return [
                {
                    "event": str(row.event),
                    "evaluation_id": row.evaluation_id,
                    "proposal_id": str(row.proposal_id) if row.proposal_id is not None else None,
                    "reason_code": row.reason_code,
                    "detail": dict(row.detail or {}),
                }
                for row in rows
            ]

    @staticmethod
    def _proposal_view(row: StrategyPlan) -> Dict[str, Any]:
        return {
            "proposal_id": str(row.proposal_id),
            "strategy_id": str(row.strategy_id),
            "account_id": str(row.account_id),
            "evaluation_id": str(row.evaluation_id),
            "evaluation_kind": str(row.evaluation_kind),
            "job_id": row.job_id,
            "strategy_run_id": str(row.strategy_run_id),
            "target_kind": str(row.target_kind),
            "payload": dict(row.payload or {}),
            "payload_sha256": str(row.payload_sha256),
            "status": str(row.proposal_status),
        }

    @staticmethod
    def _plan_view(row: StrategyPlan) -> Dict[str, Any]:
        return {
            "plan_id": str(row.plan_id),
            "proposal_id": str(row.proposal_id),
            "strategy_id": str(row.strategy_id),
            "account_id": str(row.account_id),
            "plan_kind": str(row.plan_kind),
            "plan_hash": str(row.plan_hash),
            "logical_plan": dict(row.logical_plan or {}),
            "resolved_plan": dict(row.resolved_plan or {}),
            "pinned_universe_revision_id": row.pinned_universe_revision_id,
            "pinned_member_hash": row.pinned_member_hash,
            "pinned_catalog_generation": str(row.pinned_catalog_generation),
        }

    # -- submission ---------------------------------------------------------

    def submit(self, submission: ProposalSubmission) -> Dict[str, Any]:
        """Validate one evaluation into a frozen plan (or a terminal refusal)."""
        self._validate_submission(submission)
        digest = payload_sha256(submission.payload)

        existing = self.find_by_evaluation(
            strategy_id=submission.strategy_id, evaluation_id=submission.evaluation_id
        )
        if existing is not None:
            return self._resolve_existing(existing, digest)

        # Pin + compile BEFORE the write: the envelope is insert-only, so its
        # status must be final on first write.
        refusal: Optional[ValidationRefusal] = None
        resolved_plan = None
        compiled = None
        market_service: Any = None
        is_option_structure = submission.target_kind == "option_structure"
        try:
            pinned = self._pinned_read(submission)
            compile_payload = self._compile_payload(submission)
            chain_resolver = None
            if is_option_structure and self._option_market_reader is not None:
                market_service = self._option_market_reader()
                if market_service is None:
                    raise ValidationRefusal(
                        "OPTION_CHAIN_SNAPSHOT_UNAVAILABLE",
                        {"message": "no active option market session source is configured"},
                    )
                # RELATIVE legs (ATM+N/ITMn/OTMn, delta_target) resolve against
                # the live chain, never a guess; the structure's own expiry may
                # itself be a selector, so it is pinned to one concrete date
                # here, before any leg is asked to match against it.
                # Only a SELECTOR is resolved here. A payload without an expiry
                # (an exit or adjust that names its run) or with a plain date
                # compiles exactly as before - never refuse risk reduction.
                raw_expiry = str(compile_payload.get("expiry") or "").strip()
                if raw_expiry:
                    compile_payload["expiry"] = resolve_structure_expiry(
                        market_service,
                        underlying=str(compile_payload.get("underlying") or "").upper(),
                        expiry=raw_expiry,
                    )
                chain_resolver = build_production_chain_resolver(market_service)
            if self._compiler is not None:
                compiled = self._compiler.compile(compile_payload, pinned)
            else:
                compiled = compile_resolved_plan(
                    submission.target_kind,
                    compile_payload,
                    pinned,
                    chain_resolver=chain_resolver,
                )
        except ValidationRefusal as exc:
            refusal = exc

        if refusal is None and is_option_structure and self._option_market_reader is not None:
            try:
                if market_service is None:
                    market_service = self._option_market_reader()
                if market_service is None:
                    raise ValidationRefusal(
                        "OPTION_CHAIN_SNAPSHOT_UNAVAILABLE",
                        {"message": "no active option market session source is configured"},
                    )
                compiled.resolved["option_chain_evidence"] = option_chain_freeze_evidence(
                    market_service,
                    {"resolved_plan": compiled.resolved},
                )
            except OptionChainEvidenceRefusal as exc:
                refusal = ValidationRefusal(exc.reason_code, exc.detail)
            except Exception as exc:
                refusal = ValidationRefusal(
                    "OPTION_CHAIN_SNAPSHOT_UNAVAILABLE", {"reason": str(exc)}
                )

        try:
            return self._write(
                submission, digest=digest, compiled=compiled, refusal=refusal
            )
        except IntegrityError:
            # Lost the race on UNIQUE (strategy_id, evaluation_id): the winner's
            # envelope is the truth, and this submission resolves against it as
            # idempotent-or-conflict — never as a duplicate.
            self._rollback_and_forget()
            existing = self.find_by_evaluation(
                strategy_id=submission.strategy_id, evaluation_id=submission.evaluation_id
            )
            if existing is None:
                raise
            return self._resolve_existing(existing, digest)

    def _rollback_and_forget(self) -> None:
        """No-op hook: ``_write`` closes its own session on failure."""
        return None

    def _validate_submission(self, submission: ProposalSubmission) -> None:
        if submission.evaluation_kind not in EVALUATION_KINDS:
            raise ProposalStoreError(f"unknown evaluation_kind: {submission.evaluation_kind}")
        if not str(submission.evaluation_id or "").strip():
            raise ProposalStoreError("evaluation_id is required")
        if not str(submission.strategy_id or "").strip():
            raise ProposalStoreError("strategy_id is required")
        if not str(submission.account_id or "").strip():
            raise ProposalStoreError("account_id is required")
        if not str(submission.strategy_run_id or "").strip():
            raise ProposalStoreError("strategy_run_id is required provenance")
        if submission.evaluation_kind in ("scheduled_occurrence", "session_occurrence") and (
            not submission.job_id
        ):
            # Mirrors ck_plans_scheduled_requires_job: a scheduled or
            # session occurrence always names the job that produced it.
            raise ProposalStoreError("a scheduled occurrence requires job_id")

    def _pinned_read(self, submission: ProposalSubmission) -> PinnedCatalogRead:
        if self._catalog is not None:
            return self._catalog
        generation = submission.payload.get("catalog_generation")
        return PinnedCatalogRead(
            self.session_factory, generation=str(generation) if generation else None
        )

    def _compile_payload(self, submission: ProposalSubmission) -> Dict[str, Any]:
        """The payload the compiler sees.

        A weights plan needs a capital basis, and the PLATFORM resolves it here
        from the strategy's recorded admission policy, then the compiler freezes
        it with the plan: an approved size must not be narratable into existence.
        At execution time the frozen basis is what sizes the order, so a later
        policy change cannot re-size an already-approved target.

        A caller may STATE the basis (it is part of a readable plan), but stating
        one does not create it. A stated basis that is not a finite positive
        number is ``CAPITAL_BASIS_INVALID``, and one that differs from the owner's
        recorded allocation is ``CAPITAL_BASIS_MISMATCH`` - refused by name here,
        before an envelope, plan, reservation or order exists. Silently replacing
        a stated smaller budget with the owner's allocation is exactly the
        overspend this refusal exists to prevent. Omitting the field keeps the
        existing policy basis; stating the matching value freezes the policy
        value, not the caller's number.
        """
        payload = dict(submission.payload or {})
        target_kind = str(submission.target_kind or "").strip()
        if target_kind == "target_futures":
            from backend.algo_runtime.account_scope import parse_account_scope

            try:
                payload["execution_environment"] = parse_account_scope(
                    str(submission.account_id or "")
                ).mode
            except ValueError:
                payload.pop("execution_environment", None)
        if target_kind != "target_weights":
            # An exact-quantity proposal may STATE the allocation basis it was
            # sized against (an ``intent_bundle`` carrying whole shares is the
            # real case). Stating one does not create it: a stated basis that is
            # not a finite positive number is ``CAPITAL_BASIS_INVALID``, and one
            # that differs from the owner's recorded allocation is
            # ``CAPITAL_BASIS_MISMATCH`` — refused by name, so a child cannot
            # silently size from a budget the owner never granted. Omitting the
            # field leaves the existing governed behaviour completely unchanged.
            stated = payload.get("capital_basis_inr")
            if stated is None:
                return payload
            stated_value = self._stated_capital_basis(stated, submission)
            authoritative = self._capital_basis(submission)
            if not math.isclose(
                stated_value, authoritative, rel_tol=1e-9, abs_tol=1e-6
            ):
                raise ValidationRefusal(
                    "CAPITAL_BASIS_MISMATCH",
                    {
                        "strategy_id": str(submission.strategy_id),
                        "account_id": str(submission.account_id),
                        "target_kind": target_kind,
                        "stated_capital_basis_inr": stated_value,
                        "authoritative_allocation_inr": authoritative,
                        "message": (
                            "an exact-quantity plan cannot be sized past the budget it "
                            "states: the stated capital basis must equal the owner's "
                            "recorded admission allocation"
                        ),
                    },
                )
            payload["capital_basis_inr"] = authoritative
            return payload
        authoritative = self._capital_basis(submission)
        stated = payload.get("capital_basis_inr")
        if stated is None:
            payload["capital_basis_inr"] = authoritative
            return payload
        stated_value = self._stated_capital_basis(stated, submission)
        if not math.isclose(
            stated_value, authoritative, rel_tol=1e-9, abs_tol=1e-6
        ):
            raise ValidationRefusal(
                "CAPITAL_BASIS_MISMATCH",
                {
                    "strategy_id": str(submission.strategy_id),
                    "account_id": str(submission.account_id),
                    "stated_capital_basis_inr": stated_value,
                    "authoritative_allocation_inr": authoritative,
                    "message": (
                        "a weights plan cannot be sized past the budget it states: "
                        "the stated capital basis must equal the owner's recorded "
                        "admission allocation, and the platform sizes from that "
                        "allocation, never from the caller's number"
                    ),
                },
            )
        payload["capital_basis_inr"] = authoritative
        return payload

    @staticmethod
    def _stated_capital_basis(value: Any, submission: ProposalSubmission) -> float:
        """A caller-stated basis as a finite positive number, or a named refusal."""
        if isinstance(value, bool):
            raise ValidationRefusal(
                "CAPITAL_BASIS_INVALID",
                {
                    "strategy_id": str(submission.strategy_id),
                    "account_id": str(submission.account_id),
                    "capital_basis_inr": value,
                    "reason": "a boolean is not a capital amount",
                },
            )
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise ValidationRefusal(
                "CAPITAL_BASIS_INVALID",
                {
                    "strategy_id": str(submission.strategy_id),
                    "account_id": str(submission.account_id),
                    "capital_basis_inr": str(value),
                    "reason": "the stated capital basis is not a number",
                },
            ) from exc
        if not math.isfinite(numeric) or numeric <= 0:
            raise ValidationRefusal(
                "CAPITAL_BASIS_INVALID",
                {
                    "strategy_id": str(submission.strategy_id),
                    "account_id": str(submission.account_id),
                    "capital_basis_inr": numeric,
                    "reason": "the stated capital basis must be finite and positive",
                },
            )
        return numeric

    def _capital_basis(self, submission: ProposalSubmission) -> float:
        from backend.strategies.admission import AdmissionService

        policy = AdmissionService(self.session_factory).policy_for(str(submission.strategy_id))
        allocation = policy["allocation_inr"] if policy and policy["account_id"] == str(submission.account_id) else None
        if allocation is None or allocation <= 0:
            raise ValidationRefusal(
                "CAPITAL_BASIS_UNAVAILABLE",
                {
                    "strategy_id": str(submission.strategy_id),
                    "account_id": str(submission.account_id),
                    "message": (
                        "a weights plan must freeze a capital basis from the strategy's "
                        "recorded admission policy"
                    ),
                },
            )
        return allocation

    def _resolve_existing(self, existing: Mapping[str, Any], digest: str) -> Dict[str, Any]:
        if str(existing.get("payload_sha256") or "") != digest:
            self._journal(
                strategy_id=str(existing["strategy_id"]),
                evaluation_id=str(existing["evaluation_id"]),
                proposal_id=str(existing["proposal_id"]),
                event="conflict",
                reason_code=ProposalConflict.reason_code,
                detail={"existing_payload_sha256": str(existing.get("payload_sha256") or "")},
            )
            raise ProposalConflict(
                {
                    "proposal_id": str(existing["proposal_id"]),
                    "evaluation_id": str(existing["evaluation_id"]),
                    "message": (
                        "This evaluation already produced a different proposal. A new market "
                        "decision requires a new evaluation_id."
                    ),
                }
            )
        self._journal(
            strategy_id=str(existing["strategy_id"]),
            evaluation_id=str(existing["evaluation_id"]),
            proposal_id=str(existing["proposal_id"]),
            event="idempotent_retry",
        )
        return {
            "proposal_id": str(existing["proposal_id"]),
            "status": str(existing["status"]),
            "plan": self.plan_for_proposal(str(existing["proposal_id"]))
            if str(existing["status"]) == "validated"
            else None,
            "idempotent": True,
        }

    @staticmethod
    def _reserve_investment_period(session, submission, compiled):
        """An optional original month survives a holiday shift or a new job."""
        period = submission.payload["investment_period"]
        legs = compiled.resolved.get("legs") or []
        if (
            not isinstance(period, str) or not re.fullmatch(r"[1-9][0-9]{3}-(0[1-9]|1[0-2])", period)
            or submission.target_kind not in ("single_instrument", "target_weights")
            or not legs or any(leg.get("product") != "CNC" for leg in legs)
        ):
            return ValidationRefusal("PAYLOAD_INVALID", {"field": "investment_period"})
        environment = session.execute(select(StrategyRunBinding.execution_environment).where(
            StrategyRunBinding.strategy_run_id == submission.strategy_run_id,
            StrategyRunBinding.strategy_id == submission.strategy_id,
            StrategyRunBinding.account_id == submission.account_id,
        )).scalar_one_or_none()
        if environment not in ("paper", "live", "dry_run"):
            return ValidationRefusal("INVESTMENT_BINDING_UNAVAILABLE")
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {
                "key": f"investment:{submission.account_id}:{submission.strategy_id}:{environment}:{period}",
            })
        previous = session.execute(select(StrategyPlan.plan_id).where(
            StrategyPlan.strategy_id == submission.strategy_id,
            StrategyPlan.account_id == submission.account_id,
            StrategyPlan.proposal_status == "validated",
            StrategyPlan.resolved_plan["investment_period"].as_string() == period,
            StrategyPlan.resolved_plan["investment_environment"].as_string() == environment,
        ).limit(1)).scalar_one_or_none()
        if previous:
            return ValidationRefusal("INVESTMENT_PERIOD_ALREADY_PLANNED", {"investment_period": period})
        compiled.resolved["investment_period"] = period
        compiled.resolved["investment_environment"] = environment
        compiled.logical["investment_period"] = period
        return None

    def _write(
        self,
        submission: ProposalSubmission,
        *,
        digest: str,
        compiled: Any,
        refusal: Optional[ValidationRefusal],
    ) -> Dict[str, Any]:
        proposal_id = str(uuid.uuid4())
        # Journal rows written in one transaction must stay ordered: `created_at`
        # is the only ordering evidence the schema carries, and a whole
        # transaction can land inside one second (SQLite's CURRENT_TIMESTAMP has
        # second precision). Stamping an explicit, increasing timestamp per event
        # keeps the trail readable without adding a column.
        base = datetime.now(timezone.utc)
        events = 0

        def _stamp() -> datetime:
            nonlocal events
            value = base + timedelta(microseconds=events)
            events += 1
            return value

        session = self.session_factory()
        try:
            if refusal is None and submission.account_id.startswith("kite:"):
                from backend.strategies.corporate_actions import CASH_EXCHANGES, REASON, open_case, run_strategy

                for leg in compiled.resolved.get("legs", ()):
                    exchange = leg.get("broker_exchange") or leg.get("exchange")
                    if leg.get("product") == "CNC" and exchange in CASH_EXCHANGES:
                        symbol = leg.get("broker_symbol") or leg.get("tradingsymbol")
                        case = open_case(session, submission.account_id, submission.strategy_id, symbol)
                        if case and run_strategy(session, submission.account_id, submission.strategy_run_id) == submission.strategy_id:
                            refusal = ValidationRefusal(REASON, {"tradingsymbol": symbol, "case_id": str(case)})
                            break
            if refusal is None and "investment_period" in submission.payload:
                refusal = self._reserve_investment_period(session, submission, compiled)
            status = "refused" if refusal is not None else "validated"
            # One record carries the decision and, when it validated, its frozen
            # plan: both land in ONE insert, so a plan can never exist without
            # its envelope and a refusal keeps its row with the plan columns NULL.
            row = StrategyPlan(
                proposal_id=proposal_id,
                strategy_id=submission.strategy_id,
                account_id=submission.account_id,
                evaluation_id=submission.evaluation_id,
                evaluation_kind=submission.evaluation_kind,
                job_id=submission.job_id,
                strategy_run_id=submission.strategy_run_id,
                target_kind=submission.target_kind,
                payload=dict(submission.payload),
                payload_sha256=digest,
                proposal_status=status,
            )
            session.add(
                StrategyProposalJournal(
                    id=str(uuid.uuid4()),
                    strategy_id=submission.strategy_id,
                    evaluation_id=submission.evaluation_id,
                    proposal_id=proposal_id,
                    event="received",
                    detail={"target_kind": submission.target_kind},
                    created_at=_stamp(),
                )
            )

            plan_view: Optional[Dict[str, Any]] = None
            if refusal is not None:
                session.add(row)
                session.add(
                    StrategyProposalJournal(
                        id=str(uuid.uuid4()),
                        strategy_id=submission.strategy_id,
                        evaluation_id=submission.evaluation_id,
                        proposal_id=proposal_id,
                        event="validation_refused",
                        reason_code=refusal.reason_code,
                        detail=dict(refusal.detail),
                        created_at=_stamp(),
                    )
                )
            else:
                pin = plan_pin(
                    pinned_catalog_generation=compiled.resolved["catalog_generation"],
                    pinned_universe_revision_id=compiled.universe_revision_id,
                    pinned_member_hash=compiled.member_hash,
                )
                plan_hash = compute_plan_hash(
                    logical=compiled.logical, resolved=compiled.resolved, pin=pin
                )
                plan_id = str(uuid.uuid4())
                row.plan_id = plan_id
                row.plan_kind = compiled.target_kind
                row.plan_hash = plan_hash
                row.logical_plan = dict(compiled.logical)
                row.resolved_plan = dict(compiled.resolved)
                row.pinned_universe_revision_id = compiled.universe_revision_id
                row.pinned_member_hash = compiled.member_hash
                row.pinned_catalog_generation = str(compiled.resolved["catalog_generation"])
                session.add(row)
                session.add(
                    StrategyProposalJournal(
                        id=str(uuid.uuid4()),
                        strategy_id=submission.strategy_id,
                        evaluation_id=submission.evaluation_id,
                        proposal_id=proposal_id,
                        event="plan_created",
                        detail={"plan_hash": plan_hash},
                        created_at=_stamp(),
                    )
                )
                plan_view = {
                    "plan_id": plan_id,
                    "proposal_id": proposal_id,
                    "strategy_id": submission.strategy_id,
                    "account_id": submission.account_id,
                    "plan_kind": compiled.target_kind,
                    "plan_hash": plan_hash,
                    "logical_plan": dict(compiled.logical),
                    "resolved_plan": dict(compiled.resolved),
                    "pinned_universe_revision_id": compiled.universe_revision_id,
                    "pinned_member_hash": compiled.member_hash,
                    "pinned_catalog_generation": str(compiled.resolved["catalog_generation"]),
                }

            session.commit()
            result: Dict[str, Any] = {
                "proposal_id": proposal_id,
                "status": status,
                "plan": plan_view,
                "idempotent": False,
            }
            if refusal is not None:
                result["refusal"] = refusal.as_detail()
            return result
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def _journal(
        self,
        *,
        strategy_id: str,
        event: str,
        evaluation_id: Optional[str] = None,
        proposal_id: Optional[str] = None,
        reason_code: Optional[str] = None,
        detail: Optional[Mapping[str, Any]] = None,
    ) -> None:
        session = self.session_factory()
        try:
            session.add(
                StrategyProposalJournal(
                    id=str(uuid.uuid4()),
                    strategy_id=strategy_id,
                    evaluation_id=evaluation_id,
                    proposal_id=proposal_id,
                    event=event,
                    reason_code=reason_code,
                    detail=dict(detail or {}),
                    created_at=datetime.now(timezone.utc),
                )
            )
            session.commit()
        except SQLAlchemyError:
            session.rollback()
        finally:
            session.close()


def plan_invalidation_state(
    plan: Mapping[str, Any],
    *,
    session_factory: Optional[Callable[[], Any]] = None,
    catalog: Optional[PinnedCatalogRead] = None,
) -> Dict[str, Any]:
    """Whether a frozen plan is still resolvable against the current catalog (D-5).

    **Derived, never stored.** A plan is an immutable fact and is never rewritten
    when the catalog moves; what changes is the answer to "does this plan still
    mean what it meant". The rule is deliberately narrow, because invalidating on
    any generation change would make every plan hostage to unrelated listings:

    * the pinned generation is still the current one → ``valid``;
    * a newer generation exists and **re-maps a pinned instrument's coordinate to
      a different instrument**, or its record is no longer ``active``, or its
      record is gone → ``invalidated``;
    * a newer generation that changes nothing about the pinned instruments →
      ``valid``. An unrelated catalog update must not invalidate a plan.

    Nothing here mutates or deletes the plan: superseded plans stay queryable.
    """
    pinned_generation = str(plan.get("pinned_catalog_generation") or "")
    factory = session_factory
    read = catalog or PinnedCatalogRead(factory)
    current = read.current_published_generation()

    base = {
        "pinned_catalog_generation": pinned_generation,
        "current_catalog_generation": current,
    }
    if not current or str(current) == pinned_generation:
        return {**base, "state": "valid", "reason": "CATALOG_GENERATION_CURRENT"}

    # Compare against the newest content — the question is about now, not the pin.
    latest = PinnedCatalogRead(factory, generation=str(current))
    try:
        latest.pin()
    except ValidationRefusal:
        return {**base, "state": "valid", "reason": "CATALOG_GENERATION_CURRENT"}

    # One query per exchange, including omitted portfolio members. The mapping
    # query joins each coordinate to its current instrument record, so the
    # identity and lifecycle checks see the same snapshot.
    legs = [
        (str(leg["instrument_id"]), (
            str(leg.get("broker_exchange") or "").upper(),
            str(leg.get("broker_symbol") or "").upper(),
        ))
        for leg in plan.get("resolved_plan", {}).get("legs", [])
        if leg.get("instrument_id")
    ]
    mappings = latest.resolve_symbols([key for _, key in legs])
    relevant: list = []
    for instrument_id, key in legs:
        now = mappings.get(key)
        if now is None:
            relevant.append({"instrument_id": instrument_id, "reason": "COORDINATE_UNMAPPED"})
            continue
        if str(now["instrument_id"]) != instrument_id:
            relevant.append(
                {
                    "instrument_id": instrument_id,
                    "reason": "COORDINATE_REMAPPED",
                    "current_instrument_id": str(now["instrument_id"]),
                }
            )
            continue
        lifecycle = now["lifecycle_status"]
        if not lifecycle:
            relevant.append({"instrument_id": instrument_id, "reason": "INSTRUMENT_RECORD_MISSING"})
        elif lifecycle != "active":
            relevant.append(
                {
                    "instrument_id": instrument_id,
                    "reason": "INSTRUMENT_NOT_ACTIVE",
                    "lifecycle_status": lifecycle,
                }
            )

    if relevant:
        return {
            **base,
            "state": "invalidated",
            "reason": "PINNED_INSTRUMENT_CHANGED",
            "changes": relevant,
        }
    return {**base, "state": "valid", "reason": "CATALOG_GENERATION_UNRELATED"}
