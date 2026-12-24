from __future__ import annotations

from collections import defaultdict
from math import isfinite
from typing import Any

from backend.options.execution.models import OptionRunState

from .models import SUPPORTED_PROTECTION_METRIC_KEYS


def derive_protection_metrics(
    run: OptionRunState,
    *,
    metric_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    metrics: dict[str, Any] = {}
    snapshot_supplied = metric_snapshot is not None
    snapshot = dict(metric_snapshot or {})

    for key in SUPPORTED_PROTECTION_METRIC_KEYS:
        if key in snapshot:
            metrics[key] = snapshot.get(key)

    if "open_quantity" not in metrics:
        metrics["open_quantity"] = derive_open_quantity(run)

    # A supplied snapshot is one complete observation, even when it is sparse.
    # Missing live values are unavailable; they must never be backfilled from a
    # previous metadata snapshot because that can turn an old market price into a
    # current protection trigger. Metadata remains the read model for callers
    # that did not supply a live snapshot (for example, the owner state route).
    if not snapshot_supplied:
        metadata_metrics = _extract_metadata_metrics(run)
        for key, value in metadata_metrics.items():
            metrics.setdefault(key, value)

    return metrics


def derive_open_quantity(run: OptionRunState) -> int:
    if run.trades:
        net_by_leg: dict[str, int] = defaultdict(int)
        for trade in run.trades:
            leg_id = str(trade.get("leg_id") or "")
            if not leg_id:
                continue
            quantity = int(trade.get("quantity") or 0)
            side = str(trade.get("transaction_type") or "").upper()
            if side == "BUY":
                net_by_leg[leg_id] += quantity
            elif side == "SELL":
                net_by_leg[leg_id] -= quantity
        open_qty = sum(abs(value) for value in net_by_leg.values() if value != 0)
        if open_qty > 0:
            return int(open_qty)

    if run.completed_legs:
        return int(len(run.completed_legs))

    return 0


def _extract_metadata_metrics(run: OptionRunState) -> dict[str, Any]:
    payload = run.metadata if isinstance(run.metadata, dict) else {}
    maybe_metrics = payload.get("protection_metrics")
    if not isinstance(maybe_metrics, dict):
        return {}

    normalized: dict[str, Any] = {}
    for key in SUPPORTED_PROTECTION_METRIC_KEYS:
        if key in maybe_metrics:
            normalized[key] = maybe_metrics.get(key)
    return normalized


def premium_change_pct(mtm: float, entry_cash: float) -> float | None:
    """Whole-basket return on the absolute entry credit or debit."""
    if abs(entry_cash) > 1e-8:
        return round(100 * mtm / abs(entry_cash), 6)
    return None


def _price(row: dict[str, Any], *keys: str, allow_zero: bool = False) -> float | None:
    for key in keys:
        try:
            price = float(row.get(key))
        except (TypeError, ValueError):
            continue
        if isfinite(price) and (price > 0 or (allow_zero and price == 0)):
            return price
    return None


def _residual_basis(run, legs, net_by_leg, entry_quantity, entry_cash_by_leg):
    """Signed gross entry cash of a confirmed, unchanged set of scaled-down contracts."""
    history = (run.metadata or {}).get("structure_generation_history")
    generation = (run.metadata or {}).get("structure_generation")
    if (run.status != "entered" or run.pending_legs or run.failed_legs or not isinstance(history, list) or not history
            or not isinstance(generation, int) or generation < 2 or not isinstance(history[-1], dict)
            or history[-1].get("generation") != generation - 1):
        return None
    prior = history[-1].get("legs") or []
    if not isinstance(prior, list) or len(prior) != len(legs) or len(legs) != len(run.legs) or not legs:
        return None
    previous = {leg["leg_id"]: leg for leg in prior if isinstance(leg, dict) and isinstance(leg.get("leg_id"), str)}
    if previous.keys() != legs.keys() or set(run.completed_legs) != set(legs):
        return None
    # A roll or a reopen after a reduction needs a fresh cost basis. Never
    # average a closed generation's cash into the surviving contracts.
    reduced = set()
    for fill in run.trades:
        key = fill.get("leg_id")
        if key not in legs or fill.get("transaction_type") not in {"BUY", "SELL"} or int(fill.get("quantity") or 0) <= 0:
            return None
        if fill["transaction_type"] != legs[key]["transaction_type"]:
            reduced.add(key)
        elif key in reduced:
            return None
    basis = 0.0
    ratio = None
    for key, leg in legs.items():
        old = previous[key]
        if any(not leg.get(field) or old.get(field) != leg[field] for field in (
                "tradingsymbol", "instrument_token", "transaction_type", "exchange", "product", "lot_size")):
            return None
        qty, original, lot = leg.get("quantity"), old.get("quantity"), leg["lot_size"]
        if (any(type(value) is not int or value <= 0 for value in (qty, original, lot))
                or not qty < original <= entry_quantity[key] or qty % lot or original % lot
                or abs(net_by_leg[key]) != qty or (ratio and ratio[0] * original != qty * ratio[1])):
            return None
        ratio = (qty, original)
        basis += entry_cash_by_leg[key] * qty / entry_quantity[key]
    return basis


def option_pnl_metrics(
    run: OptionRunState, positions: list[dict[str, Any]], marks: dict[str, float],
    *, require_fill_prices: bool = False,
) -> tuple[dict[str, float], dict[str, str]]:
    """Value the run's cash flows and mark only its remaining open quantities.

    Cash received is positive. Entry cash minus the total mark-to-close (paid
    exit fills plus current marks) is the whole run's P&L. The premium remains
    scaled to a unit of the entered basket even if only one leg is still open.
    """
    legs = {str(leg.get("leg_id") or ""): leg for leg in run.legs}
    entry_quantity: dict[str, int] = defaultdict(int)
    entry_cash_by_leg: dict[str, float] = defaultdict(float)
    net_by_leg: dict[str, int] = defaultdict(int)
    cash = 0.0
    actual_entry = bool(run.trades)
    error = None

    if run.trades:
        for fill in run.trades:
            leg_id = str(fill.get("leg_id") or "")
            side = str(fill.get("transaction_type") or "").upper()
            quantity = int(fill.get("quantity") or 0)
            if quantity <= 0 or side not in {"BUY", "SELL"}:
                continue
            leg = legs.get(leg_id)
            opens = leg is not None and side == str(leg.get("transaction_type") or "").upper()
            price = _price(fill, "price", "average_price", "fill_price", allow_zero=not opens)
            if opens and price is None and not require_fill_prices:
                # Older runs sometimes carried their basis on the leg itself.
                actual_entry = False
                price = _price(leg, "price", "ltp")
            if price is None:
                error = f"one or more confirmed option {'entry' if opens else 'exit'} fill prices are unavailable"
                break
            value = quantity * price * (1 if side == "SELL" else -1)
            net_by_leg[leg_id] += quantity if side == "BUY" else -quantity
            cash += value
            if opens:
                entry_cash_by_leg[leg_id] += value
                entry_quantity[leg_id] += quantity
    elif not require_fill_prices:
        # Preserve price-based legacy observations without treating them as fills.
        for position in positions:
            leg_id = position["leg_id"]
            price = _price(legs.get(leg_id, {}), "price", "ltp")
            if price is None:
                error = "one or more open option entry fill prices are unavailable"
                break
            quantity = position["quantity"]
            entry_quantity[leg_id] = quantity
            entry_cash_by_leg[leg_id] = quantity * price * position["exposure_sign"]
        cash = sum(entry_cash_by_leg.values())

    if not error and run.trades and {leg: net for leg, net in net_by_leg.items() if net} != {
        position["leg_id"]: int(position["quantity"] * -position["exposure_sign"]) for position in positions
    }:
        error = "confirmed option fills do not match the run's open legs"
    if not error and any(position["leg_id"] not in marks for position in positions):
        error = "one or more open option LTPs are missing or stale"
    if not error and not entry_quantity:
        error = "confirmed option entry fills are incomplete"
    if error:
        return {}, dict.fromkeys((
            "combined_premium", "combined_premium_change_pct", "strategy_mtm",
            "premium_change_pct", "max_profit_captured_pct",
        ), error)

    entry_cash = sum(entry_cash_by_leg.values())
    actual_entry = actual_entry and all(
        entry_quantity.get(leg_id, 0) >= int(leg.get("quantity") or 0)
        and leg_id in entry_quantity
        for leg_id, leg in legs.items()
    )
    open_mark = sum(
        position["exposure_sign"] * position["quantity"] * marks[position["leg_id"]]
        for position in positions
    )
    mtm = cash - open_mark
    metrics = {
        "combined_premium": round((entry_cash - mtm) / min(entry_quantity.values()), 6),
        "strategy_mtm": round(mtm, 6),
    }
    if actual_entry and run.trades:
        basis = _residual_basis(run, legs, net_by_leg, entry_quantity, entry_cash_by_leg)
        if basis is not None:
            metrics["residual_mtm"] = round(basis - open_mark, 6)
    change = premium_change_pct(mtm, entry_cash)
    errors = {}
    if change is None:
        errors["combined_premium_change_pct"] = "entry combined premium was zero"
    else:
        metrics["combined_premium_change_pct"] = -change  # Frozen legacy rules use loss-positive changes.
        if actual_entry:
            metrics["premium_change_pct"] = change
    if not actual_entry:
        errors["premium_change_pct"] = "priced entry fills for the whole option basket are unavailable"
    elif change is None:
        errors["premium_change_pct"] = errors["combined_premium_change_pct"]
    if actual_entry and entry_cash < 0 and len(entry_quantity) == 2:
        # Invert the filled basket and reuse the bounded expiry payoff calculator.
        from backend.strategies.risk_policy import worst_case_loss_inr

        max_profit = worst_case_loss_inr([
            {
                **legs[leg_id],
                "signed_quantity": quantity if entry_cash_by_leg[leg_id] > 0 else -quantity,
                "reference_price": abs(entry_cash_by_leg[leg_id]) / quantity,
            }
            for leg_id, quantity in entry_quantity.items()
        ])
        if max_profit:
            metrics["max_profit_captured_pct"] = round(100 * mtm / max_profit, 6)
    return metrics, errors
