"""Preserve the actual question across local parsing, scope changes and corrections."""

import asyncio
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from backend.assistant import analysis, pi, service
from backend.assistant.analysis_parser import parse_question
from backend.assistant.router import Message


def test_daily_contribution_and_a_change_to_multiple_intraday_windows():
    daily = analysis.validate(parse_question(
        "Nifty 50 tech stocks technicals, how are moving averages 8,16,50 ema and rsi. "
        "How far from 30 days close price. How much these stocks contributed to nifty 50 points."
    ))
    assert daily["sector"] == "tech"
    assert daily["emas"] == [8, 16, 50]
    assert daily["rsi"] == 14 and daily["lookback"] == 30
    movement = analysis.validate(parse_question(
        "Make it 15 minutes, 1 hour, 2 hours and 5 hours", daily
    ))
    assert movement["windows"] == [15, 60, 120, 300]
    assert movement["sector"] == "tech" and "EMA" not in movement["title"]
    named = dict(movement, title="My selection")
    assert parse_question("Make that 45 minutes", named)["title"] == "My selection"


def recipe(**stated):
    """The whole recipe: only the stated fields may differ from the defaults."""
    return dict(
        dict(kind="analysis", analysis="movement", sector=None, windows=[60], direction="all",
             emas=[8, 16, 50], rsi=14, lookback=30),
        **stated,
    )


LAST_HOUR = recipe(windows=[60], direction="gainers")
TECH_DAILY = recipe(analysis="technicals", sector="tech", emas=[8, 16, 50], rsi=14, lookback=30)
VELOCITY = recipe(windows=[15, 60, 120, 300])
LAST_45 = recipe(windows=[45], direction="gainers")


@pytest.mark.parametrize("question, expected", [
    ("In last one hour how much stocks gained in Nifty 50?", LAST_HOUR),
    ("In the last one hour, how much have stocks gained in NIFTY-50?", LAST_HOUR),
    ("IN LAST ONE HOUR HOW MUCH STOCKS GAINED IN NIFTY50??", LAST_HOUR),
    ("How much did Nifty 50’s stocks gain in the last 1 hr.?", LAST_HOUR),
    ("Nifty 50 tech stocks technicals EMA 8,16,50 RSI 14 how far from 30 days close price "
     "and how much these stocks contributed to Nifty 50 points?", TECH_DAILY),
    ("Nifty 50 tech stocks' technicals: EMA (8, 16, 50), RSI (14); how far from 30 days' close price, "
     "and how much have these stocks contributed to Nifty 50 points?", TECH_DAILY),
    ("NIFTY 50 IT STOCKS TECHNICALS EMA 8/16/50 RSI 14 HOW FAR FROM 30-DAY CLOSE PRICE "
     "AND HOW MUCH THESE STOCKS CONTRIBUTED TO NIFTY 50 POINTS?", TECH_DAILY),
    ("NIFTY 50 price velocity over 15 minutes, 1 hour, 2 hours, 5 hours", VELOCITY),
    ("NIFTY 50 price velocity: 15 mins, 1 hr, 2 hrs & 5 hrs.", VELOCITY),
    ("What is the price velocity of Nifty 50 over 15m/1h/2h/5h?", VELOCITY),
    ("Which NIFTY 50 stocks gained in the last 45 mins?", LAST_45),
    ("Which of Nifty 50's stocks gained, in the last forty-five minutes?", LAST_45),
    ("How many NIFTY 50 stocks gained in the last hour?", LAST_HOUR),
    ("NIFTY 50 IT stocks EMA 8, 16, 50 and RSI 14", TECH_DAILY),
    ("Screen NIFTY 50 IT stocks for EMA 8, 16 and 50, RSI, return over 30 sessions and points contributed to NIFTY 50.",
     TECH_DAILY),
    ("screen nifty 50 it stocks for ema 8, 16 and 50, rsi, return over 30 days and points contributed to nifty 50",
     TECH_DAILY),
    ("Please scan NIFTY 50 tech stocks for EMAs 8/16/50, RSI 14, 30-session return and contribution to NIFTY 50 points",
     TECH_DAILY),
    ("Can you find NIFTY 50 IT shares with 8, 16 and 50 EMA, RSI, returns over the last thirty trading sessions, "
     "plus points contributed to NIFTY 50?", TECH_DAILY),
    # No default values here, so a dropped one would show.
    ("Screen NIFTY 50 banks for EMA 9 and 21, RSI 7 and return over 20 sessions",
     recipe(analysis="technicals", sector="banks", emas=[9, 21], rsi=7, lookback=20)),
    ("Find NIFTY 50 IT stocks with RSI above 60 and return over 20 sessions",
     recipe(analysis="technicals", sector="tech", lookback=20, filters=["rsi_gt_60"])),
])
def test_actual_questions_keep_every_stated_value(question, expected):
    parsed = parse_question(question)
    assert parsed == expected
    analysis.validate(parsed)


@pytest.mark.parametrize("question, reason", [
    ("Screen NIFTY 50 IT stocks for EMA 8, 16 and 50 and return over 30", "Threshold"),
    ("Screen NIFTY 50 IT stocks for return over 5% over 30 sessions and RSI", "Threshold"),
    ("Screen NIFTY 50 IT stocks for RSI above 60 over 3 sessions", "Threshold"),
    ("Screen NIFTY 50 IT stocks for RSI above 60 on each of the last 3 sessions", "Threshold"),
    ("Screen NIFTY 50 IT stocks except Infosys for RSI and return over 30 sessions", "Exclusions"),
    ("Screen NIFTY 50 IT stocks for RSI and return over 5 and 30 sessions", "Only one lookback"),
    ("Screen NIFTY 50 IT stocks for RSI, profits and return over 30 sessions", "verify every condition"),
    # 50 could be an EMA or the lookback.
    ("Screen NIFTY 50 IT stocks for EMA 8, 16 and 50 sessions", "which is the lookback"),
    ("Screen NIFTY 50 IT stocks for RSI 14 sessions", "which is the lookback"),
    ("Screen these NIFTY 50 IT stocks for RSI", "verify every condition"),
])
def test_a_session_lookback_does_not_hide_another_condition(question, reason):
    with pytest.raises(ValueError, match=reason):
        parse_question(question)


