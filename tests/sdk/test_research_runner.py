import json

import pytest

from kite_algo_worker.research.experiments import grid_search, walk_forward
from kite_algo_worker.research.results import compare, first_divergence
from kite_algo_worker.research.runner import backtest


def bars(prices, symbol="ETF"):
    return [dict(session=f"2026-01-{i:02d}", symbol=symbol, open=o, close=c)
            for i, (o, c) in enumerate(prices, 1)]


ROWS = bars([(100, 100), (110, 120), (120, 130), (130, 140)])


def buy_one(inputs):
    return {"ETF": inputs["snapshot"]["input"]["params"].get("quantity", 1)}


def test_fills_next_open_without_lookahead():
    result = backtest(ROWS, buy_one, capital=1000)
    assert result["timeline"][0]["orders"] == []
    assert result["timeline"][1]["orders"][0]["price"] == 110
    assert result["gross_only"] and result["metrics"]["net_return"] is None
    changed = backtest(ROWS[:-1] + bars([(1, 1)] * 4)[-1:], buy_one, capital=1000)
    assert changed["timeline"][:3] == result["timeline"][:3]
    json.dumps(result, allow_nan=False)
    assert backtest(ROWS, buy_one, capital=1000) == result


def test_fee_changes_net_by_exactly_the_fee():
    free = backtest(ROWS, buy_one, capital=1000, fees={"buy_fixed": 0})
    paid = backtest(ROWS, buy_one, capital=1000, fees={"buy_fixed": 7})
    assert free["metrics"]["final_equity"] - paid["metrics"]["final_equity"] == pytest.approx(7)
    assert paid["metrics"]["gross_return"] == pytest.approx(free["metrics"]["net_return"])
    with pytest.raises(ValueError, match="No fee schedule covers"):
        backtest(ROWS, buy_one, fees={"buy_bps": 1, "effective_from": "2026-02-01"})


@pytest.mark.parametrize("reuse, filled", [(False, 0), (True, 1)])
def test_sale_proceeds_do_not_fund_same_bar_buys(reuse, filled):
    rows = bars([(100, 100)] * 3, "A") + bars([(100, 100)] * 3, "B")

    def switch(inputs):
        return {"B": 1, "A": 0}

    result = backtest(rows, switch, capital=0, initial_holdings={"A": 1}, reuse_sale_proceeds=reuse)
    assert result["timeline"][1]["orders"][1]["filled"] == filled
    if not reuse:
        assert result["timeline"][2]["holdings"] == {"B": 1}


def test_missing_bar_refuses_sale():
    rows = bars([(100, 100)] * 2, "A") + bars([(100, 100)], "B")
    result = backtest(rows, lambda inputs: {"B": 0}, initial_holdings={"B": 1})
    assert result["timeline"][1]["orders"][0]["reason"] == "no_bar"
    assert result["timeline"][1]["stale"] == ["B"]


def test_divergence_and_comparison():
    one = backtest(ROWS, buy_one, capital=1000)
    two = backtest(ROWS, buy_one, capital=1000, params={"quantity": 2})
    difference = first_divergence(one, two)
    assert difference["config_differences"] == ["params"]
    assert difference["first_divergence"]["stage"] == "target"
    assert compare({"one": one, "two": two})["same_data"]
    with pytest.raises(ValueError, match="fee schedule"):
        compare({"one": one}, require_net=True)


def test_experiments_record_every_trial():
    grid = {"quantity": [1, 2]}
    assert grid_search(ROWS, buy_one, grid, capital=1000)["trial_count"] == 2
    walked = walk_forward(ROWS, buy_one, grid, train=2, test=2, capital=1000,
                          used_holdouts=[("2026-01-04", "2026-01-04")])
    assert walked["trial_count"] == 3 and walked["contaminated"]
    with pytest.raises(ValueError, match="max_trials"):
        grid_search(ROWS, buy_one, grid, max_trials=1)


@pytest.mark.parametrize("rows", [[], ROWS + ROWS[:1], [{**ROWS[0], "close": float("nan")}]])
def test_bad_rows_are_rejected(rows):
    with pytest.raises(ValueError):
        backtest(rows, buy_one)


def test_cli_study_uses_confirmed_closes_and_pins_the_file(tmp_path):
    import hashlib
    from kite_algo_worker.cli import backtest_file, init_project, validate_file

    init_project("etf", tmp_path)
    source = tmp_path / "strategy.py"
    data = tmp_path / "bars.csv"
    data.write_text("session,symbol,open,close\n"
                    "2026-12-16,NSE:NIFTYBEES,101,100\n"
                    "2026-12-17,NSE:NIFTYBEES,102,110\n"
                    "2026-12-18,NSE:NIFTYBEES,111,120\n")
    assert validate_file(source, data=data)["data"]["identity"]["rows"] == 3
    result = backtest_file(source, data, params={"window": 2})
    assert result["timeline"][1]["orders"] == []
    assert result["timeline"][2]["orders"][0]["price"] == 111
    assert result["reproducibility"]["targets_digest"] == hashlib.sha256(source.read_bytes()).hexdigest()
