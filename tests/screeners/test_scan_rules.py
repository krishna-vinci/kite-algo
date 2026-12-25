"""Scan rules end to end on small price histories that can be checked by eye."""

from datetime import date, datetime, time, timedelta, timezone

import pytest

from backend.screeners.runner import NIFTY, SPARE_BARS, ScreenerPipeline
from backend.workflows.compiler import WorkflowValidationError, compile_document
from backend.workflows.parser import parse_workflow_dict, parse_workflow_yaml
from backend.workflows.parser import document_to_yaml

IST = timezone(timedelta(hours=5, minutes=30))
LAST = date(2026, 11, 27)  # a Friday


class Bar:
    epoch_id, final = "candle", True

    def __init__(self, day, close, volume=100, high=None, low=None):
        self.ts = datetime.combine(day, time(0), IST)
        self.open = self.close = self.ltp = float(close)
        self.high, self.low = float(high or close), float(low or close)
        self.volume = float(volume)


def weekdays(count, last=LAST):
    days, day = [], last
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]


class History:
    """Closing prices per stock, all ending on the same Friday."""

    def __init__(self, closes, sectors=None):
        self.bars = {key: [value if isinstance(value, Bar) else Bar(day, value)
                           for day, value in zip(weekdays(len(values)), values)]
                     for key, values in closes.items()}
        self._sectors = sectors or {}
        self.asked = []

    def recent_bars(self, key, timeframe, limit):
        self.asked.append((key, limit))
        return self.bars.get(key, [])[-limit:]

    def completed_nse_days(self, as_of, limit):
        return weekdays(limit)[::-1]

    def sectors(self):
        return self._sectors


def rule(left, op, right, **span):
    return {"left": left, "op": op, "right": right, **span}


CLOSE = {"field": "close"}


def compiled(conditions, **screener):
    return compile_document(parse_workflow_dict({
        "version": 1, "name": "scan", "session": "nse_equity", "instruments": ["NSE:A"],
        "stages": [{"id": "scan", "type": "filter", "clock": "candle_close", "timeframe": "day",
                    "conditions": conditions}],
        "alerts": [], "screener": screener,
    })).document


def run(conditions, history, *, warmer=None, **screener):
    pipeline = ScreenerPipeline(candle_history=history, warmer=warmer)
    members = [key for key in history.bars if key != NIFTY]
    outcome = pipeline.evaluate(compiled(conditions, **screener), members, as_of=datetime.combine(LAST, time(16), IST))
    return outcome, {member.instrument_key: member for member in outcome["members"]}


def matched(conditions, closes, **kwargs):
    _, members = run(conditions, History({"NSE:A": closes}, **kwargs))
    return members["NSE:A"].matched


@pytest.mark.parametrize("closes, expected", [
    ([90, 101, 105, 106, 107], True),    # crossed 100 three days ago
    ([101, 105, 106, 107, 108], False),  # above all along, never crossed
    ([90, 101, 105, 106, 107, 108], False),  # crossed four days ago
])
def test_within_the_last_days_finds_an_earlier_event(closes, expected):
    assert matched({"all": [rule(CLOSE, "crosses_above", 100, within_bars=4)]}, [50] * 5 + closes if closes[0] == 90
                   else [101] * 5 + closes) is expected


@pytest.mark.parametrize("closes, expected", [([99, 101, 102, 103], True), ([101, 99, 102, 103], False), ([102, 103], None)])
def test_days_in_a_row_needs_every_day(closes, expected):
    assert matched({"all": [rule(CLOSE, "gt", 100, for_bars=3)]}, closes) is expected


def test_at_least_some_of_the_rules():
    rules = [rule(CLOSE, "gt", level) for level in (10, 20, 30, 40)]  # price 25 meets two
    for needed, expected in ((2, True), (3, False)):
        assert matched({"any": rules, "at_least": needed}, [25, 25]) is expected
    # One rule is unknown: it can still decide 3 of 4, so the answer is unknown.
    unknown = [rule({"indicator": "sma", "period": 50}, "gt", 1), *rules[:3]]
    assert matched({"any": unknown, "at_least": 3}, [25, 25]) is None
    assert matched({"any": unknown, "at_least": 2}, [25, 25]) is True


