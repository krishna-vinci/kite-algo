"""Read-only paper study of a neutral NIFTY options structure. Places and proposes nothing.

Use a finite Run now job with data permission. Parameters: structure (required,
a two-sided ready-made name your server supports, such as a straddle or
strangle), expiry="next_week", lots=1, min_dte=2, max_abs_delta=25 (INR per
index point), max_spread_points=2.

To trade a protected directional spread, use templates/spread.py. This study
has no entry, exit or re-entry authority.
"""

from datetime import datetime, timezone

from kite_algo_worker.cadence import instant
from kite_algo_worker.options.analysis import assess_preview

REQUIREMENTS = (
    "Study only. Entry blocked without margin, liquidity and hedge evidence. "
    "Exit needs server-held protection, fresh quotes and confirmed fills; buy back shorts before releasing hedges. "
    "Re-entry needs a confirmed flat book, no pending work, a cooldown and a new signal."
)


def _blocked(ctx, reason):
    print("Blocked:", reason)
    ctx.report("Neutral options watch", summary=f"Blocked: {reason}. {REQUIREMENTS}"[:500])
    return 0


def main(ctx):
    if ctx.execution_mode != "paper":
        raise ValueError("Run this example in paper mode")
    structure = ctx.params.get("structure")
    if not structure:
        raise ValueError("Set structure to a two-sided ready-made name supported by your server")
    preview = ctx.client.options.preview_strategy({
        "structure": structure, "underlying": "NIFTY", "expiry": ctx.params.get("expiry", "next_week"),
        "lots": ctx.positive_int("lots", default=1),
    })
    try:
        view = assess_preview(preview, min_dte=ctx.params.get("min_dte", 2), require_depth=True,
                              max_spread_points=ctx.params.get("max_spread_points", 2))
        legs = view["contracts"]  # (exchange, symbol, side, quantity)
        symbols = [f"{exchange}:{symbol}" for exchange, symbol, _, _ in legs]
        batch = ctx.quotes(symbols)
        now = datetime.now(timezone.utc)
        quotes = {q["symbol"]: q for q in batch["quotes"]}
        if batch["missing"] or set(quotes) != set(symbols):
            return _blocked(ctx, "Incomplete leg quotes")
        ages = {s: (now - instant(q["received_at"])).total_seconds() for s, q in quotes.items()}
        if any(q.get("is_stale") is not False or not 0 <= ages[s] <= 10 for s, q in quotes.items()):
            return _blocked(ctx, "Stale leg quote")
    except (KeyError, TypeError, ValueError) as exc:
        return _blocked(ctx, str(exc) or "Invalid preview or quote")

    reasons = list(view["reasons"])
    if {symbol[-2:] for _, symbol, _, _ in legs} != {"CE", "PE"}:
        reasons.append("structure does not hold both calls and puts")
    if abs(view["delta"]) > ctx.params.get("max_abs_delta", 25):
        reasons.append("net delta above limit")
    summary = f"{'Blocked: ' + ', '.join(reasons) if reasons else 'Observed'}. {REQUIREMENTS}"
    metrics = {
        "Expiry": view["expiry"], "Days to expiry": view["dte"],
        "Premium INR (+credit)": view["premium_inr"], "Delta INR/point": view["delta"],
        "Gamma INR/point^2": view["gamma"], "Theta INR/day (model)": view["theta_inr_per_day"],
        "Vega INR/IV point": view["vega_inr_per_iv_point"], "Oldest quote age s": round(max(ages.values()), 1),
    }
    print(summary)
    print(metrics)
    ctx.report("Neutral options watch", summary=summary[:500], metrics=metrics,
               rows=[{"Contract": symbol, "Side": side, "Units": quantity,
                      "Quote age s": round(ages[f"{exchange}:{symbol}"], 1)}
                     for exchange, symbol, side, quantity in legs])
    return 0
