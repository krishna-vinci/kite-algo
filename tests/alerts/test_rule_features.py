"""Screener rule numbers, each checked against a value worked out by hand.

The library formulas (ADX, stochastic, Keltner) are also compared with the SDK,
and every function is proved to use no later bar.
"""

import random
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from backend.alerts import rule_features as rules
from backend.workflows import registry
from backend.workflows.feature_engine import FeatureSpec, feature_series
from tests.alerts.test_feature_numerics import _assert_matches, _sample_inputs

IST = timezone(timedelta(hours=5, minutes=30))
MONDAY = datetime(2026, 11, 2, tzinfo=IST)


def _bars(rows, start=MONDAY, days=None):
    """``rows`` are (open, high, low, close[, volume]) on consecutive weekdays."""
    out, day = [], start
    for index, row in enumerate(rows):
        if days is None:
            while day.weekday() > 4:
                day += timedelta(days=1)
            ts, day = day, day + timedelta(days=1)
        else:
            ts = days[index]
        out.append(dict(zip(("open", "high", "low", "close", "volume"), (*row, 100)[:5]), ts=ts))
    return out


def _closes(values, volumes=None):
    volumes = volumes or [100] * len(values)
    return _bars([(c, c, c, c, v) for c, v in zip(values, volumes)])


def _last(name, bars, **params):
    return rules.compute(name, bars, params)[-1]


@pytest.mark.parametrize("name, params, bars, expected", [
    # 100 -> 110 is +10%; 5 bars are needed to look 4 back.
    ("change_over", {"period": 4}, _closes([100, 90, 95, 105, 110]), pytest.approx(10.0)),
    ("change_over", {"period": 5}, _closes([100, 90, 95, 105, 110]), None),
    # Opened at 103 after a close of 100.
    ("gap", {}, _bars([(99, 101, 98, 100), (103, 105, 102, 104)]), 3.0),
    # Highest of the two bars BEFORE this one; today's 130 does not count.
    ("highest", {"period": 2}, _bars([(1, 150, 1, 1), (1, 120, 1, 1), (1, 110, 1, 1), (1, 130, 1, 1)]), 120.0),
    ("lowest", {"period": 2}, _bars([(9, 9, 1, 9), (9, 9, 5, 9), (9, 9, 6, 9), (9, 9, 2, 9)]), 5.0),
    # High 200, close 180: 10% below. Low 90, close 180: 100% above.
    ("below_high", {"period": 3}, _bars([(1, 200, 100, 150), (1, 160, 90, 150), (1, 185, 140, 180)]), 10.0),
    ("above_low", {"period": 3}, _bars([(1, 200, 100, 150), (1, 160, 90, 150), (1, 185, 140, 180)]), 100.0),
    # SMA(2): 100, 105, 110 at the last three bars -> +10% over two bars.
    ("average_slope", {"period": 2, "over": 2}, _closes([100, 100, 110, 110]), 10.0),
    # Volume 300 against an average of 100 and 200 before it.
    ("volume_surge", {"period": 2}, _closes([1, 1, 1], [100, 200, 300]), 2.0),
    ("average_turnover", {"period": 2}, _closes([10, 20], [100, 200]), 2500.0),
    # (10*100 + 20*300) / 400
    ("vwap_over", {"period": 2}, _closes([10, 20], [100, 300]), 17.5),
    # Up on 200, down on 100, out of 300 traded.
    ("obv_change", {"period": 2}, _closes([10, 11, 10.5], [50, 200, 100]), pytest.approx(100 / 3)),
    ("inside_bar", {}, _bars([(5, 10, 1, 5), (5, 9, 2, 5)]), 1.0),
    ("inside_bar", {}, _bars([(5, 10, 1, 5), (5, 10, 2, 5)]), 0.0),
    ("narrow_range", {"period": 3}, _bars([(5, 10, 1, 5), (5, 8, 2, 5), (5, 7, 3, 5)]), 1.0),
    ("narrow_range", {"period": 3}, _bars([(5, 10, 1, 5), (5, 8, 4, 5), (5, 7, 3, 5)]), 0.0),
    # A red 105->100, then a green 99->106 that covers it.
    ("engulfing", {}, _bars([(105, 106, 99, 100), (99, 107, 98, 106)]), 1.0),
    ("engulfing", {}, _bars([(100, 106, 99, 105), (106, 107, 98, 99)]), -1.0),
    ("engulfing", {}, _bars([(105, 106, 99, 100), (101, 107, 98, 106)]), 0.0),
    # Body 1, lower tail 5, upper tail 0.5.
    ("hammer", {}, _bars([(100, 101.5, 95, 101)]), 1.0),
    ("hammer", {}, _bars([(101, 106, 99.5, 100)]), -1.0),
    ("hammer", {}, _bars([(100, 106, 99, 105)]), 0.0),
    ("doji", {}, _bars([(100, 105, 95, 100.5)]), 1.0),
    ("doji", {}, _bars([(100, 105, 95, 102)]), 0.0),
    ("close_position", {}, _bars([(100, 110, 100, 109)]), pytest.approx(90.0)),
    # Locked at one price all day: known, and neither strong nor weak.
    ("close_position", {}, _bars([(100, 100, 100, 100)]), 50.0),
    # Highs 12>10 and lows 6>5 -> up; both lower -> down; mixed -> neither.
    ("structure", {"period": 1}, _bars([(7, 10, 5, 7), (7, 12, 6, 7)]), 1.0),
    ("structure", {"period": 1}, _bars([(7, 10, 5, 7), (7, 9, 4, 7)]), -1.0),
    ("structure", {"period": 1}, _bars([(7, 10, 5, 7), (7, 12, 4, 7)]), 0.0),
    # True ranges 10 and 10, close 200.
    ("atr_percent", {"period": 2}, _bars([(200, 205, 195, 200), (200, 205, 195, 200)]), 5.0),
    # Closes 90 and 110: average 100, deviation 10, so bands are 80 and 120.
    ("bollinger_width", {"period": 2, "num_std": 2.0}, _closes([90, 110]), 40.0),
])
def test_hand_worked_values(name, params, bars, expected):
    assert _last(name, bars, **params) == expected


