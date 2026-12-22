"""Short authoring path for paper CNC strategies, over the existing cadence and decisions.

A strategy supplies pure ``targets(inputs)`` and ``decide(inputs)`` functions.
Reads happen before the callback. Backend receipts, not this module, govern execution.
"""

from datetime import datetime, timezone
from math import isfinite, nextafter
from types import SimpleNamespace

from .cadence import Lookback, instant


def require_paper(ctx):
    if ctx.execution_mode != "paper":
        raise ValueError("Run this template in paper mode")


def weights_for(units, prices, capital):
    """Weights that floor back to the same whole units at the reference prices."""
    weights = {}
    for symbol, count in units.items():
        weight = count * prices[symbol] / capital
        while int(weight * capital / prices[symbol]) < count:
            weight = nextafter(weight, float("inf"))
        weights[symbol] = weight
    return weights


class _Counter:
    def __init__(self, client):
        self.client, self.requests = client, 0

    def __getattr__(self, name):
        method = getattr(self.client, name)

        def call(*args, **kwargs):
            self.requests += 1
            return method(*args, **kwargs)

        return call


def read_closes(ctx, symbols, *, count, interval="day", now=None):
    """Read ``count`` contiguous confirmed closes per symbol at one cutoff.

    At 10:02 the latest 5minute bar is the one that closed at 10:00 (stamped
    09:55, its start). The calendar is read once and shared. History has no bulk
    endpoint, so it costs at least one request per symbol. Nothing is cached
    between calls. Symbols without full coverage are named in ``missing``.
    """
    now = instant(now or datetime.now(timezone.utc))
    client, cache = _Counter(ctx.client), {}
    reader = SimpleNamespace(client=client, candles=client.get_candles)
    closes, missing, stamps = {}, {}, []
    for symbol in symbols:
        result = Lookback(symbol, interval, count).read(reader, now, cache=cache)
        if result["ready"]:
            closes[symbol] = [float(bar["close"]) for bar in result["bars"]]
            stamps.append(result["latest"])
        else:
            missing[symbol] = result["reason"]
    as_of = min(stamps) if stamps else None
    return {"closes": closes, "missing": missing, "as_of": as_of, "requests": client.requests,
            "bar_age_seconds": int((now - instant(as_of)).total_seconds()) if as_of else None}


def read_inputs(ctx, symbols, *, count, params, now=None):
    """One decision's input: owned CNC units, batched identities and confirmed daily closes.

    ``cash`` is params["budget_inr"] less owned units at the last close, not broker funds.
    Returns None, with a printed reason, when any part is unverified or incomplete.
    """
    work = ctx.ready_book()
    if work is None:
        return None
    batch = ctx.quotes(list(symbols))
    quotes = {q["symbol"]: q for q in batch["quotes"]}
    if (batch["missing"] or set(quotes) != set(symbols) or len(batch["quotes"]) != len(symbols)
            or any(q["instrument_type"] != "EQ" or f"{q['exchange']}:{q['tradingsymbol']}" != s
                   for s, q in quotes.items())):
        print("Hold: incomplete or ambiguous instruments")
        return None
    holdings = {symbol: 0 for symbol in symbols}
    for row in work["positions"]:
        symbol = f"{row['exchange']}:{row['tradingsymbol']}"
        units = row["net_quantity"]
        if (symbol not in quotes or row["product"] != "CNC" or row.get("unresolved_reason")
                or row["instrument_token"] != quotes[symbol]["instrument_token"]
                or type(units) is not int or units < 0):
            print("Hold: unverified or unexpected holding", symbol)
            return None
        holdings[symbol] += units
    data = read_closes(ctx, symbols, count=count, now=now)
    if data["missing"]:
        print("Hold: missing confirmed history", data["missing"])
        return None
    value = sum(units * data["closes"][symbol][-1] for symbol, units in holdings.items())
    return dict(data, holdings=holdings, cash=params["budget_inr"] - value, params=dict(params),
                instruments={s: q["instrument_token"] for s, q in quotes.items()})


def check_params(params, defaults):
    """Return defaults plus overrides. Whole-number and fraction types follow the defaults."""
    merged = {**defaults, **params}
    budget = merged.get("budget_inr")
    if type(budget) not in (int, float) or not isfinite(budget) or budget <= 0:
        raise ValueError("Set budget_inr to a positive allocation")
    for name, default in defaults.items():
        value = merged[name]
        if type(default) is int and (type(value) is not int or value < 1):
            raise ValueError(f"{name} must be a positive whole number")
        if type(default) is float and (type(value) not in (int, float) or not 0 < value <= 1):
            raise ValueError(f"{name} must be above 0 and at most 1")
    return merged


def _report(ctx, decision, data, targets, reason):
    try:
        _render(ctx, decision, data, targets, reason)
    except Exception as exc:
        print("Report unavailable:", type(exc).__name__)


def _render(ctx, decision, data, targets, reason):
    wanted = targets({"snapshot": {"input": data}}) or {}
    ctx.report(
        "Paper decision", summary=reason, decision_id=decision.get("evaluation_id"),
        metrics={"Data cutoff": data["as_of"], "Bar age (s)": data["bar_age_seconds"],
                 "Symbols covered": len(data["closes"]), "Data requests": data["requests"]},
        rows=[{"Symbol": symbol, "Held": held, "Target": wanted.get(symbol, held),
               "Close": data["closes"][symbol][-1]}
              for symbol, held in list(data["holdings"].items())[:25]],
    )


def run_paper(ctx, trigger, *, decide, targets, read):
    """Drive one paper session trigger. ``read()`` returns the callback input or None."""
    require_paper(ctx)
    if ctx.session is None:
        raise ValueError("Use a paper market-session schedule")
    seen = {}

    def reader(_boundary):
        seen["data"] = read()
        return seen["data"]

    for decision in ctx.cadence(trigger).run_clock(decide, data_reader=reader):
        result = decision.get("proposal_result") or {}
        data = seen.get("data")
        if decision["status"] == "delivered" and result.get("status") == "validated":
            request = ctx.request_decision_execution(decision)
            if data:
                _report(ctx, decision, data, targets, "Target proposed. Check the request for fills.")
            return ctx.report_execution(request)
        refused = decision["status"] == "delivered"
        reason = str(result.get("refusal") or decision.get("reason") or (
            "No change to targets" if decision["status"] == "noop" else
            "Input unavailable or late" if decision["status"] == "skipped" else decision["status"]))
        print("No execution requested:", reason)
        if data:
            _report(ctx, decision, data, targets, reason[:500])
        if refused:
            return 1
    return 0
