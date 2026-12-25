"""Plain wording for rules and recorded evidence."""

from datetime import datetime, timedelta, timezone

from backend.alerts.explain import describe_stage, explain_evidence
from backend.alerts.predicates import Observation, evaluate_stage
from backend.alerts.types import Condition, Operand, Stage

T0 = datetime(2026, 12, 24, 4, 30, tzinfo=timezone.utc)


def _field(name):
    return Operand(kind="field", name=name)


def _value(number):
    return Operand(kind="value", value=number)


def _ema(period):
    return Operand(kind="indicator", name="ema", params={"period": period})


def _stage(*conditions, clock="ltp", timeframe=None, **extra):
    return Stage(id="s", type="signal", clock=clock, timeframe=timeframe, conditions=conditions, **extra)


def _run(stage, observations, features=None):
    state = {}
    for index, values in enumerate(observations):
        result = evaluate_stage(
            stage,
            Observation(ts=T0 + timedelta(minutes=5 * index), epoch_id="candle" if stage.clock != "ltp" else "e",
                        final=stage.clock != "ltp", **values),
            state, {}, (features or [None] * len(observations))[index],
        )
        state = result.state
    return {**result.evidence, "epoch_id": "candle" if stage.clock != "ltp" else "e", "timeframe": stage.timeframe}


def test_fixed_price_cross_shows_both_prices():
    evidence = _run(_stage(Condition(_field("ltp"), "crosses_above", _value(1248.0))),
                    [{"ltp": 1247.8}, {"ltp": 1248.0}])
    result = explain_evidence(evidence)
    assert result["reasons"] == ["Price crossed above 1,248: it was 1,247.80, then 1,248"]
    assert result["basis"] == "Checked on the live price"


def test_indicator_cross_shows_both_lines_at_both_times():
    stage = _stage(Condition(_ema(20), "crosses_above", _ema(50)), clock="candle_close", timeframe="5minute")
    features = [{'ema:{"period":20}:close': 104.0, 'ema:{"period":50}:close': 105.0},
                {'ema:{"period":20}:close': 126.0, 'ema:{"period":50}:close': 120.0}]
    result = explain_evidence(_run(stage, [{"close": 1.0}, {"close": 1.0}], features))
    assert result["reasons"] == [
        "EMA 20 crossed above EMA 50: it was 104 against 105, then 126 against 120"
    ]
    assert result["basis"] == "Checked on a completed 5-minute candle"
    assert describe_stage(stage) == "EMA 20 crosses above EMA 50, on 5-minute candles"


def test_percent_move_names_its_baseline():
    evidence = _run(_stage(Condition(_field("ltp"), "falls_pct", _value(2.0))), [{"ltp": 100.0}, {"ltp": 97.5}])
    assert explain_evidence(evidence)["reasons"] == [
        "Price fell 2.50%: from 100 at 24 Dec 10:00 IST to 97.50, your limit was 2%"
    ]


def test_any_of_separates_what_was_met():
    stage = _stage(any_conditions=(
        Condition(_field("ltp"), "gte", _value(100.0)), Condition(_field("ltp"), "lt", _value(50.0))))
    result = explain_evidence(_run(stage, [{"ltp": 120.0}]))
    assert result["reasons"] == ["Price was at or above 100: it was 120"]
    assert result["others"] == ["Price is below 50 was not met (it was 120)"]


def test_unreadable_evidence_is_not_guessed():
    assert explain_evidence({"ltp": 1, "x:y": {"a": 1}}) == {"reasons": [], "others": [], "basis": None}
    assert explain_evidence(None)["reasons"] == []


def test_expression_and_volume_rule_wording():
    stage = _stage(
        Condition(_field("volume"), "gt", Operand(kind="indicator", params={
            "multiply": [2, {"indicator": "sma", "source": "volume", "period": 20, "offset": 1}]})),
        clock="candle_close", timeframe="day")
    assert describe_stage(stage) == "Volume is above 2 × SMA 20 of volume, 1 bar back, on daily candles"
