"""The model talks and names specialists. The backend decides what is read and what may be sent."""

import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from pydantic import ValidationError
import pytest

from backend.assistant import agents, orchestrator, pi, service, store
from backend.assistant.router import Message
from backend.market.envelope import MarketResult

MODEL = "deepseek-v4.1-flash"
BREADTH = dict(
    title="NIFTY 50 breadth", source="kite", as_of="2026-01-06T04:50:00+00:00", warnings=[],
    rows=[dict(label=k, value=v) for k, v in [
        ("Period", "1D"), ("Advancing", "30"), ("Declining", "20"), ("Unchanged", "0"), ("Priced", "50/50"),
    ]],
)
NEWS = dict(
    title="INFY news", source="Newsy", as_of="2026-01-06T04:55:00+00:00", warnings=["Limited sample."],
    rows=[dict(label="06 Jan 10:00 IST", value="Infosys wins a contract", url="https://example.test/1")],
)


def say(answer="", *slugs, model=MODEL):
    return dict(answer=answer, agents=list(slugs), model=model)


@pytest.fixture
def chat(monkeypatch):
    """`replies` answers converse calls in order. The last one repeats."""
    state = SimpleNamespace(calls=[], replies=[say("Hello.")], other={}, models=[])

    async def request(kind, **values):
        state.calls.append((kind, deepcopy(values)))
        state.models.append(pi.MODEL.get())
        if kind != "converse":
            return deepcopy(state.other.get(kind, {}))
        reply = state.replies.pop(0) if len(state.replies) > 1 else state.replies[0]
        if callable(reply):
            reply = reply(values)
        if isinstance(reply, Exception):
            raise reply
        return deepcopy(reply)

    reads = {name: AsyncMock(side_effect=RuntimeError("private details")) for name in agents.READS}
    reads["breadth"] = AsyncMock(side_effect=lambda ask: (deepcopy(BREADTH), "30 of 50 advanced."))
    reads["headlines"] = AsyncMock(side_effect=lambda ask: (deepcopy(NEWS), "1 matching headline for INFY."))
    monkeypatch.setattr(pi, "request", request)
    monkeypatch.setattr(agents, "READS", reads)

    def ask(text, history=(), scope="NIFTY", **kwargs):
        message = Message(message_id=uuid4(), thread_id=uuid4(), text=text, scope=scope, **kwargs)
        return asyncio.run(service.answer(message, list(history), None, None, "app:test"))

    state.ask, state.reads = ask, reads
    state.kinds = lambda: [kind for kind, _ in state.calls]
    return state


def past(text, answer="An answer.", skill="conversation", scope="NIFTY", **extra):
    return dict(text=text, answer=answer, skill=skill, scope=scope, **extra)


@pytest.mark.parametrize("text", [
    "Hi",
    "good evening, how are you",
    "What can you do?",
    "Can you see my portfolio?",
    "What is a screener?",
    "What is a limit order?",
    "How does position sizing work?",
    "How does MACD work for stocks?",
    "What is a covered call strategy?",
    "Which option strategies suit a flat market?",
])
def test_conversation_is_one_model_reply_and_never_a_menu(chat, text):
    chat.replies = [say("A natural reply.")]
    turn = chat.ask(text)
    assert turn["answer"] == "A natural reply." and turn["skill"] == "conversation"
    assert turn["model"] == MODEL and turn["text"] == text
    assert not {"card", "agents", "watch", "workflow_request", "open"} & set(turn)
    assert chat.calls == [("converse", dict(text=text, scope="NIFTY", history=[], available=list(agents.PUBLIC)))]


@pytest.mark.parametrize("text", [
    "How are my positions doing?",
    "What is my P&L today?",
    "Can you show my holdings?",
    "I own 200 TCS, what now?",
    "What are the open positions?",
    "How is Alpha Momentum strategy doing?",
    "Why did my strategy skip the trade?",
    "Write to me at someone@example.com",
])
def test_private_questions_never_reach_a_model(chat, text):
    turn = chat.ask(text)
    assert turn["answer"] and turn["skill"] == "unsupported" and not chat.calls


