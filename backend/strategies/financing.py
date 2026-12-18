"""One capacity rule for both the admission verdict and the reservation ledger.

Before this module the two gates disagreed: admission compared a strategy's
attributed book against that strategy's own allocation, while the reservation
ledger summed *account-wide* ``consumed`` + held rows (with no environment) and
compared that against a single strategy's allocation. Two coherent questions
were being answered with one incoherent number.

The contract keeps them separate and explicit:

* **strategy exposure budget** — ``strategy_admission_policies.allocation_inr`` is
  a limit on ONE strategy's own book, in ONE execution environment. Every term
  below is scoped to ``(account, strategy, environment)``, so strategy B's
  reservations can never consume strategy A's budget and a paper plan can never
  be charged for a live book.
* **account actual funds** — the broker's usable margin / the paper account's
  available funds. That is a real, separate constraint enforced against the
  *incremental* funding a plan needs, never against a strategy allocation.

Two rules make the numbers honest:

1. ``consumed`` reservations carry capacity ONLY until the exposure they backed
   is visible in the published attributed book (``strategy_projection_state``).
   After that the position itself carries the exposure, and charging the
   reservation too would double-count the same filled exposure. History stays in
   the ledger; it is simply not capacity any more.
2. A plan's allocation test is on its DESIRED POST-PLAN book (what the strategy
   will hold once the plan is done), while its *funding* test is incremental. A
   rebalance that sells A and buys B therefore fits the budget when the post-plan
   book fits — but the part of the funding that is not covered by free budget
   headroom must come from this plan's own confirmed releases, which is what
   :func:`staged_funding` describes for the executor.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

from sqlalchemy import func, select

from backend.strategies.attribution_models import (
    OrderRequestStep,
    StrategyPlan,
    StrategyPlanExecutionEvent,
    StrategyPlanOptionRun,
    StrategyPositionProjection,
    StrategyProjectionState,
)
from backend.strategies.models import HostedExecutionRequest

__all__ = [
    "PENDING_COMMITMENT_STATUSES",
    "account_capacity_held_inr",
    "capacity_held",
    "current_book",
    "free_headroom_inr",
    "increases_exposure",
    "opens_or_grows_exposure",
    "option_direction_conflict",
    "plan_exposure",
    "staged_funding",
    "weight_target_quantity",
]

#: Statuses that hold capacity as an UNFILLED commitment.
PENDING_COMMITMENT_STATUSES = ("active", "renewed", "action_required")


def _as_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_aware(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _leg_key(leg: Mapping[str, Any]) -> Tuple[str, str]:
    return (
        str(
            leg.get("instrument_id")
            or leg.get("canonical_instrument_id")
            or leg.get("tradingsymbol")
            or ""
        ),
        str(leg.get("product") or "").upper(),
    )


def _option_directions(resolved: Mapping[str, Any]):
    """Frozen post-trade sides, never the side used to close a position."""
    if str((resolved.get("option_run") or {}).get("phase") or "entry") == "exit":
        return {}
    directions = {}
    for leg in resolved.get("legs") or ():
        symbol = str(leg.get("broker_symbol") or leg.get("tradingsymbol") or "").upper()
        coordinate = (str(leg.get("broker_exchange") or leg.get("exchange") or "").upper(),
                      symbol, str(leg.get("product") or resolved.get("product") or "").upper())
        quantity = leg.get("signed_quantity")
        if quantity is None:
            quantity = int(leg.get("quantity") or 0) * (-1 if leg.get("side") == "SELL" else 1)
        if quantity:
            directions[coordinate] = int(quantity)
    return directions


def option_direction_conflict(db, plan, *, execution_environment):
    """One account lock at reservation serializes the entire basket across setups.

    Live setups cannot share a contract and product. A manual close can make
    one setup's expected quantity indistinguishable from a sibling's broker
    balance. Paper fills remain attributable and only opposing sides conflict.

    An active hold owns all frozen directions even before any step exists.
    Consumption transfers ownership to the published book, never on time alone.
    Unsettled live steps also fence work whose holder is no longer executable.
    """
    resolved = plan.get("resolved_plan") or {}
    if resolved.get("target_kind") != "option_structure":
        return None
    requested = _option_directions(resolved)
    if not requested:
        return None
    account = str(plan["account_id"])
    strategy = str(plan["strategy_id"])
    conflicts = []
    live = execution_environment == "live"

    def conflicts_with(key, quantity):
        return key in requested and (live or requested[key] * quantity < 0)

    hold, published = HostedExecutionRequest, StrategyProjectionState
    pending = select(hold.plan_id).outerjoin(published, (
        (published.account_id == hold.account_id)
        & (published.strategy_id == hold.canonical_strategy_id)
        & (published.execution_environment == hold.execution_environment)
    )).where(
        hold.account_id == account, hold.execution_environment == execution_environment,
        hold.canonical_strategy_id != strategy,
        hold.hold_status.in_(PENDING_COMMITMENT_STATUSES) | (
            (hold.hold_status == "consumed") & (
                hold.hold_consumed_at.is_(None) | published.last_rebuild_at.is_(None)
                | published.content_sha256.is_(None) | (published.content_sha256 == "")
                | (published.last_rebuild_at < hold.hold_consumed_at)
            )
        ),
    )
    if live:
        step = OrderRequestStep
        pending = pending.union(select(step.plan_id).where(
            step.account_id == account, step.execution_environment == execution_environment,
            step.strategy_id != strategy,
            step.state.not_in(("filled", "rejected", "no_op", "residual_abandoned")),
        ))
    for owner, plan_id, other in db.execute(select(
        StrategyPlan.strategy_id, StrategyPlan.plan_id, StrategyPlan.resolved_plan,
    ).where(
        StrategyPlan.plan_id.in_(pending), StrategyPlan.account_id == account,
        StrategyPlan.plan_kind == "option_structure",
    )):
        for key, quantity in _option_directions(other).items():
            if conflicts_with(key, quantity):
                conflicts.append((key, owner, "pending", str(plan_id)))
    # Read positions after the holds. A concurrent publication may transfer
    # ownership from a consumed hold to the book between these statements.
    projection = StrategyPositionProjection
    positions = db.execute(select(
        projection.exchange, projection.tradingsymbol, projection.product,
        projection.strategy_id, projection.net_quantity,
    ).where(
        projection.account_id == account, projection.execution_environment == execution_environment,
        projection.strategy_id != strategy, projection.net_quantity != 0,
        projection.tradingsymbol.in_([symbol for _, symbol, _ in requested]),
    ))
    for exchange, symbol, product, owner, quantity in positions:
        key = (exchange, symbol, product)
        if conflicts_with(key, quantity):
            conflicts.append((key, owner, "position", ""))

    if live and not conflicts:
        from backend.options.protection.shared_exit import active_contract_owners

        # An entry has no run id until execution. Only its own durable edge
        # exempts it at handoff. An adjustment may name its existing run.
        binding = StrategyPlanOptionRun
        target = resolved.get("option_run") or {}
        own_run = db.scalar(select(binding.option_run_id).where(
            binding.account_id == account, binding.strategy_id == strategy,
            binding.execution_environment == "live", binding.phase == "entry",
            (binding.option_run_id == target.get("option_run_id") if target.get("phase") == "adjust"
             else binding.plan_id == plan.get("plan_id")),
        ))
        owners = active_contract_owners(
            db, account_id=account, coordinates=set(requested), option_run_id=own_run,
        )
        conflicts.extend((key, owner, "active_run", "") for key, owner in owners.items())

    if not conflicts:
        return None
    (exchange, symbol, product), owner, source, conflicting_plan = min(conflicts)
    return {
        "account_id": account, "exchange": exchange, "tradingsymbol": symbol, "product": product,
        "conflicting_strategy_id": owner, "conflicting_plan_id": conflicting_plan or None,
        "source": source,
        "message": ("Another live run holds or has reserved this option contract and product."
                    if live else "Another setup holds or has reserved the opposite option direction."),
    }


def opens_or_grows_exposure(target: Optional[int], current: Optional[int]) -> bool:
    """Unknown quantities, a larger absolute position or a reversal need admission."""
    return target is None or current is None or abs(target) > abs(current) or target * current < 0


def increases_exposure(exposure: Mapping[str, Any]) -> bool:
    return bool(exposure.get("option_risk_increase")) or any(
        row["increases_exposure"] for row in exposure["per_instrument"]
    )


def _floor_to_lot(delta: int, lot: int) -> int:
    """The executor's own delta flooring."""
    if delta == 0 or lot <= 1:
        return delta
    sign = 1 if delta > 0 else -1
    return sign * ((abs(delta) // lot) * lot)


def weight_target_quantity(
    *, weight: float, capital: float, price: float, lot: int
) -> int:
    """The ONE ``target_weight`` -> quantity rule, shared by every lane.

    ``weight x capital / price``, floored to a whole lot toward zero; the sign
    of ``weight`` is preserved. ``capital`` is the ALREADY-BUFFERED sizing
    capital - ``basis x (1 - cash_buffer_pct)`` - so every caller applies the
    frozen buffer exactly once, never twice and never not at all.

    A weight that resolves to less than ONE lot floors to ZERO rather than up to
    a lot. Admission reserved no capital for a lot it did not fund and the paper
    executor bought none, so the live lane must not buy one either: rounding up
    would trade exposure no lane counted against allocation or capacity. A leg
    that genuinely wants exposure must carry a weight that resolves to a lot.

    Long-only callers pass ``|weight|`` (admission) or clamp the delta downstream
    (paper and live), so the sign here is the plan's, never a lane's invention.
    """
    if weight == 0.0 or price <= 0:
        return 0
    raw = float(weight) * float(capital) / float(price)
    floored = _floor_to_lot(int(abs(raw)), lot)
    return floored if raw >= 0 else -floored


def current_book(
    db: Any, *, strategy_id: str, account_id: str, execution_environment: str
) -> Tuple[Dict[Tuple[str, str], int], List[str]]:
    """The strategy's own attributed book for ONE environment.

    Environment-scoped on purpose: a paper plan must never be sized against the
    live book, and vice versa. ``identity_kind='raw'`` rows are unresolved facts
    and are NAMED, never valued as if they were attributed.
    """
    rows = db.execute(
        select(
            StrategyPositionProjection.canonical_instrument_id,
            StrategyPositionProjection.product,
            StrategyPositionProjection.net_quantity,
            StrategyPositionProjection.identity_kind,
        ).where(
            StrategyPositionProjection.account_id == str(account_id),
            StrategyPositionProjection.strategy_id == str(strategy_id),
            StrategyPositionProjection.execution_environment == str(execution_environment),
        )
    ).all()
    book: Dict[Tuple[str, str], int] = {}
    unresolved: List[str] = []
    for canonical_id, product, quantity, identity_kind in rows:
        if str(identity_kind) != "canonical":
            unresolved.append(f"{product}:{quantity}")
            continue
        key = (str(canonical_id or ""), str(product or "").upper())
        book[key] = book.get(key, 0) + int(quantity or 0)
    return {key: value for key, value in book.items() if value != 0}, unresolved


def plan_exposure(
    db: Any, plan: Mapping[str, Any], *, execution_environment: str
) -> Dict[str, Any]:
    """Current / desired / incremental exposure for one plan, per instrument.

    The desired post-plan quantity for a coordinate is exactly what the executors
    produce: a leg's frozen target where the plan names the coordinate, and
    today's attributed quantity where it does not. Re-applying an unchanged
    target is therefore a zero-quantity, zero-additional-capital operation, and
    the allocation check includes unchanged held names.

    Sizing mirrors the executor EXACTLY: a signed quantity is the instruction and
    the DELTA is floored to the pinned lot; a weight leg is sized with
    ``weight x basis x (1 - buffer) / price`` and floored to the pinned lot, and
    is long-only. Valuation is per coordinate from the plan's pinned reference
    prices; a required coordinate with no valid price is reported in ``unvalued``
    so the caller refuses rather than valuing it as zero. Sell legs contribute no
    incremental funding.

    This lives here (not in admission) because the RESERVATION LEDGER must be able
    to run the same arithmetic under its own lock: a detached admission verdict is
    not authoritative by the time capacity is claimed.
    """
    resolved = dict(plan.get("resolved_plan") or {})
    legs = list(resolved.get("legs") or [])
    close_old = (
        resolved.get("target_kind") == "target_futures"
        and (resolved.get("roll") or {}).get("role") == "close_old"
    )
    # A futures roll is one strategy, one position, two contracts for a moment.
    # Its roll-peer is deliberately NOT an order leg (executor sequencing forbids
    # one plan to move both contracts), but it IS part of the post-plan book.
    # The compiler freezes that peer with its own reference price exactly so the
    # unvalued-coordinate gate below can remain strict for every other plan.
    if (
        str(resolved.get("target_kind") or "") == "target_futures"
        and resolved.get("roll")
    ):
        legs = legs + list(resolved.get("old_legs") or [])
    account_id = str(plan.get("account_id") or "")
    strategy_id = str(plan.get("strategy_id") or "")
    logical = dict(plan.get("logical_plan") or {})
    try:
        basis_raw = resolved.get("capital_basis_inr", logical.get("capital_basis_inr"))
        capital_basis = None if basis_raw is None else float(basis_raw)
    except (TypeError, ValueError):
        capital_basis = None
    try:
        buffer_raw = resolved.get("cash_buffer_pct", logical.get("cash_buffer_pct"))
        buffer_pct = 0.0 if buffer_raw is None else float(buffer_raw)
    except (TypeError, ValueError):
        buffer_pct = 0.0

    prices: Dict[Tuple[str, str], float] = {}
    targets: Dict[Tuple[str, str], int] = {}
    untargeted = set()
    lots: Dict[Tuple[str, str], int] = {}
    long_only: set = set()
    symbols: Dict[Tuple[str, str], str] = {}
    unvalued: List[Dict[str, Any]] = []
    option_phase = str((resolved.get("option_run") or {}).get("phase") or "")
    for leg in legs:
        key = _leg_key(leg)
        symbol = str(leg.get("tradingsymbol") or leg.get("broker_symbol") or "")
        symbols.setdefault(key, symbol)
        price = _as_float(leg.get("reference_price"))
        valid_price = price is not None and abs(price) > 0
        if valid_price:
            prices[key] = abs(float(price))
        try:
            lots[key] = int(leg.get("lot_size") or 1)
        except (TypeError, ValueError):
            lots[key] = 1
        lot = lots[key]
        explicit = leg.get("signed_quantity")
        weight = leg.get("target_weight")
        if close_old and leg not in resolved["legs"]:
            # The replacement is a valuation input, never a second order.
            continue
        if close_old or option_phase == "exit":
            target_qty: Optional[int] = 0
        elif explicit is not None:
            target_qty = int(float(explicit))
        elif weight is not None:
            if float(weight) == 0:
                target_qty = 0
            elif capital_basis is None or not valid_price:
                target_qty = None
            else:
                target_qty = weight_target_quantity(
                    weight=abs(float(weight or 0.0)),
                    capital=capital_basis * max(0.0, 1.0 - buffer_pct),
                    price=abs(float(price)),
                    lot=lot,
                )
            long_only.add(key)
        else:
            target_qty = None
        if target_qty is None:
            untargeted.add(key)
            unvalued.append(
                {"coordinate": list(key), "tradingsymbol": symbol, "reason": "no_sized_target"}
            )
        else:
            targets[key] = int(target_qty)

    current, unresolved_facts = current_book(
        db,
        strategy_id=strategy_id,
        account_id=account_id,
        execution_environment=execution_environment,
    )
    unknown_book = bool(unresolved_facts) or (
        execution_environment == "live"
        and not current
        and not _publication(
            db, account_id=account_id, strategy_id=strategy_id, execution_environment=execution_environment
        )["complete"]
    )
    roll_peer_mismatches: List[Dict[str, Any]] = []
    if (
        str(resolved.get("target_kind") or "") == "target_futures"
        and resolved.get("roll")
    ):
        for leg in list(resolved.get("old_legs") or []):
            key = _leg_key(leg)
            try:
                expected = int(float(leg.get("signed_quantity")))
            except (TypeError, ValueError):
                expected = None
            if expected is None or int(current.get(key, 0)) != expected:
                roll_peer_mismatches.append(
                    {
                        "coordinate": list(key),
                        "expected_quantity": expected,
                        "attributed_quantity": int(current.get(key, 0)),
                    }
                )
    # An option ADJUST's frozen desired state IS the post-plan book: the engine
    # releases every leg the run holds that the target does not name (the release
    # half of a roll, and a removal). Leaving those coordinates at "held
    # unchanged" would keep a generation the plan is about to empty in the
    # post-plan book, where it has no reference price of its own - so a legitimate
    # roll would be refused POSITION_VALUATION_UNAVAILABLE for a book the plan
    # closes. Their target is flat, so the release is visible as a reduction and
    # the post-plan book is exactly what the run will hold.
    if option_phase == "adjust":
        for key in current:
            if key not in targets:
                targets[key] = 0
                lots.setdefault(key, 1)
    for raw_key in unresolved_facts:
        unvalued.append(
            {
                "coordinate": [str(raw_key)],
                "tradingsymbol": "",
                "reason": "unresolved_projection_fact",
            }
        )

    post: Dict[Tuple[str, str], int] = dict(current)
    for key, target in targets.items():
        post[key] = int(target)
    post = {key: value for key, value in post.items() if value != 0}

    for key in sorted(set(current) | set(targets)):
        # A coordinate whose POST-plan quantity is zero contributes zero to the
        # post-plan book: its missing price is not required evidence. This is
        # what lets a pure EXIT (reduce-to-flat) be admitted without a reference
        # price, while any surviving or growing holding still must be priceable.
        if int(post.get(key, 0)) == 0:
            continue
        if key not in prices:
            unvalued.append(
                {
                    "coordinate": list(key),
                    "tradingsymbol": symbols.get(key, ""),
                    "reason": "no_valid_price",
                }
            )

    def _value(key: Tuple[str, str], quantity: int) -> Optional[float]:
        price = prices.get(key)
        if price is None:
            return None
        return abs(float(quantity)) * float(price)

    current_values = [_value(key, value) for key, value in current.items()]
    current_exposure = (
        None if any(value is None for value in current_values) else float(sum(current_values))
    )
    post_values = [_value(key, value) for key, value in post.items()]
    desired_exposure = (
        None if any(value is None for value in post_values) else float(sum(post_values))
    )

    incremental = 0.0
    per_instrument: List[Dict[str, Any]] = []
    # Iterate the FULL coordinate set (held names plus the plan's own targets),
    # not the zero-filtered post book: a coordinate CLOSED to zero is a real
    # reduction and must be visible as a negative order quantity (it is what
    # funds a staged rebalance), even though it is absent from the post book.
    for key in sorted(set(current) | set(targets) | untargeted):
        before = int(current.get(key, 0))
        price = prices.get(key)
        target = int(targets.get(key, before))
        delta = target - before
        if key in long_only and delta < 0:
            delta = max(delta, -before)
        quantity = _floor_to_lot(delta, lots.get(key, 1))
        increases = (
            (key in targets or key in untargeted)
            and opens_or_grows_exposure(
                targets.get(key), None if unknown_book else before
            )
        )
        if increases and price is not None:
            incremental += abs(float(quantity)) * float(price)
        per_instrument.append(
            {
                "coordinate": list(key),
                "tradingsymbol": symbols.get(key, ""),
                "current_quantity": before,
                "target_quantity": int(target),
                "delta": int(delta),
                "order_quantity": int(quantity),
                "increases_exposure": bool(increases),
                "notional_inr": (
                    None if price is None else abs(float(int(target))) * float(price)
                ),
            }
        )

    # A new run opens its own legs even if another run holds the same symbols.
    # Removing a long can open uncovered risk without growing a single quantity.
    option_risk_increase = False
    if resolved.get("target_kind") == "option_structure":
        from backend.strategies.risk_policy import unhedged_target

        option_risk_increase = (option_phase or "entry") == "entry" or (
            option_phase == "adjust" and unhedged_target(plan) is not None
            and any(row["current_quantity"] > 0 and row["order_quantity"] < 0 for row in per_instrument)
        )

    return {
        "execution_environment": str(execution_environment),
        "current_exposure_inr": current_exposure,
        "option_risk_increase": option_risk_increase,
        "desired_exposure_inr": desired_exposure,
        "incremental_funding_inr": float(incremental),
        "plan_requirement_inr": float(incremental),
        "post_instruments": len(post),
        "post_quantities": {f"{key[0]}:{key[1]}": value for key, value in post.items()},
        "per_instrument": per_instrument,
        "unvalued": unvalued,
        "roll_peer_mismatches": roll_peer_mismatches,
        "unresolved_projection_facts": len(unresolved_facts),
    }


def _publication(
    db: Any, *, account_id: str, strategy_id: str, execution_environment: str
) -> Dict[str, Any]:
    """The book's publication evidence: when, and whether it was COMPLETE.

    An unreadable or absent marker is treated as "never published": the
    fail-closed direction, because it keeps a consumed reservation holding
    capacity instead of releasing it on missing evidence.
    """
    try:
        row = db.execute(
            select(
                StrategyProjectionState.last_rebuild_at,
                StrategyProjectionState.content_sha256,
            ).where(
                StrategyProjectionState.account_id == str(account_id),
                StrategyProjectionState.strategy_id == str(strategy_id),
                StrategyProjectionState.execution_environment == str(execution_environment),
            )
        ).first()
    except Exception:  # noqa: BLE001 - a missing/unreadable marker is no evidence
        return {"published_at": None, "complete": False, "content_sha256": None}
    if row is None:
        return {"published_at": None, "complete": False, "content_sha256": None}
    return {
        "published_at": _as_aware(row[0]),
        # A publication without a content digest is not a complete snapshot.
        "complete": bool(row[1]),
        "content_sha256": row[1],
    }


def _consumption_times(rows: Any) -> Dict[str, datetime]:
    """The time each consumed hold was consumed, keyed by hold (request) id.

    The hold's own creation time is NOT the consumption time: a rebuild that
    lands between creation and consumption would otherwise look like proof that
    the fill is published. A consumed hold with no recorded time is no evidence.
    """
    stamps: Dict[str, datetime] = {}
    for reservation_id, consumed_at in rows:
        aware = _as_aware(consumed_at)
        if aware is not None:
            stamps[str(reservation_id)] = aware
    return stamps


def _published_reservation_fills(
    db: Any, *, account_id: str, strategy_id: str, environment: str,
    content_sha256: str, plans: Mapping[str, Mapping[str, Any]],
) -> Dict[str, Tuple[float, bool]]:
    """Value buys already in the book at the prices used to reserve them."""
    if environment == "live":
        submission = OrderRequestStep
        rows = db.execute(
            select(submission.plan_id, submission.step_no, submission.broker_order_ids, submission.detail)
            .where(submission.plan_id.in_(plans))
        )
        steps = []
        for plan_id, step, orders, detail in rows:
            cursor = detail.get("cursor") or {}
            filled = cursor.get("filled_quantity") or detail.get("filled_quantity") or 0
            steps.append((plan_id, step, tuple(orders or ()), int(filled)))
    else:
        event = StrategyPlanExecutionEvent
        rows = db.execute(
            select(event.plan_id, event.step_no, event.paper_order_id, func.max(event.filled_quantity))
            .where(
                event.plan_id.in_(plans),
                event.paper_order_id.is_not(None),
            ).group_by(event.plan_id, event.step_no, event.paper_order_id)
        )
        steps = [(plan_id, step, (order,), int(filled or 0)) for plan_id, step, order, filled in rows]
    order_ids = {order for _, _, orders, _ in steps for order in orders}
    if not order_ids:
        return {}

    from backend.strategies.attribution import SqlAttributionStore, StrategyAttributionService

    fills = StrategyAttributionService(SqlAttributionStore(lambda: db)).matching_published_fills(
        db, account_id=account_id, strategy_id=strategy_id,
        execution_environment=environment, order_ids=order_ids, content_sha256=content_sha256,
    )
    result: Dict[str, Tuple[float, bool]] = {}
    counted_orders = set()
    for plan_id, step, orders, known_quantity in steps:
        covered, complete = result.get(plan_id, (0.0, True))
        legs = plans[plan_id]["legs"]
        leg = legs[step - 1] if 0 < step <= len(legs) else {}
        price = _as_float(leg.get("reference_price")) or 0.0
        target = _as_float(leg.get("signed_quantity", leg.get("target_weight"))) or 0.0
        quantities = [fills.get(order, 0) for order in orders if order not in counted_orders]
        counted_orders.update(orders)
        if price > 0 and target > 0:
            covered += price * sum(max(0, quantity) for quantity in quantities)
        complete = complete and known_quantity > 0 and sum(map(abs, quantities)) >= known_quantity
        result[plan_id] = (covered, complete)
    return result


def capacity_held(
    db: Any,
    *,
    account_id: str,
    strategy_id: str,
    execution_environment: str,
    exclude_plan_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Capacity held for ONE strategy in ONE environment, with its evidence.

    A complete publication after consumption proves the fill is in the book.
    CNC also publishes before consumption in live, and an unfinished plan may
    have some fills in the book. Match those orders to the published fold so
    the allocation only carries their remaining commitment.

    ``exclude_plan_id`` exists for the SEND-TIME re-evaluation of an already
    reserved plan: the plan's own reservation was made for exactly this
    requirement, so counting it here and then adding the requirement on top
    charges the same money twice. Reserve-time admission passes nothing, since
    there the plan has no reservation yet and every other reservation must count.
    """
    published = _publication(
        db,
        account_id=account_id,
        strategy_id=strategy_id,
        execution_environment=execution_environment,
    )
    statement = select(
        HostedExecutionRequest.request_id,
        HostedExecutionRequest.hold_status,
        HostedExecutionRequest.hold_notional_inr,
        HostedExecutionRequest.plan_id,
        HostedExecutionRequest.hold_consumed_at,
    ).where(
        HostedExecutionRequest.account_id == str(account_id),
        HostedExecutionRequest.canonical_strategy_id == str(strategy_id),
        HostedExecutionRequest.execution_environment == str(execution_environment),
        HostedExecutionRequest.hold_status.in_(PENDING_COMMITMENT_STATUSES + ("consumed",)),
    )
    if exclude_plan_id is not None:
        # A plan's OWN reservation is not "capacity held beside" it: it is the
        # claim this very plan made, and the caller adds the requirement itself.
        statement = statement.where(HostedExecutionRequest.plan_id != str(exclude_plan_id))
    held_rows = db.execute(statement).all()
    rows = [row[:4] for row in held_rows]
    consumed_ids = [str(row[0]) for row in rows if str(row[1]) == "consumed"]
    consumed_at = _consumption_times((row[0], row[4]) for row in held_rows if str(row[1]) == "consumed")

    def published_after_consumption(reservation_id: str) -> bool:
        stamp = consumed_at.get(reservation_id)
        return bool(stamp and published["complete"] and published["published_at"]
                    and published["published_at"] >= stamp)

    candidates = {
        plan_id for reservation_id, status, amount, plan_id in rows
        if amount and (status in PENDING_COMMITMENT_STATUSES
                       or (str(reservation_id) in consumed_at
                           and not published_after_consumption(str(reservation_id))))
    }
    fills = {}
    if candidates and published["complete"]:
        plans = db.execute(
            select(StrategyPlan.plan_id, StrategyPlan.resolved_plan)
            .where(StrategyPlan.plan_id.in_(candidates))
        )
        # Cash-equity buys, delivery or intraday, publish their fills before the
        # reservation is consumed. Without this, an intraday holding was charged
        # twice until the next publication (live, 9 Dec 2026).
        cnc_plans = {
            plan_id: resolved for plan_id, resolved in plans
            if (resolved or {}).get("legs")
            and all(leg.get("product") in ("CNC", "MIS") for leg in resolved["legs"])
        }
        if cnc_plans:
            fills = _published_reservation_fills(
                db, account_id=account_id, strategy_id=strategy_id, environment=execution_environment,
                content_sha256=published["content_sha256"], plans=cnc_plans,
            )
    unfilled = 0.0
    consumed_published = 0.0
    consumed_unpublished = 0.0
    for reservation_id, status, notional, plan_id in rows:
        value = float(notional or 0.0)
        covered, complete = fills.get(plan_id, (0.0, False))
        if str(status) in PENDING_COMMITMENT_STATUSES:
            unfilled += max(0.0, value - covered)
            continue
        if published_after_consumption(str(reservation_id)) or complete:
            consumed_published += value
        else:
            consumed_published += min(value, covered)
            consumed_unpublished += max(0.0, value - covered)
    return {
        "unfilled_commitments_inr": float(unfilled),
        "consumed_published_inr": float(consumed_published),
        "consumed_unpublished_inr": float(consumed_unpublished),
        # Capacity a new plan must fit beside, including fills awaiting publication.
        "held_inr": float(unfilled + consumed_unpublished),
        # The original ledger totals remain available separately for audit.
        "committed_inr": sum((float(row[2] or 0.0) for row in rows), 0.0),
        "consumed_evidence": {
            str(reservation_id): (
                "published" if consumed_at.get(str(reservation_id)) else "no_consumption_event"
            )
            for reservation_id in consumed_ids
        },
        "projection_published_at": published["published_at"],
        "publication_complete": bool(published["complete"]),
    }


def account_capacity_held_inr(
    db: Any, *, account_id: str, execution_environment: str
) -> float:
    """Unfilled commitments across EVERY strategy of the account/environment.

    This is the ACCOUNT-FUNDS number, and it is deliberately narrower than the
    per-strategy :func:`capacity_held`: two strategies must not both promise the
    same account money, and the money a ``consumed`` reservation already spent is
    absent from the broker's *currently available* figure the caller supplies.
    Counting consumed rows here would therefore subtract the same cash twice.
    (The strategy BUDGET, by contrast, is spent by a fill whether or not the book
    has caught up, which is why ``consumed`` IS in ``capacity_held``'s
    ``committed_inr``.)
    """
    total = db.execute(
        select(func.coalesce(func.sum(HostedExecutionRequest.hold_notional_inr), 0.0)).where(
            HostedExecutionRequest.account_id == str(account_id),
            HostedExecutionRequest.execution_environment == str(execution_environment),
            HostedExecutionRequest.hold_status.in_(PENDING_COMMITMENT_STATUSES),
        )
    ).scalar()
    return float(total or 0.0)


def free_headroom_inr(*, allocation_inr: Optional[float], committed_inr: float) -> Optional[float]:
    """Budget left after everything already committed for this strategy.

    ``None`` means the budget is not enforced (a NULL allocation), which is a
    different statement from a budget of zero.
    """
    if allocation_inr is None:
        return None
    return float(allocation_inr) - float(committed_inr)


def staged_funding(
    *,
    allocation_inr: Optional[float],
    current_exposure_inr: float,
    pending_commitments_inr: float,
    incremental_funding_inr: float,
) -> Dict[str, Any]:
    """How much of a plan's funding must come from its OWN confirmed releases.

    ``incremental_funding_inr`` is what the plan must actually place. The part
    covered by free budget headroom (allocation minus the strategy's current book
    and its unfilled commitments) is available immediately; any remainder is a
    ``shortfall`` that may only be funded by the plan's own confirmed sell
    outcomes. Nothing here credits a PROJECTED sale: the number is a
    requirement, and the executor enforces it against confirmed fills.
    """
    headroom = free_headroom_inr(
        allocation_inr=allocation_inr,
        committed_inr=float(current_exposure_inr) + float(pending_commitments_inr),
    )
    if headroom is None:
        return {
            "account_allocation_enforced": False,
            "free_headroom_inr": None,
            "funding_shortfall_inr": 0.0,
            "requires_staged_financing": False,
        }
    shortfall = max(0.0, float(incremental_funding_inr) - float(headroom))
    return {
        "account_allocation_enforced": True,
        "free_headroom_inr": float(headroom),
        "funding_shortfall_inr": float(shortfall),
        "requires_staged_financing": bool(shortfall > 0),
    }
