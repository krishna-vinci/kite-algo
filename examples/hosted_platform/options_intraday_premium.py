"""Practice only. Sell one hedged NIFTY straddle or strangle a day and close it the same day.

Run it on a daily schedule at ``entry_time``. The script enters once and ends. The server owns
every exit: the rupee stop, the two index limits and the time exit.

Market context (breadth, top 10 stocks, index path, volatility, events) is saved with each decision.
Only an Indian interest rate decision that day, or a high-importance Indian event due before the exit,
blocks an entry. The rest is recorded so later filters can be tested against days that were traded.
"""

from datetime import datetime, timedelta

from kite_algo_worker.cadence import IST

EXIT_AT = "15:10"
SHAPES = {
    "straddle": {"structure": "iron_fly", "wing_points": 500},
    "strangle": {"structure": "iron_condor", "wing_points": 300, "delta": 0.20},
}
CLOSED = {"exited", "settled"}


def fees_inr(sold, bought, orders):
    """Zerodha NSE option charges (zerodha.com/charges, read 23 Dec 2026) on rupee premium turnover."""
    turnover = sold + bought
    brokerage, exchange, sebi = 20 * orders, turnover * 0.0003553, turnover * 0.000001
    return (brokerage + exchange + sebi) * 1.18 + sold * 0.0015 + bought * 0.00003


def entry_costs(legs):
    """Credit at the touch, what crossing the spread gives up, and estimated round-trip fees.

    Fees assume the exit happens at the entry prices. Returns None without a two-sided quote per leg.
    """
    credit = mid_credit = sold = bought = 0.0
    for leg in legs:
        book = leg.get("book") or {}
        bid, ask = book.get("bid"), book.get("ask")
        if not bid or not ask or not 0 < bid <= ask:
            return None
        sell = leg["side"] == "SELL"
        value = (bid if sell else ask) * leg["quantity"]
        credit += value if sell else -value
        mid_credit += (bid + ask) / 2 * leg["quantity"] * (1 if sell else -1)
        sold += value if sell else 0
        bought += 0 if sell else value
    return {
        "credit_inr": round(credit, 2),
        "spread_cost_inr": round(mid_credit - credit, 2),
        # Each leg is sold once and bought once over the round trip.
        "fees_estimate_inr": round(fees_inr(sold + bought, sold + bought, 2 * len(legs)), 2),
    }


def index_path(client, now):
    """Net move against distance travelled over the last 60 completed minutes."""
    bars = client.get_market_candles("NIFTY 50", interval="1m", from_date=now.date().isoformat())["data"]
    minute = now.replace(second=0, microsecond=0)
    closes = {datetime.fromisoformat(bar["t"]).astimezone(IST): bar["c"] for bar in bars}
    # Bars carry their opening minute. Drop the forming one and allow the newest to arrive late.
    end = max(stamp for stamp in closes if stamp < minute)
    if minute - end > timedelta(minutes=3):
        raise ValueError("index minutes are stale")
    path = [closes[end - timedelta(minutes=back)] for back in range(60, -1, -1)]
    moves = [abs(b - a) for a, b in zip(path, path[1:])]
    return {
        "last_bar": end.isoformat(),
        "net_points": round(path[-1] - path[0], 2),
        "travel_points": round(sum(moves), 2),
        "range_points": round(max(path) - min(path), 2),
        "last_15m_travel": round(sum(moves[-15:]), 2),
        "prior_15m_travel": round(sum(moves[-30:-15]), 2),
    }


def stock_context(client):
    """Breadth and heavyweight contribution since the previous close."""
    data = client.get_market_movers(index="NIFTY 50")["data"]
    result = {**data["breadth"], "index_points": round(data["index_change_points"], 2)}
    stocks = data["stocks"]
    if any(row["points"] is None or row["weight_pct"] is None for row in stocks):
        return {**result, "top10_points": None, "rest_points": None, "top10": []}
    top = sorted(stocks, key=lambda row: -row["weight_pct"])[:10]
    top_points = sum(row["points"] for row in top)
    return {
        **result,
        "top10_points": round(top_points, 2),
        "rest_points": round(sum(row["points"] for row in stocks) - top_points, 2),
        "top10": [{"symbol": row["symbol"], "weight_pct": round(row["weight_pct"], 2),
                   "change_pct": round(row["change_pct"], 2), "points": round(row["points"], 2)} for row in top],
    }


