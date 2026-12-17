"""Production factory and executor for hosted LIVE plan execution (Phase 1).

This is the shared live path: one service factory wires the existing intent
handler, canonical attribution, account truth, admission, reservations,
approvals, the execution barrier and the durable submission claim. There is no
independent live fill ledger and no second options engine.

Phase 1 dispatches ``single_instrument`` plans only. Every other plan kind is a
named refusal (``LIVE_PLAN_KIND_UNSUPPORTED``); the all-lane dispatch is the next
phase and reuses this same executor/factory.

The deployment setting ``HOSTED_LIVE_ENABLED`` gates ALL live execution here and
is false by default.

``HOSTED_LIVE_LANES`` (default deny) additionally says WHICH lanes may take NEW
exposure. A lane that is not named refuses a new plan (``LIVE_LANE_NOT_ENABLED``)
and any later exposure-INCREASING release in that lane; reductions, exits, the
MIS square-off, repair and flatten keep working while a lane is closed.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Any, Callable, Dict, List, Mapping, Optional

from sqlalchemy import text

from backend.app.database import SessionLocal
from backend.platform import trading_readiness
from backend.strategies.execution import ExecutionRefusal, PaperPlanExecutor
from backend.strategies.financing import increases_exposure, plan_exposure
from backend.strategies.live_adapter import LivePlanAdapter, LiveRefusal
from backend.strategies.live_authority import LiveAuthorityRefusal, derive_live_authority, live_authority_reader
from backend.strategies.live_readers import (
    LiveEvidenceUnavailable,
    attributed_position_reader,
    ingested_fill_reader,
    live_catalog_tick_size,
    live_quote_for_leg,
    live_session_id_for_account,
)
from backend.strategies.plan_pipeline import (
    OptionMarginEvidenceRefusal,
    live_margin_evidence,
    option_live_margin_evidence,
)
from backend.strategies.live_settings import hosted_live_disabled_detail, hosted_live_enabled
from backend.strategies.live_sequence import (
    LANE_MIS,
    BLOCKER_HEDGE_NOT_FILLED,
    BLOCKER_HEDGE_SHORT_NOT_CLOSED,
    BLOCKER_OPTION_ROLL_NOT_PROVEN,
    RULE_MIS_SQUAREOFF,
    RULE_HEDGE_FILL_GATE,
    RULE_HEDGE_RELEASE_WITHHELD,
    RULE_OPTION_ROLL_RELEASE_GATE,
    RULE_ROLL_CLOSE_RELEASED,
    RULE_STAGED_FUNDING_GATE,
    LivePlanSequence,
    lane_for_plan,
    prerequisites_met,
    staged_funding_blocked_steps,
)
from backend.strategies.reservations import (
    ReleaseForbidden,
    ReservationLedger,
    ReservationStateError,
)
from backend.strategies.settlement import ExecutionBarrier

LIVE_ENVIRONMENT = "live"

logger = logging.getLogger(__name__)

#: The exchange-local zone every platform square-off schedule is expressed in.
#: ``mis_squareoff.squareoff_schedule()`` returns exchange-local wall-clock times
#: (15:20 NSE/MCX 23:20), so comparing them against a UTC "now" would read the
#: due time 5h30m late - which is exactly a guessed close.
EXCHANGE_TZ = timezone(timedelta(hours=5, minutes=30))

#: Plan kinds this executor dispatches. Every lane runs on the SAME executor,
#: parent protocol and release pass; the lane builders live in ``live_sequence``.
LIVE_PLAN_KINDS = (
    "single_instrument",
    "target_weights",
    "target_futures",
    "option_structure",
)

EXECUTABLE_RESERVATION_STATUSES = ("active", "renewed")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_datetime(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def build_live_plan_adapter(
    session_factory: Optional[Callable[[], Any]] = None,
    *,
    intent_handler: Any = None,
    fill_reader: Any = None,
    position_reader: Any = None,
    authority_reader: Any = None,
    clock: Optional[Callable[[], datetime]] = None,
    option_chain_reader: Optional[Callable[[Mapping[str, Any]], Mapping[str, Any]]] = None,
    option_price_max_drift_pct: Optional[float] = None,
) -> LivePlanAdapter:
    """The production live adapter: every reader comes from real platform data.

    ``intent_handler`` is the broker boundary. Tests inject a FAKE broker there;
    production leaves it unset and the factory builds the real intent handler, so
    a test can never accidentally become the production wiring.
    """
    factory = session_factory or SessionLocal
    if intent_handler is None:
        from backend.algo_runtime.intent_bridge import KiteOrdersIntentHandler

        intent_handler = KiteOrdersIntentHandler(session_factory=factory)
    return LivePlanAdapter(
        session_factory=factory,
        barrier=ExecutionBarrier(session_factory=factory),
        intent_handler=intent_handler,
        fill_reader=fill_reader or ingested_fill_reader(factory),
        position_reader=position_reader or attributed_position_reader(factory),
        authority_reader=authority_reader or live_authority_reader(factory),
        option_chain_reader=option_chain_reader,
        option_price_max_drift_pct=option_price_max_drift_pct,
        # The bounded-LIMIT dispatch needs the broker TICK from the instrument
        # catalog; an unknown tick refuses rather than guessing a grid.
        tick_reader=lambda plan, leg: live_catalog_tick_size(
            plan, leg, session_factory=factory
        ),
        clock=clock or _utcnow,
    )


class LivePlanExecutor:
    """Execute one frozen plan on the live book, or refuse by name."""

    def __init__(
        self,
        session_factory: Optional[Callable[[], Any]] = None,
        *,
        adapter: Optional[LivePlanAdapter] = None,
        ledger: Optional[ReservationLedger] = None,
        clock: Optional[Callable[[], datetime]] = None,
        intent_handler: Any = None,
        environ: Optional[Mapping[str, str]] = None,
        quote_reader: Any = None,
        margin_reader: Any = None,
        session_id_reader: Any = None,
        mis_clock: Optional[Callable[[], datetime]] = None,
        authorization: Any = None,
        option_chain_reader: Optional[Callable[[Mapping[str, Any]], Mapping[str, Any]]] = None,
        option_price_max_drift_pct: Optional[float] = None,
    ) -> None:
        self.session_factory = session_factory or SessionLocal
        self.adapter = adapter
        self.ledger = ledger or ReservationLedger(session_factory=self.session_factory)
        self._clock = clock or _utcnow
        self._intent_handler = intent_handler
        self._environ = environ
        # Market/margin evidence are the broker/network boundary; production
        # leaves these unset so the real wrappers are used. A test may inject
        # deterministic market data, never an authority or an admission verdict.
        self._quote_reader = quote_reader
        self._margin_reader = margin_reader
        self._session_id_reader = session_id_reader
        self._option_chain_reader = option_chain_reader
        self._option_price_max_drift_pct = option_price_max_drift_pct
        #: The clock the PLATFORM SESSION compares a square-off schedule against.
        #: Production leaves it equal to the executor's clock; it is separate so a
        #: deployment (or a test) can pin the session instant while authority,
        #: quote freshness and reservation windows keep using the request clock.
        self._session_clock = mis_clock or self._clock
        #: Phase 2: the governed-execution authorization reader. It re-derives the
        #: authority of the GOVERNING request - mode, grant, version, source,
        #: policy and attempt - on every dependent release, so the initial request
        #: cannot hand unbounded approval to a step that is released later. When a
        #: caller injects nothing, the authoritative reader is constructed here:
        #: the production release pass must never run un-governed by omission.
        if authorization is None:
            from backend.strategies.execution_requests import ExecutionRequestService

            authorization = ExecutionRequestService(session_factory=self.session_factory)
        self._authorization = authorization
        self._trail = PaperPlanExecutor(session_factory=self.session_factory, clock=self._clock)
        #: The durable multi-step parent store, shared by first-leg dispatch and
        #: the sequence release pass so both read the SAME frozen protocol.
        self.sequence = LivePlanSequence(
            session_factory=self.session_factory,
            ledger=self.ledger,
            clock=self._clock,
        )
        # The option domain contributes its settlement axes to the execution
        # barrier (a run with no authoritative settlement evidence is ``unsettled``,
        # never quietly settled). Registering here - idempotently - is what makes
        # that adapter ACTUALLY wired on the live path rather than merely available.
        try:
            from backend.options.protection.expiry_policy import (
                register_option_settlement_adapter,
            )

            register_option_settlement_adapter()
        except ImportError:  # pragma: no cover - a deployment without the option engine
            pass

    # ------------------------------------------------------------------ entry

    async def execute(
        self, plan: Mapping[str, Any], *, actor: str, mis_reduction: Optional[int] = None,
        recovery_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        plan_id = str(plan.get("plan_id") or "")
        plan_kind = str(plan.get("plan_kind") or "")
        reservation = self.ledger.for_plan(plan_id)
        try:
            if not hosted_live_enabled(self._environ):
                raise ExecutionRefusal(
                    "LIVE_DISABLED",
                    hosted_live_disabled_detail(plan_id=plan_id, surface="plan_execute"),
                )
            if plan_kind not in LIVE_PLAN_KINDS:
                raise ExecutionRefusal(
                    "LIVE_PLAN_KIND_UNSUPPORTED",
                    {"plan_id": plan_id, "plan_kind": plan_kind, "supported": list(LIVE_PLAN_KINDS)},
                )
            envelope = self._envelope(plan)
            if str(envelope.get("status") or "") != "validated":
                raise ExecutionRefusal(
                    "PLAN_NOT_VALIDATED",
                    {"plan_id": plan_id, "proposal_status": str(envelope.get("status") or "")},
                )
            # Environment/authority come from PERSISTED records, never the
            # request or the reservation alone.
            derived = derive_live_authority(self.session_factory, plan=plan, now=self._clock())
            binding = derived["binding"]
            authority = derived["authority"]
            legs = list((plan.get("resolved_plan") or {}).get("legs") or [])
            if not legs:
                raise ExecutionRefusal(
                    "LIVE_PLAN_COMPOSITION_EMPTY", {"plan_id": plan_id}
                )
            lane = lane_for_plan(plan)
            with self.session_factory() as db:
                exposure = plan_exposure(db, plan, execution_environment="live")
            increasing = mis_reduction is None and increases_exposure(exposure)
            # The C2 per-lane allowlist, checked at ADMISSION: a lane that this
            # deployment has not opened cannot take NEW exposure. A plan whose
            # frozen legs only reduce is still admitted, so closing a lane never
            # blocks an exit, a repair or a flatten.
            if increasing and not live_lane_enabled(lane, self._environ):
                raise ExecutionRefusal(
                    "LIVE_LANE_NOT_ENABLED",
                    live_lane_disabled_detail(
                        lane=lane, plan_id=plan_id, environ=self._environ
                    ),
                )
            if increasing:
                ready, detail = await trading_readiness.entry_gate()
                if not ready:
                    raise ExecutionRefusal("LIVE_ENTRY_NOT_READY", detail)
            if increasing or (mis_reduction is None and reservation is not None):
                self._reservation_preconditions(reservation)
        except ExecutionRefusal as exc:
            self._record_refusal(
                plan_id=plan_id, actor=actor, exc=exc, reservation=reservation
            )
            raise
        except LiveAuthorityRefusal as exc:
            wrapped = ExecutionRefusal(exc.reason_code, exc.detail)
            self._record_refusal(
                plan_id=plan_id, actor=actor, exc=wrapped, reservation=reservation
            )
            raise wrapped from exc
        except LiveRefusal as exc:
            wrapped = ExecutionRefusal(exc.reason_code, exc.detail)
            self._record_refusal(
                plan_id=plan_id, actor=actor, exc=wrapped, reservation=reservation, typed_live_refusal=True,
            )
            raise wrapped from exc

        account_id = str(plan.get("account_id") or "")
        try:
            if self._margin_reader is not None:
                margin_reader = self._margin_reader
            elif (
                str((plan.get("resolved_plan") or {}).get("target_kind") or "")
                == "option_structure"
            ):
                margin_reader = lambda account, plan: option_live_margin_evidence(
                    account, plan, session_factory=self.session_factory
                )
            else:
                margin_reader = lambda account, plan: live_margin_evidence(
                    account, plan, session_factory=self.session_factory
                )
            margin = margin_reader(account_id, plan) if increasing else None
            session_id_reader = self._session_id_reader or (
                lambda account: live_session_id_for_account(account, session_factory=self.session_factory)
            )
            session_id = session_id_reader(account_id)
            quote_reader = self._quote_reader or live_quote_for_leg
            adapter = self.adapter or build_live_plan_adapter(
                self.session_factory,
                intent_handler=self._intent_handler,
                clock=self._clock,
                option_chain_reader=self._option_chain_reader,
                option_price_max_drift_pct=self._option_price_max_drift_pct,
            )
            submission = await adapter.submit(
                plan,
                actor=actor,
                run_binding=binding,
                evaluation_authority=authority,
                margin_evidence=margin,
                session_id=session_id,
                lane=lane,
                sequence=self.sequence,
                quote_reader=quote_reader,
                **({"recovery_key": recovery_key} if recovery_key else {}),
                **({"mis_reduction": mis_reduction} if mis_reduction is not None else {}),
                **({"mis_clock": self._session_clock} if lane == LANE_MIS else {}),
            )
        except ExecutionRefusal as exc:
            self._record_refusal(
                plan_id=plan_id, actor=actor, exc=exc, reservation=reservation
            )
            raise
        except LiveAuthorityRefusal as exc:
            wrapped = ExecutionRefusal(exc.reason_code, exc.detail)
            self._record_refusal(
                plan_id=plan_id, actor=actor, exc=wrapped, reservation=reservation
            )
            raise wrapped from exc
        except LiveEvidenceUnavailable as exc:
            wrapped = ExecutionRefusal(exc.reason_code, exc.detail)
            self._record_refusal(
                plan_id=plan_id, actor=actor, exc=wrapped, reservation=reservation
            )
            raise wrapped from exc
        except OptionMarginEvidenceRefusal as exc:
            wrapped = ExecutionRefusal(exc.reason_code, exc.detail)
            self._record_refusal(
                plan_id=plan_id, actor=actor, exc=wrapped, reservation=reservation
            )
            raise wrapped from exc
        except LiveRefusal as exc:
            wrapped = ExecutionRefusal(exc.reason_code, exc.detail)
            self._record_refusal(
                plan_id=plan_id, actor=actor, exc=wrapped, reservation=reservation, typed_live_refusal=True,
            )
            raise wrapped from exc

        return self._record_submission(
            plan=plan,
            actor=actor,
            submission=submission,
            reservation=reservation,
            authority=self._authority_trail_note(authority),
        )

    # ------------------------------------------------------------- internals

    def _envelope(self, plan: Mapping[str, Any]) -> Dict[str, Any]:
        from backend.strategies.proposals import ProposalStore

        envelope = ProposalStore(session_factory=self.session_factory).get_proposal(
            str(plan.get("proposal_id") or "")
        )
        if envelope is None:
            raise ExecutionRefusal(
                "PLAN_NOT_VALIDATED",
                {"plan_id": str(plan.get("plan_id") or ""), "message": "no proposal envelope for this plan"},
            )
        return envelope

    @staticmethod
    def _authority_trail_note(
        authority: Optional[Mapping[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """The compact authority note written into the plan's execution trail.

        Only the OWNER's flatten authority is called out: every other live plan
        is already explained by its run credential, so its trail stays as it was.
        """
        from backend.strategies.live_authority import OWNER_FLATTEN_AUTHORITY

        if str((authority or {}).get("authority_kind") or "") != OWNER_FLATTEN_AUTHORITY:
            return None
        return {
            "authority_kind": OWNER_FLATTEN_AUTHORITY,
            "flatten_operation_id": str(
                (authority or {}).get("flatten_operation_id") or ""
            ),
            "owner_actor_id": str((authority or {}).get("owner_actor_id") or ""),
        }

    def _reservation_preconditions(self, reservation: Optional[Dict[str, Any]]) -> None:
        plan_id = str(reservation.get("plan_id") or "") if reservation else ""
        if reservation is None or str(reservation.get("status")) not in EXECUTABLE_RESERVATION_STATUSES:
            raise ExecutionRefusal(
                "RESERVATION_REQUIRED",
                {
                    "plan_id": plan_id,
                    "reservation_status": None if reservation is None else str(reservation.get("status")),
                },
            )
        environment = str(reservation.get("execution_environment") or "")
        if environment != LIVE_ENVIRONMENT:
            raise ExecutionRefusal(
                "PAPER_ONLY_EXECUTION",
                {
                    "plan_id": plan_id,
                    "execution_environment": environment,
                    "message": "this executor serves live accounts only",
                },
            )
        valid_until = _as_datetime(reservation.get("valid_until"))
        if valid_until is not None and self._clock() >= valid_until:
            raise ExecutionRefusal("RESERVATION_EXPIRED", {"plan_id": plan_id})

    def _record_refusal(
        self,
        *,
        plan_id: str,
        actor: str,
        exc: ExecutionRefusal,
        reservation: Optional[Dict[str, Any]] = None,
        typed_live_refusal: bool = False,
    ) -> None:
        if typed_live_refusal:
            try:
                if not self.sequence.step_states(plan_id):
                    exc.detail = {**exc.detail, "outcome_state": "not_sent"}
            except Exception:
                logger.exception("Could not verify the submission state for live refusal %s", plan_id)
        self._trail._record_event(
            plan_id,
            step_no=1,
            event="rejected",
            refusal_reason=exc.reason_code,
            actor_id=actor,
            detail=exc.detail,
            at=self._clock(),
        )
        self._release_refused_before_submission(plan_id, reservation)
        try:
            from backend.options.execution.entry_abort import close_unsent_entry_runs

            closed = close_unsent_entry_runs(self.session_factory, plan_id)
            if closed:
                logger.info("closed unsent option entry runs %s after refusal of plan %s", closed, plan_id)
        except Exception:
            logger.exception("Could not close the unsent option entry of refused plan %s", plan_id)

    def _release_refused_before_submission(
        self, plan_id: str, reservation: Optional[Dict[str, Any]]
    ) -> None:
        reservation_id = str((reservation or {}).get("reservation_id") or "")
        if not reservation_id:
            return
        try:
            with self.session_factory() as session:
                submissions = int(
                    session.execute(
                        text(
                            "SELECT COUNT(*) FROM order_request_steps "
                            "WHERE plan_id = :plan_id"
                        ),
                        {"plan_id": plan_id},
                    ).scalar()
                    or 0
                )
            if submissions:
                logger.info(
                    "keeping reservation %s after refusal: plan %s has a live submission",
                    reservation_id,
                    plan_id,
                )
                return
            self.ledger.release(
                reservation_id,
                reason="refused_before_submission",
                actor_id="system",
            )
        except (ReleaseForbidden, ReservationStateError) as exc:
            logger.info(
                "refusal retained reservation %s: %s",
                reservation_id,
                getattr(exc, "reason_code", type(exc).__name__),
            )
        except Exception:  # noqa: BLE001 - a release fault cannot mask the refusal
            logger.warning(
                "could not release refused-before-submission reservation %s",
                reservation_id,
                exc_info=True,
            )

    def _record_submission(
        self,
        *,
        plan: Mapping[str, Any],
        actor: str,
        submission: Any,
        reservation: Optional[Dict[str, Any]],
        authority: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Write the per-step trail for a materialized plan, then report it.

        A ``withheld`` step is deliberately NOT written as a submission: nothing
        was sent, and the durable protocol (the parent row, its claim and the
        barrier ``work_created``) is the record. The release pass appends the
        ``submitted`` event when - and only when - it actually releases the step.

        ``authority`` is the compact note of WHICH authority backed the order
        (only present for an owner-flatten reduction): the plan's append-only
        execution trail then says the owner's flatten act, not a worker token,
        authorised the close.
        """
        plan_id = str(plan.get("plan_id") or "")
        entries = list(getattr(submission, "steps", None) or [])
        if not entries:
            state = str(getattr(submission, "state", "") or "")
            entries = [
                {
                    "step_no": 1,
                    "step_ref": str(getattr(submission, "step_ref", "") or ""),
                    "state": state,
                    "event": {
                        "no_op": "no_op",
                        "rejected": "rejected",
                        "filled": "filled",
                    }.get(state, "submitted"),
                    "refusal_reason": getattr(submission, "reason_code", None),
                    "broker_order_ids": list(getattr(submission, "broker_order_ids", []) or []),
                    "detail": dict(getattr(submission, "detail", {}) or {}),
                    "withheld": False,
                }
            ]

        steps_out: List[Dict[str, Any]] = []
        broker_order_ids: List[str] = []
        status = "submitted"
        for entry in entries:
            state = str(entry.get("state") or "")
            event = str(entry.get("event") or "submitted")
            refusal_reason = entry.get("refusal_reason")
            detail = dict(entry.get("detail") or {})
            step_orders = [str(value) for value in (entry.get("broker_order_ids") or [])]
            if state == "uncertain":
                detail = {**detail, "state": "uncertain", "recovery_required": True}
            elif state in ("pending", "releasing"):
                detail = {**detail, "state": state}
            if authority:
                detail = {**detail, "authority": dict(authority)}
            if not entry.get("withheld"):
                self._trail._record_event(
                    plan_id,
                    step_no=int(entry.get("step_no") or 0),
                    event=event,
                    refusal_reason=refusal_reason,
                    actor_id=actor,
                    detail=detail,
                    broker_order_id=(step_orders[0] if step_orders else None),
                    at=self._clock(),
                )
            broker_order_ids.extend(step_orders)
            steps_out.append(
                {
                    "step_no": int(entry.get("step_no") or 0),
                    "state": state,
                    "event": event,
                    "refusal_reason": refusal_reason,
                    "withheld": bool(entry.get("withheld")),
                    "depends_on": [int(value) for value in (entry.get("depends_on") or [])],
                    "detail": detail,
                    "broker_order_ids": step_orders,
                }
            )
            if state == "rejected":
                status = "rejected"

        terminal_states = {str(entry.get("state") or "") for entry in entries}
        if terminal_states == {"rejected"}:
            # EVERY leg was authoritatively refused: the reservation's capacity
            # backs nothing, so it is released once. One refused leg among legs
            # that are still pending keeps the reservation held for them.
            self._release_terminal_unfilled(reservation, reason="broker_rejected")

        # A terminal step that the executor itself resolved (an authoritative
        # refusal, or a risk-reducing no-op) also advances the parent: the outcome
        # consumer only sees the states it scans, so "rejected" would otherwise
        # never reach the parent's settlement rule.
        for entry in entries:
            if str(entry.get("state") or "") not in ("rejected", "no_op"):
                continue
            self.sequence.declare_leg_terminal(
                plan_id=plan_id,
                step_no=int(entry.get("step_no") or 0),
                outcome=str(entry.get("state") or ""),
                filled=0,
                ordered=int((entry.get("detail") or {}).get("quantity") or 0),
            )

        return {
            "plan_id": plan_id,
            "status": status,
            "steps": steps_out,
            "reservation_id": str((reservation or {}).get("reservation_id") or "") or None,
            "paper_order_ids": [],
            "broker_order_ids": broker_order_ids,
        }

    def _release_terminal_unfilled(self, reservation: Optional[Dict[str, Any]], *, reason: str) -> None:
        reservation_id = str((reservation or {}).get("reservation_id") or "")
        if not reservation_id:
            return
        try:
            self.ledger.release(
                reservation_id,
                actor_id="live-executor",
                reason=reason,
            )
        except Exception:  # noqa: BLE001 - a refused release is reported by the trail
            pass

    # ------------------------------------------------ shared sequence pass

    async def release_sequence(
        self, *, limit: int = 50, actor: str = "live-sequence"
    ) -> Dict[str, int]:
        """The shared background sequence pass: release withheld steps on evidence.

        A withheld step is dispatched ONLY when, at the moment of the pass, every
        prerequisite is ``filled``; the deployment flag is on; the PERSISTED
        evaluation authority still re-derives (run open + live, token active with
        ``intents:submit``, hosting job in an authority status with a live lease at
        the current attempt); the owner approval still validates against the frozen
        plan; the reservation still validates and covers every outstanding
        increasing leg; and the lane's own release rule (the MIS square-off clock)
        is satisfied. Anything else records a NAMED blocker and places NOTHING.

        It is deliberately not a "continue the plan" button: a restarted process, a
        repeated callback or an expired attempt can never turn into a new order.
        """
        counts = {"scanned": 0, "released": 0, "blocked": 0, "no_op": 0, "errors": 0}
        if not hosted_live_enabled(self._environ):
            return counts
        from backend.strategies.proposals import ProposalStore

        # C1.2 S4: a GATED LIMIT that has worked past the platform timeout is
        # cancelled BEFORE any dependent release, so a dead hedge can never
        # release the short it defends. The cancel is sent once (the durable
        # claim records the attempt first) and never repriced or replaced.
        try:
            expired = await self._expire_working_limits(limit=limit)
            counts["limit_expired"] = int(expired.get("expired") or 0)
            counts["limit_partial"] = int(expired.get("partial") or 0)
            counts["limit_uncertain"] = int(expired.get("uncertain") or 0)
            if expired.get("errors"):
                counts["errors"] += int(expired.get("errors") or 0)
            for leg in expired.get("declared") or []:
                # The parent records the leg's terminal outcome so a fully
                # terminal parent settles exactly once (an unfilled acquisition
                # releases nothing and releases no dependent).
                self.sequence.declare_leg_terminal(
                    plan_id=str(leg.get("plan_id") or ""),
                    step_no=int(leg.get("step_no") or 0),
                    outcome=str(leg.get("outcome") or ""),
                    filled=int(leg.get("filled") or 0),
                    ordered=int(leg.get("ordered") or 0),
                )
        except Exception as exc:  # noqa: BLE001 - a bad pass is not a clean pass
            counts["errors"] += 1
            counts["error_detail"] = f"limit_timeout: {exc}"

        store = ProposalStore(session_factory=self.session_factory)
        try:
            parents = self.sequence.releasable_parents(limit=limit)
        except Exception:  # noqa: BLE001 - an unreadable source is not "nothing to do"
            counts["errors"] += 1
            return counts
        for parent in parents:
            counts["scanned"] += 1
            try:
                plan = store.get_plan(str(parent["plan_id"]))
            except Exception:  # noqa: BLE001 - one bad parent never kills the pass
                counts["errors"] += 1
                continue
            if plan is None:
                continue
            try:
                await self._release_parent(parent, plan, counts=counts, actor=actor)
            except Exception as exc:  # noqa: BLE001 - isolation is the contract
                counts["errors"] += 1
                # Named, never swallowed: a pass that raised is a degraded pass and
                # an operator has to be able to see which plan it was.
                counts["error_detail"] = f"{parent.get('plan_id')}: {exc}"
            try:
                # A parent whose legs are ALL terminal but whose reservation was
                # never settled (a crashed disposition, a consumer that died before
                # its effect) is repaired here: the parent's own idempotent rule
                # re-attempts the settlement it never recorded.
                self.sequence.settle_parent_if_complete(plan_id=str(parent["plan_id"]))
            except Exception:  # noqa: BLE001 - retried on the next pass
                counts["errors"] += 1
        return counts

    async def _expire_working_limits(self, *, limit: int) -> Dict[str, Any]:
        """Run the bounded-LIMIT timeout sweep through the adapter's broker boundary."""
        adapter = self.adapter or build_live_plan_adapter(
            self.session_factory,
            intent_handler=self._intent_handler,
            clock=self._clock,
            option_chain_reader=self._option_chain_reader,
            option_price_max_drift_pct=self._option_price_max_drift_pct,
        )
        return await adapter.expire_timed_out_limits(limit=limit)

    def _release_authority_check(self, plan: Mapping[str, Any]):
        """The governed authority check for one plan's dependent release, or None.

        Returned as a callable so the live adapter runs it INSIDE the release
        claim transaction (holding the canonical book lock AND the hosted-strategy
        row lock), which is what linearises it against a grant revocation.
        """
        authorization = self._authorization
        if authorization is None:
            # No explicit collaborator was injected. Rather than release WITHOUT
            # a governed check, use the PRODUCTION one built from this executor's
            # own session factory: a plan that a governed execution request
            # created is re-derived against that request, and a plan with no
            # governing request (the operator path, a pre-Phase-2 row) is
            # unaffected. A default factory therefore fails closed instead of
            # skipping the authority check.
            from backend.strategies.execution_requests import ExecutionRequestService

            authorization = ExecutionRequestService(self.session_factory)
            self._authorization = authorization
        if hasattr(authorization, "release_authority_check"):
            return authorization.release_authority_check(plan)
        if hasattr(authorization, "authorize_dependent_release"):
            # Compatibility seam: a collaborator that only implements the
            # standalone query is still authoritative, just not session-bound.
            capture = dict(plan)

            def _check(_session: Any) -> Any:
                return authorization.authorize_dependent_release(capture)

            return _check
        return None

    async def _release_parent(
        self,
        parent: Mapping[str, Any],
        plan: Mapping[str, Any],
        *,
        counts: Dict[str, int],
        actor: str,
    ) -> None:
        from backend.options.execution.durable_store import DurableOptionRunStore
        from backend.options.execution.entry_abort import (
            ENTRY_RELEASE_ABORT_REASONS,
            entry_short_stop_reason, is_dependent_entry_short, request_entry_exit,
        )

        plan_id = str(parent["plan_id"])
        specs = {int(spec.step_no): spec for spec in parent["step_spec"]}
        states = self.sequence.step_states(plan_id)
        for step in self.sequence.withheld_steps(plan_id):
            step_no = int(step["step_no"])
            spec = specs.get(step_no)
            if spec is None:
                continue
            if is_dependent_entry_short(spec):
                store = DurableOptionRunStore(session_factory=self.session_factory)
                run_id = spec.detail["option"]["option_run_id"]
                with self.session_factory() as db:
                    run = store.get_run_in_session(db, run_id)
                    reason = entry_short_stop_reason(run, parent, spec, now=self._clock(), session=db)
                if reason:
                    request_entry_exit(self.session_factory, store, run_id, reason=reason)
                    counts["blocked"] += 1
                    return
            if not prerequisites_met(spec, states):
                # Ordinary sequencing: the legs this one depends on have not all
                # filled. Nothing is released and no blocker is recorded, because
                # waiting is the protocol working, not a refusal. A STAGED buy is
                # the exception: once EVERY funding reduction is terminal and did
                # not fill, no sale proceeds can ever arrive, so the owner is told
                # WHICH funding legs are blocking the buy instead of watching a
                # silently, permanently withheld step.
                if str(getattr(spec, "release_rule", "")) == RULE_STAGED_FUNDING_GATE:
                    blocked_steps = staged_funding_blocked_steps(spec, states)
                    if blocked_steps:
                        self.sequence.record_release_blocker(
                            plan_id=plan_id,
                            step_no=step_no,
                            reason_code="STAGED_FUNDING_REDUCTION_NOT_CONFIRMED",
                            detail={
                                "plan_id": plan_id,
                                "step_no": step_no,
                                "blocked_funding_steps": blocked_steps,
                                "funding_leg_states": {
                                    str(step): str(states.get(int(step)) or "")
                                    for step in blocked_steps
                                },
                                "message": (
                                    "every funding reduction for this buy is terminal "
                                    "without filling it, so the sale proceeds the buy "
                                    "waits for can never arrive; the buy stays withheld "
                                    "until an operator dispositions the plan"
                                ),
                            },
                        )
                        counts["blocked"] += 1
                continue

            # A lane CLOSED after this plan was admitted must not keep opening
            # risk: an exposure-INCREASING release is refused by name, with the
            # SAME allowlist and the SAME frozen-delta classification the
            # admission gate uses. Reducing steps - exits, protective and staged
            # exits, the MIS square-off, repair and flatten - never see this
            # gate, so closing a lane cannot block risk reduction.
            plan_lane = lane_for_plan(plan)
            if bool(getattr(spec, "increases_exposure", False)):
                if not live_lane_enabled(plan_lane, self._environ):
                    self.sequence.record_release_blocker(
                        plan_id=plan_id,
                        step_no=step_no,
                        reason_code="LIVE_LANE_NOT_ENABLED",
                        detail=live_lane_disabled_detail(
                            lane=plan_lane, plan_id=plan_id, environ=self._environ
                        )
                        | {"step_no": step_no},
                    )
                    counts["blocked"] += 1
                    continue
                ready, detail = await trading_readiness.entry_gate()
                if not ready:
                    self.sequence.record_release_blocker(
                        plan_id=plan_id,
                        step_no=step_no,
                        reason_code="LIVE_ENTRY_NOT_READY",
                        detail=detail,
                    )
                    counts["blocked"] += 1
                    continue

            # The authority must re-derive from PERSISTED records on every pass:
            # an expired attempt, a revoked token or a moved lease epoch refuses.
            try:
                derived = derive_live_authority(
                    self.session_factory, plan=plan, now=self._clock()
                )
            except LiveAuthorityRefusal as exc:
                self.sequence.record_release_blocker(
                    plan_id=plan_id,
                    step_no=step_no,
                    reason_code=exc.reason_code,
                    detail=exc.detail,
                )
                counts["blocked"] += 1
                continue
            binding = derived["binding"]
            authority = derived["authority"]

            # Phase 2: a GOVERNED plan's dependent step re-derives the authority of
            # the request that started it - its mode, grant, version, source,
            # policy and attempt - against the CURRENT persisted records. The
            # authoritative check also runs INSIDE the release claim transaction
            # (below), so this pass is a fast, named blocker rather than the only
            # gate. Approval-based plans keep their existing pin-by-pin approval
            # check inside the adapter.
            release_check = self._release_authority_check(plan)
            if release_check is not None:
                release_refusal = release_check(None)
                if release_refusal is not None:
                    self.sequence.record_release_blocker(
                        plan_id=plan_id,
                        step_no=step_no,
                        reason_code=str(release_refusal.get("reason_code") or "GRANT_REQUIRED"),
                        detail=dict(release_refusal) | {"stage": "dependent_release"},
                    )
                    counts["blocked"] += 1
                    continue

            allowed, rule_reason, rule_detail = self._lane_release_rule(
                plan=plan,
                spec=spec,
                binding=binding,
                authority=authority,
                parent=parent,
            )
            if not allowed:
                self.sequence.record_release_blocker(
                    plan_id=plan_id,
                    step_no=step_no,
                    reason_code=rule_reason,
                    detail=rule_detail,
                )
                counts["blocked"] += 1
                continue

            account_id = str(plan.get("account_id") or "")
            try:
                if self._margin_reader is not None:
                    margin_reader = self._margin_reader
                elif (
                    str((plan.get("resolved_plan") or {}).get("target_kind") or "")
                    == "option_structure"
                ):
                    margin_reader = lambda account, plan: option_live_margin_evidence(
                        account, plan, session_factory=self.session_factory
                    )
                else:
                    margin_reader = lambda account, plan: live_margin_evidence(
                        account, plan, session_factory=self.session_factory
                    )
                session_id_reader = self._session_id_reader or (
                    lambda account: live_session_id_for_account(
                        account, session_factory=self.session_factory
                    )
                )
                adapter = self.adapter or build_live_plan_adapter(
                    self.session_factory,
                    intent_handler=self._intent_handler,
                    clock=self._clock,
                    option_chain_reader=self._option_chain_reader,
                    option_price_max_drift_pct=self._option_price_max_drift_pct,
                )
                staged_gate = str(spec.release_rule) == RULE_STAGED_FUNDING_GATE
                with self.session_factory() as db:
                    exposure = plan_exposure(db, plan, execution_environment="live")
                result = await adapter.release_step(
                    plan,
                    spec,
                    binding=binding,
                    authority=authority,
                    actor=actor,
                    margin_evidence=margin_reader(account_id, plan) if increases_exposure(exposure) and not staged_gate else None,
                    funds_reader=(lambda: margin_reader(account_id, plan))
                    if staged_gate
                    else None,
                    session_id=session_id_reader(account_id),
                    quote_reader=self._quote_reader or partial(
                        live_quote_for_leg, include_depth=spec.increases_exposure
                    ),
                    all_specs=list(parent["step_spec"]),
                    parent=parent,
                    governed_authority_check=release_check,
                )
            except (
                LiveRefusal,
                ExecutionRefusal,
                LiveAuthorityRefusal,
                LiveEvidenceUnavailable,
                OptionMarginEvidenceRefusal,
            ) as exc:
                if (is_dependent_entry_short(spec)
                        and getattr(exc, "reason_code", None) in ENTRY_RELEASE_ABORT_REASONS):
                    request_entry_exit(self.session_factory, store, run_id, reason=exc.reason_code)
                    counts["blocked"] += 1
                    return
                self.sequence.record_release_blocker(
                    plan_id=plan_id,
                    step_no=step_no,
                    reason_code=str(getattr(exc, "reason_code", "LIVE_SEQUENCE_RELEASE_REFUSED")),
                    detail=dict(getattr(exc, "detail", {}) or {})
                    | {"lane_rule": rule_detail},
                )
                counts["blocked"] += 1
                continue
            if result.get("skipped"):
                continue
            released_state = str(result.get("state") or "")
            if released_state == "no_op":
                counts["no_op"] += 1
            else:
                counts["released"] += 1
            self._record_release_trail(
                plan_id=plan_id, spec=spec, actor=actor, released_state=released_state
            )
            if str(spec.release_rule) == RULE_MIS_SQUAREOFF:
                self._record_mis_squareoff_evidence(
                    plan=plan,
                    spec=spec,
                    parent=parent,
                    authority=authority,
                    released_state=released_state,
                    rule_detail=rule_detail,
                )

    def _lane_release_rule(
        self,
        *,
        plan: Mapping[str, Any],
        spec: Any,
        binding: Mapping[str, Any],
        authority: Mapping[str, Any],
        parent: Optional[Mapping[str, Any]] = None,
    ) -> tuple[bool, str, Dict[str, Any]]:
        """The lane's own release rule. Portfolio/roll dependencies live in
        ``depends_on``; legacy MIS steps use the platform's square-off clock, a
        roll close owns its replacement-fill proof and a structure hedge owns its
        proven short closure."""
        rule = str(getattr(spec, "release_rule", ""))
        if rule == RULE_STAGED_FUNDING_GATE:
            # The lane passes sequencing here; executable quote/funds/admission
            # and the keyed reservation authorization run inside the release
            # transaction, immediately before its withheld -> releasing CAS.
            return True, "", {"staged_funding_gate": "enforced_in_release_transaction"}
        if rule == RULE_ROLL_CLOSE_RELEASED:
            return self._roll_close_release_rule(plan=plan, spec=spec)
        if rule == RULE_HEDGE_FILL_GATE:
            return self._hedge_fill_release_rule(spec=spec, parent=parent)
        if rule == RULE_HEDGE_RELEASE_WITHHELD:
            return self._hedge_release_withheld_rule(spec=spec, parent=parent)
        if rule == RULE_OPTION_ROLL_RELEASE_GATE:
            return self._option_roll_release_rule(spec=spec, parent=parent)
        if rule != RULE_MIS_SQUAREOFF:
            return True, "", {}
        from backend.strategies.live_authority import OWNER_FLATTEN_AUTHORITY

        if str(authority.get("authority_kind") or "") == OWNER_FLATTEN_AUTHORITY:
            # An owner_flatten plan is the owner's explicit close of THIS book,
            # already authorised by `_owner_flatten_authority` (a pure
            # target-zero reduction scoped to a real flatten operation of this
            # owner/strategy/account). Waiting on the 15:20 square-off clock (or
            # the stale-worker exit) here would strand the reduction forever once
            # the run that owned the clock has stopped - the owner does not need
            # to wait for a clock to close their own position.
            return True, "", {
                "authority_source": "owner_flatten",
                "flatten_operation_id": str(authority.get("flatten_operation_id") or ""),
            }
        from backend.strategies.mis_squareoff import scheduled_time_for, squareoff_schedule
        from backend.strategies.mis_stale_exit import (
            MisStaleExitPolicy,
            STALE_EXIT_POLICY,
        )

        _ = squareoff_schedule()
        mis = dict((getattr(spec, "detail", {}) or {}).get("mis") or {})
        exchange = str(mis.get("exchange") or getattr(spec, "exchange", "") or "")
        now = self._session_clock()
        scheduled = scheduled_time_for(exchange, "MIS")
        detail: Dict[str, Any] = {
            "exchange": exchange,
            "product": "MIS",
            "scheduled_at": scheduled,
            "session_date": now.date().isoformat(),
            "evaluated_at": now.isoformat(),
            "attempt": int(authority.get("attempt") or 0),
        }
        if scheduled:
            hour, minute = (int(part) for part in str(scheduled).split(":")[:2])
            # The schedule is EXCHANGE-LOCAL wall clock: compare it in that zone,
            # never against the UTC instant, or 15:20 reads as 20:50 IST.
            local_now = now.astimezone(EXCHANGE_TZ)
            due = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            detail["due_at"] = due.isoformat()
            if now >= due:
                detail["authority_source"] = "squareoff_clock"
                return True, "", detail

        # Risk reduction is ALWAYS available; it just has to come from the
        # platform's own conditions rather than a guessed exchange close.
        context = self._mis_context(plan=plan, binding=binding)
        if context.get("stop_requested"):
            detail["authority_source"] = "operator_stop"
            return True, "", detail
        if (
            context.get("stale_exit_armed")
            and MisStaleExitPolicy.is_stale(
                last_heartbeat_at=context.get("last_heartbeat_at"),
                stale_seconds=context.get("worker_stale_sec"),
                now=now,
            )
        ):
            detail["authority_source"] = "stale_worker_exit"
            detail["stale_exit_policy"] = STALE_EXIT_POLICY
            return True, "", detail
        return False, "MIS_SQUAREOFF_NOT_DUE", detail

    def _roll_close_release_rule(
        self, *, plan: Mapping[str, Any], spec: Any
    ) -> tuple[bool, str, Dict[str, Any]]:
        """A roll's old-contract close: released ONLY by the roll's own state.

        The rule re-runs the paper executor's ``_roll_preconditions`` against the
        roll as it is NOW, so the release cannot happen while the acquisition is
        partial, stalled, rejected or unknown - ``RollStateMachine`` reaches
        ``releasing_old`` only on the FULL required replacement quantity being
        proven filled by this roll's OWN recorded replacement executions. The
        plan's own contract, account and quantity are re-validated in the same
        call, so a close can never be aimed at another roll, another account or a
        quantity the acquisition did not buy.
        """
        from backend.strategies.execution import ExecutionRefusal, PaperPlanExecutor
        from backend.strategies.live_sequence import BLOCKER_ROLL_CLOSE_NOT_RELEASED

        plan_id = str(plan.get("plan_id") or "")
        trail = PaperPlanExecutor(session_factory=self.session_factory, clock=self._clock)
        try:
            ref = PaperPlanExecutor._roll_binding(plan)
        except ExecutionRefusal as exc:
            return False, str(exc.reason_code), dict(exc.detail)
        role = str((ref or {}).get("role") or "")
        if not ref or role != "close_old":
            return False, BLOCKER_ROLL_CLOSE_NOT_RELEASED, {
                "plan_id": plan_id,
                "step_no": int(getattr(spec, "step_no", 0) or 0),
                "roll_role": role or None,
                "message": (
                    "a roll close step must be the roll's declared close_old half; "
                    "an unbound plan may not close an open roll's old contract"
                ),
            }
        try:
            roll = trail._roll_preconditions(plan, ref)
        except ExecutionRefusal as exc:
            return False, str(exc.reason_code), {
                **dict(exc.detail),
                "plan_id": plan_id,
                "step_no": int(getattr(spec, "step_no", 0) or 0),
                "roll_role": role,
            }
        return True, "", {
            "roll_id": str(roll.get("roll_id") or ""),
            "roll_state": str(roll.get("state") or ""),
            "roll_role": role,
            "required_replacement_quantity": int(
                roll.get("required_replacement_quantity") or 0
            ),
            "proven_filled_quantity": int(roll.get("proven_filled_quantity") or 0),
            "release_authority": "roll_state_machine",
        }

    @staticmethod
    def _parent_leg_outcomes(
        parent: Optional[Mapping[str, Any]],
    ) -> tuple[Dict[int, Any], Dict[int, Dict[str, Any]]]:
        specs = {
            int(item.step_no): item for item in ((parent or {}).get("step_spec") or [])
        }
        legs = dict(((parent or {}).get("detail") or {}).get("legs") or {})
        return specs, {int(key): dict(value or {}) for key, value in legs.items()}

    def _hedge_fill_release_rule(
        self, *, spec: Any, parent: Optional[Mapping[str, Any]]
    ) -> tuple[bool, str, Dict[str, Any]]:
        """A short entry leg: released only against the CONFIRMED hedge fill.

        ``hedge_fill_gate`` is the options engine's own rule and this is a
        production caller of it: the gate is asked how much of the dependent short
        the hedge's CONFIRMED fill releases, and only a FULL release proceeds. A
        submitted-but-unfilled hedge, a partial fill, a rejection, a cancellation
        or a timeout releases nothing and the short stays withheld.
        """
        from backend.options.protection.hedge_gate import hedge_fill_gate

        specs, legs = self._parent_leg_outcomes(parent)
        required = 0
        filled = 0
        outcomes: List[str] = []
        exact = True
        for step_no in tuple(getattr(spec, "depends_on", ()) or ()):
            hedge_spec = specs.get(int(step_no))
            if hedge_spec is None:
                exact = False
                continue
            entry = dict(legs.get(int(step_no)) or {})
            size = int(hedge_spec.quantity)
            observed = int(entry.get("filled_quantity") or 0)
            if (size <= 0 or hedge_spec.side != "BUY" or observed != size
                    or int(entry.get("ordered_quantity") or 0) != size):
                exact = False
            required += size
            filled += observed
            outcomes.append(str(entry.get("outcome") or "pending"))
        dependent = abs(int(getattr(spec, "quantity", 0) or 0))
        if outcomes and all(value == "filled" for value in outcomes):
            outcome = "filled"
        elif filled > 0:
            outcome = "partially_filled"
        else:
            outcome = "pending"
        decision = hedge_fill_gate(
            required_hedge_quantity=required,
            confirmed_filled_quantity=filled,
            dependent_short_quantity=dependent,
            outcome=outcome,
        )
        detail = {
            "rule": RULE_HEDGE_FILL_GATE,
            "step_no": int(getattr(spec, "step_no", 0) or 0),
            "depends_on": [int(value) for value in (getattr(spec, "depends_on", ()) or ())],
            "hedge_outcomes": outcomes,
            "dependent_short_quantity": dependent,
            **decision.as_dict(),
        }
        if not exact or outcome != "filled" or int(decision.released_quantity) < dependent:
            return False, BLOCKER_HEDGE_NOT_FILLED, detail
        return True, "", detail

    def _hedge_release_withheld_rule(
        self, *, spec: Any, parent: Optional[Mapping[str, Any]]
    ) -> tuple[bool, str, Dict[str, Any]]:
        """An exit leg that releases a HEDGE: released only against proven closure.

        The options engine's ``build_structure_exit_orders`` states the rule (short
        liabilities close first, and a hedge is released only for the quantity its
        short is PROVEN to have closed), so this asks the builder directly with the
        parent's own confirmed fills as the proof. Nothing here trusts a submitted
        order: a submission is not a closure.
        """
        from backend.options.protection.exit_builder import build_structure_exit_orders

        specs, legs = self._parent_leg_outcomes(parent)
        proven: Dict[str, int] = {}
        rows: List[Dict[str, Any]] = []
        run_id = (spec.detail.get("option") or {}).get("option_run_id")
        frozen = specs.get(spec.step_no)
        if (not run_id or frozen is None or frozen.detail != spec.detail or frozen.instrument_id != spec.instrument_id
                or frozen.quantity != spec.quantity or len(specs) != len(parent["step_spec"])):
            return False, BLOCKER_HEDGE_SHORT_NOT_CLOSED, {"reason": "ambiguous_hedge_step"}
        required = set(spec.depends_on)
        confirmed = set()
        identities = set()
        for item in specs.values():
            current = int(item.current_quantity)
            if current == 0:
                continue
            option = item.detail.get("option") or {}
            leg_id = option.get("run_leg_id")
            if (not leg_id or leg_id in identities or option.get("option_run_id") != run_id
                    or not item.tradingsymbol or item.lot_size <= 0):
                return False, BLOCKER_HEDGE_SHORT_NOT_CLOSED, {"reason": "ambiguous_run_leg"}
            identities.add(leg_id)
            if current < 0 and item.step_no in required:
                result = legs.get(item.step_no) or {}
                if (result.get("outcome") == "filled" and item.side == "BUY"
                        and 0 < item.quantity <= -current and item.quantity % item.lot_size == 0
                        and int(result.get("ordered_quantity") or 0) == item.quantity
                        and int(result.get("filled_quantity") or 0) == item.quantity):
                    confirmed.add(item.step_no)
                    proven[leg_id] = item.quantity
            rows.append({
                "leg_id": leg_id, "tradingsymbol": item.tradingsymbol,
                "side": "SELL" if current < 0 else "BUY", "quantity": current,
                "exchange": item.exchange, "product": item.product, "lot_size": item.lot_size,
                "underlying": option.get("underlying"), "expiry": option.get("expiry"),
                "option_type": item.domain,
            })
        all_closed = all(proven.get(row["leg_id"]) == -row["quantity"] for row in rows if row["quantity"] < 0)
        ordered, meta = build_structure_exit_orders(rows, closed_short_quantities=proven, no_open_shorts=all_closed)
        symbol = spec.tradingsymbol
        matching = [order for order in ordered if order["tradingsymbol"] == symbol
                    and order["exchange"] == spec.exchange and order["product"] == spec.product
                    and order["transaction_type"] == "SELL"]
        released = (bool(required) and confirmed == required and spec.side == "SELL"
                    and spec.current_quantity - spec.quantity == spec.target_quantity >= 0
                    and spec.quantity > 0 and spec.quantity % spec.lot_size == 0
                    and len(matching) == 1 and matching[0]["quantity"] >= spec.quantity)
        detail = {
            "rule": RULE_HEDGE_RELEASE_WITHHELD,
            "step_no": int(getattr(spec, "step_no", 0) or 0),
            "depends_on": [int(value) for value in (getattr(spec, "depends_on", ()) or ())],
            "tradingsymbol": symbol,
            "proven_short_closures": dict(proven),
            "short_plan": list(meta.get("short_plan") or []),
            "withheld_hedges": list(meta.get("withheld_hedges") or []),
            "released_tradingsymbols": [
                str(order.get("tradingsymbol") or "") for order in ordered
            ],
        }
        if not released:
            return False, BLOCKER_HEDGE_SHORT_NOT_CLOSED, detail
        return True, "", detail

    def _option_roll_release_rule(
        self, *, spec: Any, parent: Optional[Mapping[str, Any]]
    ) -> tuple[bool, str, Dict[str, Any]]:
        """Prove a roll's replacement generation before touching its old one.

        The graph has already bound every old leg to every acquisition. This gate
        re-checks those parent outcomes and asks the durable option ledger the
        stronger question: does the run itself now hold the exact desired
        generation? A submitted or partially filled acquisition is not proof, and
        an exact-fill check cannot be satisfied by unrelated work on the same
        contract.
        """
        from backend.options.execution.durable_store import DurableOptionRunStore
        from backend.strategies.live_sequence import _as_dict

        # The parent's recorded leg outcomes round-trip through JSON keyed by
        # STRING step number; read them with the shared normaliser so the acquire
        # proof is never silently skipped as "pending".
        specs, legs = self._parent_leg_outcomes(parent)
        acquire_nos = [
            int(step_no)
            for step_no, item in specs.items()
            if _as_dict(getattr(item, "detail", {})).get("option", {}).get("step_class")
            == "option_roll_acquire"
        ]
        unfilled = [
            int(step_no)
            for step_no in acquire_nos
            if str(legs.get(int(step_no), {}).get("outcome") or "pending") != "filled"
        ]
        step_no = int(getattr(spec, "step_no", 0) or 0)
        common = {
            "rule": RULE_OPTION_ROLL_RELEASE_GATE,
            "step_no": step_no,
            "acquire_steps": acquire_nos,
            "unfilled_acquire_steps": unfilled,
        }
        if unfilled:
            return False, BLOCKER_OPTION_ROLL_NOT_PROVEN, common

        run_ids = {
            str(_as_dict(getattr(item, "detail", {})).get("option", {}).get("option_run_id") or "")
            for item in specs.values()
        }
        run_ids.discard("")
        if len(run_ids) != 1:
            return False, "LIVE_OPTION_RUN_LEDGER_INCONSISTENT", {
                **common,
                "option_run_ids": sorted(run_ids),
                "message": "roll steps do not name exactly one option run",
            }
        store = DurableOptionRunStore(session_factory=self.session_factory)
        try:
            run = store.get_run(next(iter(run_ids)))
        except Exception as exc:  # noqa: BLE001 - an unreadable ledger is never clear
            return False, "LIVE_OPTION_RUN_LEDGER_INCONSISTENT", {
                **common,
                "error": type(exc).__name__,
                "message": "the option run ledger could not be read",
            }
        open_by_leg: Dict[str, int] = {}
        for trade in getattr(run, "trades", []) or []:
            leg_id = str((trade or {}).get("leg_id") or "")
            side = str((trade or {}).get("transaction_type") or "").upper()
            open_by_leg[leg_id] = open_by_leg.get(leg_id, 0) + (
                int((trade or {}).get("quantity") or 0)
                if side == "BUY"
                else -int((trade or {}).get("quantity") or 0)
            )
        expected_by_leg: Dict[str, int] = {}
        for item in specs.values():
            detail = _as_dict(getattr(item, "detail", {}))
            option = _as_dict(detail.get("option"))
            if str(option.get("step_class") or "") != "option_roll_acquire":
                continue
            expected_by_leg[str(option.get("run_leg_id") or "")] = int(
                detail.get("sizing", {}).get("target") or 0
            )
        mismatches = [
            {
                "run_leg_id": leg_id,
                "expected_quantity": expected,
                "ledger_quantity": open_by_leg.get(leg_id, 0),
            }
            for leg_id, expected in expected_by_leg.items()
            if open_by_leg.get(leg_id, 0) != expected
        ]
        if mismatches:
            return False, "LIVE_OPTION_RUN_LEDGER_INCONSISTENT", {
                **common,
                "expected_quantities": expected_by_leg,
                "ledger_quantities": open_by_leg,
                "mismatches": mismatches,
                "message": "the run ledger does not hold the exact replacement generation",
            }
        # The old generation is now inside the ordinary structure-exit rule:
        # shorts may close, but each hedge remains behind its proven short closure.
        # The release steps carry no ``depends_on`` (the gate IS the proof), so the
        # closure is asked of the parent's own OLD-generation short steps directly.
        option = _as_dict(getattr(spec, "detail", {})).get("option", {})
        if str(option.get("step_class") or "") == "option_roll_release":
            current = int(getattr(spec, "current_quantity", 0) or 0)
            if current > 0:
                release_shorts = tuple(
                    int(item.step_no)
                    for item in specs.values()
                    if str(
                        _as_dict(getattr(item, "detail", {})).get("option", {}).get(
                            "step_class"
                        )
                        or ""
                    )
                    == "option_roll_release"
                    and int(getattr(item, "current_quantity", 0) or 0) < 0
                )
                if release_shorts:
                    import dataclasses

                    delegated = dataclasses.replace(spec, depends_on=release_shorts)
                    return self._hedge_release_withheld_rule(
                        spec=delegated, parent=parent
                    )
        return True, "", {**common, "ledger_quantities": expected_by_leg}

    def _mis_context(
        self, *, plan: Mapping[str, Any], binding: Mapping[str, Any]
    ) -> Dict[str, Any]:
        """The platform's own MIS release inputs: heartbeat, policy, stop."""
        from sqlalchemy import text

        run_id = str(binding.get("strategy_run_id") or "")
        strategy_id = str(plan.get("strategy_id") or "")
        with self.session_factory() as session:
            row = session.execute(
                text(
                    """
                    SELECT s.stale_exit_policy,
                           r.last_heartbeat_at,
                           r.runtime_state_json,
                           j.desired_state
                    FROM public.hosted_strategies s
                    LEFT JOIN public.algo_worker_runs r ON r.strategy_run_id = :run_id
                    LEFT JOIN public.strategy_jobs j ON j.run_id = :run_id
                    WHERE s.id = :strategy_id
                    ORDER BY j.created_at DESC
                    LIMIT 1
                    """
                ),
                {"run_id": run_id, "strategy_id": strategy_id},
            ).mappings().first()
        if row is None:
            return {}
        runtime = row["runtime_state_json"]
        if isinstance(runtime, str):
            import json as _json

            try:
                runtime = _json.loads(runtime or "{}")
            except ValueError:
                runtime = {}
        operations = ((runtime or {}).get("backend_protection") or {}).get("operations") or {}
        armed = bool(operations.get("exit_on_worker_stale"))
        stale_seconds = operations.get("worker_stale_sec")
        return {
            "stale_exit_armed": armed,
            "last_heartbeat_at": row["last_heartbeat_at"],
            "worker_stale_sec": stale_seconds,
            "stop_requested": str(row["desired_state"] or "") == "stopped",
            "policy": str(row["stale_exit_policy"] or ""),
        }

    def _record_release_trail(
        self, *, plan_id: str, spec: Any, actor: str, released_state: str
    ) -> None:
        """Append the trail event a released dependent step never got at freeze."""
        stored = self.sequence.submissions.get(plan_id=plan_id, step_no=int(spec.step_no)) or {}
        snapshot = dict(stored.get("delta_snapshot") or {})
        detail = {**snapshot, **dict(stored.get("detail") or {})}
        detail = {"state": released_state, **detail}
        broker_order_ids = [str(value) for value in (stored.get("broker_order_ids") or [])]
        event = {
            "no_op": "no_op",
            "rejected": "rejected",
            "filled": "filled",
        }.get(released_state, "submitted")
        self._trail._record_event(
            plan_id,
            step_no=int(spec.step_no),
            event=event,
            refusal_reason=("LIVE_ORDER_REJECTED" if released_state == "rejected" else None),
            actor_id=actor,
            detail=detail,
            broker_order_id=(broker_order_ids[0] if broker_order_ids else None),
            at=self._clock(),
        )

    def _record_mis_squareoff_evidence(
        self,
        *,
        plan: Mapping[str, Any],
        spec: Any,
        parent: Mapping[str, Any],
        authority: Mapping[str, Any],
        released_state: str,
        rule_detail: Mapping[str, Any],
    ) -> None:
        """Record the platform's OWN square-off evidence for a released exit.

        A failed square-off is ``action_required`` and keeps reconciling; it is
        explicitly not settlement. Nothing here guesses an exchange close: the
        evidence names the clock (or the stop / stale-worker policy) that released
        the exit and the quantity that went through the durable claim path.
        """
        from backend.strategies.mis_squareoff import MisSquareoffEvidenceStore, SquareoffRecord

        plan_id = str(plan.get("plan_id") or "")
        stored = self.sequence.submissions.get(plan_id=plan_id, step_no=int(spec.step_no)) or {}
        delta = dict(stored.get("delta_snapshot") or {})
        stored_detail = dict(stored.get("detail") or {})
        mis = dict((getattr(spec, "detail", {}) or {}).get("mis") or {})
        exchange = str(mis.get("exchange") or getattr(spec, "exchange", "") or "")
        now = self._session_clock()
        outcome = "action_required" if released_state == "rejected" else "squared_off"
        scheduled = rule_detail.get("due_at") or rule_detail.get("scheduled_at")
        scheduled_at = now
        if scheduled:
            parsed = _as_datetime(scheduled)
            if parsed is not None:
                scheduled_at = parsed
        try:
            MisSquareoffEvidenceStore(session_factory=self.session_factory).record(
                SquareoffRecord(
                    account_id=str(plan.get("account_id") or ""),
                    strategy_id=str(plan.get("strategy_id") or ""),
                    strategy_run_id=str(authority.get("worker_run_id") or ""),
                    product="MIS",
                    session_date=now.date(),
                    exchange=exchange or "NSE",
                    scheduled_at=scheduled_at,
                    outcome=outcome,
                    exit_claim_id=str(spec.step_ref),
                    detail={
                        "plan_id": plan_id,
                        "step_no": int(spec.step_no),
                        "lane": str(parent.get("lane") or ""),
                        "release_authority": str(rule_detail.get("authority_source") or ""),
                        "frozen_quantity": int(
                            (getattr(spec, "detail", {}) or {}).get("sizing", {}).get("quantity")
                            or spec.quantity
                            or 0
                        ),
                        "released_state": str(released_state),
                        # What actually went through the durable claim path, not
                        # what the frozen step asked for.
                        "released_quantity": int(
                            stored_detail.get("released_quantity")
                            or (
                                int(delta.get("quantity") or 0)
                                if str(released_state) != "no_op"
                                else 0
                            )
                        ),
                        "released_side": str(
                            stored_detail.get("side") or delta.get("side") or ""
                        ),
                        "attributed_quantity": delta.get("current"),
                        "attempt": int(authority.get("attempt") or 0),
                        "target_quantity": int(spec.target_quantity),
                    },
                )
            )
        except Exception:  # noqa: BLE001 - the trail still names the release
            pass




