"""Investigations combine existing public checks. The provider sees topics and facts, never the question."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from backend.assistant import analysis, investigation, pi, service
from backend.assistant.router import Message

MOVEMENT = dict(
    title="PRIVATE title", source="Stored NSE minute candles", as_of="2026-01-06T10:20:00+05:30",
    warnings=["PRIVATE warning"],
    rows=[
        dict(label="Breadth, 60m", value="30 up, 18 down, 2 unchanged (50 of 50 priced)"),
        dict(label="NIFTY 50, 60m", value="+0.20% net, 0.90% travelled, -0.10% in the preceding 60m"),
        dict(label="Estimated points, 60m",
             value="+20.00 positive, -8.00 negative, +12.00 net from 50 of 50 stocks, 100.0% of index weight"),
    ],
    table=dict(
        columns=["Stock", "Sector", "60m %", "Day %", "Est. points"],
        rows=[["AAA", "PRIVATE", 2.0, -1.0, 12.0], ["BBB", "PRIVATE", -1.5, -2.0, -8.0]],
    ),
)
TECHNICALS = dict(
    title="PRIVATE title", source="Stored NSE daily closes", as_of="2026-01-05T15:30:00+05:30", warnings=[], rows=[],
    table=dict(
        columns=["Symbol", "Close", "EMA 8", "EMA 16", "EMA 50", "RSI 14", "Points (30)", "EMA alignment"],
        rows=[["AAA", 110, 105, 102, 100, 72.0, 12.0, "Up"], ["BBB", 90, 95, 97, 100, 31.0, -8.0, "Down"]],
    ),
)
OPEN = "Nifty is green but feels weak, investigate"
LINE = dict(text="Participation is broad, while AAA adds the most among listed stocks.", refs=["f1", "f6"])


@pytest.fixture
def chat(monkeypatch):
    replies = dict(plan_research=dict(tools=["breadth", "movement"]), synthesise=dict(lines=[LINE]))
    cards = dict(movement=MOVEMENT, technicals=TECHNICALS)
    envelope = dict(
        as_of="2026-01-06T04:52:00+00:00", source="kite", warnings=[], stale=False,
        data=dict(index="NIFTY50", period="1D", stocks=[
            dict(symbol=f"S{n}", change_pct=1.0 if n < 30 else -1.0) for n in range(50)
        ]),
    )

    async def request(kind, **values):
        if isinstance(replies[kind], Exception):
            raise replies[kind]
        return deepcopy(replies[kind])

    async def evaluate(factory, recipe, now, *, interactive=False):
        card = cards[recipe["analysis"]]
        if card == "slow":
            await asyncio.sleep(5)
        return dict(summary="Local.", card=deepcopy(card)) if isinstance(card, dict) else dict(summary=card, matched=None)

    infer, run = AsyncMock(side_effect=request), AsyncMock(side_effect=evaluate)
    get_movers = AsyncMock(return_value=SimpleNamespace(to_envelope=lambda: deepcopy(envelope)))
    parse = AsyncMock(return_value=None)
    monkeypatch.setattr(pi, "request", infer)
    monkeypatch.setattr(pi, "parse", parse)
    monkeypatch.setattr(analysis, "evaluate", run)
    monkeypatch.setattr(investigation.movers, "get_movers", get_movers)

    def ask(text, history=(), scope="NIFTY"):
        message = Message(message_id=uuid4(), thread_id=uuid4(), text=text, scope=scope)
        return asyncio.run(service.answer(message, list(history), None, None, "app:test"))

    return SimpleNamespace(
        ask=ask, infer=infer, run=run, movers=get_movers, parse=parse,
        replies=replies, cards=cards, envelope=envelope,
    )


def values(turn):
    return {row["label"]: row["value"] for row in turn["card"]["rows"]}


def test_an_open_question_combines_checks_and_labels_the_interpretation(chat):
    turn = chat.ask(OPEN)
    plan, synthesis = chat.infer.await_args_list
    assert plan.args == ("plan_research",) and plan.kwargs == dict(topics=[])
    assert synthesis.args == ("synthesise",) and set(synthesis.kwargs) == {"facts"}
    facts = synthesis.kwargs["facts"]
    assert [f["id"] for f in facts] == [f"f{n}" for n in range(1, len(facts) + 1)]
    assert all(set(f) == {"id", "type", "text", "tool"} and 1 <= len(f["text"]) <= 160 for f in facts)
    assert "PRIVATE" not in str(facts) and "weak" not in str(chat.infer.await_args_list)

    assert turn["skill"] == "investigation" and turn["scope"] == "NIFTY"
    assert set(turn["card"]) == {"title", "source", "as_of", "warnings", "rows", "table"}
    rows = values(turn)
    assert turn["answer"].startswith(f"DeepSeek interpretation\n{LINE['text']} Based on Participation, 60m added.")
    assert turn["card"]["table"] == dict(
        columns=["Stock", "60m %", "Day %", "Est. points"],
        rows=[["AAA", 2.0, -1.0, 12.0], ["BBB", -1.5, -2.0, -8.0]],
    )
    assert rows["Previous-close breadth"] == "10:22 IST on 6 Jan 2026"
    assert rows["Last 60 minutes"] == "10:20 IST on 6 Jan 2026"
    assert rows["Participation"].startswith("30 advanced, 20 declined") and "AAA +12.00" in rows["60m added"]
    assert turn["card"]["as_of"] == "2026-01-06T10:20:00+05:30"
    assert "30 advanced, 20 declined" in turn["answer"]
    chat.parse.assert_not_awaited()


def test_three_named_topics_run_without_a_plan_and_send_at_most_twelve_facts(chat):
    turn = chat.ask("Investigate Nifty participation, intraday leadership and daily trend")
    assert [call.args[0] for call in chat.infer.await_args_list] == ["synthesise"]
    facts = chat.infer.await_args.kwargs["facts"]
    assert len(facts) <= 12 and {f["tool"] for f in facts} == {"breadth", "movement", "technicals"}
    assert values(turn)["Daily technicals"] == "15:30 IST on 5 Jan 2026"
    recipes = [call.args[1] for call in chat.run.await_args_list]
    assert recipes[0]["windows"] == [60]
    assert (recipes[1]["emas"], recipes[1]["rsi"], recipes[1]["lookback"]) == ([8, 16, 50], 14, 30)


@pytest.mark.parametrize("text,topics", [
    (OPEN, []),
    ("Investigate NIFTY 50 breadth and what drove the last hour", ["breadth", "movement"]),
    ("Investigate Nifty participation, intraday leadership and daily trend", ["breadth", "movement", "technicals"]),
    ("Deep dive into Nifty EMA 8/16/50 and RSI 14", ["technicals"]),
    ("Investigate the Nifty trend over the last 60 minutes", ["movement"]),
    # Other routes keep these.
    ("NIFTY 50 gainers in the last hour", None),
    ("What is Nifty breadth?", None),
    ("Investigate INFY", None),
    ("Investigate Nifty news", None),
    ("Investigate Nifty breadth every morning", None),
    ("Should I buy Nifty? Investigate breadth", None),
    ("Investigate why the login code fails", None),
])
def test_only_explicit_supported_investigations_are_taken(text, topics):
    assert investigation.wanted(text, "NIFTY") == topics


@pytest.mark.parametrize("text", [
    "Investigate Nifty breadth over the last 15 minutes",
    "Investigate Nifty RSI over the last hour",
    "Investigate Nifty hourly RSI",
    "Investigate Nifty EMA 20",
    "Investigate Nifty breadth with RSI above 60",
    "Investigate Bank Nifty breadth",
    "Investigate NIFTY 50 metals breadth",
    "Investigate why Reliance dragged Nifty",
    "Investigate what drove Nifty today",
])
def test_unsupported_specifics_are_refused_before_any_call(chat, text):
    turn = chat.ask(text)
    assert turn["skill"] == "unsupported" and "card" not in turn and turn["answer"]
    for mock in (chat.infer, chat.parse, chat.run, chat.movers):
        mock.assert_not_awaited()


def test_private_and_other_scope_questions_are_not_investigated(chat):
    assert "Ask Journal" in chat.ask("Investigate my Nifty trades")["answer"]
    assert "name NIFTY 50" in chat.ask("Investigate Nifty breadth", scope="INFY")["answer"]
    chat.infer.assert_not_awaited()
    assert chat.ask("Investigate NIFTY 50 breadth", scope="INFY")["scope"] == "NIFTY"


@pytest.mark.parametrize("reply,text,expected", [
    (dict(tools=["technicals", "breadth"]), OPEN, ["breadth", "technicals"]),
    (dict(tools=["movement"]), "Investigate Nifty RSI", ["movement", "technicals"]),
    ({}, "Investigate Nifty RSI", ["technicals"]),
    ({}, OPEN, ["breadth", "movement"]),
    (dict(tools=["breadth"]), OPEN, ["breadth", "movement"]),
    (dict(tools=["technicals", "orders"]), OPEN, ["breadth", "movement"]),
    (dict(tools=["technicals", "technicals"]), OPEN, ["breadth", "movement"]),
    (dict(tools=["technicals", "breadth"], note="x"), OPEN, ["breadth", "movement"]),
    (TimeoutError(), OPEN, ["breadth", "movement"]),
])
def test_plans_are_validated_and_named_topics_kept(chat, reply, text, expected):
    chat.replies["plan_research"] = reply
    rows = values(chat.ask(text))
    assert [tool for tool, title in investigation.TITLES.items() if title in rows] == expected


@pytest.mark.parametrize("reply", [
    {}, TimeoutError(), dict(lines=[]), dict(lines=[LINE] * 4), dict(lines=[LINE], action="trade"),
    *(dict(lines=[LINE, bad]) for bad in [
        dict(LINE, refs=["f99"]), dict(LINE, refs=[]), dict(LINE, refs=[["f1"]]), dict(LINE, url="x"),
        dict(LINE, refs=["f1", "f2"]),  # AAA is not in the cited facts
        *(dict(text=text, refs=["f1", "f2"]) for text in [
            "About 30 stocks advanced.", "Twenty stocks declined.", "Infosys leads the advance.",
            "The advance includes Infosys.", "Gains will extend from here.", "Buy the index on breadth.",
            "Breadth is firm because banks rose.", "More detail is at example.com today.", "<b>Breadth</b> is broad.",
        ]),
    ]),
])
def test_a_bad_interpretation_never_costs_the_figures(chat, reply):
    chat.replies["synthesise"] = reply
    turn = chat.ask(OPEN)
    rows = values(turn)
    assert "DeepSeek interpretation" not in turn["answer"] and "AAA +12.00" in rows["60m added"]
    assert any("No DeepSeek interpretation" in w for w in turn["card"]["warnings"])


def test_failed_and_slow_checks_stay_visible_beside_the_rest(chat, monkeypatch):
    monkeypatch.setattr(investigation, "TOOLS_BY", 0.2)
    chat.cards.update(movement="slow", technicals="The NSE calendar is incomplete.")
    text = "Investigate Nifty participation, intraday leadership and daily trend"
    turn = chat.ask(text)
    rows = values(turn)
    assert rows["Last 60 minutes"] == "Unavailable. It did not finish in time."
    assert rows["Daily technicals"] == "Unavailable. The NSE calendar is incomplete."
    assert "Last 60 minutes unavailable." in turn["answer"] and "30 advanced" in turn["answer"]

    chat.movers.side_effect = RuntimeError("private details")
    none = chat.ask(text)
    assert "No check could be verified" in none["answer"] and "card" not in none and "private" not in str(none)


def test_stale_figures_are_marked_and_not_interpreted(chat):
    chat.envelope["stale"] = True
    turn = chat.ask(OPEN)
    assert "stale or stored prices" in values(turn)["Previous-close breadth"]
    assert "stale or stored prices" in turn["answer"]
    assert {f["tool"] for f in chat.infer.await_args.kwargs["facts"]} == {"movement"}


def test_followups_reuse_the_card_without_new_calls(chat):
    first = chat.ask(OPEN)
    before = deepcopy(first)
    calls = chat.infer.await_count, chat.run.await_count, chat.movers.await_count
    drivers = chat.ask("What drove that?", [first])
    assert "AAA +12.00" in drivers["answer"] and "BBB -8.00" in drivers["answer"] and "not why" in drivers["answer"]
    assert "10:20 IST on 6 Jan 2026" in drivers["answer"]
    assert drivers["explains"] and drivers["card"] == first["card"] and first == before
    assert "30 advanced" in chat.ask("Summarise this", [first, drivers])["answer"]
    assert "can’t explain" in chat.ask("Summarise this", [first], scope="INFY")["answer"]
    assert calls == (chat.infer.await_count, chat.run.await_count, chat.movers.await_count)
