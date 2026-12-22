"""Local research smoke test. Needs pandas + pyarrow and quant-ml-india's Nifty500 cache.

The cache contains today's universe applied to history. There is no broker,
point-in-time membership, cash settlement, slippage or fill simulation here.
"""
import argparse
from collections import Counter
from pathlib import Path

import pandas as pd

from nifty500_dual_engine import allocate, combined, select, stock_signal, weights_for


def replay(root, initial):
    raw = pd.read_parquet(root / "raw/cash_prices.parquet",
                          columns=["date", "tradingsymbol", "open", "close", "volume"])
    stocks = raw[raw.tradingsymbol != "NIFTY 500"].drop_duplicates()
    index = pd.read_parquet(root / "derived/index_levels.parquet").set_index("date").index_close.sort_index()
    # Earlier special sessions in the archive have as few as four stocks.
    start = index.index.searchsorted(index.index[-1] - pd.DateOffset(years=5))
    index = index.iloc[start - 253:]
    # pivot refuses conflicting duplicate bars. Never carry a missing price forward.
    frames = {col: stocks.pivot(index="date", columns="tradingsymbol", values=col).reindex(index.index)
              for col in ("open", "close", "volume")}
    days = index.index.strftime("%Y-%m-%d").tolist()
    closes, volumes = {}, {}
    levels = index.tolist()
    symbols = frames["close"].columns.tolist()
    data = {col: frame.to_numpy().tolist() for col, frame in frames.items()}
    counts = Counter()
    cash, state = initial, {}
    for i in range(1, len(days)):
        prices, signals = {}, {}
        for j, key in enumerate(symbols):
            close = data["close"][i - 1][j]
            if not close > 0:
                closes.pop(key, None)
                volumes.pop(key, None)
                continue
            series = closes.setdefault(key, [])
            series.append(close)
            volume = volumes.setdefault(key, [])
            volume.append(data["volume"][i - 1][j])
            price = data["open"][i][j]
            if i >= 253:
                signals[key] = stock_signal(series, volume)
                if price > 0:
                    prices[key] = price
        if i < 253:
            continue
        old = combined(state)
        choice = select(state, days[i-253:i+1], levels[i-253:i], signals)
        needed = old.keys() | choice["entries"].keys()
        if choice["exposure"]:
            needed.update(choice["names"])
        if not needed <= prices.keys():
            counts["skipped_missing_open_or_close"] += 1
            continue
        equity = cash + sum(prices[k] * n for k, n in old.items())
        # Leave room for 10 bps each way even on a full rotation.
        basis = min(initial, equity / 1.002)
        target = allocate(state, choice, prices, basis)
        new = combined(target)
        weights_for(new, prices, basis)
        sells = sum(max(n - new.get(k, 0), 0) * prices[k] for k, n in old.items())
        buys = sum(max(n - old.get(k, 0), 0) * prices[k] for k, n in new.items())
        cash += sells * 0.999 - buys * 1.001
        if cash < -0.00001:
            raise ValueError(f"Unfunded buy on {days[i]}")
        counts["sessions"] += 1
        counts["both_active"] += bool(target["momentum"] and target["pullback"])
        counts["shared_symbol"] += bool(target["momentum"].keys() & target["pullback"].keys())
        counts["pullback_only"] += bool(not target["momentum"] and target["pullback"])
        counts["handoff_to_full_momentum"] += bool(state.get("pullback") and choice["exposure"] == 1)
        counts["traded"] += bool(buys or sells)
        state = target
    print(days[253], "through", days[-1], dict(counts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--capital", type=float, required=True)
    args = parser.parse_args()
    replay(args.root, args.capital)
