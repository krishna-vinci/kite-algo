"""Follow-ups that filter the last daily technicals table, with nothing read again."""

import asyncio
from contextlib import nullcontext
from copy import deepcopy

import pytest

from backend.assistant import analysis

ROWS = [
    # Symbol, Close, EMA 50, EMA 8, RSI 14, Points (30), EMA alignment
    ["A", 110, 100, 105, 65.0, 5.0, "Up"],
    ["B", 110, 108, 104, 60.0, -2.0, "Mixed"],  # above both EMAs, but not aligned
    ["C", 90, 100, 95, 35.0, -7.0, "Down"],
    ["D", 102, 100, 104, 40.0, 3.0, "Mixed"],
    ["E", 50, None, 49, None, None, None],
]


def technicals_answer(rows=ROWS, emas=(50, 8)):
    names = ["Symbol", "Close", *(f"EMA {n}" for n in emas), "RSI 14", "Points (30)"]
    return dict(
        recipe=analysis.validate(dict(kind="analysis", analysis="technicals", emas=list(emas))),
        card=dict(
            title="NIFTY 50 daily technicals", source="Stored NSE daily closes",
            as_of="2026-01-06T15:30:00+05:30", warnings=["Points are estimates."],
            rows=[dict(label="Stocks", value="5 of 50")],
            table=dict(columns=[*names, *(["EMA alignment"] if len(emas) > 1 else [])], rows=rows),
        ),
    )


def symbols(result):
    return [row[0] for row in result["card"]["table"]["rows"]]


@pytest.mark.parametrize("question, expected, label", [
    ("Which of those are above all their EMAs?", ["A", "B"], "close above EMA 8 and EMA 50"),
    ("Which of those are below all their EMAs?", ["C"], "close below EMA 8 and EMA 50"),
    ("Which of those have bullish EMA alignment?", ["A"], "close > EMA 8 > EMA 50"),
    ("Which of those have bearish EMA alignment?", ["C"], "close < EMA 8 < EMA 50"),
    # Exactly 60 is not above 60, and exactly 40 is not below 40.
    ("Which of those have RSI above 60?", ["A"], "RSI 14 above 60"),
    ("Show me those with RSI 14 under 40", ["C"], "RSI 14 below 40"),
    ("Which of those contributed the most points?", ["A", "D"], "2 of 2 stocks with positive"),
    ("Which of those were the biggest drags?", ["C", "B"], "2 of 2 stocks with negative"),
])
def test_filters_the_last_table_at_the_same_close(question, expected, label):
    prior = technicals_answer()
    before = deepcopy(prior)
    result = analysis.refine(question, prior)
    assert symbols(result) == expected
    assert label in result["answer"] and "Unavailable for 1." in result["answer"]
    card, old = result["card"], prior["card"]
    assert all(card[key] == old[key] for key in ("source", "as_of", "warnings"))
    assert card["table"]["columns"] == old["table"]["columns"] and card["rows"] == []
    assert result["reference"] == prior["recipe"] and "cohort" not in result
    assert prior == before


@pytest.mark.parametrize("question, token", [
    ("Which of those are above all their EMAs?", "above_emas"),
    ("Which of those have bullish EMA alignment?", "ema_stack"),
    ("Which of those have RSI above 60?", "rsi_gt_60"),
    ("Which of those have RSI below 40?", "rsi_lt_40"),
    # These still answer, but are not on the saved list.
    ("Which of those are below all their EMAs?", None),
    ("Which of those have bearish EMA alignment?", None),
    ("Which of those have RSI above 55?", "rsi_gt_55"),
    ("Which of those were the biggest drags?", None),
])
def test_a_saved_filter_repeats_the_followup(monkeypatch, question, token):
    prior = technicals_answer()
    shown = analysis.refine(question, prior)
    if token is None:
        assert "recipe" not in shown
        return
    assert shown["recipe"]["filters"] == [token]
    fresh = dict(summary="5 stocks.", card=prior["card"])
    settings = []
    monkeypatch.setattr(analysis.technicals, "run", lambda db, recipe, now: settings.append(recipe) or fresh)
    result = asyncio.run(analysis.evaluate(nullcontext, shown["recipe"], None))
    assert symbols(result) == symbols(shown) and "cohort" not in result
    assert result["card"]["warnings"][0] == "Points are estimates." and "1 left out" in result["summary"]
    assert "filters" not in settings[0]  # the daily calculation itself is unchanged