def test_sessions_can_edit_the_lookback():
    edited = parse_question("Make that 20 sessions", analysis.validate(TECH_DAILY))
    assert analysis.validate(edited) == analysis.validate(dict(TECH_DAILY, lookback=20))


IT_DAILY = dict(analysis="technicals", sector="tech")


@pytest.mark.parametrize("question, stated", [
    ("NIFTY 50 gainers in last hour still down today", dict(direction="gainers", filters=["day_down"])),
    ("Which Nifty 50 stocks gained in the last hour but are down today?", dict(direction="gainers", filters=["day_down"])),
    ("Which Nifty 50 stocks are down today but gained in the last hour?", dict(direction="gainers", filters=["day_down"])),
    ("Which Nifty 50 stocks gained in the last hour and are also up today?", dict(direction="gainers", filters=["day_up"])),
    ("Which Nifty 50 stocks gained in the last hour and are up vs yesterday's close?",
     dict(direction="gainers", filters=["day_up"])),
    ("Nifty 50 gainers and losers in the last hour that are down today", dict(filters=["day_down"])),
    ("NIFTY 50 stocks rising faster over the last hour", dict(filters=["rising_faster"])),
    ("NIFTY 50 stocks that reversed up in the last 15 minutes and are down today",
     dict(windows=[15], filters=["day_down", "reversed_up"])),
    ("NIFTY 50 gainers in the last hour with rising volatility", dict(direction="gainers", filters=["volatility_up"])),
    ("NIFTY 50 IT stocks EMA 8,16,50 bullish stack and RSI above 60", dict(IT_DAILY, filters=["rsi_gt_60", "ema_stack"])),
    ("NIFTY 50 IT stocks EMA 9, 21 RSI 7 below 40", dict(IT_DAILY, emas=[9, 21], rsi=7, filters=["rsi_lt_40"])),
    ("NIFTY 50 IT stocks above all their EMAs", dict(IT_DAILY, filters=["above_emas"])),
])
def test_a_compound_question_keeps_every_condition(question, stated):
    parsed = parse_question(question)
    assert parsed == recipe(**stated)
    assert analysis.validate(parsed)["filters"] == stated["filters"]


@pytest.mark.parametrize("question", [
    "NIFTY 50 gainers in the last hour not down today",
    "NIFTY 50 gainers in the last hour or down today",
    "NIFTY 50 gainers in the last hour with no rising volatility",
    "NIFTY 50 IT stocks with RSI above 60 for 3 days",
    "NIFTY 50 IT stocks with bullish aligned EMAs for 3 days",
    "NIFTY 50 IT stocks with bullish EMA alignment or RSI above 60",
    "NIFTY 50 IT stocks with RSI above 101",
    "NIFTY 50 IT stocks with RSI above 60 and below 70",
    "NIFTY 50 IT stocks with bearish EMA alignment",
    "NIFTY 50 stocks rising faster",  # no period, so none is assumed
    "NIFTY 50 IT stocks with RSI above 60 rising faster over the last hour",
])
def test_an_unlisted_or_mixed_filter_is_refused(question):
    with pytest.raises(ValueError):
        parse_question(question)


@pytest.mark.parametrize("question", [
    "Which Nifty 50 stocks gained in the last hour and today?",
    "Nifty 50 gainers today and in the last hour",
    "Nifty 50 movement over 15 minutes, 1 hour, today",
    "Which Nifty 50 stocks gained in the last hour but fell in the last 15 minutes?",
    "Which Nifty 50 stocks gained in the last hour and what was the change today?",
    "Nifty 50 stocks with RSI 14 that are up today but down over 30 days",
])
def test_a_second_condition_is_refused_with_two_steps(question):
    with pytest.raises(ValueError, match="Which of those are still down today"):
        parse_question(question)


@pytest.mark.parametrize("question, direction", [
    ("Nifty 50 gainers and losers in the last hour", "all"),
    ("How many Nifty 50 stocks gained and how many lost in the last hour?", "all"),
    ("Nifty 50 stocks up or down in the last hour today", "all"),
    ("Nifty 50 gainers and/or losers in the last hour", "all"),
    ("Nifty 50 gainers, and which stocks have lost in the last hour?", "all"),
    # Here "today" only says which session's last hour.
    ("Which Nifty 50 stocks gained in the last hour today?", "gainers"),
    ("Today, which Nifty 50 stocks fell in the last hour?", "losers"),
    # The first of the two suggested steps.
    ("NIFTY 50 gainers over the last 60 minutes", "gainers"),
])
def test_one_list_or_one_move_still_runs(question, direction):
    assert parse_question(question) == recipe(windows=[60], direction=direction)


def test_and_between_two_periods_is_not_a_second_condition():
    parsed = parse_question("Nifty 50 movement over 15 and 45 minutes today")
    assert parsed == recipe(windows=[15, 45])


@pytest.mark.parametrize("separator", [" ,", " and", ", and", " /"])
def test_repeated_separators_are_read_quickly(separator):
    # With a nested repeat, a few dozen of these would never finish.
    question = f"Nifty 50 gainers{separator * 120} in the last hour"
    assert parse_question(question) == LAST_HOUR


