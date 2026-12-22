"""Paper monthly momentum: hold the strongest names from a small fixed list.

Use a paper NSE market-session schedule with data and trade permissions, and a
saved universe whose members are exactly SYMBOLS.
Parameters: budget_inr and universe (saved name, both required), lookback=63
sessions, top_n=2, allocation=0.9 of budget split into top_n equal slots.
It trades only when the selected names change. The fixed list carries selection
bias. Check stored history for splits.
"""

from math import floor

from kite_algo_worker.authoring import check_params, read_inputs, require_paper, run_paper, weights_for
from kite_algo_worker.cadence import Trigger

SYMBOLS = ("NSE:RELIANCE", "NSE:HDFCBANK", "NSE:ICICIBANK", "NSE:INFY", "NSE:TCS")
RESEARCH_CADENCE = "monthly"
DEFAULTS = {"lookback": 63, "top_n": 2, "allocation": 0.9}


def targets(inputs):
    """Absolute units for every symbol, or None to hold."""
    data = inputs["snapshot"]["input"]
    params = {**DEFAULTS, **data["params"]}
    closes, held = data["closes"], data["holdings"]
    lookback = params["lookback"]
    if any(len(closes.get(symbol, ())) <= lookback for symbol in SYMBOLS):
        return None
    returns = {s: closes[s][-1] / closes[s][-lookback - 1] - 1 for s in SYMBOLS}
    chosen = sorted((s for s in SYMBOLS if returns[s] > 0), key=lambda s: (-returns[s], s))[:params["top_n"]]
    equity = data["cash"] + sum(held.get(s, 0) * closes[s][-1] for s in SYMBOLS)
    slot = min(equity, params.get("budget_inr", equity)) * params["allocation"] / params["top_n"]
    units = {s: max(0, floor(slot / closes[s][-1])) if s in chosen else 0 for s in SYMBOLS}
    if {s for s in SYMBOLS if units[s]} == {s for s in SYMBOLS if held.get(s, 0)}:
        return None
    return units


def decide(inputs):
    """A hosted proposal also needs universe_revision_id. Offline, use targets()."""
    wanted = targets(inputs)
    data = inputs["snapshot"]["input"]
    proposal = None
    if wanted is not None and "universe_revision_id" in data:
        prices = {s: data["closes"][s][-1] for s in SYMBOLS}
        budget = data["params"]["budget_inr"]
        proposal = {"target_kind": "target_weights", "payload": {
            "product": "CNC", "universe_revision_id": data["universe_revision_id"],
            "capital_basis_inr": budget, "members": list(SYMBOLS),
            "target_weights": weights_for(wanted, prices, budget), "reference_prices": prices,
        }}
    return {"next_state": {}, "proposal": proposal}


def _read(ctx, params):
    resolved = ctx.client.resolve_universe(params["universe"])
    listing = ctx.client.universe_revisions(params["universe"], limit=1)
    rows = listing["revisions"]
    if (not rows or not rows[0].get("revision_id") or resolved["rejected"]
            or resolved["universe_id"] != listing["universe_id"] or resolved["revision"] != rows[0]["revision"]
            or not sorted(resolved["members"]) == sorted(rows[0]["members"]) == sorted(SYMBOLS)):
        print("Hold: saved universe must contain exactly", SYMBOLS)
        return None
    data = read_inputs(ctx, SYMBOLS, count=params["lookback"] + 1, params=params)
    return data and dict(data, universe_revision_id=rows[0]["revision_id"])


def main(ctx):
    require_paper(ctx)
    params = check_params(ctx.params, DEFAULTS)
    if not params.get("universe"):
        raise ValueError("Set universe to a saved universe of SYMBOLS")
    trigger = Trigger(1, "monthly", "NSE", holiday="next", open_offset_seconds=300, catch_up_seconds=900)
    return run_paper(ctx, trigger, decide=decide, targets=targets, read=lambda: _read(ctx, params))