def test_none_of_several():
    rules = lambda *levels: {"all": [rule(CLOSE, "gt", 1)], "not": [rule(CLOSE, "gt", level) for level in levels]}
    assert matched(rules(30, 40), [25, 25]) is True
    assert matched(rules(30, 20), [25, 25]) is False


def test_a_breakout_leaves_today_out_of_the_level():
    high = {"indicator": "highest", "period": 3}
    assert matched({"all": [rule(CLOSE, "crosses_above", high)]}, [10, 12, 11, 11, 13]) is True
    assert matched({"all": [rule(CLOSE, "crosses_above", high)]}, [10, 14, 11, 11, 13]) is False


def test_a_level_can_be_a_multiple_of_another_value():
    above = {"multiply": [{"indicator": "sma", "period": 2}, 1.05]}  # SMA of 100 and 112 is 106 -> 111.3
    assert matched({"all": [rule(CLOSE, "gt", above)]}, [100, 100, 112]) is True
    assert matched({"all": [rule(CLOSE, "gt", above)]}, [100, 100, 110]) is False


def test_weekly_and_daily_rules_mix():
    closes = list(range(1, 21))  # four weeks; the first is left out, Fridays close 10, 15 and 20
    weekly = {"indicator": "sma", "period": 3, "candles": "week"}  # (10 + 15 + 20) / 3 = 15
    _, members = run({"all": [rule(CLOSE, "gt", weekly)]}, History({"NSE:A": closes}))
    check = members["NSE:A"].values["checks"][0]
    assert (check["value"], check["limit"], check["against"]) == (20.0, 15.0, "Weekly SMA 3")


def test_strength_against_nifty_sector_and_list():
    history = History(
        {"NSE:A": [100, 130], "NSE:B": [100, 110], "NSE:C": [100, 90], "NSE:D": [100, 105], NIFTY: [1000, 1050]},
        sectors={"NSE:A": "IT", "NSE:B": "IT", "NSE:C": "IT", "NSE:D": "Power"},
    )

    def values(name):
        _, members = run({"all": [rule({"indicator": name, "period": 1}, "gt", -1000)]}, history)
        return {key[-1]: (round(m.values["checks"][0]["value"], 6) if m.matched else m.exclusion_reason)
                for key, m in members.items()}

    assert values("vs_nifty") == {"A": 25.0, "B": 5.0, "C": -15.0, "D": 0.0}
    # IT averages +10%. One Power stock is not a sector.
    assert values("vs_sector") == {"A": 20.0, "B": 0.0, "C": -20.0, "D": "insufficient_history"}
    assert values("strength_rank") == {"A": 100.0, "B": 66.666667, "C": 0.0, "D": 33.333333}


def test_ranking_by_an_indicator_that_no_rule_mentions():
    history = History({"NSE:A": [100, 101], "NSE:B": [100, 120], "NSE:C": [100, 110]})
    outcome, members = run({"all": [rule(CLOSE, "gt", 1)]}, history,
                           rank={"by": {"indicator": "change_over", "period": 1}}, top_n=2)
    assert outcome["status"] == "complete"
    assert [key for key, m in sorted(members.items(), key=lambda row: row[1].rank) if m.passed] == ["NSE:B", "NSE:C"]


def test_a_match_says_why_with_the_values_used():
    history = History({"NSE:A": [Bar(day, 10, volume) for day, volume in zip(weekdays(3), (100, 100, 250))]})
    _, members = run({"all": [
        rule({"indicator": "volume_surge", "period": 2}, "gte", 2, within_bars=2),
        rule({"indicator": "doji"}, "lte", 0),
    ]}, history)
    first = members["NSE:A"].values["checks"][0]
    assert first == {"rule": "volume against its previous 2-day average is at or above 2× within the last 2 days",
                     "name": "Volume against its previous 2-day average", "met": True, "value": 2.5, "shown": "2.50×"}
    assert members["NSE:A"].values["checks"][1]["shown"] is not None


