"""Run once per evaluation on paper or, when the version says live, on real money with the owner approving each entry.
Enter one structure per expiry, or a single explicit basket, and close it near expiry."""

import time
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
CLOSED = {"exited", "settled"}
UNSETTLED = {"partial_entry", "cleanup_required", "partial_exit"}
FINISHED = {"executed", "refused", "rejected", "dispatch_unresolved"}
LIVE_WAIT_SECONDS = 840  # inside the 15 minute run limit


def say(message):
    print(f"[options-ready-made] {message}", flush=True)


def expiry_for(run):
    expiries = {leg["expiry_key"] for leg in run["legs"]}
    expiry, = expiries
    return date.fromisoformat(expiry)


def trading_days_to(ctx, today, expiry):
    """Exchange trading days in (today, expiry]. Holidays come from the platform calendar;
    if it cannot be read, fall back to weekdays only."""
    holidays = set()
    try:
        calendar = ctx.client.get_market_calendar(today.isoformat(), expiry.isoformat())
        holidays = {
            str(row.get("session_date"))
            for row in calendar.get("sessions") or []
            if str(row.get("session_type") or "").upper() == "HOLIDAY"
        }
    except Exception as exc:  # noqa: BLE001
        say(f"Calendar unreadable ({exc}); counting weekdays only.")
    days, day = 0, today
    while day < expiry:
        day += timedelta(days=1)
        if day.weekday() < 5 and day.isoformat() not in holidays:
            days += 1
    return days


def owner_action(ctx, channels, message):
    say(f"Owner action needed: {message}")
    if not channels:
        return
    try:
        ctx.run.notify(
            f"options-ready-made: {message}",
            channels=channels,
            idempotency_key=f"options-ready-made-{ctx.run_id}",
        )
    except Exception as exc:  # noqa: BLE001
        say(f"Could not notify the owner: {exc}")


def closing_payload(ctx, run, expiry, held=None):
    """Close every leg, or, when ``held`` (symbol -> net quantity) is given, only what is held."""
    legs = []
    for leg in run["legs"]:
        exchange, symbol = leg["exchange"], leg["tradingsymbol"]
        if held is not None:
            net = held.get(symbol)
            if not net:
                continue
            leg = {**leg, "quantity": abs(int(net)), "transaction_type": "BUY" if net > 0 else "SELL"}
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
    if not legs:
        raise ValueError("No held legs to close")
    return {
        "phase": "exit",
        "option_run_id": run["option_run_id"],
        "underlying": run["underlying"],
        "expiry": expiry.isoformat(),
        "product": run["product"],
        "legs": legs,
    }


def live_refusal(params):
    """Real money: one lot of a hedged structure, nothing else."""
    if not params.get("legs") and str(params.get("structure") or "").startswith("short_"):
        return "Real money does not take a naked short. Choose a hedged structure."
    if int(params.get("lots") or 1) != 1 or any(int(leg.get("lots") or 1) != 1 for leg in params.get("legs") or []):
        return "Real money starts with exactly 1 lot."
    return None


def wait_for_fills(ctx, deadline, known, exit_run_id):
    """Live: `executed` only means the orders were sent. Wait until the option run shows the legs filled
    (entry: status entered, nothing pending or failed) or closed (exit)."""
    while time.monotonic() < deadline:
        work = ctx.run.owned_work()
        rows = work.get("option_runs") or []
        if exit_run_id:
            row = next((r for r in rows if r.get("option_run_id") == exit_run_id), None)
            if row and row.get("status") in CLOSED:
                say(f"Run {exit_run_id} is {row.get('status')}.")
                return 0
        else:
            row = next((r for r in rows if r.get("option_run_id") not in known), None)
            if row and row.get("status") == "entered" and not row.get("pending_legs") and not row.get("failed_legs"):
                say(f"Run {row.get('option_run_id')} is entered. All legs are filled.")
                return 0
        if row and (row.get("status") in UNSETTLED or row.get("failed_legs")):
            say(f"Run {row.get('option_run_id')} is {row.get('status')}. Check it on the strategy page.")
            return 1
        ctx.progress("Waiting for the legs to fill")
        time.sleep(2)
    say("The legs are not filled yet. Check the strategy page.")
    return 2


