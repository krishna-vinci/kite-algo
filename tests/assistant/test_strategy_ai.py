import asyncio
from unittest.mock import AsyncMock

import pytest

from backend.assistant import strategy_ai as ai


IDEA = "Theta measures decay as time passes. IV can rise and offset it."


def plan(monkeypatch, question, reply, previous=None, previous_question=None):
    request = AsyncMock(return_value=reply)
    monkeypatch.setattr(ai.pi, "request", request)
    return asyncio.run(ai.plan(question, previous, previous_question)), request


def says(*intents, explanation=""):
    return dict(intents=list(intents), explanation=explanation)


@pytest.mark.parametrize(
    "question,intent",
    [
        ("Why did it exit yesterday?", "decision"),
        ("why was my order rejected", "decision"),
        ("Why didn't it trade today?", "decision"),
        ("Any rejections today?", "exceptions"),
        ("Did anything go wrong?", "exceptions"),
        ("What data is missing?", "missing"),
        ("How have IV and decay changed since entry?", "entry"),
        ("What are my holdings?", "positions"),
        ("what does it own right now", "positions"),
        ("How strong is the momentum?", "momentum"),
        ("Which holdings are losing momentum?", "momentum"),
        ("How is my strategy doing?", "performance"),
        ("Show my P&L this month", "performance"),
        ("What are the exit rules?", "rules"),
        ("exit rules", "rules"),
        ("How does it work?", "rules"),
        ("Show the settings", "settings"),
        ("What if NIFTY falls 200 points?", "scenario"),
        ("what-if two days pass", "scenario"),
        ("How is market breadth?", "market"),
        ("What do you remember?", "memory"),
        ("What is the weather?", "unsupported"),
        ("", "unsupported"),
    ],
)
def test_local_intents(question, intent):
    assert ai.local(question, None) == intent


@pytest.mark.parametrize("question", ["why?", "and yesterday?", "Explain that in simple words", "what about now"])
def test_followups_keep_the_last_subject(question):
    assert ai.local(question, "performance") == "performance"
    assert ai.local(question, "made-up") in ("decision", "unsupported")


def test_a_new_subject_replaces_the_last_one():
    assert ai.local("and my positions?", "performance") == "positions"
    assert ai.local("tell me a joke", "performance") == "unsupported"


@pytest.mark.parametrize(
    "question",
    ["Sell everything", "please exit now", "Should I buy more?", "Will nifty rise tomorrow?", "can you close my position"],
)
def test_orders_advice_and_predictions_never_reach_the_model(monkeypatch, question):
    result, request = plan(monkeypatch, question, says("positions"))
    assert result == (["unsupported"], False, "")
    request.assert_not_called()


@pytest.mark.parametrize(
    "question,safe",
    [
        ("Why did hs_1234 exit at 24,500.50?", "why did _ exit at #"),
        ('How is "momentum profit" doing', "how is _ doing"),
        ("How is Momentum Breakout doing?", "how is _ doing"),
        ("how is the strategy called short market risk", "how is the strategy _"),
        ("Did Ravi lose \u20b95000 on RELIANCE?", "did _ lose # on _"),
        ("compare entry/exit IV with NIFTY P&L", "compare entry exit iv with nifty p&l"),
        ("me@example.com NIFTY26D2224500CE", "_"),
    ],
)
def test_only_listed_words_leave(question, safe):
    assert ai.redact(question) == safe


def test_plan_sends_redacted_text_and_a_listed_previous_only(monkeypatch):
    result, request = plan(
        monkeypatch, "Why did Alpha exit 75?", says("decision"), "secret note", "my Beta positions"
    )
    assert result == (["decision"], True, "")
    # A question with its own subject never takes the last one along.
    request.assert_awaited_once_with(
        "strategy", text="why did _ exit #", previous=None, previous_text=None
    )


@pytest.mark.parametrize("question", ["why", "and yesterday?", "what if we waited 30 minutes instead?"])
def test_a_followup_sends_the_last_question_redacted(monkeypatch, question):
    _, request = plan(monkeypatch, question, says("entry"), "entry", "Did Ravi lose 5000 on theta?")
    sent = request.await_args.kwargs
    assert (sent["previous"], sent["previous_text"]) == ("entry", "did _ lose # on theta")


def test_several_intents_and_a_general_explanation(monkeypatch):
    reply = says("decision", "market", "decision", explanation=IDEA)
    result, _ = plan(monkeypatch, "why did we buy despite weak market breadth?", reply)
    assert result == (["decision", "market"], True, IDEA)
    result, _ = plan(monkeypatch, "a joke", says("unsupported", explanation=IDEA))
    assert result == (["unsupported"], True, "")


@pytest.mark.parametrize(
    "question,intents",
    [
        ("why did we buy despite weak market breadth?", ["decision", "market"]),
        ("what if we waited 30 minutes instead?", ["scenario"]),
        ("entry and exit rules", ["rules"]),
        ("my positions and performance and settings and momentum", ["settings", "positions", "performance"]),
    ],
)
def test_local_choice_reads_each_part(monkeypatch, question, intents):
    assert plan(monkeypatch, question, {})[0] == (intents, False, "")


@pytest.mark.parametrize(
    "note",
    [
        "You should wait.", "Breadth fell 20 points.", "The strategy bought on weakness.", "IV will rise.",
        "See example.com for more.", "Decay hurt Alpha most.", "no capital or stop", "A" * 400 + ".", None, ["x"],
    ],
)
def test_an_explanation_with_claims_figures_or_advice_is_dropped(monkeypatch, note):
    assert ai.general(IDEA) == IDEA
    result, _ = plan(monkeypatch, "iv or theta", says("entry", explanation=note))
    assert result == (["entry"], True, "")


@pytest.mark.parametrize(
    "reply",
    [{}, None, says(), says("buy"), says(["rules"]), {"intents": "rules", "explanation": ""},
     {"intents": ["rules"]}, {**says("rules"), "x": 1}, says("rules", "entry", "market", "memory")],
)
def test_a_bad_reply_uses_the_local_choice(monkeypatch, reply):
    assert plan(monkeypatch, "my holdings", reply)[0] == (["positions"], False, "")


def test_nothing_is_sent_when_every_word_is_private(monkeypatch):
    result, request = plan(monkeypatch, "zxqv 123", says("rules"))
    assert result == (["unsupported"], False, "")
    request.assert_not_called()