def test_the_scan_asks_for_the_history_its_rules_need():
    history = History({"NSE:A": [1, 2]})
    run({"all": [rule({"indicator": "below_high", "period": 252}, "lt", 5, for_bars=3)]}, history)
    assert history.asked[-1] == ("NSE:A", 254 + SPARE_BARS)


def test_a_candle_on_a_closed_day_does_not_cost_a_session():
    """A Sunday candle the calendar does not count left every long rule one bar short."""
    history = History({"NSE:A": [10] * 200})
    history.bars["NSE:A"].insert(-3, Bar(LAST - timedelta(days=5), 99))
    _, members = run({"all": [rule({"indicator": "sma", "period": 180}, "lte", 10)]}, history)
    assert members["NSE:A"].matched is True


def test_a_recent_listing_does_not_make_the_scan_partial():
    class Warmer:
        def __init__(self, *young):
            self.young = young

        def ensure_members(self, members, *, session, as_of, required_bars):
            from types import SimpleNamespace as N
            return N(to_coverage=dict, members=[N(instrument_key=key, recently_listed=key in self.young) for key in members])

    rules = {"all": [rule({"indicator": "sma", "period": 5}, "gt", 1)]}
    history = History({"NSE:OLD": [10] * 6, "NSE:NEW": [10] * 3})
    outcome, members = run(rules, history, warmer=Warmer("NSE:NEW"))
    assert members["NSE:NEW"].exclusion_reason == "listed_recently" and not members["NSE:NEW"].passed
    assert (outcome["status"], outcome["coverage"]["listed_recently"]) == ("complete", 1)
    outcome, members = run(rules, history, warmer=Warmer())  # the same gap without that proof
    assert (outcome["status"], members["NSE:NEW"].exclusion_reason) == ("partial", "insufficient_history")


def test_a_scan_without_a_schedule_survives_the_round_trip():
    conditions = {"any": [rule(CLOSE, "gt", 1, within_bars=3), rule(CLOSE, "lt", 9, for_bars=2)], "at_least": 2}
    document = compiled(conditions)
    assert document.screener.schedule is None
    assert parse_workflow_dict(document.to_document_dict()) == document
    assert parse_workflow_yaml(document_to_yaml(document)) == document


@pytest.mark.parametrize("conditions, message", [
    ({"all": [rule({"indicator": "sma"}, "gt", 1)]}, "needs a 'period'"),
    ({"all": [rule({"indicator": "sma", "period": 100, "candles": "week"}, "gt", 1)]}, "at most 480"),
    ({"all": [rule({"indicator": "vs_nifty", "period": 5, "candles": "week"}, "gt", 1)]}, "daily candles"),
    ({"all": [rule({"indicator": "rsi", "candles": "year"}, "gt", 1)]}, "must be one of"),
    ({"all": [rule({"indicator": "macd", "output": "colour"}, "gt", 1)]}, "must be one of"),
    ({"all": [rule(CLOSE, "gt", 1, within_bars=61)]}, "1 to 60"),
    ({"all": [rule(CLOSE, "gt", 1, within_bars=2, for_bars=2)]}, "not both"),
    ({"any": [rule(CLOSE, "gt", 1)], "at_least": 2}, "between 1 and"),
])
def test_unusable_scan_rules_are_refused(conditions, message):
    with pytest.raises(WorkflowValidationError) as refused:
        compiled(conditions)
    assert any(message in issue.message for issue in refused.value.issues)


@pytest.mark.parametrize("condition, timeframe, message", [
    (rule({"indicator": "strength_rank", "period": 5}, "gt", 1), "day", "only a screener"),
    (rule({"indicator": "rsi", "candles": "week"}, "gt", 1), "day", "screeners only"),
    (rule(CLOSE, "gt", {"indicator": "week_high"}), "5minute", "needs daily candles"),
    (rule({"indicator": "below_high", "period": 450}, "gt", 1), "day", "at most 400"),
    (rule(CLOSE, "gt", 1, within_bars=2), "day", "screeners only"),
])
def test_an_alert_refuses_what_only_a_scan_can_do(condition, timeframe, message):
    with pytest.raises(WorkflowValidationError) as refused:
        compile_document(parse_workflow_dict({
            "version": 1, "name": "a", "session": "nse_equity", "instruments": ["NSE:A"],
            "stages": [{"id": "s", "clock": "candle_close", "timeframe": timeframe, "conditions": {"all": [condition]}}],
            "alerts": [{"id": "a", "source": "s", "trigger": "once"}],
        }))
    assert any(message in issue.message for issue in refused.value.issues)


