import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "examples" / "hosted_platform"))

from research_nifty500 import research_nifty500, stage  # noqa: E402

DAYS = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(258)]


def market(gap=0.999):
    """Six rising names, ten falling (breadth below 40%), and one sharp S00 pullback."""
    rows = []
    for j in range(16):
        close = 200.0
        for i, day in enumerate(DAYS):
            previous = close
            if j == 0 and i in (253, 254):
                close *= 0.965
            elif not (j == 0 and i > 254):
                close *= 1.002 if j < 6 else 0.999
            opening = previous * gap if j == 0 and i == 255 else previous
            rows.append(dict(session=day, symbol=f"S{j:02d}", open=opening, close=close, volume=1e8))
    return rows, {day: 1000.0 + i for i, day in enumerate(DAYS)}


def orders(result):
    return [dict(order, session=record["session"])
            for record in result["timeline"] for order in record["orders"]]


def test_pullback_observed_at_close_fills_at_next_open():
    rows, benchmark = market()
    output = research_nifty500(rows, benchmark)
    json.dumps(output, allow_nan=False)
    assert output["stopped"] == {}
    assert orders(output["results"]["momentum"]) == []
    entry = orders(output["results"]["pullbacks"])[0]
    observed = next(r for r in rows if r["symbol"] == "S00" and r["session"] == DAYS[254])
    assert (entry["decided_on"], entry["session"]) == (DAYS[254], DAYS[255])
    assert entry["price"] == pytest.approx(observed["close"] * 0.999)
    assert entry["requested"] == int(19600 // observed["close"])
    assert output["benchmark"]["total_return"] == pytest.approx(1257 / 1252 - 1)


def test_unfunded_opening_gap_stops_only_affected_variants():
    output = research_nifty500(*market(gap=10))
    assert set(output["results"]) == {"momentum"}
    assert output["stopped"]["pullbacks"]["session"] == DAYS[255]
    assert output["stopped"]["combined"]["actual"] != output["stopped"]["combined"]["expected"]


def test_future_prices_do_not_change_earlier_decisions():
    rows, benchmark = market()
    changed = [dict(r, close=r["close"] * 2) if r["session"] == DAYS[-1] else r for r in rows]
    one = research_nifty500(rows, benchmark)["results"]["combined"]["timeline"]
    two = research_nifty500(changed, benchmark)["results"]["combined"]["timeline"]
    assert [r["targets"] for r in one[:-1]] == [r["targets"] for r in two[:-1]]


def test_buys_needing_sale_proceeds_wait():
    prices = {"A": 100, "B": 100}
    assert stage({"A": 10}, {"B": 10}, prices, 20, 0.02) == ({"A": 0}, {"B": 10})
    assert stage({"A": 10}, {"B": 1}, prices, 200, 0.02) == ({"A": 0, "B": 1}, None)


def test_insufficient_warmup_is_rejected():
    with pytest.raises(ValueError, match="more than 253"):
        research_nifty500([], {day: 1.0 for day in DAYS[:253]})