def test_private_requests_link_to_local_tools(chat):
    assert chat.ask("Which holdings have news?")["open"] == "tools"
    assert chat.ask("Why did my strategy skip the trade?")["open"] == "strategies"
    assert not chat.calls


def test_followups_carry_only_public_turns_of_this_scope(chat):
    history = [
        past("What is beta?", scope="INFY"),
        past("What is RSI?", "RSI measures momentum."),
        past("How are my holdings?", "PRIVATE", skill="unsupported"),
        past("PORTFOLIO EVENTS", "PRIVATE", skill="exposure"),
        past("LIVE JOURNAL REVIEW", "PRIVATE", skill="journal"),
        past("What did I earn on my trades?", "PRIVATE"),
        past("India events", "Two events.", skill="events", scope="IN"),
        past("And how do traders read it?", "Often beside price."),
    ]
    turn = chat.ask("Why?", history)
    assert turn["skill"] == "conversation"
    sent = chat.calls[0][1]
    assert sent["history"] == [
        dict(user="What is RSI?", assistant="RSI measures momentum."),
        dict(user="India events", assistant="Two events."),
        dict(user="And how do traders read it?", assistant="Often beside price."),
    ]
    assert "PRIVATE" not in str(chat.calls)

    chat.calls.clear()
    chat.ask("Tell me more", [past(f"Question {n}") for n in range(9)])
    assert [pair["user"] for pair in chat.calls[0][1]["history"]] == [f"Question {n}" for n in range(3, 9)]


def test_a_clarification_is_part_of_the_conversation(chat):
    first = chat.ask("What changed?")
    assert not chat.calls and "Which period" in first["answer"]
    chat.ask("the last hour", [first])
    assert chat.calls[0][1]["history"] == [dict(user="What changed?", assistant=first["answer"])]


def test_requests_stay_within_the_internal_limit(chat):
    history = [past("क" * 800, "ख" * 3000) for _ in range(6)]
    chat.ask("ग" * 800, history)
    sent = chat.calls[0][1]
    assert len(json.dumps(dict(sent, kind="converse", model="m" * 100)).encode()) < 16 * 1024
    assert sent["text"] == "ग" * 800


def respond(values):
    """Delegate, then a reading per specialist, then one answer."""
    if "evidence" not in values:
        return say("", "market", "news")
    return say("Reading." if "agent" in values else "Breadth is positive with 30 advancing, and Infosys has news.")


def test_specialists_read_only_their_own_checks_and_failures_stay_visible(chat):
    chat.replies = [respond]
    turn = chat.ask("How is the market, and any Infosys news?")
    assert turn["agents"] == ["market", "news"] and turn["model"] == MODEL
    assert turn["answer"].startswith("Breadth is positive with 30 advancing")
    assert "NIFTY 50 over the last 60 minutes unavailable. The source could not be read." in turn["answer"]
    assert "private details" not in str(turn)
    labels = [row["label"] for row in turn["card"]["rows"]]
    assert "NIFTY 50 breadth" in labels and "INFY news" in labels

    first, *readings, final = [values for _, values in chat.calls]
    assert len(readings) == 2 and "evidence" not in first
    for values in readings:
        (item,) = values["evidence"]
        assert item["agent"] == values["agent"] and values["history"] == []
        assert ("Infosys wins" in item["summary"]) is (values["agent"] == "news")
        assert ("30 advanced" in item["summary"]) is (values["agent"] == "market")
    assert [item["agent"] for item in final["evidence"]] == ["market", "news"] and "agent" not in final
    awaited = {name for name, read in chat.reads.items() if read.await_count}
    assert awaited == {"breadth", "movement", "headlines"}
    assert all(read.await_count <= 1 for read in chat.reads.values())


