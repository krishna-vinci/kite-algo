"""One paper NIFTY bull call spread with server-managed exits.

Use a finite Run now job in a fresh paper setup with data and trade permissions
and a vertical_spread options risk policy. Parameters: enter_above (NIFTY level,
required), lots=1, expiry="next_week", stop_pct=20 (premium stop).
The server keeps the stop and the 15:10 IST time exit after this worker ends.
"""

from datetime import datetime

from kite_algo_worker.authoring import require_paper
from kite_algo_worker.cadence import IST


def main(ctx):
    require_paper(ctx)
    if ctx.session is not None:
        raise ValueError("Use a finite Run now job for this template")
    lots = ctx.positive_int("lots", default=1)
    enter_above = ctx.positive_number("enter_above")
    stop_pct = ctx.positive_number("stop_pct") if "stop_pct" in ctx.params else 20
    exit_at = ctx.entry_deadline("NFO", exit_by="15:10", close_buffer_seconds=300)
    if exit_at is None or ctx.ready_book(require_fresh=True) is None:
        return 0

    preview = ctx.client.options.preview_strategy({
        "structure": "bull_call_spread", "underlying": "NIFTY",
        "expiry": ctx.params.get("expiry", "next_week"), "lots": lots,
        "exits": {"premium_stop_pct": stop_pct, "time_exit": exit_at.strftime("%H:%M"),
                  "index_lower": None, "index_upper": None, "premium_target_pct": None, "trailing_pct": None},
    })
    reason = None
    if preview["payload"]["protection_policy"]["naked"]:
        reason = "Preview is not a covered spread."
    elif preview["expiry"] <= exit_at.date().isoformat():
        reason = "Choose an expiry after today."
    elif preview["spot"] <= enter_above:
        reason = "Index is not above enter_above."
    elif datetime.now(IST) >= exit_at:
        reason = "The time exit is already due."
    if reason:
        print("No entry:", reason)
        ctx.report("Paper spread", summary=reason, metrics={"Spot": preview["spot"]})
        return 0

    result = ctx.propose_and_execute_once("option_structure", preview["payload"])
    request = result["execution_request"]
    ctx.report("Paper spread", summary="Entry proposed. Check the option run for fills.",
               metrics={"Spot": preview["spot"], "Expiry": preview["expiry"], "Lots": lots,
                        "Refusal": None if request else str(result["refusal"])[:160]})
    if request is None:
        print("Plan refused:", result["refusal"])
        return 1
    return ctx.report_execution(request, exit_at=exit_at)
