"""Prove the intraday path with a tiny position. Run every few minutes.

The first run before ``buy_before`` buys ``quantity`` shares as MIS with a stop-loss the app enforces.
Later runs only report. The app sells what is left before the market closes, keeps the stop between runs,
and the owner may keep some shares overnight from the strategy page.
"""

import time
from datetime import datetime, timedelta, timezone

from kite_algo_worker import BackendProtection

IST = timezone(timedelta(hours=5, minutes=30))
FINISHED = {"executed", "refused", "rejected", "dispatch_unresolved"}


def say(text):
    print(f"[intraday-check] {text}", flush=True)


def own(ctx, symbol):
    work = ctx.run.owned_work()
    rows = [row for row in work.get("positions") or [] if str(row.get("tradingsymbol") or "").upper() == symbol]
    held = {str(row.get("product")): int(row.get("net_quantity") or 0) for row in rows}
    return held, work.get("coverage") == "known" and not work.get("pending")


def main(ctx):
    params = dict(ctx.params or {})
    symbol = str(params["symbol"]).upper()
    quantity = int(params["quantity"])
    now = datetime.now(IST)
    identity = ctx.run.attribution()
    if not identity.get("attributed"):
        say("stopped: this run is not linked to a strategy")
        return 1
    held, settled = own(ctx, symbol)
    if not settled:
        say(f"waiting: the position is not known yet {held}")
        return 0
    if held.get("MIS") or held.get("CNC"):
        say(f"holding {held}; the app keeps the stop and sells MIS before close")
        return 0
    if now.strftime("%H:%M") >= str(params.get("buy_before") or "13:45"):
        say("nothing held and past the buying time: done for today")
        return 0

    coordinate = f"NSE:{symbol}"
    resolved = ctx.client.resolve_ticker(coordinate)
    instrument = dict(resolved.get("instrument") or resolved)
    quotes = ctx.client.get_quotes([coordinate], mode="quote") or {}
    rows = quotes.get("quotes") or quotes.get("data") or []
    price = next((row.get("last_price") or row.get("ltp") for row in rows
                  if str(row.get("tradingsymbol") or row.get("symbol") or "").split(":")[-1].upper() == symbol), None)
    if str(instrument.get("tradingsymbol") or "").upper() != symbol or not price:
        say("no order: the instrument or its price is unavailable")
        return 0
    stop = float(params.get("stoploss_pct") or 1.5)
    ctx.run.update_backend_protection(BackendProtection(enabled=True, positions=[{
        "instrument_token": int(instrument["instrument_token"]), "product": "MIS", "side": "BUY",
        "entry_price": float(price), "quantity": quantity, "stoploss_pct": stop,
    }]), reason="intraday check stop-loss")
    say(f"buying {quantity} {symbol} at about {price} with a {stop}% stop-loss")
    occurrence = ctx.occurrence or {}
    key = f"intraday-check-{identity['strategy_id']}-{now.date()}"
    submitted = ctx.run.submit_and_request_execution({
        "evaluation_id": occurrence.get("evaluation_id") or key,
        "evaluation_kind": occurrence.get("evaluation_kind") or "run_now",
        "strategy_id": identity["strategy_id"],
        "strategy_run_id": ctx.run_id,
        "account_scope": identity["account_id"],
        "target_kind": "single_instrument",
        "payload": {
            "instrument_token": int(instrument["instrument_token"]), "exchange": "NSE", "tradingsymbol": symbol,
            "product": "MIS", "target_quantity": quantity, "reference_price": float(price),
        },
    }, idempotency_key=key)
    request_id = str((submitted.get("execution_request") or {}).get("request_id") or "")
    if not request_id:
        say(f"no order: refused {submitted.get('refusal') or submitted}")
        return 0
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        row = ctx.run.execution_request(request_id)
        if row.get("status") in FINISHED:
            say(f"request {request_id}: {row['status']} {row.get('refusal_code') or ''}")
            return 0 if row["status"] == "executed" else 1
        ctx.progress("waiting for the order")
        time.sleep(3)
    say(f"NEEDS CHECKING: request {request_id} did not finish")
    return 2