@pytest.mark.parametrize("final", [
    say("About 45 stocks advanced."), say("More please.", "options"), say("I have placed the order."), {}, TimeoutError(),
])
def test_a_bad_interpretation_keeps_the_verified_figures(chat, final):
    chat.replies = [say("", "market", "news"), final]
    turn = chat.ask("How is the market, and any Infosys news?")
    assert "30 of 50 advanced." in turn["answer"] and "1 matching headline" in turn["answer"]
    assert "45" not in turn["answer"] and "placed" not in turn["answer"]
    assert "No usable model interpretation" in turn["card"]["warnings"][-1]
    assert not chat.reads["straddle"].await_count  # a specialist cannot delegate


def test_local_specialists_hand_off_and_read_nothing(chat):
    chat.replies = [say("", "portfolio", "market"), say("Breadth is positive.")]
    turn = chat.ask("What is the market doing, and what does a portfolio need?")
    assert turn["agents"] == ["portfolio", "market"]
    assert "Portfolio: holdings and positions stay in this app" in turn["answer"]
    assert "Nothing was read here" in turn["answer"] and "portfolio" not in str(chat.calls[1:]).replace(turn["text"], "")

    chat.replies = [say("", "automation")]
    turn = chat.ask("Could something watch this for me?")
    assert turn["open"] == "updates" and "Nothing was created or changed" in turn["answer"]
    assert not {"watch", "workflow_request", "card"} & set(turn)


def test_an_uncovered_period_is_asked_about_not_substituted(chat):
    chat.replies = [say("", "market")]
    chat.other["interpret"] = dict(skill="breadth", scope="NIFTY")
    turn = chat.ask("How did the market do last month?")
    assert "“last month”" in turn["answer"] and "Which should I check?" in turn["answer"]
    assert "card" not in turn and not any(read.await_count for read in chat.reads.values())


def test_one_specialist_can_still_use_the_existing_typed_tool(chat, monkeypatch):
    stocks = [dict(symbol=f"S{n}", change_pct=1.0 if n < 30 else -1.0) for n in range(50)]
    movers = AsyncMock(return_value=MarketResult(
        {"index": "NIFTY 50", "stocks": stocks}, "derived", store.now().isoformat()
    ))
    monkeypatch.setattr(service.movers, "get_movers", movers)
    chat.replies = [say("", "market"), say("Participation is broad, with 30 of 50 advancing.")]
    chat.other["interpret"] = dict(skill="breadth", scope="NIFTY")
    turn = chat.ask("Is the market broad today?")
    assert chat.kinds() == ["converse", "interpret", "converse"]
    assert turn["skill"] == "breadth" and turn["agents"] == ["market"]
    assert turn["answer"] == "Participation is broad, with 30 of 50 advancing."
    assert turn["card"]["title"] == "NIFTY 50 breadth"
    assert chat.calls[-1][1]["agent"] == "market"


def test_exact_checks_skip_the_conversation(chat):
    chat.other["interpret"] = dict(skill="unsupported", scope="NIFTY")
    chat.ask("Breadth?")
    assert chat.kinds() == ["interpret"]


def test_an_unsourced_live_figure_is_checked_instead_of_repeated(chat):
    chat.replies = [say("NIFTY is at 24,312.50 today."), say("Breadth is positive.")]
    turn = chat.ask("How are things looking?")
    assert "24,312" not in str(turn) and turn["agents"] == ["market"]
    assert chat.reads["breadth"].await_count == 1
    chat.replies = [say("Suppose you risk 2% on each idea. A 70 RSI is often called overbought.")]
    assert chat.ask("Teach me risk basics")["skill"] == "conversation"


