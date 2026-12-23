import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "examples" / "research"))

from compare_portfolio import compare, main, universe_digest  # noqa: E402

from kite_algo_worker.research import load_data  # noqa: E402
from kite_algo_worker.research.runner import backtest  # noqa: E402

CUTOFF = "2026-01-01"
MAPPING = {"adjustment": "split adjusted"}
CSV = (
    "session,symbol,open,close\n"
    "2026-01-01,A,100,100\n2026-01-01,B,50,50\n"
    "2026-01-02,A,101,102\n2026-01-02,B,50,50\n"
)


def targets(inputs):
    inputs["state"].update(ranking=["A", "B"], allocation={"A": 0.5})
    return {"A": 10}


@pytest.fixture
def case(tmp_path):
    path = tmp_path / "bars.csv"
    path.write_text(CSV)
    bars, coverage = load_data(path, mapping=MAPPING)
    result = backtest(bars, targets, fees={"buy_bps": 10}, metadata={"strategy_version": "sha256:v1"})
    export = dict(
        format="portfolio-decision/1", strategy_version="sha256:v1", cutoff=CUTOFF,
        price_basis="split adjusted", universe_digest=universe_digest(["NSE:B", "NSE:A"]),
        rows=[
            dict(symbol="NSE:A", close=100, rank=1, target_weight=0.5, target_quantity=10,
                 side="BUY", filled_quantity=10, fill_price=101, fee=1.01),
            dict(symbol="NSE:B", close=50, rank=2),
        ],
    )
    return export, result, bars, coverage


def changed(case, **row):
    export = deepcopy(case[0])
    export["rows"][0].update(row)
    return compare(export, *case[1:])


def test_identical_decision_has_no_divergence(case):
    output = compare(*case)
    assert set(output["preconditions"].values()) == {"match"}
    assert {s["status"] for s in output["stages"]} == {"match"}
    assert output["first_divergence"] == "none"


@pytest.mark.parametrize("row, stage", [
    (dict(close=99, fee=9), "closes"),
    (dict(rank=2), "ranking"),
    (dict(target_weight=0.4), "allocation"),
    (dict(target_quantity=9, filled_quantity=9), "rounding"),
    (dict(fill_price=103), "fills"),
    (dict(fee=2), "fees"),
])
def test_reports_the_earliest_differing_stage(case, row, stage):
    assert changed(case, **row)["first_divergence"] == stage


def test_missing_evidence_stays_unknown_and_keeps_a_later_lead(case):
    export = deepcopy(case[0])
    export["universe_digest"] = None
    export["rows"][0]["fee"] = 2
    output = compare(export, *case[1:])
    assert output["first_divergence"] == "unknown"
    assert output["first_observed_difference"] == "fees"

    export = deepcopy(case[0])
    del export["rows"][0]["target_quantity"]
    export["rows"][1]["target_quantity"] = 0
    assert compare(export, *case[1:])["first_divergence"] == "unknown"  # A is unlisted, not equal

    for name in ("strategy_version", "price_basis", "cutoff"):
        output = compare(dict(case[0], **{name: None}), *case[1:])
        assert output["preconditions"][name] == "unknown"
        assert output["first_divergence"] == "unknown"


@pytest.mark.parametrize("name, value", [
    ("strategy_version", "sha256:v2"), ("price_basis", "raw"), ("cutoff", "2025-12-31"),
])
def test_different_preconditions_are_not_compared(case, name, value):
    output = compare(dict(case[0], **{name: value}), *case[1:])
    assert output["preconditions"][name] == "differs"
    assert output["first_divergence"] == "not_comparable"
    assert output["stages"] == []


def test_other_bars_are_refused(case):
    export, result, bars, coverage = case
    other = [dict(bars[0], close=1), *bars[1:]]
    with pytest.raises(ValueError, match="not the bars"):
        compare(export, result, other, coverage)


def test_command_reads_local_files(case, tmp_path, capsys):
    export, result, _, _ = case
    for name, value in (("decision", export), ("result", result), ("mapping", MAPPING)):
        (tmp_path / f"{name}.json").write_text(json.dumps(value))
    assert main([str(tmp_path / "decision.json"), "--bars", str(tmp_path / "bars.csv"),
                 "--mapping", str(tmp_path / "mapping.json"), "--result", str(tmp_path / "result.json")]) == 0
    assert json.loads(capsys.readouterr().out)["first_divergence"] == "none"
