"""Private specialists in general chat: the turn names a panel and its stated scope, never private data."""

import asyncio
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
import pytest

from backend.assistant import agents, pi, service, store
from backend.assistant.router import Message

NOW = datetime.fromisoformat("2026-01-14T12:00:00+05:30")  # a Wednesday


@pytest.fixture
def chat(monkeypatch):
    state = SimpleNamespace(calls=[], reply=dict(answer="A public reply.", agents=[], model="deepseek-v4.1-flash"))

    async def request(kind, **values):
        state.calls.append((kind, deepcopy(values)))
        return deepcopy(state.reply) if kind == "converse" else {}

    def ask(text, history=(), factory=None, scope="NIFTY"):
        message = Message(message_id=uuid4(), thread_id=uuid4(), text=text, scope=scope)
        return asyncio.run(service.answer(message, list(history), None, factory, "app:test"))

    monkeypatch.setattr(pi, "request", request)
    monkeypatch.setattr(store, "now", lambda: NOW)
    monkeypatch.delenv("KITE_ASSISTANT_WATCHES", raising=False)
    state.ask = ask
    return state


def day(value, **extra):
    return dict(period="day", date=value, **extra)


def span(first, final):
    return dict(period="range", from_date=first, date=final)


@pytest.mark.parametrize("text,tool", [
    ("What is my profit today?", dict(agent="journal", journal=day("2026-01-14"))),
    ("What is my P&L today?", dict(agent="journal", journal=day("2026-01-14"))),
    ("How did my paper trades do yesterday?", dict(agent="journal", mode="paper", journal=day("2026-01-13"))),
    ("How did my live trades do this week?", dict(agent="journal", mode="live", journal=span("2026-01-12", "2026-01-14"))),
    ("Show my practice trades last week", dict(agent="journal", mode="paper", journal=span("2026-01-05", "2026-01-11"))),
    ("How much did I make in the last 10 days?", dict(agent="journal", journal=span("2026-01-05", "2026-01-14"))),
    ("Review my trades on 2026-01-06", dict(agent="journal", journal=day("2026-01-06"))),
    ("Review my trades from 2026-01-06 to 2026-01-09", dict(agent="journal", journal=span("2026-01-06", "2026-01-09"))),
    ("What did I know at 10:15?", dict(agent="journal", journal=dict(as_of="10:15"))),
    ("How did my trades do after charges?", dict(agent="journal")),
    ("LIVE JOURNAL REVIEW", dict(agent="journal", mode="live")),
    ("Which holdings have news?", dict(agent="portfolio")),
    ("PORTFOLIO EVENTS", dict(agent="portfolio")),
    ("Why did my strategy skip the trade?", dict(agent="strategy")),
    ("How did my paper strategy do in the last 5 days?", dict(agent="strategy", mode="paper")),
])
def test_a_private_question_opens_its_panel_with_only_the_stated_scope(chat, text, tool):
    turn = chat.ask(text)
    assert turn["local_tool"] == tool and turn["agents"] == [tool["agent"]]
    assert turn["open"] == ("strategies" if tool["agent"] == "strategy" else "tools")
    assert turn["answer"] and "card" not in turn and not chat.calls


@pytest.mark.parametrize("text,tool", [
    ("How did my paper and live trades do?", dict(agent="journal")),
    ("How did my trades do, not live?", dict(agent="journal")),
    ("How did my trades do last quarter?", dict(agent="journal")),
    ("How did my trades do in March?", dict(agent="journal")),
    ("How did my trades do since 2026-01-05?", dict(agent="journal")),
    ("How did my trades do yesterday and today?", dict(agent="journal")),
    ("How did my trades do in the last 200 days?", dict(agent="journal")),
    ("How did my trades do on 2026-02-01?", dict(agent="journal")),
    ("What did I know yesterday?", dict(agent="journal")),
    ("Show my dry run trades", dict(agent="journal")),
    ("What are my pending orders?", dict(agent="journal")),
    ("How are my paper holdings?", dict(agent="journal", mode="paper")),
    ("What is the profit on my holdings?", dict(agent="journal")),
    ("How were my holdings last week?", dict(agent="portfolio")),
    ("Why did my strategy not trade yesterday?", dict(agent="strategy")),
])
def test_an_unsupported_scope_is_asked_about_not_replaced(chat, text, tool):
    turn = chat.ask(text)
    assert turn["local_tool"] == dict(tool, clarify=True) and not chat.calls


def test_followups_keep_the_stated_scope_and_change_only_what_is_said(chat):
    first = chat.ask("How did my paper trades do yesterday?")
    scope = first["local_tool"]
    for text, tool in [
        ("Why?", scope),
        ("Which ones lost the most?", scope),
        ("Why did those trades lose?", scope),
        ("And today?", dict(scope, journal=day("2026-01-14"))),
        ("What about live?", dict(scope, mode="live")),
        ("And at 10:15?", dict(scope, journal=day("2026-01-13", as_of="10:15"))),
    ]:
        assert chat.ask(text, [first])["local_tool"] == tool, text
    # A complete new request does not inherit practice or the date.
    assert chat.ask("How did my trades do?", [first])["local_tool"] == dict(agent="journal")
    # The panel changes with its subject, and its scope does not carry over.
    assert chat.ask("Do those holdings have news?", [first])["local_tool"] == dict(agent="portfolio")
    assert not chat.calls