@pytest.mark.parametrize("question, windows", [
    ("Nifty 50 movement in the last one hour and 15 minutes", [75]),
    ("Nifty 50 movement in the past 2 hrs and 30 mins", [150]),
    ("Nifty 50 movement over 1 hour 15 minutes", [75]),
    # A list, a comma, a repeated "last" or no "last" keeps the periods apart.
    ("Nifty 50 movement in the last 1 hour and 15 minutes, 2 hours", [60, 15, 120]),
    ("Nifty 50 movement in the last hour, and 15 minutes", [60, 15]),
    ("Nifty 50 movement in the last hour and the last 15 minutes", [60, 15]),
    ("Nifty 50 movement over 1 hour and 15 minutes", [60, 15]),
    ("Nifty 50 movement in the last hour and 90 minutes", [60, 90]),
    ("Nifty 50 movement over 15 minutes, 1 hour, 2 hours, 5 hours", [15, 60, 120, 300]),
])
def test_only_a_clear_hour_and_minutes_is_one_period(question, windows):
    assert parse_question(question) == recipe(windows=windows)


def test_stated_periods_replace_the_defaults():
    # None of these values is a default, so a dropped period would show.
    assert parse_question(
        "Nifty 50 tech stocks technicals EMA 9,21 RSI 7 how far from 20 days close price"
    ) == recipe(analysis="technicals", sector="tech", emas=[9, 21], rsi=7, lookback=20)
    # Here 14 could be an EMA or the RSI period.
    with pytest.raises(ValueError, match="RSI period after RSI"):
        parse_question("Nifty 50 stocks EMA 8, 14 RSI")


@pytest.mark.parametrize("question", [
    "NIFTY 50 price velocity over 3 days",
    "Which NIFTY 50 stocks gained today?",
    "How much has Nifty moved up today?",
    "Is Nifty rising faster than before?",
])
def test_a_requested_day_is_not_replaced_by_the_default_hour(question):
    assert parse_question(question) is None


@pytest.mark.parametrize("question", [
    "NIFTY 50 volatility over 15 minutes, 1 hour",
    "Which NIFTY 50 stocks gained most in the last 45 mins?",
    "Which of Nifty 50's top 5 stocks gained in the last hour?",
    "Which NIFTY 50 stocks gained 45 in the last hour?",
    "Nifty 50's gainers in the last hour except banks",
    "NIFTY 500 gainers in the past hour",
    "Nifty 50 stocks with EMA 8 and SMA 16",
    "Nifty 50 gainers in 15 minutes above 3%",
    "Bank Nifty losers over the last hour",
    "Buy Nifty 50 gainers over the last hour",
])
def test_do_not_discard_unavailable_conditions(question):
    with pytest.raises(ValueError):
        parse_question(question)


COLUMNS = ["Stock", "60m %", "Motion", "Est. points", "Added later"]


def intraday_answer(*rows, direction="gainers"):
    """One earlier answer. Each row is a symbol, its motion and its estimated points."""
    return dict(
        recipe=analysis.validate(dict(kind="analysis", analysis="movement", direction=direction, windows=[60])),
        card=dict(
            title="NIFTY 50 gainers, 60 minutes", source="test", as_of="2026-01-06T10:20:00+05:30",
            warnings=["Partial result"], rows=[dict(label="Breadth, 60m", value="30 up")],
            table=dict(columns=COLUMNS, rows=[[s, 1.0, motion, points, "x"] for s, motion, points in rows]),
        ),
        cohort=[dict(symbol=s, return_pct=1.0, day_pct=-1.0 if s == "B" else 1.0) for s, *_ in rows],
    )


def symbols(result):
    assert [r[0] for r in result["card"]["table"]["rows"]] == [m["symbol"] for m in result["cohort"]]
    return [m["symbol"] for m in result["cohort"]]


MIXED = intraday_answer(
    ("A", "reversed up", 2.0), ("B", "reversed down", -3.0), ("C", "rising faster", 5.0),
    ("D", "falling faster", -1.0), ("E", None, None), ("F", "slowing up", 0.0),
)


@pytest.mark.parametrize("question, expected", [
    ("Which of those reversed up?", ["A"]),
    ("which of them reversed down?", ["B"]),
    ("Which ones have turned lower?", ["B"]),
    ("which of those are rising faster?", ["C"]),
    ("How many of the gainers are gaining faster than before?", ["C"]),
    ("Which of those are falling faster?", ["D"]),
    ("Which of those contributed the most points?", ["C", "A"]),
    ("Which of these stocks contributed most to Nifty 50?", ["C", "A"]),
    ("Which of those were the biggest drags?", ["B", "D"]),
    ("Which of those dragged Nifty the most?", ["B", "D"]),
])
def test_followup_filters_the_last_table_at_its_own_cutoff(question, expected):
    result = analysis.refine(question, MIXED)
    assert symbols(result) == expected
    card = result["card"]
    assert card["as_of"] == MIXED["card"]["as_of"] and card["warnings"] == ["Partial result"]
    assert card["table"]["columns"] == COLUMNS and card["rows"] == []
    assert result["reference"] == MIXED["recipe"]
    assert "unavailable for 1." in result["answer"]
    assert len(MIXED["cohort"]) == len(MIXED["card"]["table"]["rows"]) == 6


def test_points_followups_show_five_and_say_how_many_there_were():
    prior = intraday_answer(*((f"S{i}", "rising faster", float(i)) for i in range(1, 8)))
    top = analysis.refine("Which of those contributed the most points?", prior)
    assert symbols(top) == ["S7", "S6", "S5", "S4", "S3"]
    assert "5 of 7 stocks with positive estimated points over 60 minutes" in top["answer"]
    drags = analysis.refine("Which of those are the biggest drags?", prior)
    assert symbols(drags) == [] and "0 of 0 stocks with negative" in drags["answer"]


