import json
import subprocess
import sys
from datetime import date, timedelta

import pytest

from backend.assistant.nifty_report import build_nifty_report


def test_importing_nifty_report_does_not_load_indicator_stack():
    # The rest of the test process may already have imported pandas.
    subprocess.run(
        [sys.executable, "-c", (
            "import sys\n"
            "from backend.assistant import nifty_report\n"
            "assert 'kite_algo_worker.indicators' not in sys.modules\n"
            "assert 'pandas' not in sys.modules"
        )],
        check=True,
    )


def _inputs():
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(90)]
    rows = [
        {
            "symbol": f"S{i:02d}",
            "sector": "Banks" if i < 5 else "Other",
            "weight_pct": 8 if i == 0 else 92 / 49,
        }
        for i in range(50)
    ]
    candles = {"NIFTY 50": {day: {"close": 25000} for day in days}}
    candles["NIFTY 50"][days[-1]]["close"] = 25030
    for row in rows:
        candles[row["symbol"]] = {day: {"close": 100, "low": 99} for day in days}
        candles[row["symbol"]][days[-1]]["close"] = 99.95
    candles["S00"][days[-1]]["close"] = 102
    return dict(
        as_of=days[-1],
        sessions=days,
        members={d: rows for d in days},
        candles=candles,
        fundamentals={"S00": {"latest_quarter_net_profit": 4}},
    )


def test_green_index_with_falling_majority_and_unknown_earnings():
    data = _inputs()
    result = build_nifty_report(**data)
    json.dumps(result, allow_nan=False)
    first = result["members"][0]
    assert first["qualified"] is True
    assert first["above_low_60d_pct"] == pytest.approx(100 * (102 / 99 - 1), abs=0.0001)
    assert first["points"] == {"30": 40, "40": 40, "50": 40}
    assert result["members"][1]["qualified"] is None
    assert result["breadth"]["qualified"] == dict(count=1, known=1, weight_pct=8, covered_weight_pct=8)
    assert result["breadth"]["advancing"]["count"] == 1
    assert result["attribution"]["30"]["residual"] == 1.5
    assert result["attribution"]["30"]["status"] == "complete"
    assert result["changes"]["1"]["newly_qualified"] is None


def test_dated_weights_membership_and_calendar_gaps():
    data = _inputs()
    yesterday, today = data["sessions"][-2:]
    data["candles"]["S00"][yesterday]["close"] = 101
    rows = data["members"][yesterday]
    data["members"][yesterday] = [
        dict(rows[0], weight_pct=4),
        *rows[1:-1],
        dict(rows[-1], symbol="REMOVED", weight_pct=4 + 92 / 49),
    ]
    data["candles"]["REMOVED"] = data["candles"]["S49"]
    del data["members"][data["sessions"][-36]]
    result = build_nifty_report(**data)
    assert result["members"][0]["points"]["30"] == pytest.approx(10 + 2000 / 101, abs=0.0001)
    assert result["changes"]["1"]["removed"] == ["REMOVED"]
    assert result["changes"]["1"]["added"] == ["S49"]
    assert result["attribution"]["40"]["status"] == "partial"
    assert result["attribution"]["30"]["status"] == "complete"
    data["members"] = {today: rows}
    assert build_nifty_report(**data)["attribution"]["30"]["covered_sessions"] == 1


def test_split_adjusts_lows_and_points_or_marks_unknown():
    data = _inputs()
    for day in data["sessions"][:-1]:
        data["candles"]["S00"][day] = dict(close=200, low=198, adjustment_factor=0.5)
    first = build_nifty_report(**data)["members"][0]
    assert first["points"]["30"] == 40
    assert first["above_low_40d_pct"] == pytest.approx(100 * (102 / 99 - 1), abs=0.0001)
    for bar in data["candles"]["S00"].values():
        bar.pop("adjustment_factor", None)
    report = build_nifty_report(**data)
    assert report["members"][0]["strong"] is None
    assert report["members"][0]["above_low_40d_pct"] is None
    assert report["attribution"]["50"]["status"] == "partial"
    assert report["members"][0]["points"]["50"] is None


def test_invalid_weights_keep_counts_but_never_rank_partial_points():
    data = _inputs()
    today = data["as_of"]
    rows = data["members"][today]
    data["members"][today] = [dict(rows[0], weight_pct=12), *rows[1:]]
    result = build_nifty_report(**data)
    assert result["breadth"]["advancing"]["count"] == 1
    assert result["breadth"]["advancing"]["weight_pct"] is None
    assert result["attribution"]["30"]["covered_sessions"] == 29
    assert result["attribution"]["30"]["leaders"] == []
    assert result["members"][0]["points"]["30"] is None

    data["members"][today] = [rows[1], *rows[1:]]
    result = build_nifty_report(**data)
    assert result["members"] == []
    assert result["changes"]["1"]["removed"] is None
    assert result["attribution"]["30"]["points"] == {}


def test_replacement_has_no_pre_entry_points_and_departed_member_keeps_prior_points():
    data = _inputs()
    yesterday, today = data["sessions"][-2:]
    rows = data["members"][today]
    data["members"][today] = [dict(rows[0], symbol="NEW"), *rows[1:]]
    data["candles"]["S00"][yesterday]["close"] = 101
    data["candles"]["NEW"] = {day: {"close": 100, "low": 99} for day in data["sessions"]}
    data["candles"]["NEW"][yesterday]["close"] = 110
    result = build_nifty_report(**data)
    points = result["attribution"]["30"]["points"]
    assert points["S00"] == 20
    assert points["NEW"] == pytest.approx(2000 * (100 / 110 - 1))
    assert all(row["symbol"] != "S00" for row in result["members"])
