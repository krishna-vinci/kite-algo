"""Save strength_scan(input_universe) as a workflow once. Create a screener
universe with source_config={"workflow": "weekly-trend-volume", "top_n": 10}.
Pass its name as universe to a paper setup with data access. Use sectors and
contracts dictionaries keyed by EXCHANGE:SYMBOL. No broker writes.
"""


def strength_scan(universe):
    """Rank daily returns across the universe after weekly trend and volume gates."""
    return {
        "version": 1, "name": "weekly-trend-volume", "session": "nse_equity",
        "universe": {"union": [{"universe": universe}]},
        "stages": [{
            "id": "scan", "type": "filter", "clock": "candle_close", "timeframe": "1d",
            "conditions": {"all": [
                {"field": "weekly_change_pct", "op": "gt", "value": 0},
                {"left": {"indicator": "volume_ratio", "period": 20}, "op": "gt",
                 "right": {"value": 2}},
            ]},
        }],
        "alerts": [],
        "screener": {
            "schedule": {"every": "1d", "at": "session_close"},
            "rank": {"by": {"field": "change_pct"}, "direction": "desc"},
            "top_n": 10, "attachments": [],
        },
    }


def sector_ranking(scan, sectors):
    """Best mean rank among shortlisted names first."""
    if scan.ranked is None:
        return None
    groups = {}
    for rank, key in enumerate(scan.ranked, 1):
        groups.setdefault(sectors[key], []).append(rank)
    means = [(name, sum(scores) / len(scores)) for name, scores in groups.items()]
    return sorted(means, key=lambda item: (item[1], item[0]))


def breakouts(scan, quotes, highs):
    """Fresh live prices above the last completed daily high."""
    if scan.ranked is None:
        return None
    prices = {q["symbol"]: q["last_price"] for q in quotes if q.get("is_stale") is False}
    return [key for key in scan.ranked if highs.get(key) and (prices.get(key) or 0) > highs[key]]


def liquid_options(scan, contracts, quotes, *, max_spread, min_units, iv_history=None):
    """Map underlying keys to resolved contracts. Spread in INR, depth in units."""
    if scan.ranked is None:
        return None
    by_symbol = {q["symbol"]: q for q in quotes}
    results = []
    for key in scan.ranked:
        for symbol in contracts.get(key, []):
            quote = by_symbol.get(symbol, {})
            depth = quote.get("depth") or {}
            if quote.get("is_stale") is not False or not quote.get("depth_available"):
                continue
            if not depth.get("buy") or not depth.get("sell"):
                continue
            bid, ask = depth["buy"][0], depth["sell"][0]
            if (0 < bid["price"] <= ask["price"] <= bid["price"] + max_spread
                    and min(bid["quantity"], ask["quantity"]) >= min_units):
                history = (iv_history or {}).get(symbol)
                results.append({"symbol": symbol, "iv_history": history or None})
    return results


def main(ctx):
    """Paper watchlist. Set universe, sectors and optional contracts."""
    from kite_algo_worker.screening import IST, instant, read_scan

    if ctx.execution_mode != "paper":
        raise ValueError("paper only")
    params = ctx.params
    scan = read_scan(ctx, params["universe"])
    if scan.ranked is None:
        print("Hold", scan.reasons)
        return
    contracts = params.get("contracts", {})
    keys = list(scan.ranked)
    symbols = keys + [symbol for key in keys for symbol in contracts.get(key, [])]
    quotes = ctx.quotes(symbols, mode="full")["quotes"] if symbols else []
    print("Sectors", sector_ranking(scan, params["sectors"]))
    highs = {}
    day = scan.freshness["candle_dates"][0]
    for key in keys:
        for bar in ctx.candles(key, interval="day", lookback=2)["candles"]:
            if bar["is_complete"] and instant(bar["ts"]).astimezone(IST).date().isoformat() == day:
                highs[key] = bar["high"]
    print("Breakouts", breakouts(scan, quotes, highs))
    print("Options", liquid_options(scan, contracts, quotes, max_spread=0.5, min_units=100))