#: The plan kind each public lane is entered through. A lane is advertised only
#: while the EXECUTOR also admits its plan kind, so the capability surface and the
#: submission gate can never disagree.
_LANE_PLAN_KINDS = {
    "cnc": ("target_weights", "single_instrument"),
    "mis": ("single_instrument",),
    "futures": ("target_futures",),
    "options": ("option_structure",),
}


def hosted_live_lanes() -> list:
    """The live lanes this deployment can actually execute.

    Three independent gates must agree: the lane's step builder must be
    registered (``live_sequence.hosted_live_lanes``), the executor must admit the
    plan kind the lane is entered through, AND the deployment must have opened the
    lane in ``HOSTED_LIVE_LANES`` (default deny). Anything else is not advertised.
    """
    from .live_sequence import hosted_live_lanes as _registered_lanes

    enabled = set(enabled_live_lanes())
    return [
        lane
        for lane in _registered_lanes()
        if lane in enabled
        and all(kind in LIVE_PLAN_KINDS for kind in _LANE_PLAN_KINDS.get(lane, ()))
    ]


#: The deployment setting that opens lanes for NEW exposure, one at a time (the
#: C2 rollout order). A comma-separated list of PUBLIC lane names.
ENABLED_LIVE_LANES_ENV = "HOSTED_LIVE_LANES"