def test_followups_can_be_chained_and_then_compared_with_the_day():
    prior = intraday_answer(("A", "rising faster", 1.0), ("B", "rising faster", 4.0), ("C", "slowing up", 9.0))
    faster = analysis.refine("Which of those are rising faster?", prior)
    top = analysis.refine("Which of those contributed the most points?", faster)
    assert symbols(top) == ["B", "A"] and top["reference"] == prior["recipe"]
    day = analysis.refine("Which of those are down today?", top)
    assert [m["symbol"] for m in day["cohort"]] == ["B"] and day["reference"] == prior["recipe"]
    # The day answer has no motion, so nothing is guessed.
    assert "no Motion column" in analysis.refine("Which of those reversed up?", day)["answer"]
    # Each title keeps its screen and says when a filter is left out. A repeat adds nothing.
    screen = "NIFTY 50 gainers, 60 minutes"
    assert top["card"]["title"] == f"{screen} · rising faster · top positive points"
    assert day["card"]["title"] == f"{screen} · … · top positive points · down versus previous close"
    again = analysis.refine("Which of those are rising faster?", faster)
    assert again["card"]["title"] == faster["card"]["title"] == f"{screen} · rising faster"


def screen(*rows):
    """Fresh evidence shaped like the real gainers table: symbol, day %, motion, volatility and prior volatility."""
    return dict(
        summary="4 stocks rose.",
        card=dict(
            title="NIFTY 50 gainers, 60 minutes", source="test", as_of="2026-01-06T10:20:00+05:30",
            warnings=["Estimates."], rows=[dict(label="Breadth, 60m", value="4 up")],
            table=dict(
                columns=["Stock", "60m %", "Day %", "Motion", "Est. points", "Volatility %", "Prior volatility %"],
                rows=[[s, 1.0, day, motion, 1.0, now, before] for s, day, motion, now, before in rows],
            ),
        ),
        cohort=[dict(symbol=s, return_pct=1.0, day_pct=day, volatility_pct=now, prior_volatility_pct=before)
                for s, day, _, now, before in rows],
    )


FRESH = screen(
    ("A", -1.0, "rising faster", 0.3, 0.2), ("B", 2.0, "rising faster", 0.3, 0.2),
    ("C", None, "rising faster", 0.3, 0.2), ("D", -2.0, "reversed up", 0.1, 0.2),
)
GAINERS = analysis.validate(LAST_HOUR)


def run_saved(monkeypatch, sample, *filters, interactive=False):
    monkeypatch.setattr(analysis.intraday, "run", lambda db, recipe, now: sample)
    monkeypatch.setattr(analysis.intraday, "interactive", AsyncMock(return_value=sample))
    rule = analysis.validate(dict(GAINERS, title="", **({"filters": list(filters)} if filters else {})))
    return asyncio.run(analysis.evaluate(nullcontext, rule, None, interactive=interactive))


@pytest.mark.parametrize("interactive", [False, True])  # a scheduled check, then a chat question
def test_every_run_applies_the_filters_to_fresh_evidence(monkeypatch, interactive):
    before = deepcopy(FRESH)
    result = run_saved(monkeypatch, FRESH, "day_down", "rising_faster", interactive=interactive)
    assert symbols(result) == ["A"]
    # C rises faster, but its day change is not known.
    gap = "1 left out of the filtered list because a value is missing."
    assert result["summary"] == (
        f"1 of 4 stocks match all filters: down versus previous close, rising faster. {gap} Before filters: 4 stocks rose."
    )
    card = result["card"]
    assert card["title"] == "NIFTY 50 gainers, 60 minutes · down versus previous close · rising faster"
    assert card["warnings"] == ["Estimates.", gap] and card["as_of"] == FRESH["card"]["as_of"]
    assert [r["label"] for r in card["rows"]] == ["Matches all filters", "Before filters · Breadth, 60m"]
    assert "matched" not in result and FRESH == before
    assert symbols(run_saved(monkeypatch, FRESH, "volatility_up", "day_up", interactive=interactive)) == ["B"]
    assert run_saved(monkeypatch, FRESH, interactive=interactive) == before


def test_a_filter_without_its_evidence_shows_no_list(monkeypatch):
    early = screen(("A", 1.0, None, None, None), ("B", 1.0, None, None, None))
    older = deepcopy(FRESH)
    for member in older["cohort"]:
        del member["volatility_pct"], member["prior_volatility_pct"]
    for sample, token in ((early, "rising_faster"), (early, "volatility_up"), (older, "volatility_up")):
        result = run_saved(monkeypatch, sample, token)
        assert set(result) == {"summary", "matched"} and result["matched"] is None
        assert "unavailable, so no list is shown" in result["summary"]
    nothing = run_saved(monkeypatch, FRESH, "reversed_up", "day_up")
    assert symbols(nothing) == [] and nothing["summary"].startswith("0 of 4 stocks match")


@pytest.mark.parametrize("filters", [
    ["cheap"], ["day_pct < 0"], ["DAY_DOWN"], ["rsi_gt_60"], ["day_down", "day_down"], ["day_up", "day_down"],
    ["rising_faster", "reversed_up"], ["day_up"] * 5, "day_up", None, [1],
])
def test_only_listed_filters_of_the_same_type_are_valid(filters):
    with pytest.raises(ValueError):
        analysis.validate(dict(GAINERS, filters=filters))


def test_recipes_change_only_when_a_filter_is_used():
    assert "filters" not in GAINERS and "filters" not in analysis.validate(dict(GAINERS, filters=[]))
    ruled = analysis.validate(dict(GAINERS, title="", filters=["day_down"]))
    assert ruled == dict(GAINERS, title=f"{GAINERS['title']} · down versus previous close", filters=["day_down"])
    assert analysis.validate(ruled) == ruled
    with pytest.raises(ValueError):
        analysis.validate(dict(kind="analysis", analysis="technicals", emas=[8], filters=["ema_stack"]))


