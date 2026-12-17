"""Generate and replay one synthetic practice recipe without credentials."""

import argparse
import hashlib
import json
from pathlib import Path

from kite_algo_worker.practice import Recorder, run_practice, run_replay


RECIPES = ("opening_range", "interval_vwap", "spread", "monthly_etf", "event_rebalance")
SOURCE = Path(__file__).with_name("recipes.py")
DAY = "2025-10-06"


def at(clock):
    return f"{DAY}T{clock}+05:30"


def contract(key, token, *, option=None, product="CNC"):
    exchange = "NFO" if option else "NSE"
    row = dict(contract_id=key, exchange=exchange, tradingsymbol=key, instrument_token=token, lot_size=1,
               product=product, catalog_at=at("08:00:00"), valid_from=at("09:00:00"), valid_through=at("15:30:00"))
    if option:
        row.update(instrument_type="CE", expiry="2025-10-09", strike=option, underlying="NIFTY")
    if product == "CNC":
        row.update(sell_authorized=True, sell_from=at("09:15:00"))
    return row


def quote(key, clock, price, *, size=20):
    return dict(type="quote", contract_id=key, observed_at=at(clock), available_at=at(clock), last_price=price,
                bid=str(price - 1), ask=str(price + 1), bid_size=size, ask_size=size)


def bar(start, close):
    return dict(type="bar", contract_id="DEMOETF", interval="5minute", ts=at(start), observed_at=at(close),
                available_at=at(close), open=100, high=101, low=99, close=100, volume=200, is_complete=True)


def evaluate(key, clock, release):
    return dict(type="evaluate", available_at=at(clock), evaluation_id=key, evaluation_kind="run_now", release=release)


def fixture(recipe):
    header = dict(source_sha256=hashlib.sha256(SOURCE.read_bytes()).hexdigest(), source="synthetic_demo", seed=7,
                  starting_cash="5000", fee_bps="2", slippage_bps="1", latency_jitter_ms=5,
                  contracts=[contract("DEMOETF", 1)], params={"recipe": recipe, "quantity": 2,
                  "instrument": "NSE:DEMOETF", "product": "CNC"})
    if recipe == "spread":
        header["contracts"] = [contract("HEDGE", 2, option="25100", product="NRML"),
                               contract("SHORT", 3, option="25000", product="NRML")]
        header["option_margin_per_unit"] = "500"
        header["params"].update(hedge="NFO:HEDGE", short="NFO:SHORT", underlying="NIFTY",
                                expiry="2025-10-09", structure_id="demo-spread")
        return header, [
            quote("HEDGE", "09:30:00", 20), quote("SHORT", "09:30:00", 45), evaluate("entry", "09:30:00", "entry"),
            quote("HEDGE", "09:30:01", 20), quote("SHORT", "09:30:02", 45),
            quote("HEDGE", "09:30:30", 16), quote("SHORT", "09:30:30", 35),
            evaluate("take-profit", "09:30:30", "take_profit"),
            quote("SHORT", "09:30:31", 35), quote("HEDGE", "09:30:32", 16),
            evaluate("exit", "09:30:33", "exit"), quote("SHORT", "09:30:34", 30), quote("HEDGE", "09:30:35", 15),
        ]
    if recipe == "event_rebalance":
        header["contracts"].append(contract("DEMOBANK", 4))
        members = {"DEMOETF": "NSE:DEMOETF", "DEMOBANK": "NSE:DEMOBANK"}
        header["universe"] = dict(revision="demo-universe", members=members, capital="1000", published_at=at("09:10:00"))
        header["params"].update(members=members, universe_revision_id="demo-universe", weights=dict.fromkeys(members, 0.25))
        return header, [
            quote("DEMOETF", "09:30:00", 100), quote("DEMOBANK", "09:30:00", 100), evaluate("rebalance", "09:30:00", "signal"),
            quote("DEMOBANK", "09:30:01", 100), quote("DEMOETF", "09:30:02", 101),
            evaluate("flatten", "09:30:03", "risk_off"), quote("DEMOBANK", "09:30:04", 101),
            quote("DEMOETF", "09:30:05", 101),
        ]
    if recipe == "monthly_etf":
        header["outcomes"] = {"first-entry": {"reject": True}}
    frames = [bar("09:15:00", "09:20:00"), bar("09:20:00", "09:25:00")] if recipe != "monthly_etf" else []
    if recipe == "monthly_etf":
        frames.extend((quote("DEMOETF", "09:30:00", 102), evaluate("first-entry", "09:30:00", "signal")))
    frames.extend((quote("DEMOETF", "09:30:01", 103), evaluate("entry", "09:30:01", "signal"),
                   quote("DEMOETF", "09:30:02", 103, size=1), evaluate("pending", "09:30:02", "signal"),
                   dict(type="restart", available_at=at("09:30:02")),
                   quote("DEMOETF", "09:30:03", 104), evaluate("no-change", "09:30:03", "signal"),
                   evaluate("exit", "09:30:04", "exit"), quote("DEMOETF", "09:30:05", 105)))
    return header, frames


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recipe", choices=RECIPES)
    parser.add_argument("--record", type=Path)
    args = parser.parse_args()
    header, frames = fixture(args.recipe)
    practice = run_practice(SOURCE, header, frames)
    if args.record:
        with Recorder(args.record, header, max_bytes=64 * 1024) as recorder:
            for frame in frames:
                if not recorder.record(frame):
                    raise RuntimeError("fixture exceeds recording budget")
            if not recorder.record_result(practice):
                raise RuntimeError("practice result exceeds recording budget")
        replay = run_replay(SOURCE, args.record)
        if replay["sha256"] != practice["sha256"]:
            raise RuntimeError("practice and replay diverged")
    print(json.dumps(practice, indent=2))
    return int(practice["coverage"] != "complete")


if __name__ == "__main__":
    raise SystemExit(main())