#: The name of the PERSISTED setting (``platform_live_settings``) reported in a
#: refusal when the owner's stored row, not the env, is what closed the lane.
PERSISTED_LIVE_LANES_SETTING = "platform_live_settings"

#: The public lane names ``HOSTED_LIVE_LANES`` may name: exactly the lanes the
#: executor maps plan kinds for (``_LANE_PLAN_KINDS``), so the allowlist cannot
#: drift from the admission map. Anything else is ignored.
KNOWN_LIVE_LANES = tuple(_LANE_PLAN_KINDS)

#: The public lane that owns each INTERNAL lane implementation (the value
#: ``live_sequence.lane_for_plan`` returns). MIS is not a plan kind: that function
#: splits it out of the single-instrument shape by frozen product, so the
#: single-instrument implementation belongs to ``cnc`` and ``LANE_MIS`` to ``mis``.
_LANE_PUBLIC_NAMES = {
    "target_weights": "cnc",
    "single_instrument": "cnc",
    "mis": "mis",
    "futures_roll": "futures",
    "option_structure": "options",
}

#: Unknown lane names already reported, so the per-call read warns ONCE per
#: process (at startup) instead of on every release pass. A restart clears it.
_WARNED_UNKNOWN_LANES: set = set()


def public_live_lane(lane: str) -> str:
    """The PUBLIC lane name for a lane name or an internal lane implementation."""
    name = str(lane or "").strip().lower()
    return _LANE_PUBLIC_NAMES.get(name, name)