def test_followups_build_one_saveable_rule_that_repeats_their_result(monkeypatch):
    prior = dict(FRESH, recipe=GAINERS)
    before = deepcopy(prior)
    down = analysis.refine("Which of those are still down today?", prior)
    assert symbols(down) == ["A", "D"] and down["recipe"]["filters"] == ["day_down"]
    faster = analysis.refine("Which of those are rising faster?", down)
    louder = analysis.refine("Which of those are more volatile than before?", faster)
    assert symbols(louder) == ["A"] and louder["reference"] == down["reference"] == GAINERS
    rule = louder["recipe"]
    assert rule["filters"] == ["day_down", "rising_faster", "volatility_up"]
    assert symbols(run_saved(monkeypatch, FRESH, *rule["filters"])) == symbols(louder)
    assert prior == before
    # A chosen name stays.
    named = analysis.refine("Which of those reversed up?", dict(prior, recipe=dict(GAINERS, title="Mine")))
    assert named["recipe"]["title"] == "Mine"


def test_a_ranking_or_opposite_filter_cannot_be_saved():
    prior = dict(FRESH, recipe=GAINERS)
    top = analysis.refine("Which of those contributed the most points?", prior)
    after = analysis.refine("Which of those are down today?", top)
    down = analysis.refine("Which of those are down today?", prior)
    opposite = analysis.refine("Which of those are up today?", down)
    for result in (top, after, opposite):
        assert "recipe" not in result and result["reference"] == GAINERS
    assert symbols(after) == ["A", "D"] and symbols(opposite) == []


def answer_at(**card):
    """A was up and B was down on the day of an answer with this card time."""
    prior = intraday_answer(("A", None, 1.0), ("B", None, 1.0))
    rest = {key: value for key, value in prior["card"].items() if key != "as_of"}
    return dict(prior, card=dict(rest, **card))


@pytest.mark.parametrize("as_of, cutoff", [
    ("2026-12-24T12:15:00+05:30", "12:15 IST on 24 Dec 2026"),
    ("2026-12-24T06:45:00Z", "12:15 IST on 24 Dec 2026"),
    ("2026-12-24T19:00:00+00:00", "00:30 IST on 25 Dec 2026"),
])
def test_day_followup_states_the_time_of_the_old_answer(as_of, cutoff):
    prior = answer_at(as_of=as_of)
    result = analysis.refine("Which of those are still down today?", prior)
    assert result["answer"] == (
        f"1 of 2 priced stocks were down at {cutoff} versus the previous close. "
        "0 missing previous closes. Same cutoff as the last answer."
    )
    assert symbols(result) == ["B"] and result["card"]["table"]["rows"] == [["B", 1.0, -1.0]]
    assert result["card"]["as_of"] == as_of and result["card"]["warnings"] == ["Partial result"]
    # Asking again keeps the same time.
    assert cutoff in analysis.refine("Which of those are down today?", result)["answer"]


@pytest.mark.parametrize("card", [
    {}, {"as_of": None}, {"as_of": ""}, {"as_of": "yesterday"}, {"as_of": 5},
    {"as_of": "2026-12-24"}, {"as_of": "2026-12-24T12:15:00"},  # no time, or no timezone
])
def test_day_followup_never_invents_a_missing_time(card):
    result = analysis.refine("Which of those are still down today?", answer_at(**card))
    assert result["answer"] == (
        "1 of 2 priced stocks were down versus the previous close. "
        "0 missing previous closes. The cutoff time of the last answer is not known."
    )
    assert symbols(result) == ["B"]
    assert {key: result["card"][key] for key in ("as_of",) if key in result["card"]} == card


def test_motion_and_points_name_the_only_window_they_cover():
    prior = dict(MIXED, recipe=dict(MIXED["recipe"], windows=[15, 60, 300]))
    for question in ("Which of those reversed up?", "Which of those contributed the most points?"):
        assert " over 15 minutes" in analysis.refine(question, prior)["answer"]
    older = dict(MIXED, recipe=dict(kind="analysis", direction="gainers"))  # saved without windows
    assert "minutes" not in analysis.refine("Which of those reversed up?", older)["answer"]


@pytest.mark.parametrize("question", [
    "How many of the gainers are down today?",
    "Which of those gainers are up today?",
])
def test_day_followups_do_not_treat_another_list_as_the_gainers(question):
    for direction in ("all", "losers"):
        prior = intraday_answer(("A", None, 1.0), ("B", None, -1.0), direction=direction)
        result = analysis.refine(question, prior)
        assert set(result) == {"answer"} and "not a list of gainers" in result["answer"]
    prior = intraday_answer(("A", None, 1.0), ("B", None, 1.0))
    assert symbols(analysis.refine(question, prior)) == (["B"] if "down" in question else ["A"])


@pytest.mark.parametrize("question", [
    "Which of those reversed?",
    "Which of those reversed up except banks?",
    "Which of those are not rising faster?",
    "Which of those are rising faster over 15 minutes?",
    "Which of those contributed the most points in 2 hours?",
    "Which of those rose the most?",
    "Which of the losers reversed up?",
])
def test_unclear_followups_never_run_a_check(question):
    assert set(analysis.refine(question, MIXED)) == {"answer"}


def test_table_followups_leave_other_questions_alone():
    asked = "Which of those reversed up?"
    assert set(analysis.refine(asked, {})) == {"answer"}
    assert analysis.refine("Which of those had the most impact?", dict(card={"source": "news"})) is None
    assert analysis.refine("Which of those are banks?", MIXED) is None
    assert analysis.refine(
        "Nifty 50 tech stocks technicals. How much these stocks contributed to nifty 50 points.", MIXED
    ) is None


DAILY = dict(
    recipe=analysis.validate(dict(kind="analysis", analysis="technicals", emas=[8, 50])),
    card=dict(
        title="NIFTY 50 daily technicals", source="test", as_of="2026-01-06T15:30:00+05:30",
        warnings=[], rows=[],
        table=dict(columns=["Symbol", "RSI 14", "EMA alignment"], rows=[["A", 65.0, "Up"], ["B", 35.0, "Down"]]),
    ),
)


