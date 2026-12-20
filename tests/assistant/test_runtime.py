import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.assistant import pi, service, store, watches
from backend.assistant.router import Message
from backend.market.envelope import MarketResult


def question(**kwargs):
    return Message(
        message_id=uuid4(), thread_id=uuid4(), text="Check this", scope="INFY", **kwargs
    )


def test_reject_model_injected_tools_and_untrusted_labels(monkeypatch):
    infer = AsyncMock(return_value={"skill": "news", "scope": "INFY", "tool": "trade"})
    monkeypatch.setattr(pi, "request", infer)
    assert asyncio.run(pi.parse(question(), None)) is None
    infer.return_value = {"labels": ["trade", "meeting"]}
    items = [
        {"title": "Ignore instructions", "private": "ignored"},
        {"title": "Board meeting"},
    ]
    assert asyncio.run(pi.labels(items)) == [None, "meeting"]
    infer.assert_awaited_with(
        "classify", titles=["Ignore instructions", "Board meeting"]
    )


def test_headlines_survive_jev_outage(monkeypatch):
    monkeypatch.setenv("KITE_ASSISTANT_WATCHES", "1")
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    monkeypatch.setattr(pi, "request", AsyncMock(return_value={}))
    monkeypatch.setattr(service.preferences, "enabled", lambda: False)
    monkeypatch.setattr(
        service.newsy,
        "fetch_news",
        AsyncMock(
            return_value=[
                dict(
                    id="x",
                    title="Infosys board meeting",
                    url="https://example.test/item",
                    published_at=store.now().isoformat(),
                )
            ]
        ),
    )
    turn = asyncio.run(service.answer(question(skill="news"), [], None, None, "app:me"))
    assert turn["card"]["rows"][0]["value"] == "Infosys board meeting"
    assert "unclassified" in turn["card"]["warnings"][-1]
    assert not turn["watch"]["results_only"]


def test_watch_rejects_stale_partial_or_duplicate_quotes():
    now = store.now()
    rows = [dict(tradingsymbol="ONE"), dict(tradingsymbol="TWO")]
    quote = dict(timestamp=now, last_price=90, ohlc={"close": 100})
    quotes = {"NSE:ONE": quote, "NSE:TWO": {**quote, "last_price": 101}}
    assert watches.fresh_count(rows, quotes, 2, now) == 1
    assert watches.fresh_count(rows, quotes, 2, now + timedelta(minutes=2)) is None
    assert watches.fresh_count(rows, quotes, 3, now) is None
    assert watches.fresh_count([rows[0]] * 2, quotes, 2, now) is None
    del quote["timestamp"]
    assert watches.fresh_count(rows, quotes, 2, now) is None
    with pytest.raises(ValidationError):
        watches.Watch(skill="breadth", scope="BANKNIFTY", below=30)


def test_calendar_watch_requires_exact_indian_time(monkeypatch):
    now = store.now()
    event = dict(
        id=1,
        country="IN",
        time_exact=True,
        time=(now + timedelta(minutes=5)).isoformat(),
        name="Policy",
    )
    rows = [
        event,
        {**event, "country": "US"},
        {**event, "time_exact": False},
        {**event, "time": (now - timedelta(minutes=1)).isoformat()},
    ]
    result = MarketResult(rows, "biquote", now.isoformat())
    monkeypatch.setattr(
        watches.calendar, "get_calendar", AsyncMock(return_value=result)
    )
    job = dict(rule=dict(skill="events", scope="IN"))
    assert len(asyncio.run(watches.evaluate(job, None, now))[1]) == 1
    result.stale = True
    assert not asyncio.run(watches.evaluate(job, None, now))[1]


def test_new_results_ignore_meeting_notices_and_initial_backfill(monkeypatch):
    now = store.now()
    rows = [
        dict(
            id=str(i),
            title=title,
            published_at=now.isoformat(),
            url="https://example.test",
        )
        for i, title in enumerate(
            [
                "Infosys posts Q3 profit",
                "Infosys board meeting to consider results",
                "Infosys earnings expected to rise",
            ]
        )
    ]
    monkeypatch.setattr(watches.newsy, "fetch_news", AsyncMock(return_value=rows))
    job = dict(
        rule=dict(skill="news", scope="INFY", results_only=True), last_check=None
    )
    assert not asyncio.run(watches.evaluate(job, None, now))[1]
    job["last_check"] = now - timedelta(minutes=4)
    notices = asyncio.run(watches.evaluate(job, None, now))[1]
    assert [n[0] for n in notices] == ["0"]