def india_vix(client):
    row, = client.get_market_indices(symbols="INDIA VIX")["data"]
    return row["ltp"]


def events_today(client, now):
    """Indian events dated today in IST. The source rates RBI decisions medium and refuses a one-day range."""
    rows = client.get_economic_calendar(from_date=now.date().isoformat(),
                                        to_date=(now.date() + timedelta(days=1)).isoformat(),
                                        countries="IN", importance="high,medium")["data"]
    events = []
    for row in rows:
        at = datetime.fromisoformat(row["time"].replace("Z", "+00:00")) if row["time_exact"] else None
        day = at.astimezone(IST).date().isoformat() if at else row["time"]
        if day == now.date().isoformat():
            events.append({"name": row["name"], "importance": row["importance"],
                           "at": at.astimezone(IST).isoformat() if at else None})
    return events


def market_context(client, now):
    """Every input is optional. A failed read is named, never guessed."""
    context, missing = {}, []
    for name, read in (
        ("path", lambda: index_path(client, now)), ("stocks", lambda: stock_context(client)),
        ("india_vix", lambda: india_vix(client)), ("events", lambda: events_today(client, now)),
    ):
        try:
            context[name] = read()
        except Exception as exc:  # noqa: BLE001 - context never decides whether the script survives
            context[name] = None
            missing.append(f"{name}: {type(exc).__name__}")
    context["missing"] = missing
    return context


def blocking_event(events, now, exit_at):
    for event in events or []:
        # The RBI speaks through the morning after its 10:00 decision, so the whole day is out.
        if "interest rate decision" in event["name"].lower():
            return event["name"]
        if (event["importance"] == "high" and event["at"]
                and now <= datetime.fromisoformat(event["at"]) <= exit_at):
            return event["name"]
    return None


def record(ctx, action, summary, details):
    """Save the decision for later tuning. A logging failure never changes or repeats a trade."""
    print(f"[intraday-premium] {summary}", flush=True)
    try:
        ctx.log_decision(decision_type="entry", action=action, summary=summary[:500],
                         metadata={"intraday_premium": details})
    except Exception as exc:  # noqa: BLE001
        print(f"[intraday-premium] The decision was not saved: {type(exc).__name__}", flush=True)
    context = details.get("context") or {}
    path, stocks = context.get("path") or {}, context.get("stocks") or {}
    ctx.report("Intraday premium", summary=summary[:500], metrics={
        "Decision": action, "Shape": details["shape"], "Spot": details.get("spot"),
        "Credit ₹": details.get("credit_inr"), "Fees estimate ₹": details.get("fees_estimate_inr"),
        "Max loss ₹": details.get("max_loss_inr"), "60m net": path.get("net_points"),
        "60m travel": path.get("travel_points"), "Advancers": stocks.get("advancers"),
        "Decliners": stocks.get("decliners"), "Top 10 points": stocks.get("top10_points"),
        "India VIX": context.get("india_vix"),
    })