def test_a_chosen_model_is_used_throughout_and_never_swapped(chat):
    chat.replies = [say("Hello.", model="glm-5")]
    turn = chat.ask("Hi", model="glm-5")
    assert turn["model"] == "glm-5" and chat.models == ["glm-5"]
    assert pi.MODEL.get() is None

    # Another model answered, and the chosen one is no longer offered.
    chat.replies, chat.calls[:] = [say("Hello.")], []
    chat.other["status"] = dict(chat=True, models=[MODEL], default_model=MODEL)
    turn = chat.ask("Hi", model="glm-5")
    assert "glm-5 isn’t available" in turn["answer"] and "haven’t switched" in turn["answer"]
    assert chat.kinds() == ["converse", "status"] and "model" not in turn


@pytest.mark.parametrize("model", [None, MODEL])
def test_a_model_failure_is_stated_plainly(chat, model):
    chat.replies = [TimeoutError()]
    chat.other["status"] = dict(models=[MODEL])
    turn = chat.ask("Hi there", model=model)
    assert "usable reply" in turn["answer"] and "try again" in turn["answer"]
    assert "Select" not in turn["answer"] and "card" not in turn


@pytest.mark.parametrize("reply", [
    None, [], {}, say(""), say("", "trader"), say("", "news", "news"),
    say("", "news", "market", "options", "research"), dict(answer="Hi", agents=[]), dict(answer=1, agents=[], model=MODEL),
    say("I've placed your order."),
])
def test_malformed_replies_are_refused(chat, reply):
    chat.replies = [reply]
    assert asyncio.run(orchestrator.converse("Hi", "NIFTY", 5)) is None


@pytest.mark.parametrize("text,scope,symbols", [
    ("Any Infosys and SBI news?", "NIFTY", ["INFY", "SBIN"]),
    ("How is TATAPOWER doing against the RSI?", "NIFTY", ["TATAPOWER"]),
    ("Any news?", "INFY", ["INFY"]),
    ("I rely on it, no reliance on luck", "NIFTY", []),
])
def test_symbols_come_from_the_question_or_the_selected_scope(text, scope, symbols):
    assert agents._symbols(agents.Ask(text, scope, None, None, "app:test")) == symbols


def test_bank_nifty_is_not_read_as_nifty():
    def index(text, scope="INFY"):
        return agents._index(agents.Ask(text, scope, None, None, "app:test"))

    assert index("How is Bank Nifty?") == "BANKNIFTY" and index("How is Nifty 50?") == "NIFTY"
    with pytest.raises(agents.Gap):
        index("How is Sensex?", "NIFTY")


def test_the_transport_adds_the_model_except_for_headline_labels(monkeypatch):
    sent = []

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, json, headers):
            sent.append(json)
            return SimpleNamespace(status_code=200, json=dict)

    monkeypatch.setenv("KITE_ASSISTANT_SECRET", "s" * 32)
    monkeypatch.setenv("KITE_ASSISTANT_PI_URL", "http://localhost:3000")
    monkeypatch.setattr(pi.httpx, "AsyncClient", Client)

    async def run():
        with pi.using("glm-5"):
            for kind in ("converse", "interpret", "classify", "status"):
                await pi.request(kind)
        await pi.request("converse")

    asyncio.run(run())
    assert [body.get("model") for body in sent] == ["glm-5", "glm-5", None, None, None]


def test_status_lists_configured_models_only(monkeypatch):
    from backend.assistant import router

    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    caps = dict(chat=True, models=[MODEL, "bad id", 3, MODEL], default_model=MODEL)
    monkeypatch.setattr(pi, "request", AsyncMock(return_value=caps))
    status = asyncio.run(router.status("app:test"))
    assert status["chat"] is True and status["models"] == [MODEL] and status["default_model"] == MODEL
    caps["default_model"] = "gone"
    assert asyncio.run(router.status("app:test"))["default_model"] is None
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "0")
    status = asyncio.run(router.status("app:test"))
    assert status["models"] == [] and status["default_model"] is None
    with pytest.raises(ValidationError):
        Message(message_id=uuid4(), thread_id=uuid4(), text="Hi", scope="NIFTY", model="bad id")



