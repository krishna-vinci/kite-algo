"""Add units_per_month NIFTYBEES units on the first NSE session of each month."""

from kite_algo_worker.cadence import Trigger
from kite_algo_worker.hosted import cnc_target


SYMBOL = "NSE:NIFTYBEES"


def main(ctx):
    if ctx.execution_mode != "paper" or ctx.session is None:
        raise ValueError("Run this example in a paper NSE market session")
    units = ctx.positive_int("units_per_month")
    cadence = ctx.cadence(Trigger(
        1, "monthly", "NSE", instruments=(SYMBOL,), source="latest_quote",
        holiday="next", open_offset_seconds=300, catch_up_seconds=900,
    ))

    def decide(inputs):
        quote = inputs["snapshot"]["input"]
        target = cnc_target(quote, quote["owned_units"] + units)
        return {"next_state": {}, "proposal": target}

    for decision in cadence.run_clock(decide, data_reader=lambda _: ctx.owned_cnc_quote(SYMBOL)):
        proposal = decision.get("proposal_result") or {}
        if decision["status"] == "delivered" and proposal.get("status") == "validated":
            return ctx.report_execution(ctx.request_decision_execution(decision))
        print("No purchase:", proposal.get("refusal") or decision.get("reason") or decision["status"])