def main(ctx):
    if ctx.execution_mode != "paper":
        raise ValueError("This strategy runs in Practice only")
    if ctx.session is not None:
        raise ValueError("Use a daily schedule, not an all-day session")

    params = ctx.params
    shape = params["shape"]
    preset = SHAPES[shape]
    wing_points = params.get("wing_points", preset["wing_points"])
    now = datetime.now(IST)
    details = {"shape": shape, "decided_at": now.isoformat(), "params": dict(params)}

    def skip(reason, code=0):
        record(ctx, "skip", f"Skip: {reason}", details)
        return code

    hour, minute = map(int, params.get("entry_time", "10:20").split(":"))
    opens = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if not opens <= now < opens + timedelta(minutes=params.get("entry_window_minutes", 10)):
        return skip("outside the entry window. No late entry.")
    if now.date().isoformat() in params.get("skip_dates", []):
        return skip("today is on the skip list.")
    exit_at = ctx.entry_deadline("NFO", exit_by=EXIT_AT, close_buffer_seconds=300)
    if exit_at is None or exit_at.strftime("%H:%M") != EXIT_AT:
        return skip("no verified full trading session.")
    book = ctx.ready_book()
    if (book is None or book["option_runs_coverage"]["coverage"] != "known"
            or any(run["status"] not in CLOSED for run in book["option_runs"])
            or any(row["net_quantity"] or row.get("unresolved_reason") for row in book["positions"])):
        return skip("the strategy's book is not known and flat.", 1)

    context = details["context"] = market_context(ctx.client, now)
    event = blocking_event(context["events"], now, exit_at)
    if event:
        return skip(f"{event} is on today's calendar.")

    try:
        chain = ctx.option_chain("NIFTY", expiry="nearest")
        spot, strikes = chain["spot_ltp"], sorted(chain["strikes"])
        details.update(spot=spot, expiry=chain["expiry"])
        if chain["expiry"] <= now.date().isoformat():
            return skip("expiry day.")
        step = min(b - a for a, b in zip(strikes, strikes[1:]))
        reach = params.get("index_limit_points", 250)
        request = {
            "structure": preset["structure"], "underlying": "NIFTY", "expiry": chain["expiry"], "lots": 1,
            "wing_width": max(1, round(wing_points / step)),
            "exits": {
                "max_loss_inr": params.get("stop_inr", 3000), "time_exit": EXIT_AT,
                "index_lower": spot - reach, "index_upper": spot + reach,
                "premium_stop_pct": None, "premium_target_pct": None, "trailing_pct": None,
            },
        }
        if "delta" in preset:
            request["delta"] = params.get("delta", preset["delta"])
        preview = ctx.client.options.preview_strategy(request)
    except Exception as exc:  # noqa: BLE001 - a missing or stale chain is a recorded skip
        return skip(f"no usable option preview ({exc}).", 1)

    legs = preview["legs"]
    details.update(
        spot=preview["spot"], atm_iv=preview["atm_iv"], net_greeks=preview["net_greeks"],
        max_loss_inr=preview["max_loss_inr"], breakevens=preview["breakevens"], exits=preview["exits"],
        legs=[{key: leg[key] for key in ("symbol", "side", "strike", "option_type", "quantity", "price", "book")}
              | {"iv": leg["greeks"]["iv"], "delta": leg["greeks"]["delta"]} for leg in legs],
    )
    strike = {(leg["side"], leg["option_type"]): leg["strike"] for leg in legs}
    widths = {strike["BUY", "CE"] - strike["SELL", "CE"], strike["SELL", "PE"] - strike["BUY", "PE"]}
    if widths != {wing_points}:
        return skip(f"wings are {sorted(widths)} points away, not {wing_points}.")
    costs = entry_costs(legs)
    if costs is None:
        return skip("a leg has no two-sided quote.")
    details.update(costs)
    if costs["credit_inr"] <= costs["fees_estimate_inr"] + 2 * costs["spread_cost_inr"]:
        return skip("the credit does not cover estimated fees and spreads.")
    if datetime.now(IST) >= opens + timedelta(minutes=params.get("entry_window_minutes", 10)):
        return skip("the checks ran past the entry window.")

    result = ctx.propose_and_execute_once("option_structure", preview["payload"])
    execution = result.get("execution_request")
    if execution is None:
        return skip(f"plan refused: {result.get('refusal')}", 1)
    details["request_id"] = execution["request_id"]
    record(ctx, "enter", f"Requested a hedged {shape} for ₹{costs['credit_inr']:,.0f} credit. Exit by {EXIT_AT}.",
           details)
    return ctx.report_execution(execution, exit_at=exit_at)