def _persisted_lane_settings() -> Optional[Any]:
    """The owner's persisted lane row, or ``None`` when the env is authoritative.

    An import/read failure is "no row" rather than an error: the deployment's own
    env allowlist is then still the answer, and that can only be narrower than
    "open", so a database outage never widens live exposure.
    """
    try:
        from backend.platform.settings import read_live_settings

        return read_live_settings()
    except Exception:  # noqa: BLE001 - an unreadable row is not an open lane
        logger.warning(
            "platform live settings unavailable; falling back to %s",
            ENABLED_LIVE_LANES_ENV,
        )
        return None


def live_lane_gate_source(environ: Optional[Mapping[str, str]] = None) -> str:
    """``db`` when the persisted row decides a lane's answer, else ``env``."""
    if environ is not None:
        return "env"
    return "db" if _persisted_lane_settings() is not None else "env"


def _env_live_lanes(source: Mapping[str, str]) -> List[str]:
    """``HOSTED_LIVE_LANES`` parsed into public lane names, in the named order."""
    raw = str(source.get(ENABLED_LIVE_LANES_ENV, "") or "")
    enabled: List[str] = []
    for part in raw.split(","):
        name = part.strip().lower()
        if not name:
            continue
        if name not in KNOWN_LIVE_LANES:
            if name not in _WARNED_UNKNOWN_LANES:
                _WARNED_UNKNOWN_LANES.add(name)
                logger.warning(
                    "%s names the unknown live lane %r; ignoring it (known lanes: %s)",
                    ENABLED_LIVE_LANES_ENV,
                    name,
                    ",".join(KNOWN_LIVE_LANES),
                )
            continue
        if name not in enabled:
            enabled.append(name)
    return enabled


