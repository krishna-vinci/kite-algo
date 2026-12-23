"""Preserve the actual question across local parsing, scope changes and corrections."""

import pytest

from backend.assistant import analysis
from backend.assistant.analysis_parser import parse_question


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


@pytest.mark.parametrize("question", [
    "NIFTY 500 gainers in the past hour",
    "Nifty 50 stocks with EMA 8 and SMA 16",
    "Nifty 50 gainers in 15 minutes above 3%",
    "Bank Nifty losers over the last hour",
    "Buy Nifty 50 gainers over the last hour",
])
def test_do_not_discard_unavailable_conditions(question):
    with pytest.raises(ValueError):
        parse_question(question)


def test_followup_cannot_ignore_an_extra_condition():
    prior = dict(card={"source": "test"}, cohort=[])
    assert "cohort" not in analysis.refine("Which of those are down today except banks?", prior)
