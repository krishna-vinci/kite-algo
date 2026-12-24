"""Read-only analysis of options.preview_strategy ready-made responses."""

from __future__ import annotations

from datetime import date, datetime, timezone
from math import isfinite

from ..cadence import IST, instant


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _liquidity(legs):
    spreads, ratios = [], []
    for leg in legs:
        book = leg.get("book") or {}
        bid, ask, buy, sell = (book.get(k) for k in ("bid", "ask", "bid_qty", "ask_qty"))
        if not all(_number(v) and v > 0 for v in (bid, ask, buy, sell)) or bid > ask:
            return None, None
        spreads.append(ask - bid)
        ratios.append((sell if leg["side"] == "BUY" else buy) / leg["quantity"])
    return max(spreads), min(ratios)


def assess_preview(preview, *, scenarios=(), min_dte=None, premium_range_inr=None,
                   require_depth=False, max_spread_points=None, now=None):
    """Evaluate one fresh preview. All quantities and Greeks already include lots.

    Premium is signed (+ credit). Scenarios are (spot points, IV percentage points).
    The instantaneous local estimate excludes decay, charges and slippage. Theta
    is theoretical daily decay. Displayed size cannot guarantee a fill.
    """
    if min_dte is not None and (type(min_dte) is not int or min_dte < 0):
        raise ValueError("min_dte must be a nonnegative integer")
    if max_spread_points is not None and (not _number(max_spread_points) or max_spread_points < 0):
        raise ValueError("invalid spread limit")
    now = instant(now) if now is not None else datetime.now(timezone.utc)
    legs = preview["legs"]
    if not legs or any(leg.get("side") not in ("BUY", "SELL") or not _number(leg.get("quantity"))
                       or leg["quantity"] <= 0 for leg in legs):
        raise ValueError("missing or invalid legs")
    for row in [preview, *legs]:
        if not 0 <= (now - instant(row.get("updated_at"))).total_seconds() <= 10:
            raise ValueError("stale or future quote")
    dte = (date.fromisoformat(preview["expiry"]) - now.astimezone(IST).date()).days
    greeks = preview.get("net_greeks") or {}
    delta, gamma, theta, vega = (greeks.get(k) for k in ("delta", "gamma", "theta", "vega"))
    premium = preview.get("net_premium") or {}
    amount = premium.get("amount_inr")
    if not all(_number(v) for v in (delta, gamma, theta, vega, amount)):
        raise ValueError("premium or Greeks unavailable")
    signed = amount * {"credit": 1, "debit": -1, "even": 0}[premium["type"]]
    stress = []
    for spot, iv in scenarios:
        if not _number(spot) or not _number(iv):
            raise ValueError("finite spot and IV moves required")
        change = delta * spot + .5 * gamma * spot * spot + vega * iv
        if not isfinite(change):
            raise ValueError("nonfinite stress estimate")
        stress.append({"spot_points": spot, "iv_points": iv, "change_inr": change})
    spread, depth = _liquidity(legs)
    reasons = []
    if min_dte is not None and dte < min_dte:
        reasons.append("expiry too soon")
    if premium_range_inr is not None:
        low, high = premium_range_inr
        if not _number(low) or not _number(high) or low > high:
            raise ValueError("invalid premium range")
        if not low <= signed <= high:
            reasons.append("net premium outside range")
    if (require_depth or max_spread_points is not None) and depth is None:
        reasons.append("book unavailable")
    elif depth is not None:
        if require_depth and depth < 1:
            reasons.append("insufficient displayed quantity")
        if max_spread_points is not None and spread > max_spread_points:
            reasons.append("spread above maximum")
    return {
        "contracts": sorted((leg["exchange"], leg["symbol"], leg["side"], leg["quantity"]) for leg in legs),
        "expiry": preview["expiry"], "dte": dte, "premium_inr": signed,
        "delta": delta, "gamma": gamma, "theta_inr_per_day": theta, "vega_inr_per_iv_point": vega,
        "max_spread_points": spread, "min_depth_ratio": depth, "scenarios": stress,
        "worst_scenario_loss_inr": max(0, -min(row["change_inr"] for row in stress)) if stress else None,
        "reasons": reasons,
    }


def fixed_contract_change_inr(before, after):
    """Change in marked value between assessments, never realized P&L or a rolling ATM series."""
    if before["contracts"] != after["contracts"] or before["expiry"] != after["expiry"]:
        return None
    return round(before["premium_inr"] - after["premium_inr"], 2)