def test_daily_filters_chain_into_one_rule():
    first = analysis.refine("Which of those are above all their EMAs?", technicals_answer())
    second = analysis.refine("Which of those have RSI above 60?", first)
    assert second["recipe"]["filters"] == ["above_emas", "rsi_gt_60"]
    assert "recipe" not in analysis.refine("Which of those have RSI below 40?", second)


def test_rankings_show_five_over_the_table_lookback():
    prior = technicals_answer([[f"S{i}", 1, 1, 1, 50.0, float(i), "Mixed"] for i in range(1, 8)])
    result = analysis.refine("Which of those contributed the most points?", prior)
    assert symbols(result) == ["S7", "S6", "S5", "S4", "S3"]
    assert "5 of 7 stocks with positive estimated points over 30 sessions" in result["answer"]
    none = analysis.refine("Which of those were the biggest drags?", prior)
    assert symbols(none) == [] and "0 of 0" in none["answer"]


def test_followups_chain_and_never_reach_intraday_checks():
    prior = technicals_answer()
    first = analysis.refine("Which of those are above all their EMAs?", prior)
    second = analysis.refine("Which of those have RSI below 61?", first)
    assert symbols(second) == ["B"] and second["reference"] == prior["recipe"]
    assert second["card"]["as_of"] == prior["card"]["as_of"]
    empty = analysis.refine("Which of those have bullish EMA alignment?", second)
    assert symbols(empty) == [] and "0 of 1" in empty["answer"]
    for question in ("Which of those reversed up?", "Which of those are up today?"):
        assert "Ask for intraday" in analysis.refine(question, second)["answer"]


def test_titles_stay_short_however_often_the_table_is_filtered():
    result = technicals_answer()
    titles = []
    for question in (
        "Which of those have bullish EMA alignment?",
        "Which of those have RSI above 60?",
        "Which of those have RSI above 60?",
        "Which of those contributed the most points?",
    ):
        result = analysis.refine(question, result)
        titles.append(result["card"]["title"])
    screen = "NIFTY 50 daily technicals"
    assert titles == [
        f"{screen} · bullish EMA alignment",
        f"{screen} · bullish EMA alignment · RSI 14 above 60",
        f"{screen} · bullish EMA alignment · RSI 14 above 60",
        f"{screen} · … · RSI 14 above 60 · top positive points",
    ]
    assert symbols(result) == ["A"]


@pytest.mark.parametrize("question", [
    "Which of those have RSI above 60 on 15 minutes?",
    "Which of those have hourly RSI above 60?",
    "Which of those have RSI above 60 today?",
    "Which of those have RSI above 60 and below 70?",
    "Which of those have RSI 21 above 60?",
    "Which of those have RSI above 60.5?",
    "Which of those have RSI above 100?",
    "Which of those are not above all their EMAs?",
    "Which of those are above all their EMAs except banks?",
    "Which of those are above EMA 20?",
    "Which of those contributed the most points over 10 days?",
    "Which of the gainers have RSI above 60?",
])
def test_any_extra_or_unknown_condition_is_refused(question):
    assert set(analysis.refine(question, technicals_answer())) == {"answer"}


def test_alignment_without_a_direction_offers_both():
    for question in ("Which of those have aligned EMAs?", "Which of those have EMA alignment?"):
        result = analysis.refine(question, technicals_answer())
        assert set(result) == {"answer"}
        assert "“Which of those have bullish EMA alignment?”" in result["answer"]
        assert "“Which of those have bearish EMA alignment?”" in result["answer"]


