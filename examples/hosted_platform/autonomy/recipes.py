"""Five offline recipes using the hosted main(ctx) and governed proposal surface."""


def _submit(ctx, target_kind, payload):
    identity = ctx.run.attribution()
    occurrence = ctx.occurrence
    evaluation_id = occurrence["evaluation_id"]
    return ctx.propose_and_execute(
        {"evaluation_id": evaluation_id, "evaluation_kind": occurrence.get("evaluation_kind", "run_now"),
         "strategy_id": identity["strategy_id"], "strategy_run_id": ctx.run_id,
         "account_scope": identity["account_id"], "target_kind": target_kind, "payload": payload},
        idempotency_key=evaluation_id,
    )


def _instrument(ctx, coordinate):
    resolved = ctx.client.resolve_ticker(coordinate)
    return resolved.get("instrument", resolved)


def _quote(ctx, coordinate):
    return ctx.quotes([coordinate])["quotes"][0]["last_price"]


def _log(ctx, note):
    ctx.log_decision(decision_type="note", action="skip", summary=note,
                     metadata={"evaluation_id": ctx.occurrence["evaluation_id"]})


def _single(ctx, quote, quantity):
    coordinate = ctx.params["instrument"]
    contract = _instrument(ctx, coordinate)
    return _submit(ctx, "single_instrument", {
        "instrument_token": contract["instrument_token"], "exchange": contract["exchange"],
        "tradingsymbol": contract["tradingsymbol"], "product": ctx.params["product"],
        "target_quantity": quantity, "reference_price": quote,
    })


def _opening_range(ctx, quote):
    bars = ctx.candles(ctx.params["instrument"], interval="5minute", lookback=2)["candles"]
    return ctx.params["quantity"] if quote > max(row["high"] for row in bars) else 0


def _interval_vwap(ctx, quote):
    bars = ctx.candles(ctx.params["instrument"], interval="5minute", lookback=2)["candles"]
    volume = sum(row["volume"] for row in bars)
    if not volume:
        _log(ctx, "no recorded interval volume")
        return None
    vwap = sum(row["close"] * row["volume"] for row in bars) / volume
    return ctx.params["quantity"] if quote > vwap else 0


def _spread(ctx):
    units = {"entry": ctx.params["quantity"], "take_profit": 1, "exit": 0}[ctx.occurrence["release"]]
    legs = []
    for role, side in (("hedge", "BUY"), ("short", "SELL")):
        coordinate = ctx.params[role]
        contract = _instrument(ctx, coordinate)
        legs.append({"instrument_token": contract["instrument_token"], "exchange": contract["exchange"],
                     "tradingsymbol": contract["tradingsymbol"], "side": side, "ratio": 1,
                     "reference_price": _quote(ctx, coordinate), "role": role})
    return _submit(ctx, "option_structure", {
        "structure_id": ctx.params["structure_id"], "underlying": ctx.params["underlying"],
        "expiry": ctx.params["expiry"], "phase": "entry" if not ctx.owned_work()["positions"] else "adjust",
        "product": "NRML", "structure_units": units, "legs": legs,
    })


def _rebalance(ctx):
    members = ctx.params["members"]
    weights = ctx.params["weights"] if ctx.occurrence["release"] != "risk_off" else dict.fromkeys(members, 0)
    return _submit(ctx, "target_weights", {
        "universe_revision_id": ctx.params["universe_revision_id"], "target_weights": weights,
        "product": "CNC", "reference_prices": {symbol: _quote(ctx, coordinate) for symbol, coordinate in members.items()},
    })


def main(ctx):
    recipe = ctx.params["recipe"]
    work = ctx.owned_work()
    if work["pending"]:
        _log(ctx, "still waiting for the owned request to settle")
        return
    if recipe == "spread":
        _spread(ctx)
        return
    if recipe == "event_rebalance":
        _rebalance(ctx)
        return

    quote = _quote(ctx, ctx.params["instrument"])
    if ctx.occurrence["release"] == "exit":
        quantity = 0
    elif recipe == "opening_range":
        quantity = _opening_range(ctx, quote)
    elif recipe == "interval_vwap":
        quantity = _interval_vwap(ctx, quote)
    elif recipe == "monthly_etf":
        quantity = ctx.params["quantity"]
    else:
        raise ValueError("unknown recipe")
    symbol = ctx.params["instrument"].split(":", 1)[1]
    held = sum(row["net_quantity"] for row in work["positions"] if row["tradingsymbol"] == symbol)
    if quantity is None or held == quantity:
        _log(ctx, "no change to the owned target")
        return
    _single(ctx, quote, quantity)
