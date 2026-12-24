"""One paper NIFTY bull call spread with a server-managed exit."""

from datetime import datetime

from kite_algo_worker.cadence import IST


def main(ctx):
    if ctx.execution_mode != "paper":
        raise ValueError("Run this example in paper mode")
    if ctx.session is not None:
        raise ValueError("Use a finite Run now job for this example")

    lots = ctx.positive_int("lots", default=1)
    enter_above = ctx.positive_number("enter_above")
    exit_at = ctx.entry_deadline("NFO", exit_by="15:10", close_buffer_seconds=300)
    if exit_at is None or ctx.ready_book(require_fresh=True) is None:
        return

    preview = ctx.client.options.preview_strategy({
        "structure": "bull_call_spread", "underlying": "NIFTY",
        "expiry": ctx.params.get("expiry", "next_week"), "lots": lots,
        "exits": {
            "premium_stop_pct": 20, "time_exit": exit_at.strftime("%H:%M"),
            "index_lower": None, "index_upper": None, "premium_target_pct": None, "trailing_pct": None,
        },
    })
    if preview["expiry"] <= exit_at.date().isoformat() or preview["spot"] <= enter_above:
        print("No entry: choose a later expiry and wait for the index to be above enter_above.")
        return
    if datetime.now(IST) >= exit_at:
        print("No entry: the time exit is already due.")
        return

    result = ctx.propose_and_execute_once("option_structure", preview["payload"])
    request = result["execution_request"]
    if request is None:
        print(f"Plan refused: {result['refusal']}")
        return 1
    return ctx.report_execution(request, exit_at=exit_at)