def test_one_ema_has_no_alignment_to_check():
    prior = technicals_answer([["A", 110, 105, 65.0, 5.0], ["B", 90, 95, 35.0, -1.0]], emas=(8,))
    assert symbols(analysis.refine("Which of those are above all their EMAs?", prior)) == ["A"]
    result = analysis.refine("Which of those have bullish EMA alignment?", prior)
    assert set(result) == {"answer"} and "no EMA alignment column" in result["answer"]


def mixed_answer():
    """Last-hour gainers with the same daily columns beside them. Est. points rise from A to E."""
    card = technicals_answer()["card"]
    return dict(
        recipe=analysis.validate(dict(
            kind="analysis", analysis="movement", direction="gainers", include_daily=True, emas=[50, 8])),
        card=dict(
            card, title="NIFTY 50 gainers, 60 minutes", as_of="2026-01-07T10:20:00+05:30",
            table=dict(
                columns=["Stock", "60m %", "Day %", "Motion", "Est. points", *card["table"]["columns"][1:]],
                rows=[[r[0], 1.0, -1.0, "rising faster", float(i), *r[1:]] for i, r in enumerate(ROWS, 1)],
            ),
        ),
        cohort=[dict(symbol=r[0], return_pct=1.0, day_pct=-1.0) for r in ROWS],
    )


@pytest.mark.parametrize("question, expected, token", [
    ("Which of those have RSI above 60?", ["A"], "rsi_gt_60"),
    ("Which of those have daily RSI above 60?", ["A"], "rsi_gt_60"),
    ("How many of the gainers are above all their daily EMAs?", ["A", "B"], "above_emas"),
    ("Which of those have bearish EMA alignment?", ["C"], None),
])
def test_daily_followups_on_a_mixed_answer_keep_its_cohort_and_time(question, expected, token):
    prior = mixed_answer()
    before = deepcopy(prior)
    result = analysis.refine(question, prior)
    assert symbols(result) == [m["symbol"] for m in result["cohort"]] == expected
    assert all(result["card"][key] == prior["card"][key] for key in ("source", "as_of", "warnings"))
    assert "Unavailable for 1. Same daily close and intraday cutoff" in result["answer"]
    assert result["reference"] == prior["recipe"] and prior == before
    if token:
        assert result["recipe"]["filters"] == [token] and result["recipe"]["include_daily"]
    else:
        assert "recipe" not in result


def test_points_and_day_checks_on_a_mixed_answer_stay_intraday():
    prior = mixed_answer()
    top = analysis.refine("Which of those contributed the most points?", prior)
    assert symbols(top) == ["E", "D", "C", "B", "A"] and "over 60 minutes" in top["answer"]
    # Each kind of check can follow the other.
    down = analysis.refine("Which of those are down today?", prior)
    strong = analysis.refine("Which of those have RSI above 60?", down)
    assert symbols(strong) == ["A"] and strong["recipe"]["filters"] == ["day_down", "rsi_gt_60"]
    assert symbols(analysis.refine("Which of those are rising faster?", strong)) == ["A"]


@pytest.mark.parametrize("question", [
    "Which of those have RSI above 60 and are down today?",
    "Which of those have RSI 7 above 60?",
    "Which of those are above daily EMA 50?",
    "Which of the losers have RSI above 60?",
])
def test_an_unclear_daily_followup_on_a_mixed_answer_is_refused(question):
    assert set(analysis.refine(question, mixed_answer())) == {"answer"}


def test_other_requests_and_other_answers_are_left_alone():
    prior = technicals_answer()
    for question in (
        "Show these with EMA 5 and 20",
        "Which of those gained over the last hour?",
        "Nifty 50 stocks with EMA 8 and RSI",
    ):
        assert analysis.refine(question, prior) is None
    asked = "Which of those have RSI above 60?"
    assert analysis.refine(asked, {}) is None
    # An intraday answer, even one with a table, is never read as daily technicals.
    movement = dict(prior, recipe=dict(prior["recipe"], analysis="movement"), cohort=[])
    assert analysis.refine(asked, movement) is None