class Chat:
    """A conversation through the service. New screens and the model are only counted."""

    def __init__(self, monkeypatch):
        self.history = []
        self.evaluate = AsyncMock(side_effect=lambda *args, **kwargs: dict(summary="New screen"))
        self.infer = AsyncMock(return_value=None)
        monkeypatch.setattr(analysis, "evaluate", self.evaluate)
        monkeypatch.setattr(pi, "parse", self.infer)

    def saw(self, turn, skill="analysis", scope="NIFTY"):
        self.history.append(dict(turn, skill=skill, scope=scope, text=""))
        return self

    def ask(self, text, scope="NIFTY"):
        message = Message(message_id=uuid4(), thread_id=uuid4(), text=text, scope=scope)
        reply = asyncio.run(service.answer(message, self.history, None, None, "app:test"))
        self.history.append(reply)
        return reply


@pytest.fixture
def chat(monkeypatch):
    return Chat(monkeypatch)


@pytest.mark.parametrize("prior, question", [
    (MIXED, "How many of them fell in the last 15 minutes?"),
    (MIXED, "Which of those stocks gained in the last 15 minutes?"),
    (MIXED, "Of those, which gained in the last 15 minutes?"),
    (MIXED, "Show these over 15 minutes"),  # gainers over another window are other stocks
    (MIXED, "Which of those are banks?"),
    (DAILY, "Which of those have RSI 70?"),
    (DAILY, "Which of those gained over the last hour?"),
    (None, "Which of those stocks gained in the last 15 minutes?"),
])
def test_a_picked_group_is_never_replaced_by_a_new_screen(chat, prior, question):
    if prior:
        chat.saw(prior)
    turn = chat.ask(question)
    assert turn["answer"] == analysis.GROUP_HELP and "card" not in turn and "recipe" not in turn
    chat.evaluate.assert_not_awaited()
    chat.infer.assert_not_awaited()


def test_a_narrowed_answer_is_not_widened_but_a_named_screen_still_runs(chat):
    chat.saw(MIXED)
    assert symbols(chat.ask("Which of those reversed up?")) == ["A"]
    assert chat.ask("and losers?")["answer"] == analysis.GROUP_HELP
    # After a refusal it is no longer clear what "it" means.
    assert chat.ask("make it 15 minutes")["answer"] == analysis.GROUP_HELP
    chat.evaluate.assert_not_awaited()
    assert chat.ask("NIFTY 50 gainers in the last 15 minutes")["recipe"]["windows"] == [15]
    assert chat.ask("make it 45 minutes")["recipe"]["windows"] == [45]


def test_a_new_period_right_after_a_narrowed_answer_reruns_the_screen(chat):
    chat.saw(MIXED)
    assert symbols(chat.ask("Which of those are down today?")) == ["B"]
    found = dict(card=MIXED["card"], cohort=MIXED["cohort"])
    chat.evaluate.side_effect = lambda *args, **kwargs: dict(summary="New screen.", **found)
    turn = chat.ask("Make that 30 minutes")
    changed = turn["recipe"]
    assert changed["windows"] == [30] and changed["direction"] == "gainers"
    assert turn["answer"] == (
        "New screen. This is a fresh screen, so your earlier follow-up filters were not applied."
    )
    # Nothing was filtered since, so there is nothing to explain.
    assert chat.ask("Make that 45 minutes")["answer"] == "New screen."
    # A screen that could not run says only that.
    assert symbols(chat.ask("Which of those are down today?")) == ["B"]
    chat.evaluate.side_effect = lambda *args, **kwargs: dict(summary="Prices are missing.", matched=None)
    assert chat.ask("Make that 30 minutes")["answer"] == "Prices are missing."
    for text in ("Make those 30 minutes", "Make that 30 minutes for those stocks", "Make that losers"):
        assert not analysis.changes_period(text)


def test_a_compound_question_runs_and_its_filters_survive_edits(chat):
    turn = chat.ask("Which Nifty 50 stocks gained in the last hour but are down today?")
    assert turn["recipe"]["filters"] == ["day_down"] and "reference" not in turn
    assert chat.evaluate.await_args.args[1] == turn["recipe"]
    # The filter was part of the question, so a new period keeps it.
    edited = chat.ask("Make that 30 minutes")["recipe"]
    assert edited["windows"] == [30] and edited["filters"] == ["day_down"]
    assert chat.ask("Show these over 15 minutes")["answer"] == analysis.GROUP_HELP
    chat.infer.assert_not_awaited()


def test_a_screen_request_with_a_session_lookback_runs(chat):
    turn = chat.ask(
        "Screen NIFTY 50 IT stocks for EMA 8, 16 and 50, RSI, return over 30 sessions and points contributed to NIFTY 50."
    )
    assert turn["recipe"] == analysis.validate(TECH_DAILY)
    chat.evaluate.assert_awaited_once()
    chat.infer.assert_not_awaited()


@pytest.mark.parametrize("found", [True, False])
def test_screen_news_states_both_periods_and_no_cause(chat, monkeypatch, found):
    rows = [dict(label="06 Jan 09:00 IST · A", value="A wins a contract", url="https://example.test/a")] if found else []
    news = AsyncMock(return_value=(dict(rows=rows, warnings=[]), "Headline count."))
    monkeypatch.setattr(service.agents, "screen_news", news)
    chat.evaluate.side_effect = lambda *args, **kwargs: deepcopy(FRESH)
    turn = chat.ask("NIFTY 50 gainers in the last hour and related news")
    news.assert_awaited_once_with(["A", "B", "C", "D"])
    assert "Headline count." in turn["answer"]
    for text in (turn["answer"], " ".join(turn["card"]["warnings"])):
        assert ("covers 60 minutes" in text and "last 24 hours" in text and "don’t show why" in text) is found