def main(ctx):
    live = ctx.execution_mode == "live"
    if ctx.execution_mode != "paper" and not live:
        say("Start this example in paper or live mode.")
        return 1
    identity = ctx.run.attribution()
    if not identity.get("attributed"):
        say("This run has no strategy binding.")
        return 1

    params = dict(ctx.params or {})
    entry_style = params.pop("builder_entry_style", None)
    exit_days = int(params.pop("exit_days_before_expiry", 1))
    channels = params.pop("notify_channels", None)
    if live:
        refusal = live_refusal(params)
        if refusal:
            say(refusal)
            return 1
    today = datetime.now(IST).date()
    work = ctx.run.owned_work()
    if (work.get("option_runs_coverage") or {}).get("coverage") != "known" or work.get("pending"):
        say("The strategy's option book is unreadable or has pending work.")
        return 1

    known_runs = {row.get("option_run_id") for row in work.get("option_runs") or []}
    exit_run_id = None
    active = [row for row in work.get("option_runs") or [] if row.get("status") not in CLOSED]
    if active:
        if entry_style == "one_off":
            say("A run is already open on this setup. The server manages its exit.")
            return 1
        if len(active) != 1:
            owner_action(ctx, channels, "more than one option run is open.")
            return 1
        held = active[0]
        expiry = expiry_for(held)
        if held.get("status") in UNSETTLED:
            # A half-built or half-closed structure is never left for the next day: close what is held.
            net = {
                row.get("tradingsymbol"): int(row["net_quantity"])
                for row in work.get("positions") or []
                if row.get("net_quantity")
            }
            try:
                payload = closing_payload(ctx, held, expiry, held=net)
            except Exception as exc:  # noqa: BLE001
                owner_action(ctx, channels, f"run {held['option_run_id']} is {held.get('status')} and cannot be closed automatically ({exc}).")
                return 1
            exit_run_id = held["option_run_id"]
            say(f"Run is {held.get('status')}; closing the legs that are held.")
        elif held.get("status") != "entered":
            owner_action(ctx, channels, f"run {held['option_run_id']} is {held.get('status')}.")
            return 1
        elif trading_days_to(ctx, today, expiry) > exit_days:
            say(f"Holding the protected structure through the next evaluation. Expiry {expiry}.")
            return 0
        else:
            exit_run_id = held["option_run_id"]
            payload = closing_payload(ctx, held, expiry)
    else:
        if entry_style is None and params.get("legs") and known_runs:
            say("The one-shot basket has already been traded.")
            return 0
        if work.get("coverage") != "known" or any(
            row.get("net_quantity") for row in work.get("positions") or []
        ):
            say("The strategy's positions must be known and flat before entry.")
            return 1
        preview = ctx.client.options.preview_strategy(params)
        if trading_days_to(ctx, today, date.fromisoformat(preview["expiry"])) <= exit_days:
            say("The chosen expiry is already within the exit window.")
            return 0
        if entry_style != "one_off" and any(row.get("expiry") == preview["expiry"] for row in work.get("option_runs") or []):
            say(f"Already traded expiry {preview['expiry']}. Waiting for the next one.")
            return 0
        payload = preview["payload"]
        if live and (payload.get("protection_policy") or {}).get("naked"):
            say("Real money does not take a naked short.")
            return 1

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

    deadline = time.monotonic() + (LIVE_WAIT_SECONDS if live else 120)
    while time.monotonic() < deadline:
        outcome = ctx.run.execution_request(request_id)
        status = outcome.get("status")
        if status in FINISHED:
            say(f"Request {request_id}: {status}. {outcome.get('refusal_code') or ''}")
            if status != "executed":
                return 1
            if live:
                return wait_for_fills(ctx, deadline, known_runs, exit_run_id)
            return 0
        if live and status == "awaiting_approval":
            ctx.progress(f"Request {request_id} is waiting for your approval")
        else:
            ctx.progress(f"Waiting for {'live' if live else 'paper'} request {request_id}")
        time.sleep(2)
    say(f"Request {request_id} still needs checking.")
    return 2
