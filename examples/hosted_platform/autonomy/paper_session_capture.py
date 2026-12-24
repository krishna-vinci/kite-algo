"""Observe a bound paper session through the ordered cadence and replay it later."""

from kite_algo_worker.cadence import Trigger


def observe(inputs):
    tick = inputs["snapshot"]["input"]
    return {
        "next_state": {
            "ticks": inputs["state"].get("ticks", 0) + 1,
            "last_price": tick["last_price"],
            "last_sequence": tick["sequence"],
        },
        "proposal": None,
    }


def main(ctx):
    if ctx.execution_mode != "paper":
        raise ValueError("This example requires a paper setup")
    cadence = ctx.cadence(Trigger(
        1, "received_tick", ctx.params["exchange"], instruments=(ctx.params["symbol"],),
    ))
    observed = 0
    for result in cadence.stream(observe, mode="full"):
        if result["status"] == "noop":
            # Receipts carry no strategy state. Count this process's observations.
            observed += 1
            if observed % 1000 == 0:
                print("Observed ticks:", observed, flush=True)
