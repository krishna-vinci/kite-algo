"""Run once per evaluation on paper. Enter one structure per expiry and close it near expiry."""

import time
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
CLOSED = {"exited", "settled"}
FINISHED = {"executed", "refused", "rejected", "dispatch_unresolved"}


def say(message):
    print(f"[options-ready-made] {message}", flush=True)


def expiry_for(run):
    expiries = {leg["expiry_key"] for leg in run["legs"]}
    expiry, = expiries
    return date.fromisoformat(expiry)


def closing_payload(ctx, run, expiry):
    legs = []
    for leg in run["legs"]:
        exchange, symbol = leg["exchange"], leg["tradingsymbol"]
        resolved = ctx.client.resolve_ticker(f"{exchange}:{symbol}")
        instrument = resolved.get("instrument") or resolved
        quantity, remainder = divmod(int(leg["quantity"]), int(leg["lot_size"]))
        if remainder or not quantity or instrument.get("tradingsymbol") != symbol:
            raise ValueError(f"Cannot size the close for {symbol}")
        legs.append({
            "exchange": exchange,
            "tradingsymbol": symbol,
            "instrument_token": int(instrument["instrument_token"]),
            "side": "BUY" if leg["transaction_type"] == "SELL" else "SELL",
            "ratio": quantity,
        })
    return {
        "phase": "exit",
        "option_run_id": run["option_run_id"],
        "underlying": run["underlying"],
        "expiry": expiry.isoformat(),
        "product": run["product"],
        "legs": legs,
    }


def main(ctx):
    if ctx.execution_mode != "paper":
        say("Start this example in paper mode.")
        return 1
    identity = ctx.run.attribution()
    if not identity.get("attributed"):
        say("This run has no strategy binding.")
        return 1

    params = dict(ctx.params or {})
    exit_days = int(params.pop("exit_days_before_expiry", 1))
    today = datetime.now(IST).date()
    work = ctx.run.owned_work()
    if (work.get("option_runs_coverage") or {}).get("coverage") != "known" or work.get("pending"):
        say("The strategy's option book is unreadable or has pending work.")
        return 1

    active = [row for row in work.get("option_runs") or [] if row.get("status") not in CLOSED]
    if active:
        if len(active) != 1 or active[0].get("status") != "entered":
            say("The option run has unsettled work.")
            return 0
        held = active[0]
        expiry = expiry_for(held)
        if (expiry - today).days > exit_days:
            say(f"Holding the protected structure through the next evaluation. Expiry {expiry}.")
            return 0
        payload = closing_payload(ctx, held, expiry)
    else:
        if work.get("coverage") != "known" or any(
            row.get("net_quantity") for row in work.get("positions") or []
        ):
            say("The strategy's positions must be known and flat before entry.")
            return 1
        preview = ctx.client.options.preview_strategy(params)
        if (date.fromisoformat(preview["expiry"]) - today).days <= exit_days:
            say("The chosen expiry is already within the exit window.")
            return 0
        if any(row.get("expiry") == preview["expiry"] for row in work.get("option_runs") or []):
            say(f"Already traded expiry {preview['expiry']}. Waiting for the next one.")
            return 0
        payload = preview["payload"]

    occurrence = ctx.occurrence or {}
    evaluation_id = occurrence.get("evaluation_id") or f"options-ready-made-{ctx.run_id}"
    submitted = ctx.run.submit_and_request_execution(
        {
            "evaluation_id": evaluation_id,
            "evaluation_kind": occurrence.get("evaluation_kind") or "run_now",
            "strategy_id": identity["strategy_id"],
            "strategy_run_id": ctx.run_id,
            "account_scope": identity["account_id"],
            "target_kind": "option_structure",
            "payload": payload,
        },
        idempotency_key=evaluation_id,
    )
    request_id = (submitted.get("execution_request") or {}).get("request_id")
    if not request_id:
        say(f"Plan refused: {submitted.get('refusal') or submitted}")
        return 1

    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        outcome = ctx.run.execution_request(request_id)
        status = outcome.get("status")
        if status in FINISHED:
            say(f"Request {request_id}: {status}. {outcome.get('refusal_code') or ''}")
            return 0 if status == "executed" else 1
        ctx.progress(f"Waiting for paper request {request_id}")
        time.sleep(2)
    say(f"Request {request_id} still needs checking.")
    return 2