def test_last_week_levels_need_the_whole_previous_week():
    week = [(5, high, low, 5) for high, low in ((10, 4), (12, 3), (11, 2), (9, 4), (8, 5))]
    bars = _bars(week * 2 + [(5, 99, 1, 5)])
    highs, lows = rules.week_high(bars), rules.week_low(bars)
    assert highs[5:10] == [None] * 5  # the first week may have started earlier
    assert (highs[10], lows[10]) == (12.0, 2.0)
    skipped = _bars([(5, 10, 4, 5)] * 5 + [(5, 9, 4, 5)] * 5 + [(5, 5, 5, 5)],
                    days=[MONDAY + timedelta(days=d) for d in (0, 1, 2, 3, 4, 7, 8, 9, 10, 11, 21)])
    assert rules.week_high(skipped)[-1] is None  # an absent week is never bridged


def test_squeeze_is_bollinger_inside_keltner():
    quiet = _bars([(100, 105, 95, 100)] * 20)  # closes flat, ranges wide
    assert _last("squeeze", quiet, period=20) == 1.0
    moving = _bars([(c, c + 1, c - 1, c) for c in range(100, 160, 3)])
    assert _last("squeeze", moving, period=20) == 0.0


def test_rsi_divergence_compares_the_two_halves():
    fall = [100, 102, 101, 103, 100, 92, 85, 80, 78, 77]        # hard fall
    rest = [84, 88, 86, 84, 82, 80, 79, 78, 77.5, 76.5]         # slightly lower low, softer
    assert _last("rsi_divergence", _closes(fall + rest), period=3, over=12) == 1.0
    assert _last("rsi_divergence", _closes([200 - c for c in fall + rest]), period=3, over=12) == -1.0
    assert _last("rsi_divergence", _closes(list(range(100, 130))), period=3, over=12) == 0.0


def test_library_formulas_match_the_sdk():
    from kite_algo_worker.indicators import adx, keltner, stochastic

    _, _, bars = _sample_inputs()
    frame = pd.DataFrame(bars)
    trend = adx(frame["high"], frame["low"], frame["close"], 14)
    for name, column in (("adx", "adx"), ("plus_di", "plus_di"), ("minus_di", "minus_di")):
        _assert_matches(rules.compute(name, bars, {"period": 14}), trend[column].tolist(), name)
    swing = stochastic(frame["high"], frame["low"], frame["close"], 14, 3)
    ours = rules.compute("stochastic", bars, {"period": 14, "smooth": 3})
    _assert_matches(ours["k"], swing["stoch_k"].tolist(), "k")
    _assert_matches(ours["d"], swing["stoch_d"].tolist(), "d")
    bands = keltner(frame["high"], frame["low"], frame["close"], 20, 1.5)
    from kite_algo_worker.indicators import bbands
    outer = bbands(frame["close"], 20, 2.0)
    expected = [
        None if pd.isna(top) else float(upper < top and lower > bottom)
        for top, bottom, upper, lower in zip(bands["upper"], bands["lower"], outer["upper"], outer["lower"])
    ]
    assert rules.squeeze(bars, 20) == expected