def enabled_live_lanes(environ: Optional[Mapping[str, str]] = None) -> List[str]:
    """The public lanes open for NEW exposure, in the order the gate names them.

    Two sources, in precedence order:

    1. the persisted ``platform_live_settings`` row, when one exists - so an owner
       change takes effect without a redeploy. Read PER CALL (never cached at
       import), so the very next release pass sees it.
    2. otherwise the deployment env allowlist ``HOSTED_LIVE_LANES``, unchanged:
       DEFAULT DENY - unset, empty or whitespace-only means NO lane may take new
       exposure, and an unknown name is ignored rather than guessed.

    An EXPLICIT ``environ`` mapping asks for the deployment-settings answer (the
    contract this function always had, and what a unit test passes), so the
    database is consulted only when the caller passes none - i.e. in the running
    process. A lane closed here never blocks a reduction, an exit, the MIS
    square-off, repair or flatten.
    """
    if environ is None:
        persisted = _persisted_lane_settings()
        if persisted is not None:
            lanes = dict(persisted.lanes or {})
            return [lane for lane in KNOWN_LIVE_LANES if lanes.get(lane) is True]
    return _env_live_lanes(os.environ if environ is None else environ)


def live_lane_enabled(lane: str, environ: Optional[Mapping[str, str]] = None) -> bool:
    """Whether ONE lane may take new exposure in this deployment.

    Accepts either the public lane name (``cnc``) or the internal lane
    implementation ``live_sequence.lane_for_plan`` returns (``target_weights``).
    """
    return public_live_lane(lane) in set(enabled_live_lanes(environ))


def live_lane_disabled_detail(
    *, lane: str, plan_id: str = "", environ: Optional[Mapping[str, str]] = None
) -> dict:
    """The ``LIVE_LANE_NOT_ENABLED`` detail: the lane refused, and what IS open."""
    from_db = live_lane_gate_source(environ) == "db"
    setting = PERSISTED_LIVE_LANES_SETTING if from_db else ENABLED_LIVE_LANES_ENV
    if from_db:
        message = (
            "this live lane is not open for new exposure in this deployment; "
            "the owner has not opened it in platform live settings"
        )
    else:
        message = (
            "this live lane is not open for new exposure in this deployment; "
            f"add it to {ENABLED_LIVE_LANES_ENV} and restart finance-app after "
            "owner approval"
        )
    return {
        "plan_id": str(plan_id or ""),
        "lane": public_live_lane(lane),
        "enabled_lanes": enabled_live_lanes(environ),
        "setting": setting,
        "message": message,
    }