def test_news_from_the_same_window_is_refused_with_the_reason():
    for question in (
        "NIFTY 50 gainers in the last hour and news in the same window",
        "NIFTY 50 gainers in the last hour with news from the last hour",
    ):
        with pytest.raises(ValueError, match="can’t limit it to the screen’s own window.*doesn’t show what caused it"):
            parse_question(question)


def test_a_followup_filter_is_saveable_but_a_new_period_resets_it(chat):
    chat.saw(dict(FRESH, recipe=GAINERS))
    assert chat.ask("Which of those are down today?")["recipe"]["filters"] == ["day_down"]
    assert "filters" not in chat.ask("Make that 30 minutes")["recipe"]


def test_a_second_condition_never_reaches_a_screen_or_the_model(chat):
    turn = chat.ask("Which Nifty 50 stocks gained in the last hour but fell in the last 15 minutes?")
    assert turn["analysis_gap"] and "Which of those are still down today?" in turn["answer"]
    chat.evaluate.assert_not_awaited()
    chat.infer.assert_not_awaited()
    for question in (
        "How many NIFTY 50 stocks gained in the last hour?",
        "NIFTY 50 IT stocks EMA 8, 16, 50 and RSI 14",
    ):
        assert "recipe" in chat.ask(question)
    chat.infer.assert_not_awaited()


def test_a_refusal_in_another_scope_clears_the_group(chat):
    asked = "Which of those reversed up?"
    chat.saw(MIXED)
    refused = chat.ask(asked, "BANKNIFTY")
    assert refused["scope"] == "BANKNIFTY" and "card" not in refused
    retry = chat.ask(asked)
    assert "Ask for intraday" in retry["answer"] and "card" not in retry
    chat.history.clear()
    assert chat.saw(MIXED).ask(asked)["scope"] == "NIFTY"


def test_an_unfiltered_screen_can_still_be_edited(chat):
    chat.saw(DAILY)
    assert chat.ask("Show these with EMA 5 and 20")["recipe"]["emas"] == [5, 20]
    # A question that names its own group first is a new screen, not a follow-up.
    asked = "Nifty 50 tech stocks technicals EMA 8,16 RSI 14 and contribution of these stocks to Nifty 50 points"
    assert chat.ask(asked)["recipe"]["sector"] == "tech"


@pytest.mark.parametrize("prior, refused, retry", [
    (MIXED, "Which of those reversed?", "Which of those reversed up?"),
    (MIXED, "Which of those gained more than 2% in the last 15 minutes?", "Which of those reversed up?"),
    (MIXED, "How many of them fell in the last 15 minutes?", "Which of those reversed up?"),
    (DAILY, "Which of those have EMA alignment?", "Which of those have bullish EMA alignment?"),
])
def test_a_refused_followup_keeps_the_group_for_a_retry(chat, prior, refused, retry):
    chat.saw(prior)
    for _ in range(2):
        assert "card" not in chat.ask(refused)
    turn = chat.ask(retry)
    assert [row[0] for row in turn["card"]["table"]["rows"]] == ["A"]
    assert turn["card"]["as_of"] == prior["card"]["as_of"]
    chat.evaluate.assert_not_awaited()
    chat.infer.assert_not_awaited()


def test_a_retry_never_reaches_past_another_subject_or_scope(chat):
    refusal, asked = dict(answer="Not supported"), "Which of those reversed up?"
    chat.saw(MIXED).saw(dict(card={"source": "news"}), skill="news").saw(refusal)
    assert "Ask for intraday" in chat.ask(asked)["answer"]
    chat.history.clear()
    chat.saw(MIXED, scope="INFY").saw(refusal)
    assert "Ask for intraday" in chat.ask(asked)["answer"]
    # A refused new screen is a new subject too.
    chat.history.clear()
    chat.saw(MIXED)
    assert chat.ask("Nifty 50 bank gainers over 15 minutes above 3%")["analysis_gap"]
    assert "Ask for intraday" in chat.ask(asked)["answer"]


def test_the_model_keeps_its_history_and_cannot_widen_a_group(chat):
    chat.saw(MIXED)
    refusal = chat.ask("Which of those reversed?")
    chat.infer.return_value = pi.Intent(skill="analysis", scope="NIFTY", analysis=dict(analysis="technicals"))
    assert chat.ask("Which of those look strongest?")["answer"] == analysis.GROUP_HELP
    assert chat.infer.await_args.args[1] is refusal
    chat.evaluate.assert_not_awaited()


def test_followup_cannot_ignore_an_extra_condition():
    prior = dict(card={"source": "test"}, cohort=[])
    assert "cohort" not in analysis.refine("Which of those are down today except banks?", prior)


MIXED_ASK = "NIFTY 50 gainers in the last hour with daily RSI above 50"


@pytest.mark.parametrize("asked, edit, changed", [
    ("NIFTY 50 IT stocks with RSI above 60", "Make that RSI above 55", dict(filters=["rsi_gt_55"])),
    ("NIFTY 50 IT stocks with RSI above 60", "Make that RSI below 40", dict(filters=["rsi_lt_40"])),
    # The other end of a range stays.
    ("NIFTY 50 IT stocks with RSI above 40 and RSI below 60", "Make that RSI above 45",
     dict(filters=["rsi_lt_60", "rsi_gt_45"])),
    # An edit to the daily columns keeps the intraday window, direction and other filters.
    (MIXED_ASK, "Make that RSI 7", dict(rsi=7)),
    (MIXED_ASK, "Make that daily RSI above 55", dict(filters=["rsi_gt_55"])),
    (MIXED_ASK, "Use EMA 9, 21", dict(emas=[9, 21])),
    (MIXED_ASK, "Make that 30 minutes", dict(windows=[30])),
    ("NIFTY 50 gainers in the last hour still down today with daily RSI above 50", "Make that RSI above 55",
     dict(filters=["day_down", "rsi_gt_55"])),
])
def test_an_edit_changes_only_what_it_names(asked, edit, changed):
    first = analysis.validate(parse_question(asked))
    edited = analysis.validate(parse_question(edit, first))
    assert edited == analysis.validate({**first, "title": "", **changed})


