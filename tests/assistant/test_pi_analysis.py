import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from backend.assistant import pi
from backend.assistant.router import Message


def ask(monkeypatch, text, analysis, previous=None, **extra):
    data = {"skill": "analysis", "scope": "NIFTY", "analysis": analysis, **extra}
    infer = AsyncMock(return_value=data)
    monkeypatch.setattr(pi, "request", infer)
    message = Message(message_id=uuid4(), thread_id=uuid4(), text=text, scope="NIFTY")
    return asyncio.run(pi.parse(message, previous)), infer


def movement(**values):
    return dict(analysis="movement", **values)


def technicals(**values):
    return dict(analysis="technicals", **values)


@pytest.mark.parametrize(
    "text,fields",
    [
        (
            "Show IT gainers over 5, 15 and 30 minutes",
            movement(sector="IT", windows=[5, 15, 30], direction="gainers"),
        ),
        ("NIFTY 50 losers in the last hour", movement(windows=[60], direction="losers")),
        ("Which banks moved in fifteen minutes and 2 hours?", movement(sector="banks", windows=[120, 15])),
        ("5-, 15- and 30-minute movement of each sector", movement(windows=[5, 15, 30])),
        ("How are auto stocks moving?", movement(sector="auto")),
        (
            "Daily technicals for banks: EMA 8, 21 and 50, RSI 9, last 10 sessions",
            technicals(sector="banks", emas=[8, 21, 50], rsi=9, lookback=10),
        ),
        ("20-day and 50-day EMA for NIFTY 50 energy", technicals(sector="energy", emas=[20, 50])),
        ("EMA 8 RSI 14 for pharma", technicals(sector="pharma", emas=[8], rsi=14)),
        ("Technicals of metal stocks", technicals(sector="metal")),
    ],
)
def test_accept_values_stated_in_the_question(monkeypatch, text, fields):
    intent, _ = ask(monkeypatch, text, fields)
    expected = {"sector": None, **pi.ANALYSIS_DEFAULTS, **fields}
    expected["windows"] = sorted(expected["windows"])
    assert intent.skill == "analysis"
    assert intent.analysis == expected


@pytest.mark.parametrize(
    "text,fields",
    [
        # Invented, dropped or misassigned values.
        ("Bank movement in 15 minutes", movement(windows=[30])),
        ("Bank movement in 5 and 15 minutes", movement(windows=[5])),
        ("Bank movement in 15 minutes", movement(windows=[15], sector="Pharma")),
        ("Bank gainers in 15 minutes", movement(windows=[15])),
        ("Bank movement in 15 minutes", movement(windows=[15], direction="losers")),
        ("EMA 8, RSI 14 for banks", technicals(emas=[14], rsi=8)),
        ("EMA 14 for banks", technicals()),
        ("EMA 20 for banks", movement()),
        # Conditions the fields cannot hold.
        ("Top 5 bank gainers in 15 minutes", movement(windows=[15], direction="gainers")),
        ("Banks with RSI above 70", technicals()),
        ("Banks with RSI above 70", technicals(rsi=70)),
        ("MACD technicals for banks", technicals()),
        ("Banks with rising EMA 20", technicals(emas=[20])),
        ("Bank movement over 3 days", movement()),
        ("Bank movement today", movement()),
        ("15 minute EMA 20 for banks", technicals(emas=[20])),
        ("BANKNIFTY movement in 15 minutes", movement(windows=[15])),
        ("Bank movement every 15 minutes", movement(windows=[15])),
        ("Alert me on bank movement in 15 minutes", movement(windows=[15])),
    ],
)
def test_reject_fields_that_differ_from_the_question(monkeypatch, text, fields):
    assert ask(monkeypatch, text, fields)[0] is None


@pytest.mark.parametrize(
    "fields",
    [
        None,
        {},
        movement(windows=[]),
        movement(windows=[0]),
        movement(windows=[301]),
        movement(windows=[15, 15]),
        movement(windows=["15"]),
        movement(windows=[1, 2, 3, 4, 5, 6]),
        movement(direction="up"),
        movement(sector=""),
        movement(schedule="interval"),
        movement(tool="trade"),
        technicals(emas=[1]),
        technicals(emas=[201]),
        technicals(rsi=101),
        technicals(rsi=True),
        technicals(lookback=0),
    ],
)
def test_reject_malformed_analysis(fields):
    with pytest.raises(ValueError):
        pi.Intent(skill="analysis", scope="NIFTY", analysis=fields)


@pytest.mark.parametrize(
    "extra",
    [
        {"scope": "INFY"},
        {"follow": True},
        {"detail": "changes"},
        {"below": 10},
        {"workflow": "NIFTY 50 brief"},
        {"skill": "breadth"},
    ],
)
def test_analysis_cannot_carry_other_authority(monkeypatch, extra):
    fields = movement(windows=[15])
    assert ask(monkeypatch, "Movement in 15 minutes", fields, **extra)[0] is None


def test_defaults_are_not_shared_between_intents():
    first = pi.Intent(skill="analysis", scope="NIFTY", analysis=movement())
    first.analysis["windows"].append(99)
    second = pi.Intent(skill="analysis", scope="NIFTY", analysis=movement())
    assert second.analysis["windows"] == pi.ANALYSIS_DEFAULTS["windows"] == [60]


def test_prior_private_fields_are_not_sent(monkeypatch):
    fields = movement(windows=[15])
    text = "Movement in 15 minutes"
    prior = dict(skill="breadth", scope="NIFTY", answer="private", card={"rows": []})
    _, infer = ask(monkeypatch, text, fields, prior)
    sent = infer.await_args.kwargs
    assert set(sent) == {"session", "text", "scope", "previous"}
    assert sent["previous"] == {"skill": "breadth", "scope": "NIFTY"}
    for skill in ("journal", "exposure", "analysis"):
        _, infer = ask(monkeypatch, text, fields, dict(prior, skill=skill))
        assert infer.await_args.kwargs["previous"] is None


def test_explanation_cannot_replace_a_new_period_scope_or_action(monkeypatch):
    intent = dict(skill="explain", scope="NIFTY", angle="offsets")
    text = "Which names were pulling in the other direction?"
    assert ask(monkeypatch, text, None, **intent)[0].angle == "offsets"
    assert ask(monkeypatch, "Show the last hour", None, **intent)[0] is None
    for extra in [dict(scope="BANKNIFTY"), dict(follow=True), dict(angle="trade")]:
        assert ask(monkeypatch, text, None, **(intent | extra))[0] is None
