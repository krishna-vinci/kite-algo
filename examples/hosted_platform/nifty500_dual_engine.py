"""NIFTY 500 Momentum & Mean Reversion. One NSE market session, one governed CNC portfolio.

Use a dedicated setup with an index universe backed by Nifty500. Start near
the open. Signals use the previous completed session. The decision checkpoint
is an allocation intent, never evidence that a trade filled.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
import math
import time
from zoneinfo import ZoneInfo

from kite_algo_worker import decisions

IST = ZoneInfo("Asia/Kolkata")
MAX_SIZING_AGE_S = 180
REQUEST_QUOTE_AGE_S = 15


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def positive(number):
    return type(number) in (int, float) and math.isfinite(number) and number > 0


def above(closes, window):
    return closes[-1] > math.fsum(closes[-window:]) / window


def stock_signal(closes, volumes):
    """Frozen Connors variant uses rolling two-day gains/losses, not Wilder RSI."""
    price = closes[-1]
    trend = len(closes) >= 200 and above(closes, 200)
    score = None
    exit_signal = False
    if len(closes) >= 5:
        changes = (price - closes[-2], closes[-2] - closes[-3])
        gain = sum(max(0, move) for move in changes)
        loss = sum(max(0, -move) for move in changes)
        rsi = 100 * gain / (gain + loss) if loss else 100
        exit_signal = price >= math.fsum(closes[-5:]) / 5 or rsi >= 55
        if (trend and price >= 100 and price / closes[-127] >= 1.10
                and price / closes[-4] <= 0.94 and rsi <= 12 and not exit_signal):
            turnover = math.fsum(p * v for p, v in zip(closes[-20:], volumes[-20:]))
            if turnover >= 20 * 75_000_000:
                score = 100 * (1 - price / closes[-4]) - rsi
    return dict(close=price, trend=trend if len(closes) >= 200 else None,
                momentum=price / closes[-253] - 1 if len(closes) >= 253 else None,
                score=score, exit=exit_signal)


def select(state, sessions, index, stocks):
    """Monthly names, daily regime, daily pullbacks. sessions ends on execution day."""
    day = sessions[-1]
    eligible = [s for s in stocks.values() if s["trend"] is not None]
    require(eligible and len(index) >= 200, "Insufficient trend history")
    breadth = sum(s["trend"] for s in eligible) / len(eligible)
    window = 200 if state.get("exposure") == 1 else 150
    exposure = 0 if breadth < 0.40 else (1 if above(index, window) else 0.5)
    names = state.get("names", [])
    ranking = [k for k in state.get("ranking", names) if k in stocks]
    rebalance = state.get("month") != day[:7] or not set(names) <= stocks.keys()
    if rebalance:
        ranked = [k for k in stocks if stocks[k]["momentum"] is not None]
        require(len(ranked) >= 15, "Fewer than 15 stocks have 252-session returns")
        ranking = sorted(ranked, key=lambda k: (-stocks[k]["momentum"], k))
        names = ranking[:15]

    entries = {}
    if exposure < 1:
        for key, entry in state.get("entries", {}).items():
            row = stocks.get(key)
            age = sum(entry["day"] <= session < day for session in sessions)
            if row and not row["exit"] and row["close"] > entry["price"] * 0.92 and age < 7:
                entries[key] = entry
        if above(index, 200):
            # No same-open reset of a stop or time exit on a still-oversold name.
            candidates = [k for k, row in stocks.items()
                          if row["score"] is not None and k not in state.get("entries", {})]
            for key in sorted(candidates, key=lambda k: (-stocks[k]["score"], k))[:5 - len(entries)]:
                entries[key] = None
    return dict(day=day, month=day[:7], names=names, ranking=ranking, breadth=breadth, exposure=exposure,
                entries=entries, resize=rebalance or state.get("exposure") != exposure)


def combined(state):
    book = dict(state.get("momentum", {}))
    for key, units in state.get("pullback", {}).items():
        book[key] = book.get(key, 0) + units
    return book


def momentum_units(ranking, prices, capital):
    """Keep the highest ranked affordable names, reserving one share per slot."""
    if not capital:
        return {}
    ceiling = capital / 10
    target = capital / 15
    selected = {}
    for key in ranking:
        price = Decimal(str(prices[key]))
        require(price.is_finite() and price > 0, f"Invalid price for {key}")
        if price > ceiling:
            continue
        selected[key] = price
        if sum(selected.values()) > capital:
            # Discard the costliest minimum, lower rank first on ties.
            del selected[max(reversed(selected), key=selected.get)]
        if len(selected) == 15:
            break
    if not selected:
        return {}

    # Set aside the expensive single shares first. Divide the rest evenly
    # without inflating the target if fewer than 15 stocks are affordable.
    remaining = capital
    units = {}
    for key in sorted(selected, key=selected.get, reverse=True):
        share = min(target, remaining / (len(selected) - len(units)))
        price = selected[key]
        units[key] = max(1, int(share // price))
        remaining -= units[key] * price
    # Spend residual cash only when a whole extra share improves the fit.
    def improvement(key):
        price = selected[key]
        return 2 * (target - units[key] * price) - price

    for key in sorted(selected, key=improvement, reverse=True):
        price = selected[key]
        if improvement(key) > 0 and (units[key] + 1) * price <= ceiling and price <= remaining:
            units[key] += 1
            remaining -= price
    require(remaining >= 0, "Momentum allocation exceeded")
    return {k: units[k] for k in selected}


def needs_resize(state, selection, prices, capital):
    amounts = [Decimal(str(prices[k])) * n for k, n in state.get("momentum", {}).items()]
    # Do not churn every momentum holding on a small gain between monthly
    # selections. Its marked value still reduces cash available to pullbacks.
    return selection["resize"] or any(amount > capital / 10 for amount in amounts)


def allocate(state, selection, prices, budget):
    """Size each sleeve once, then net same-symbol quantities before execution."""
    require(positive(budget), "Set budget_inr to this setup's positive allocation")
    exposure = selection["exposure"]
    day = selection["day"]
    momentum = dict(state.get("momentum", {}))
    capital = Decimal(str(budget)) * Decimal(str(exposure))
    resize = needs_resize(state, selection, prices, capital)
    if resize:
        momentum = momentum_units(selection.get("ranking", selection["names"]), prices, capital)

    # A skipped momentum slot cannot enlarge the pullback risk budget.
    marked = sum(Decimal(str(prices[k])) * n for k, n in momentum.items())
    available = max(Decimal(0), Decimal(str(budget)) - max(capital, marked))
    slot = available / 5
    pullback, entries = {}, {}
    # Reserve retained positions first, irrespective of the JSON key order.
    for key, prior in selection["entries"].items():
        if prior and not resize:
            units = state["pullback"][key]
            pullback[key], entries[key] = units, prior
            available -= units * Decimal(str(prices[key]))
    for key, prior in selection["entries"].items():
        if key in entries or available <= 0:
            continue
        price = Decimal(str(prices[key]))
        units = int(min(slot, available) // price)
        if units:
            pullback[key] = units
            entries[key] = prior or dict(day=day, price=prices[key])
            available -= units * price

    result = dict(selection, momentum=momentum, pullback=pullback, entries=entries)
    if exposure:
        result["names"] = list(momentum)
    book = combined(result)
    # Appreciation alone is not a cash inflow or a reason to trade.
    old = combined(state)
    if any(n > old.get(k, 0) for k, n in book.items()):
        require(math.fsum(n * prices[k] for k, n in book.items()) <= budget + 1e-7,
                "Portfolio exceeds allocation")
    result["marks"] = {k: prices[k] for k in book}
    # Reference-price attribution only. Actual broker P&L belongs to the platform.
    for sleeve in ("momentum", "pullback"):
        change = math.fsum(n * (prices[k] - state["marks"][k])
                           for k, n in state.get(sleeve, {}).items())
        result[sleeve + "_gross_inr"] = state.get(sleeve + "_gross_inr", 0) + change
    return result


def weights_for(book, prices, budget):
    """Encode whole units without floating-point undershoot at the compiler floor."""
    weights = {}
    for key, units in book.items():
        price = prices[key]
        weight = units * price / budget
        for _ in range(4):
            if int(weight * budget / price) >= units:
                break
            weight = math.nextafter(weight, math.inf)
        require(int(weight * budget / price) == units, f"Cannot encode whole shares for {key}")
        weights[key] = weight
    return weights


def daily_series(client, token, dates):
    # The worker calendar and storage must both see the same IST date range.
    data = client.get_historical_candles(
        token, timeframe="day", from_date=dates[0] + "T00:00:00+05:30",
        to_date=dates[-1] + "T23:59:59+05:30", ingest=False,
    )
    require(data.get("last_candle_final") is True and data.get("instrument_token") == token,
            f"Unfinished or mismatched history for {token}")
    rows = data["candles"]
    allowed = set(dates)
    actual, closes, volumes = [], [], []
    for row in rows:
        ts = datetime.fromisoformat(row.get("ts") or row["timestamp"])
        require(ts.tzinfo is not None, f"Missing time zone for {token}")
        day = ts.astimezone(IST).date().isoformat()
        if day not in allowed:
            continue
        require(positive(row["close"]), f"Invalid daily bar for {token}")
        actual.append(day)
        closes.append(row["close"])
        volume = row.get("volume") or 0
        require(volume == 0 or positive(volume), f"Invalid volume for {token}")
        volumes.append(volume)
    # New listings can lack a prefix. Never bridge a gap or use an old close.
    require(actual and actual == dates[-len(actual):], f"Stale, repeated or missing bars for {token}")
    return closes, volumes


def read_signals(ctx, tokens, state, day):
    start = (date.fromisoformat(day) - timedelta(days=410)).isoformat()
    calendar = ctx.client.get_market_calendar(start, day, exchange="NSE", segment="CM")
    sessions = [r["session_date"] for r in calendar["sessions"]
                if r["verified"] and r["session_type"] in ("REGULAR", "SPECIAL")]
    require(len(sessions) >= 254 and sessions == sorted(set(sessions)) and sessions[-1] == day,
            "Incomplete NSE calendar")
    dates = sessions[-254:-1]
    resolved = ctx.client.resolve_ticker("NSE:NIFTY 500")
    ticker = resolved.get("instrument") or resolved
    index, _ = daily_series(ctx.client, ticker["instrument_token"], dates)
    require(len(index) == 253, "Incomplete NIFTY 500 history")

    def read(key):
        closes, volumes = daily_series(ctx.client, tokens[key], dates)
        require(len(closes) >= 5 or key not in state.get("entries", {}),
                f"Insufficient exit history for {key}")
        return key, stock_signal(closes, volumes)

    stocks = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for key, row in pool.map(read, sorted(tokens)):
            stocks[key] = row
            if len(stocks) % 100 == 0:
                ctx.progress(f"Checked {len(stocks)}/500 daily histories")
    return select(state, sessions, index, stocks), stocks


def roster(client, day):
    data = client.get_index_constituents("Nifty500")
    members = data["members"]
    tokens = {"NSE:" + r["tradingsymbol"]: r["instrument_token"] for r in members}
    require(data["source_list"] == "Nifty500" and data["complete"] is True and data.get("checksum")
            and datetime.fromisoformat(data["source_as_of"]).astimezone(IST).date().isoformat() == day
            and len(tokens) == len(members) == len(set(tokens.values())) == 500
            and all(r["exchange"] == "NSE" and type(r["instrument_token"]) is int
                    and r["instrument_token"] > 0 for r in members), "Stale or incomplete NIFTY 500")
    return tokens, data["checksum"]


def pin(client, name, tokens):
    resolved = client.resolve_universe(name)
    listing = client.universe_revisions(name, limit=1)
    row = listing["revisions"][0]
    require(resolved["kind"] == "index" and not resolved["rejected"]
            and resolved["universe_id"] == listing["universe_id"]
            and resolved["revision"] == row["revision"] and row["revision_id"]
            and sorted(resolved["members"]) == sorted(row["members"]) == sorted(tokens),
            "Universe revision differs from today's constituents")
    return row["revision_id"]


def settled(ctx, checkpoint):
    work = ctx.ready_book()
    require(work is not None and not work["option_runs"], "Unknown ownership or pending work")
    book, identities = {}, {}
    for row in work["positions"]:
        key = f"{row['exchange']}:{row['tradingsymbol']}"
        n = row["net_quantity"]
        require(row["identity_kind"] == "canonical" and row["exchange"] == "NSE"
                and row["product"] == "CNC" and key not in book and not row.get("unresolved_reason")
                and type(n) is int and n > 0, f"Ambiguous holding {key}")
        book[key], identities[key] = n, row["instrument_token"]
    # Decisions commit before dispatch. A refused/unfilled order does not
    # start a holding period. A partial or unexplained fill needs reconciliation.
    for state in ([checkpoint["target"], checkpoint["before"]] if checkpoint else [{}]):
        if book == combined(state) and identities == state.get("tokens", {}):
            return state
    raise ValueError("Actual holdings differ from both snapshots. Reconcile before rebalancing.")


def sizing_age(ctx):
    limit = ctx.params.get("sizing_quote_age_s", MAX_SIZING_AGE_S)
    require(type(limit) is int and 1 <= limit <= MAX_SIZING_AGE_S,
            "sizing_quote_age_s must be between 1 and 180")
    return limit


def marks(ctx, tokens, *, max_age=None):
    if not tokens:
        return {}, None
    limit = sizing_age(ctx) if max_age is None else max_age
    for attempt in range(3):
        if attempt:
            time.sleep(2)
        batch = ctx.quotes(sorted(tokens))
        now = datetime.now(IST)
        prices, stamps, stale = {}, [], set()
        for quote in batch["quotes"]:
            key = quote["symbol"]
            price = quote["last_price"]
            require(key in tokens and key not in prices and quote["instrument_token"] == tokens[key]
                    and key == "NSE:" + quote["tradingsymbol"] and quote["exchange"] == "NSE"
                    and quote["instrument_type"] == "EQ" and positive(price),
                    f"Invalid or mismatched price for {key}")
            prices[key] = price
            # A recent response can carry an older exchange packet. Never
            # override a stale feed flag, even for slow portfolio decisions.
            if quote.get("is_stale") is not False:
                stale.add(key)
            for field in ("received_at", "exchange_timestamp"):
                try:
                    stamp = datetime.fromisoformat(quote[field])
                    age = (now - stamp).total_seconds()
                except (KeyError, TypeError, ValueError):
                    stale.add(key)
                    continue
                if not 0 <= age <= limit or stamp.astimezone(IST).date() != now.date():
                    stale.add(key)
                stamps.append(stamp)
        stale.update(tokens.keys() - prices.keys())
        if not stale and not batch["missing"]:
            return prices, min(stamps).isoformat()
        reason = f"Incomplete or stale quotes ({limit}s): {sorted(stale) or batch['missing']}"
        print(reason)
    raise ValueError(reason)


def snapshot(ctx, state, day):
    tokens, checksum = roster(ctx.client, day)
    owned = state.get("tokens", {})
    require(all(tokens.get(k, token) == token for k, token in owned.items()),
            "Held symbol changed instrument identity")
    removed = sorted(owned.keys() - tokens.keys())
    if removed:
        # Today's revision cannot express a sale outside its membership.
        # Reduce one removed coordinate, then await a settled book before buys.
        key = removed[0]
        prices, stamp = marks(ctx, owned)
        return dict(day=day, checksum=checksum, removed=key, prices=prices, stamp=stamp)

    choice, stocks = read_signals(ctx, tokens, state, day)
    revision = pin(ctx.client, ctx.params["universe"], tokens)
    require(roster(ctx.client, day) == (tokens, checksum), "Roster changed during evaluation")
    active = set(owned) | set(choice["entries"])
    capital = Decimal(str(ctx.params["budget_inr"])) * Decimal(str(choice["exposure"]))
    if capital and choice["resize"]:
        active.update(choice["ranking"][:15])
    fresh, stamp = marks(ctx, {k: tokens[k] for k in active})
    if capital and needs_resize(state, choice, fresh, capital):
        # Only quote deeper ranks when a whole-share minimum displaces a pick.
        for start in range(0, len(choice["ranking"]), 15):
            prefix = choice["ranking"][:start + 15]
            missing = set(prefix) - fresh.keys()
            if missing:
                extra, seen = marks(ctx, {k: tokens[k] for k in missing})
                fresh.update(extra)
                stamp = min(stamp, seen) if stamp else seen
            if len(momentum_units(prefix, fresh, capital)) == 15:
                break
    # Inactive, unheld zero targets cannot trade. Use the final close for these.
    prices = {key: fresh.get(key, row["close"]) for key, row in stocks.items()}
    return dict(day=day, checksum=checksum, revision=revision, selection=choice,
                tokens={k: tokens[k] for k in fresh}, prices=prices, stamp=stamp,
                budget=ctx.params["budget_inr"])


def decide(inputs):
    data = inputs["snapshot"]
    # Always close a claimed trigger. A race or late packet must not strand
    # the next session behind an unresolved claim.
    if inputs["revision"] != data["revision_before"]:
        return {"next_state": inputs["state"], "proposal": None}
    if data["stamp"]:
        age = datetime.fromisoformat(inputs["decision_time"]) - datetime.fromisoformat(data["stamp"])
        if not 0 <= age.total_seconds() <= data["sizing_quote_age_s"]:
            return {"next_state": inputs["state"], "proposal": None}
    return data["decision"]


def plan(data):
    state, prices = data["before"], data["prices"]
    proposal = None
    if "removed" in data:
        key = data["removed"]
        target = dict(state, day=data["day"], month=None)
        for field in ("momentum", "pullback", "entries", "marks", "tokens"):
            target[field] = {k: v for k, v in state[field].items() if k != key}
        for sleeve in ("momentum", "pullback"):
            target[sleeve + "_gross_inr"] += state[sleeve].get(key, 0) * (prices[key] - state["marks"][key])
        proposal = {"target_kind": "single_instrument", "payload": {
            "instrument_token": state["tokens"][key], "exchange": "NSE", "tradingsymbol": key[4:],
            "product": "CNC", "target_quantity": 0, "reference_price": prices[key],
        }}
    else:
        target = allocate(state, data["selection"], prices, data["budget"])
        book = combined(target)
        target["tokens"] = {k: data["tokens"][k] for k in book}
        if book != combined(state):
            proposal = {"target_kind": "target_weights", "payload": {
                "product": "CNC", "universe_revision_id": data["revision"],
                "capital_basis_inr": data["budget"], "members": sorted(prices),
                "target_weights": weights_for(book, prices, data["budget"]), "reference_prices": prices,
            }}
    return {"next_state": {"before": state, "target": target, "day": data["day"]}, "proposal": proposal}


def check_buys(ctx, state, target, budget):
    """Check the frozen share counts again before asking for execution."""
    old, book = combined(state), combined(target)
    if not any(n > old.get(k, 0) for k, n in book.items()):
        return
    prices, _ = marks(ctx, target["tokens"], max_age=min(sizing_age(ctx), REQUEST_QUOTE_AGE_S))
    cost = math.fsum(n * prices[k] for k, n in book.items())
    require(cost <= budget + 1e-7, f"Updated portfolio cost {cost:.2f} exceeds allocation")
    ceiling = budget * target["exposure"] / 10
    for key, units in target["momentum"].items():
        require(units * prices[key] <= ceiling + 1e-7, f"Updated {key} exceeds momentum cap")
    print(f"Checked portfolio at current quotes: INR {cost:.2f} of {budget:.2f}")


def report_target(ctx, result, data, state, target, reason=None, *, held=False):
    """Optional owner display. Nothing here changes the frozen decision or requests."""
    try:
        if not hasattr(ctx, "report"):
            return
        metrics = {"Session": data["day"], "Oldest sizing quote": data["stamp"]}
        if held:
            ctx.report("Portfolio decision", decision_id=result["evaluation_id"],
                       summary=reason, metrics=metrics)
            return
        if not reason:
            reason = ("Index removal. Reduce the removed stock first." if "removed" in data
                      else "Ranking refreshed or momentum allocation changed." if data["selection"]["resize"]
                      else "Momentum concentration limit or pullback change.")
        old, book = combined(state), combined(target)
        prices, skips = data["prices"], {}
        if "removed" not in data:
            capital = Decimal(str(data["budget"])) * Decimal(str(target["exposure"]))
            metrics.update({"Breadth": f"{target['breadth']:.2%}",
                            "Index average": f"{200 if state.get('exposure') == 1 else 150} sessions",
                            "Momentum allocation": f"{target['exposure']:.0%}"})
            if capital and needs_resize(state, data["selection"], prices, capital):
                for key in target["ranking"][:15]:
                    if key not in target["momentum"]:
                        skips[key] = ("Above 10% cap" if Decimal(str(prices[key])) > capital / 10
                                      else "Minimum shares exceed budget")
            for key in data["selection"]["entries"].keys() - target["pullback"].keys():
                skips[key] = "Above pullback slot"
            cost = math.fsum(prices[k] * n for k, n in book.items())
            metrics["Est. unused allocation (INR)"] = round(max(0, data["budget"] - cost), 2)
        rows = []
        for key in sorted(old.keys() | book.keys() | skips.keys()):
            before, after = old.get(key, 0), book.get(key, 0)
            source = " + ".join(label for name, label in (("momentum", "Momentum"), ("pullback", "Pullback"))
                                if key in target[name])
            rows.append({"Stock": key, "Held": before, "Target": after, "Change": after - before,
                         "Source": source or ("Exit" if before else "Skipped"),
                         "Skip reason": skips.get(key)})
        rows.sort(key=lambda row: (row["Change"] == 0, not row["Skip reason"]))
        summary = reason + " Held at decision time. Targets use sizing quotes and exclude fees."
        if len(rows) > 25:
            summary += f" Showing 25 of {len(rows)} stocks, changes first."
        ctx.report("Portfolio decision", decision_id=result["evaluation_id"],
                   summary=summary, metrics=metrics, rows=rows[:25])
    except Exception:
        print("Portfolio report unavailable. Check the decision and execution records.")


def main(ctx):
    require(ctx.session is not None, "Use a dedicated NSE market-session setup")
    require(positive(ctx.params["budget_inr"]), "Expected a positive portfolio allocation")
    limit = sizing_age(ctx)
    day = ctx.session.date
    checkpoint = decisions.checkpoint(ctx)
    require(not checkpoint.get("pending_trigger"), "Resolve the pending decision first")
    saved = checkpoint["state"]
    if saved.get("day") == day:
        print("Already evaluated this session. Check the original request.")
        return 0
    require(not saved or saved["day"] < day, "Invalid checkpoint date")
    state = settled(ctx, saved)
    if state:
        momentum = state["momentum_gross_inr"]
        pullback = state["pullback_gross_inr"]
        print(f"Through {state['day']} gross reference P&L (INR): momentum {momentum:.2f}, "
              f"pullback {pullback:.2f}, total {momentum + pullback:.2f}. Excludes fees and fill differences.")
    data = snapshot(ctx, state, day)
    output = plan(dict(data, before=state))
    target = output["next_state"]["target"]
    print(f"{day} target: {len(target['momentum'])} momentum, {len(target['pullback'])} pullbacks, "
          f"{len(combined(target))} distinct stocks. Breadth {target['breadth']:.1%}.")
    require(ctx.session.market_open() and settled(ctx, saved) == state, "Session or holdings changed")
    frozen = dict(revision_before=checkpoint["revision"], checksum=data["checksum"],
                  stamp=data["stamp"], sizing_quote_age_s=limit, decision=output)
    # Validating the full 500-member universe can exceed the usual 10s.
    # Wait for this one submission, without resending it or extending quote age.
    config = ctx.client.config
    ctx.client.config = replace(config, timeout=45)
    try:
        result = decisions.decide(ctx, trigger_key="dual:" + day, snapshot=frozen,
                                  watermark={"slot": 0}, callback=decide)
    finally:
        ctx.client.config = config
    if result["status"] == "noop":
        if output["proposal"]:
            reason = "Held because quotes expired or the decision revision changed."
            print(reason)
            report_target(ctx, result, data, state, target, reason, held=True)
            return 1
        print("No net change to the portfolio.")
        report_target(ctx, result, data, state, target, "No net change to the portfolio.")
        return 0
    receipt = result.get("proposal_result") or {}
    if result["status"] != "delivered" or receipt.get("status") != "validated":
        print("No execution requested", receipt.get("refusal") or result["status"])
        if result["status"] == "delivered":
            report_target(ctx, result, data, state, target, "Proposal did not validate. No execution requested.")
        return 1
    check_buys(ctx, state, target, data["budget"])
    require(ctx.session.market_open() and settled(ctx, saved) == state, "Session or holdings changed")
    request = ctx.request_decision_execution(result)
    report_target(ctx, result, data, state, target)
    return ctx.report_execution(request)