def _random_bars(count=300, seed=7):
    rng, close, rows = random.Random(seed), 100.0, []
    for _ in range(count):
        opened = close * (1 + rng.uniform(-0.01, 0.01))
        close = opened * (1 + rng.uniform(-0.03, 0.03))
        rows.append((opened, max(opened, close) * 1.01, min(opened, close) * 0.99, close, rng.randint(1, 9) * 100))
    return _bars(rows)


@pytest.mark.parametrize("name", sorted(set(registry.FEATURE_FUNCTIONS) - rules.CROSS_SECTION - {"opening_high", "opening_low"}))
@pytest.mark.parametrize("candles", [None, "week"])
def test_every_value_uses_only_the_bars_up_to_it(name, candles):
    """The whole-series value at a bar equals the value computed when it closed."""
    bars = _random_bars()
    params = {"period": 5} if "period" in registry.FEATURE_FUNCTIONS[name]["params"] else {}
    spec = FeatureSpec(name, {**params, **({"candles": candles} if candles else {})})
    whole = feature_series(spec, bars)
    assert len(whole) == len(bars) and whole[-1] is not None
    for cut in (40, 151, 260):
        assert feature_series(spec, bars[:cut])[-1] == whole[cut - 1], (name, cut)


@pytest.mark.parametrize("name", sorted(set(registry.FEATURE_FUNCTIONS) - rules.CROSS_SECTION - {"week_high", "week_low", "opening_high", "opening_low"}))
def test_declared_history_is_exactly_enough(name):
    """One bar fewer gives no value, so a scan asks for neither too little nor too much."""
    params = {"period": 5} if "period" in registry.FEATURE_FUNCTIONS[name]["params"] else {}
    slowest = {"macd": "signal", "stochastic": "d"}.get(name)
    if slowest:
        params["output"] = slowest
    least, wanted = registry.feature_history(name, params)
    bars = _random_bars(least)
    assert feature_series(FeatureSpec(name, params), bars)[-1] is not None
    if least > 1:
        assert feature_series(FeatureSpec(name, params), bars[1:])[-1] is None
    assert wanted >= least


def test_a_missing_price_is_unknown_not_skipped():
    bars = _closes([100, 101, 102, 103, 104])
    bars[3] = {**bars[3], "high": None, "close": None}
    for name, params in (("highest", {"period": 2}), ("change_over", {"period": 1}), ("engulfing", {})):
        assert _last(name, bars, **params) is None, name


def test_weekly_candles_are_finished_weeks():
    bars = _bars([(d, d + 1, d - 1, d, 10) for d in range(1, 18)])  # three weeks and two days
    weeks, final_at = rules.longer_candles(bars, "week")
    assert [(w["open"], w["high"], w["low"], w["close"], w["volume"]) for w in weeks] == [
        (6, 11, 5, 10, 50), (11, 16, 10, 15, 50),  # the first week is left out
    ]
    assert final_at == [9, 14]  # known from Friday's close
    values = feature_series(FeatureSpec("sma", {"period": 2, "candles": "week"}), bars)
    assert values[13] is None and values[14:] == [12.5] * 3


def test_a_week_without_a_friday_is_known_from_the_next_session():
    days = [MONDAY + timedelta(days=d) for d in (0, 1, 2, 3, 4, 7, 8, 9, 10, 14)]  # second Friday a holiday
    weeks, final_at = rules.longer_candles(_bars([(1, 1, 1, 1)] * 10, days=days), "week")
    assert len(weeks) == 1 and final_at == [9]


def test_vwap_starts_again_every_day():
    ts = [datetime(2026, 11, day, 10, minute, tzinfo=IST) for day in (2, 3) for minute in (0, 5)]
    bars = _bars([(10, 10, 10, 10, 100), (20, 20, 20, 20, 100), (50, 50, 50, 50, 100), (60, 60, 60, 60, 100)], days=ts)
    assert feature_series(FeatureSpec("vwap_session", {}), bars) == [10.0, 15.0, 50.0, 55.0]
