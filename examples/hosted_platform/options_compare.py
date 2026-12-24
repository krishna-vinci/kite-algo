"""Paper-only comparison. Use an exact expiry and small spot/IV shocks.

Every choice is explicit. A missing quote, changed snapshot or refused candidate
stops the comparison. The example never submits the returned proposal.
"""

from datetime import datetime, timezone

from kite_algo_worker.exceptions import KiteAlgoWorkerError
from kite_algo_worker.options.analysis import assess_preview


def main(ctx):
    if ctx.execution_mode != "paper":
        raise ValueError("Use paper mode")
    params = ctx.params
    scenarios = params.get("scenarios", [(-50, 1), (50, 1)])
    if not scenarios:
        raise ValueError("Supply at least one scenario")
    choices = [
        {"structure": "iron_fly", "wing_width": 2},
        {"structure": "iron_condor", "distance_strikes": 1, "wing_width": 2},
        {"structure": "iron_condor", "delta": .30, "wing_width": 1},
    ]
    previews = []
    for choice in choices:
        try:
            preview = ctx.client.options.preview_strategy({
                **choice, "underlying": params.get("underlying", "NIFTY"),
                "expiry": params["expiry"], "lots": params.get("lots", 1),
            })
        except KiteAlgoWorkerError as exc:
            print("Comparison unavailable", choice, str(exc))
            return
        if previews and (preview["expiry"], preview["updated_at"]) != (
                previews[0]["expiry"], previews[0]["updated_at"]):
            print("Comparison unavailable. Expiry or snapshot changed.")
            return
        previews.append(preview)

    now = datetime.now(timezone.utc)
    eligible = []
    for choice, preview in zip(choices, previews):
        try:
            row = assess_preview(
                preview, now=now, scenarios=scenarios,
                min_dte=params.get("min_dte"), premium_range_inr=params.get("premium_range_inr"),
                max_spread_points=params.get("max_spread_points"), require_depth=True,
            )
        except ValueError as exc:
            print("Comparison unavailable", choice, str(exc))
            return
        if params.get("min_theta") is not None and row["theta_inr_per_day"] < params["min_theta"]:
            row["reasons"].append("theoretical theta below minimum")
        print(choice, row, preview["warnings"])
        if not row["reasons"]:
            eligible.append(row)
    if not eligible:
        print("No candidate qualified.")
        return
    best = min(eligible, key=lambda row: (
        row["worst_scenario_loss_inr"], abs(row["delta"]), -row["theta_inr_per_day"],
    ))
    print("Lowest estimated scenario loss before charges", best["contracts"])