def test_an_edited_threshold_reaches_the_screen(chat):
    chat.ask("NIFTY 50 IT stocks with RSI above 60")
    assert chat.ask("Make that RSI above 55")["recipe"]["filters"] == ["rsi_gt_55"]
    assert chat.evaluate.await_args.args[1]["filters"] == ["rsi_gt_55"]


def test_naming_technicals_still_leaves_the_intraday_screen():
    edited = parse_question("Show daily technicals instead", analysis.validate(parse_question(MIXED_ASK)))
    assert edited["analysis"] == "technicals" and edited["direction"] == "all" and "include_daily" not in edited


@pytest.mark.parametrize("question", [
    "NIFTY 50 gainers in the last hour with rising daily RSI",
    "NIFTY 50 movement in the last hour with falling daily RSI",
    "NIFTY 50 gainers in the last hour with daily RSI above 55 and rising",
    "NIFTY 50 gainers in the last hour with daily EMA 8, 16 rising",
    "NIFTY 50 stocks in the last hour with daily RSI rising faster",
])
def test_an_indicator_trend_is_refused_not_read_as_a_price_move(question):
    with pytest.raises(ValueError, match="RSI or an EMA is rising or falling"):
        parse_question(question)


def test_a_price_move_beside_an_indicator_still_runs():
    gained = parse_question("NIFTY 50 stocks with daily RSI above 55 that gained in the last hour")
    assert gained == recipe(direction="gainers", include_daily=True, filters=["rsi_gt_55"])
    faster = parse_question("NIFTY 50 stocks rising faster in the last hour with daily RSI above 55")
    assert faster == recipe(include_daily=True, filters=["rising_faster", "rsi_gt_55"])
    assert parse_question("Is INFY RSI rising?") is None


def daily_close(as_of):
    return dict(
        as_of=as_of, source="Daily", warnings=[],
        table=dict(
            columns=["Symbol", "Close", "EMA 8", "EMA 16", "EMA 50", "RSI 14",
                     "Return % (30)", "Weight %", "Points (30)", "EMA alignment"],
            rows=[[symbol, 110, 105, 104, 101, level, 4, 2, 10, "Up"]
                  for symbol, level in [("B", 56), ("A", 55)]],
        ),
    )


BEFORE, SAME_DAY = "2026-01-05T15:30:00+05:30", "2026-01-06T15:30:00+05:30"


@pytest.mark.parametrize("closes, pending, reads", [
    ([BEFORE], False, 1),
    ([SAME_DAY, BEFORE], False, 2),  # the intraday prices stop before today's close
    ([BEFORE, BEFORE], True, 2),  # the newest close is not stored yet
    ([SAME_DAY, SAME_DAY], False, 2),  # still later than the prices, so nothing is shown
])
def test_daily_values_are_never_later_than_the_intraday_prices(monkeypatch, closes, pending, reads):
    now, asked = datetime.fromisoformat("2026-01-06T18:00:00+05:30"), []

    def daily(db, settings, at):
        asked.append(at)
        return dict(card=daily_close(closes[len(asked) - 1]), pending_close=pending and len(asked) == 1)

    monkeypatch.setattr(analysis.intraday, "run", lambda *_: FRESH)
    monkeypatch.setattr(analysis.technicals, "run", daily)
    rule = analysis.validate(recipe(direction="gainers", include_daily=True, filters=["rsi_gt_55"]))
    result = asyncio.run(analysis.evaluate(nullcontext, rule, now))
    cutoff = datetime.fromisoformat(FRESH["card"]["as_of"])
    assert asked == [now, cutoff - timedelta(microseconds=1)][:reads]
    if closes[-1] == SAME_DAY:
        assert set(result) == {"summary", "matched"} and result["matched"] is None
    else:
        assert symbols(result) == ["B"] and "15:30 IST on 5 Jan 2026" in result["summary"]
        assert result["card"]["as_of"] == FRESH["card"]["as_of"]


@pytest.mark.parametrize("interactive", [False, True])
def test_explicit_daily_filters_join_by_symbol_before_screening(monkeypatch, interactive):
    recipe = analysis.validate(parse_question(
        "NIFTY 50 gainers in the last hour with daily EMA 8, 16, 50 bullish stack and RSI above 55"
    ))
    assert recipe["include_daily"] and recipe["filters"] == ["rsi_gt_55", "ema_stack"]
    assert recipe["windows"] == [60] and recipe["direction"] == "gainers"
    monkeypatch.setattr(analysis.intraday, "run", lambda *_: FRESH)
    monkeypatch.setattr(analysis.intraday, "interactive", AsyncMock(return_value=FRESH))
    monkeypatch.setattr(analysis.technicals, "run", lambda *_: {"card": daily_close(BEFORE)})
    result = asyncio.run(analysis.evaluate(nullcontext, recipe, None, interactive=interactive))
    assert symbols(result) == ["B"]
    assert result["cohort"] == FRESH["cohort"][1:2]
    assert "05 Jan" in result["summary"] or "5 Jan" in result["summary"]
    assert result["card"]["as_of"] == FRESH["card"]["as_of"]
    with pytest.raises(ValueError):
        analysis.validate({**recipe, "filters": ["rsi_gt_55", "rsi_lt_50"]})


def test_broad_window_question_resets_earlier_sector_and_direction():
    prior = parse_question("NIFTY 50 IT losers over the last 15 minutes")
    fresh = parse_question("What changed in the last hour?", prior)
    assert (fresh["windows"], fresh["sector"], fresh["direction"]) == ([60], None, "all")
    edit = parse_question("Change that to 30 minutes", prior)
    assert (edit["windows"], edit["sector"], edit["direction"]) == ([30], "tech", "losers")