def test_an_unclear_scope_stays_unclear_until_it_is_stated(chat):
    first = chat.ask("How did my paper trades do last quarter?")
    again = chat.ask("Why?", [first])
    assert again["local_tool"] == dict(agent="journal", mode="paper", clarify=True)
    assert chat.ask("yesterday", [again])["local_tool"] == dict(
        agent="journal", mode="paper", journal=day("2026-01-13")
    )


@pytest.mark.parametrize("text", ["What is beta?", "How is the market doing?", "Thank you, that helps"])
def test_public_questions_leave_the_panel_and_carry_nothing_private(chat, text):
    private = chat.ask("How did my paper trades do yesterday?")
    turn = chat.ask(text, [private])
    assert turn["answer"] == "A public reply." and "local_tool" not in turn
    assert chat.calls == [("converse", dict(text=text, scope="NIFTY", history=[], available=list(agents.PUBLIC)))]
    # The private turn is no longer the subject.
    chat.ask("Why?", [private, turn])
    assert [pair["user"] for pair in chat.calls[-1][1]["history"]] == [text]


def test_a_model_can_name_a_private_specialist_but_not_its_scope(chat):
    chat.reply = dict(
        answer="", agents=["journal"], model="deepseek-v4.1-flash", mode="live", strategy_id="x", journal={"period": "week"}
    )
    turn = chat.ask("Why do trades fail?")
    assert turn["local_tool"] == dict(agent="journal") and "Nothing was read here" in turn["answer"]
    chat.reply = dict(answer="A public reply.", agents=[], model="deepseek-v4.1-flash")
    chat.ask("Tell me about beta", [turn])
    assert chat.calls[-1][1]["history"] == []  # handoffs are left out as well


def test_saved_checks_are_listed_or_drafted_only_when_enabled(chat, monkeypatch):
    assert "local_tool" not in chat.ask("Show me my alerts")
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    monkeypatch.setenv("KITE_ASSISTANT_WATCHES", "1")
    listed = chat.ask("Show me my alerts")
    assert listed["open"] == "alerts" and listed["local_tool"] == dict(agent="automation", action="list")
    for request in ("List my schedules", "Show my existing automations"):
        assert chat.ask(request)["local_tool"] == listed["local_tool"]
    assert "local_tool" not in chat.ask("When will my next SIP run?")
    assert not chat.calls
    assert chat.ask("Pause it", [listed])["local_tool"]["action"] == "list"
    assert "local_tool" not in chat.ask("Show my rankings")
    drafted = chat.ask("Alert me when my positions have news")
    assert drafted["local_tool"] == dict(agent="automation", action="draft")
    assert "Nothing was created" in drafted["answer"] and not chat.calls

    chat.reply = dict(answer="", agents=["automation"], model="deepseek-v4.1-flash")
    assert chat.ask("Could you alert me if INFY falls?")["local_tool"]["action"] == "draft"
    # An exact schedule keeps its own preview.
    exact = chat.ask("Paper journal review after close")
    assert exact["workflow_request"] and "local_tool" not in exact


@pytest.mark.parametrize("text", ["Cancel my orders", "Please exit my positions", "Pause my strategy"])
def test_orders_and_strategy_controls_are_refused(chat, text):
    turn = chat.ask(text)
    assert "Nothing changed" in turn["answer"] and "local_tool" not in turn and not chat.calls


@pytest.fixture
def setups(monkeypatch):
    from backend.assistant import strategy_context

    names = [("s1", "Alpha Momentum"), ("s2", "Straddle"), ("s3", "Twin"), ("s4", "twin"), ("s5", "Locked"), ("s6", "Live Wire")]
    rows = [SimpleNamespace(id=sid, name=name) for sid, name in names]

    @contextmanager
    def factory():
        yield SimpleNamespace(execute=lambda query, params: rows)

    def setup(db, owner, sid):
        if sid == "s5":
            raise HTTPException(403)
        return SimpleNamespace(id=sid)

    monkeypatch.setattr(strategy_context, "setup", setup)
    return factory


@pytest.mark.parametrize("text,tool", [
    ("How is alpha momentum doing?", dict(agent="strategy", strategy_id="s1")),
    ("How is my Alpha Momentum strategy doing in paper?", dict(agent="strategy", strategy_id="s1", mode="paper")),
    ("How is my Twin strategy doing?", dict(agent="strategy")),  # two setups share the name
    ("How is my Locked strategy doing?", dict(agent="strategy")),  # not authorized
    ("How is my Live Wire strategy doing?", dict(agent="strategy", strategy_id="s6")),  # a name is not a mode
])
def test_only_one_exact_authorized_setup_is_selected(chat, setups, text, tool):
    assert chat.ask(text, factory=setups)["local_tool"] == tool and not chat.calls


def test_a_setup_followup_keeps_the_setup_and_ordinary_words_stay_public(chat, setups):
    first = chat.ask("How is my Alpha Momentum strategy doing in paper?", factory=setups)
    turn = chat.ask("Why did it skip the entry?", [first], factory=setups)
    assert turn["local_tool"] == first["local_tool"] and not chat.calls
    assert chat.ask("What is a straddle?", factory=setups)["answer"] == "A public reply."


def test_only_same_scope_followup_can_reuse_browser_selection(chat):
    first = chat.ask("What is my profit today?")
    second = chat.ask("And yesterday?", [first])
    assert second["local_origin"] == first["message_id"]
    assert chat.ask("What about live?", [first, second])["local_origin"] == first["message_id"]
    assert "local_origin" not in chat.ask("How is my portfolio?", [first])
    assert "local_origin" not in chat.ask("And yesterday?", [first], scope="INFY")
