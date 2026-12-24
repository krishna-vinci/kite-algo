"""Hold one delivery instrument, or nothing. Run once per market day.

signal "trend":     hold while the index closed above its moving average.
signal "alternate": buy one day, sell on the next run. Used to prove the app.

The strategy reads only its own attributed book, so units the owner already
holds are never counted or sold. A date key allows at most one order per day.
"""

import time
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
FINISHED = {"executed", "refused", "rejected", "dispatch_unresolved"}


def ema(closes, period):
    value = sum(closes[:period]) / period
    for close in closes[period:]:
        value += (close - value) * 2 / (period + 1)
    return value


def trend_is_up(candles, today, period):
    """Use completed sessions only. Returns None when the history is unusable."""
    rows = []
    for row in candles:
        day = datetime.fromisoformat(str(row["ts"]).replace("Z", "+00:00"))
        day = (day.astimezone(IST) if day.tzinfo else day).date()
        if day < today and row.get("is_complete", True):
            rows.append((day, float(row["close"])))
    rows.sort()
    if len(rows) < period * 3 or (today - rows[-1][0]).days > 5:
        return None
    closes = [close for _day, close in rows]
    return closes[-1] > ema(closes, period)


def target_quantity(params, held, quantity, today, candles):
    final_date = params.get("final_date")
    if final_date and today.isoformat() >= final_date:
        return 0
    if params.get("signal", "trend") == "alternate":
        return 0 if held else quantity
    up = trend_is_up(candles, today, int(params.get("period") or 50))
    return None if up is None else quantity if up else 0


def own_book(ctx, symbol):
    """(quantity, settled). Unknown coverage or pending work is not settled."""
    work = ctx.run.owned_work()
    quantity = sum(int(row.get("net_quantity") or 0) for row in work.get("positions") or []
                   if str(row.get("tradingsymbol") or "").upper() == symbol)
    return quantity, work.get("coverage") == "known" and not work.get("pending")


def wait_for(ctx, check, note, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        ctx.progress(note)
        time.sleep(3)
    return None


def say(text):
    print(f"[nifty-trend] {text}", flush=True)


def main(ctx):
    params = dict(ctx.params or {})
    symbol = str(params["symbol"]).upper()
    quantity = int(params["quantity"])
    today = datetime.now(IST).date()
    identity = ctx.run.attribution()
    if not identity.get("attributed"):
        say("stopped: this run is not linked to a strategy")
        return 1

    held, settled = own_book(ctx, symbol)
    if not settled:
        say("no order: the strategy's own position is not known or an order is pending")
        return 1
    candles = []
    target = target_quantity(params, held, quantity, today, candles)
    if target is None:
        index = str(params.get("index") or "NSE:NIFTY 50")
        history = ctx.client.get_historical_candles(index, timeframe="day", lookback_days=600, passthrough=True)
        candles = history.get("candles") or []
        target = target_quantity(params, held, quantity, today, candles)
    if target is None:
        say("no order: the index history is missing or old")
        return 0
    if target == held:
        say(f"no order needed: holding {held}")
        return 0

    coordinate = f"NSE:{symbol}"
    resolved = ctx.client.resolve_ticker(coordinate)
    instrument = dict(resolved.get("instrument") or resolved)
    quotes = ctx.client.get_quotes([coordinate], mode="quote") if target > held else {}
    rows = quotes.get("quotes") or quotes.get("data") or []
    price = next((row.get("last_price") or row.get("ltp") for row in rows
                  if str(row.get("tradingsymbol") or row.get("symbol") or "").split(":")[-1].upper() == symbol), None)
    if str(instrument.get("tradingsymbol") or "").upper() != symbol or (target > held and not price):
        say("no order: the instrument or its price is unavailable")
        return 0

    say(f"holding {held}, target {target}, price {price}")
    key = f"nifty-trend-{identity['strategy_id']}-{today}{params.get('run_key') or ''}"
    # A scheduled run must answer the occurrence it was started for.
    occurrence = ctx.occurrence or {}
    submitted = ctx.run.submit_and_request_execution(
        {
            "evaluation_id": occurrence.get("evaluation_id") or key,
            "evaluation_kind": occurrence.get("evaluation_kind") or "run_now",
            "strategy_id": identity["strategy_id"],
            "strategy_run_id": ctx.run_id,
            "account_scope": identity["account_id"],
            "target_kind": "single_instrument",
            "payload": {
                "instrument_token": int(instrument["instrument_token"]),
                "exchange": "NSE",
                "tradingsymbol": symbol,
                "product": "CNC",
                "target_quantity": target,
                "reference_price": float(price) if price else None,
            },
        },
        idempotency_key=key,
    )
    request_id = str((submitted.get("execution_request") or {}).get("request_id") or "")
    if not request_id:
        say(f"no order: the app refused the plan: {submitted.get('refusal') or submitted}")
        return 0

    def finished():
        row = ctx.run.execution_request(request_id)
        return row if row.get("status") in FINISHED else None

    final = wait_for(ctx, finished, "waiting for the order decision", 120) or {"status": "timeout"}
    if final["status"] in {"refused", "rejected"}:
        say(f"no order: refused with {final.get('refusal_code')}")
        return 0
    if final["status"] != "executed" or not wait_for(
        ctx, lambda: own_book(ctx, symbol) == (target, True), "waiting for the fill", 240
    ):
        say(f"NEEDS CHECKING: request {request_id} is {final['status']} and the position is not {target}")
        return 2
    say(f"done: holding {target}")
    return 0
