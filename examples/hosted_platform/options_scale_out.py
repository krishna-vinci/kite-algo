"""Protection rules for a hosted three-unit option spread.

Use the strategy's own independent guard at entry and keep it on every resize.
From a confirmed three-unit run, submit a target of two remaining units with
phase="adjust", the observed based_on_generation, and the policy below. Wait
for the new entered generation and both confirmed quantities before proposing
one remaining unit. Use phase="exit" to close the last unit. A repeated signal
must reuse the original evaluation identity and generation.

These are gross rupee marks. residual_mtm compares open lots with each leg's
priced entry VWAP. A zero threshold moves their stop to entry. strategy_mtm
includes realized and open P&L across the run. A positive threshold asks the
server to start closing at that gross floor. Both exclude fees and slippage.
A cost allowance raises the requested floor and cannot guarantee the net fill.
Neither rule replaces the independent guard when prices or fills are missing.
"""


def scale_out_policy(*, guard: dict, remaining_units: int, gross_floor_inr: float, cost_allowance_inr: float = 0):
    """Example for the adjust proposal's payload.protection_policy field."""
    if remaining_units not in (2, 1) or gross_floor_inr < 0 or cost_allowance_inr < 0:
        raise ValueError("Expected a two- or one-unit target and non-negative INR amounts")
    rules = [
        dict(guard),
        {"key": "remaining_at_entry", "role": "hard_stop", "metric": "residual_mtm",
         "operator": "lte", "threshold": 0},
    ]
    if remaining_units == 1:
        rules.append({"key": "run_floor", "role": "hard_stop", "metric": "strategy_mtm",
                      "operator": "lte", "threshold": gross_floor_inr + cost_allowance_inr})
    return {"rules": rules, "precedence": ["emergency_guard", "hard_stop"]}