# -- past results -----------------------------------------------------------


def past(conditions, closes, sessions=5, **screener):
    history = History(closes)
    members = [key for key in closes if key != NIFTY]
    return ScreenerPipeline(candle_history=history).past_results(
        compiled(conditions, **screener), members, as_of=datetime.combine(LAST, time(16), IST), sessions=sessions)


def test_past_results_count_a_stock_once_and_measure_from_that_close():
    result = past({"all": [rule(CLOSE, "gt", 100)]}, {
        "NSE:A": [90, 90, 110, 121, 90, 101, 111.1],   # joins at 110 and again at 101
        NIFTY: [1000, 1000, 1000, 1010, 1010, 1010, 1010],
    })
    assert result["sessions"] == 5 and result["matches"] == 2
    again, first = result["latest"]
    assert (first["close"], again["close"]) == (110.0, 101.0)
    assert first["after"]["1"] == {"return_pct": pytest.approx(10.0), "nifty_pct": pytest.approx(1.0)}
    assert "5" not in first["after"]  # not enough days since
    one = result["after"][0]
    assert (one["matches"], one["average_pct"], one["beat_nifty_pct"]) == (2, pytest.approx(10.0), 100.0)
    assert result["after"][2]["average_pct"] is None


def test_past_results_rank_and_cut_each_day_like_a_run():
    result = past({"all": [rule(CLOSE, "gt", 1)]}, {
        "NSE:A": [100, 100, 100, 100, 100, 100, 150], "NSE:B": [100, 100, 100, 100, 100, 120, 120],
    }, rank={"by": {"field": "change_pct"}}, top_n=1)
    assert [(row["instrument_key"], row["close"]) for row in result["latest"]] == [("NSE:A", 150.0), ("NSE:B", 120.0)]
    assert result["average_list_size"] == 1.0


def test_past_results_agree_with_the_scan_run_on_that_day():
    """The replay and a real run on an earlier date must list the same stocks."""
    import random

    rng, closes = random.Random(3), {}
    for name in "ABCDEFGH":
        price, values = 100.0, []
        for _ in range(60):
            price *= 1 + rng.uniform(-0.04, 0.04)
            values.append(round(price, 2))
        closes[f"NSE:{name}"] = values
    conditions = {"any": [rule({"indicator": "rsi", "period": 5}, "gt", 60, within_bars=2),
                          rule(CLOSE, "crosses_above", {"indicator": "sma", "period": 10})],
                  "not": [rule({"indicator": "change_over", "period": 3}, "lt", -5)]}
    result = past(conditions, closes, sessions=10)
    joined = {(row["date"], row["instrument_key"]) for row in result["latest"]}
    expected, days, before = set(), weekdays(60), None
    for back in range(10, -1, -1):
        history = History({key: values[: len(values) - back] for key, values in closes.items()})
        day = days[59 - back]
        for key, bars in history.bars.items():
            for bar, when in zip(bars, days):
                bar.ts = datetime.combine(when, time(0), IST)
        history.completed_nse_days = lambda as_of, limit, day=day: weekdays(limit, day)[::-1]
        outcome = ScreenerPipeline(candle_history=history).evaluate(
            compiled(conditions), list(closes), as_of=datetime.combine(day, time(16), IST))
        listed = {m.instrument_key for m in outcome["members"] if m.passed}
        if before is not None:
            expected |= {(day.isoformat(), key) for key in listed - before}
        before = listed
    assert joined == expected and joined


def test_past_results_refuse_company_results():
    with pytest.raises(ValueError, match="looking ahead"):
        past({"all": [rule({"field": "fundamentals.pe_ratio"}, "lt", 20)]}, {"NSE:A": [1, 2, 3]})
