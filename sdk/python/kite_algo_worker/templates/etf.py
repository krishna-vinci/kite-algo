"""Paper ETF trend: own NIFTYBEES above its average, otherwise exit.

Use a paper NSE market-session schedule with data and trade permissions.
Parameters: budget_inr (required), window=50 sessions, allocation=0.95 of budget.
It enters or exits only and does not resize a holding. Check stored history for splits.
"""

from math import floor

from kite_algo_worker.authoring import check_params, read_inputs, require_paper, run_paper
from kite_algo_worker.cadence import Trigger
from kite_algo_worker.hosted import cnc_target

SYMBOLS = ("NSE:NIFTYBEES",)
DEFAULTS = {"window": 50, "allocation": 0.95}


def targets(inputs):
    """Absolute units per symbol, or None to hold."""
    data = inputs["snapshot"]["input"]
    params = {**DEFAULTS, **data["params"]}
    symbol, = SYMBOLS
    closes = data["closes"].get(symbol, ())
    if len(closes) < params["window"]:
        return None
    price, held = closes[-1], data["holdings"].get(symbol, 0)
    if price <= sum(closes[-params["window"]:]) / params["window"]:
        return {symbol: 0} if held else None
    if held:
        return None
    equity = data["cash"]
    budget = min(equity, params.get("budget_inr", equity))
    units = floor(budget * params["allocation"] / price)
    return {symbol: units} if units > 0 else None


def decide(inputs):
    """Offline inputs without instrument tokens yield no proposal. Use targets()."""
    wanted = targets(inputs)
    data = inputs["snapshot"]["input"]
    proposal = None
    if wanted is not None and "instruments" in data:
        symbol, = SYMBOLS
        exchange, name = symbol.split(":")
        proposal = cnc_target({"instrument_token": data["instruments"][symbol], "exchange": exchange,
                               "tradingsymbol": name, "last_price": data["closes"][symbol][-1]}, wanted[symbol])
    return {"next_state": {}, "proposal": proposal}


def main(ctx):
    require_paper(ctx)
    params = check_params(ctx.params, DEFAULTS)
    return run_paper(
        ctx, Trigger(1, "daily", "NSE", open_offset_seconds=300, missed="latest"),
        decide=decide, targets=targets,
        read=lambda: read_inputs(ctx, SYMBOLS, count=params["window"], params=params),
    )
