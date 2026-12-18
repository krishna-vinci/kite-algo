"""Add a fixed number of NIFTYBEES units on the first NSE session of each month."""

from kite_algo_worker.cadence import Trigger


SYMBOL = "NSE:NIFTYBEES"


def main(ctx):
    if ctx.execution_mode != "paper" or ctx.session is None:
        raise ValueError("Run this example in a paper NSE market session")
    units = ctx.params["units_per_month"]
    if type(units) is not int or units < 1:
        raise ValueError("units_per_month must be a positive whole number")

    def read_inputs(_boundary):
        work = ctx.owned_work()
        if work["coverage"] != "known" or work["pending"]:
            print("No purchase: the strategy book is unknown or has pending work.")
            return None

        batch = ctx.quotes([SYMBOL])
        if batch["missing"] or len(batch["quotes"]) != 1:
            print("No purchase: the ETF quote is unavailable.")
            return None
        quote, = batch["quotes"]
        if quote["symbol"] != SYMBOL or quote["instrument_type"] != "EQ":
            print("No purchase: the quote did not resolve to the ETF.")
            return None
        positions = [
            row for row in work["positions"]
            if row["exchange"] == quote["exchange"] and row["tradingsymbol"] == quote["tradingsymbol"]
            and row["product"] == "CNC"
        ]
        if any(row["instrument_token"] != quote["instrument_token"] or row.get("unresolved_reason")
               or row["net_quantity"] < 0 for row in positions):
            print("No purchase: the owned ETF quantity could not be verified.")
            return None
        return {**quote, "owned_units": sum(row["net_quantity"] for row in positions)}

    def decide(inputs):
        quote = inputs["snapshot"]["input"]
        return {
            "next_state": {},
            "proposal": {
                "target_kind": "single_instrument",
                "payload": {
                    "instrument_token": quote["instrument_token"],
                    "exchange": quote["exchange"],
                    "tradingsymbol": quote["tradingsymbol"],
                    "product": "CNC",
                    "target_quantity": quote["owned_units"] + units,
                    "reference_price": quote["last_price"],
                },
            },
        }

    cadence = ctx.cadence(Trigger(
        1, "monthly", "NSE", instruments=(SYMBOL,), source="latest_quote",
        holiday="next", open_offset_seconds=300, catch_up_seconds=900,
    ))
    for decision in cadence.run_clock(decide, data_reader=read_inputs):
        proposal = decision.get("proposal_result") or {}
        if decision["status"] == "delivered" and proposal.get("status") == "validated":
            request = ctx.request_decision_execution(decision)
            latest = ctx.wait_for_execution(request["request_id"])
            print(f"Paper request {request['request_id']}: {latest['status']}. Check the strategy book for fills.")
            return 0 if latest["status"] == "executed" else 1
        else:
            print("No purchase:", proposal.get("refusal") or decision.get("reason") or decision["status"])
