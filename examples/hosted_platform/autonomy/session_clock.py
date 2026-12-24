"""Read-only hosted session example. No orders or proposals.

Use a market-session binding with market data access and the decision ledger.
Set symbol to an exchange-qualified symbol or numeric instrument token.
A finite run lacks the durable clock binding. The supervisor owns heartbeats.

Change "minutes" to "seconds" for a five-second quote check. For one
monthly observation, choose kind="monthly", every=1 and holiday="next".
Weekly and monthly clocks start on Monday and the first day of the month.
Pass intended_day="YYYY-MM-DD" to run_clock for another calendar anchor.
A closed_bar trigger needs a custom data_reader(boundary) returning the
completed bar at that exact boundary or None when unavailable. Keep readers
bounded and decisions side-effect-free. The loop never retries a pending
decision or submits execution requests.
"""

from threading import Event
import signal

from kite_algo_worker.cadence import Trigger


def observe(inputs):
    quote = inputs["snapshot"]["input"]
    return {
        "next_state": {
            "observations": inputs["state"].get("observations", 0) + 1,
            "last_price": quote["last_price"],
        },
        "proposal": None,
    }


def main(ctx):
    stopping = Event()
    prior = signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    try:
        cadence = ctx.cadence(Trigger(
            1, "minutes", "NSE", every=5, source="latest_quote",
            instruments=(ctx.params["symbol"],), freshness_ms=3000,
        ))
        for result in cadence.run_clock(observe, stop=stopping.is_set):
            if result["missed_slots"]:
                print("Skipped clock slots", result["missed_slots"])
    finally:
        signal.signal(signal.SIGTERM, prior)