def test_interpret_cannot_expand_specialist_tools(chat):
    chat.replies = [say("", "news"), say("One report about Infosys.")]
    chat.other["interpret"] = dict(skill="breadth", scope="NIFTY")
    turn = chat.ask("Any reports about Infosys?")
    assert turn["agents"] == ["news"] and "card" in turn
    assert chat.reads["headlines"].await_count == 1
    assert chat.reads["breadth"].await_count == 0


def test_historical_snapshot_is_never_called_current(chat, monkeypatch):
    from datetime import datetime, timezone
    monkeypatch.setattr(store, "now", lambda: datetime(2026, 2, 1, tzinfo=timezone.utc))
    chat.replies = [say("", "market"), say("Today 30 advanced.")]
    turn = chat.ask("How is the market doing?")
    assert "Today" not in turn["answer"] and "30" in turn["answer"]
    assert agents.HISTORICAL in str(chat.calls)


def native(*names):
    return dict(say(), reads=list(names))


def test_native_reads_follow_only_public_evidence_and_stop_after_two_batches(chat):
    chat.replies = [native("breadth"), native("headlines"), say("30 advanced. Infosys has news.")]
    turn = chat.ask("How is the market and any Infosys news?")
    assert turn["answer"] == "30 advanced. Infosys has news."
    first, next_step, final = [data for _, data in chat.calls]
    assert set(first["available"]) == set(agents.READS) == set(agents.PUBLIC)
    assert "breadth" not in next_step["available"]
    assert next_step["evidence"][0]["agent"] == "market"
    assert "available" not in final and len(final["evidence"]) == 2
    assert all(not read.called for name, read in chat.reads.items() if name not in ("breadth", "headlines"))
    chat.replies = [native("breadth"), native("headlines"), native("straddle")]
    turn = chat.ask("How is the market and any Infosys news?")
    assert not chat.reads["straddle"].called and "30 of 50" in turn["answer"]


@pytest.mark.parametrize("name", ["journal", "get_account_portfolio", "place_order", "request_history", "shell"])
def test_native_unknown_and_private_tools_never_execute(chat, name):
    chat.replies = [native(name)]
    assert "usable reply" in chat.ask("Check this market")["answer"]
    assert not any(read.called for read in chat.reads.values())


@pytest.mark.parametrize("question,reason", [
    ("How many NIFTY 500 stocks advanced today?", "verified members"),
    ("Screen NIFTY 500 for EMA 9 crossing above EMA 18", "consecutive completed candles"),
    ("Show me NIFTY 50 breadth on 2026-11-12", "historical constituents"),
    ("Show NIFTY IV rank today", "comparable history"),
    ("Give me NIFTY max pain for this expiry", "complete option chain"),
    ("How did the NIFTY strangle behave today?", "call and put strikes"),
])
def test_cannot_substitute_another_index_date_or_structure(chat, question, reason):
    assert reason in chat.ask(question)["answer"]
    assert not chat.calls and not any(read.called for read in chat.reads.values())


@pytest.mark.parametrize("periods,permitted", [(["1W", "3M"], True), (["1W"], False), (["1Y"], False)])
def test_native_return_periods_must_match_the_actual_question(chat, monkeypatch, periods, permitted):
    from backend.market import returns

    get = AsyncMock(return_value=returns.ReturnsResult(
        {"INFY": {"1W": 1, "3M": -2}}, "derived", BREADTH["as_of"],
        last_bar_days={"INFY": "2026-12-24"},
    ))
    monkeypatch.setattr(returns, "get_returns", get)
    monkeypatch.setitem(agents.READS, "market_returns", agents._returns)
    chat.replies = [dict(native("market_returns"), periods=periods), {}]
    turn = chat.ask("Compare INFY returns for 1 week and 3 months")
    if permitted:
        get.assert_awaited_once_with(None, ["INFY"], periods)
        assert "-2.00%" in turn["answer"]
    else:
        assert "could not verify" in turn["answer"]
        get.assert_not_called()
