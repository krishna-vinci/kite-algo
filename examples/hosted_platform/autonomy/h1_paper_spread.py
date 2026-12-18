"""One paper NIFTY bull call spread with a server-managed exit."""

from datetime import datetime
from math import isfinite

from kite_algo_worker.cadence import IST, Trigger, instant


def main(ctx):
    if ctx.execution_mode != "paper":
        raise ValueError("Run this example in paper mode")
    if ctx.session is not None:
        raise ValueError("Use a finite Run now job for this example")

    lots = ctx.params.get("lots", 1)
    enter_above = ctx.params["enter_above"]
    if type(lots) is not int or lots < 1:
        raise ValueError("lots must be a positive whole number")
    if type(enter_above) not in (int, float) or not isfinite(enter_above) or enter_above <= 0:
        raise ValueError("enter_above must be a positive index level")

    now = datetime.now(IST)
    window = ctx.cadence(Trigger(1, "daily", "NFO", close_buffer_seconds=300),
                         day=now.date().isoformat()).preview
    if window["status"] != "ready":
        print("No entry: verified trading window unavailable.")
        return
    # Finish by 15:10 IST, or earlier on a shortened session.
    exit_at = min(instant(window["cutoff"]).astimezone(IST), now.replace(hour=15, minute=10))
    exit_at = exit_at.replace(second=0, microsecond=0)
    if not instant(window["first_at"]) <= now < exit_at:
        print("No entry: outside the entry window.")
        return

    work = ctx.owned_work()
    if (work["coverage"] != "known" or work["pending"] or work["option_runs"]
            or any(row["net_quantity"] for row in work["positions"])):
        print("No entry: use a fresh setup with a verified flat book.")
        return

    preview = ctx.client.options.preview_strategy({
        "structure": "bull_call_spread",
        "underlying": "NIFTY",
        "expiry": ctx.params.get("expiry", "next_week"),
        "lots": lots,
        "exits": {
            "premium_stop_pct": 20, "time_exit": exit_at.strftime("%H:%M"),
            "index_lower": None, "index_upper": None, "premium_target_pct": None, "trailing_pct": None,
        },
    })
    if preview["expiry"] <= now.date().isoformat() or preview["spot"] <= enter_above:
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
    seconds_to_exit = (exit_at - datetime.now(IST)).total_seconds()
    if seconds_to_exit <= 0:
        print(f"Time exit reached. Check request {request['request_id']} and reject any late approval.")
        return 1
    latest = ctx.wait_for_execution(request["request_id"], timeout=min(90, seconds_to_exit))
    print(f"Paper request {request['request_id']}: {latest['status']}. Check the option run for fills.")
    return 0 if latest["status"] == "executed" else 1
