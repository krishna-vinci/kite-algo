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
    for result in cadence.stream(observe, mode="full"):
        if result["status"] == "noop":
            # Print a bounded summary independent of the underlying run identity.
            state = result.get("next_state") or {}
            count = state.get("ticks", 0)
            if count and count % 1000 == 0:
                print("Observed ticks:", count)
