"""Signed-in chat with a simulated public Kite source. No stored candles or model access."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from backend.assistant import (
    agents,
    analysis,
    newsy,
    pi,
    price_history,
    service,
    store,
)
from backend.assistant.router import Message
from backend.market.cache import MarketCache
from backend.market.envelope import MarketSourceUnavailable
from backend.market.market_hours import IST

NOW = datetime(2026, 12, 24, 12, tzinfo=IST)


@pytest.fixture
def chat(monkeypatch):
    monkeypatch.setattr(store, "now", lambda: NOW)
    monkeypatch.setattr(
        pi, "request", AsyncMock(side_effect=AssertionError("unexpected model call"))
    )
    history = AsyncMock()
    deps = SimpleNamespace(cache=MarketCache(), kite=SimpleNamespace(history=history))

    def ask(text):
        msg = Message(message_id=uuid4(), thread_id=uuid4(), text=text, scope="NIFTY")
        result = asyncio.run(service.answer(msg, [], deps, None, "app:test"))
        pi.request.assert_not_called()
        return result

    return ask, history


def bar(when, close):
    return dict(t=when.isoformat(), o=close, h=close, l=close, c=close, v=1)


def test_single_day_prices_use_the_shared_candle_cache_and_preserve_partial_coverage(
    chat,
):
    ask, history = chat

    def prices(symbol, *_):
        return [bar(NOW - timedelta(days=2), 185)] if symbol == "RELIANCE" else []

    history.side_effect = prices
    turn = ask("Compare RELIANCE and TCS prices on 2026-12-22")
    assert "RELIANCE" in turn["answer"] and "close 185" in turn["answer"]
    assert "TCS — No bars" in turn["answer"]
    assert turn["card"]["rows"][0]["label"].startswith("RELIANCE ·")
    assert all(
        c.args[1] == "1D" and c.args[2].date() == c.args[3].date()
        for c in history.await_args_list
    )
    assert "close 185" in ask("RELIANCE close on 2026-12-22")["answer"]
    assert history.await_count == 2


def test_named_range_preserves_dates_and_comparison(chat):
    ask, history = chat
    history.return_value = [bar(NOW.replace(month=11, day=d), 100 + d) for d in (2, 30)]
    turn = ask("Compare INFY and TCS prices from November 2 to November 30.")
    assert "2026-11-02 to 2026-11-30" in turn["answer"]
    assert turn["answer"].count("+27.45%") == 2
    assert {call.args[0] for call in history.await_args_list} == {"INFY", "TCS"}
    assert "valid calendar" in ask("INFY close on February 30, 2026")["answer"]
    assert history.await_count == 2


def test_returns_with_no_live_quote_use_the_close_date_in_ist(monkeypatch):
    monkeypatch.setattr(store, "now", lambda: NOW)
    history = AsyncMock(
        return_value=[
            bar(NOW.replace(hour=0, day=d).astimezone(timezone.utc), close)
            for d, close in [(16, 100), (23, 110), (24, 120)]
        ]
    )
    deps = SimpleNamespace(
        cache=MarketCache(),
        is_market_open=AsyncMock(return_value=False),
        kite=SimpleNamespace(history=history, equity_quotes=AsyncMock(return_value={})),
    )
    card, answer = asyncio.run(
        price_history.period_returns(deps, ["INFY"], "Infosys one week", ["1W"])
    )
    assert card["as_of"] == "2026-12-23"
    assert "through 2026-12-23" in answer and "+10.00%" in answer
    assert history.await_count == 1


def quoted(history, prices, is_open=False):
    """A source whose live quotes work, including on a holiday."""
    quotes = {name: dict(ltp=price) for name, price in prices.items()}
    return SimpleNamespace(
        cache=MarketCache(),
        is_market_open=AsyncMock(return_value=is_open),
        kite=SimpleNamespace(
            history=history, equity_quotes=AsyncMock(return_value=quotes)
        ),
    )


def test_holiday_returns_with_a_quote_use_the_last_bar_date_in_ist(monkeypatch):
    monkeypatch.setattr(store, "now", lambda: NOW)
    history = AsyncMock(
        return_value=[
            bar(NOW.replace(hour=0, day=d).astimezone(timezone.utc), close)
            for d, close in [(16, 100), (23, 110)]
        ]
    )
    deps = quoted(history, {"INFY": 110})
    # The second read comes from the cache and must keep the same date.
    for _ in range(2):
        card, answer = asyncio.run(
            price_history.period_returns(deps, ["INFY"], "Infosys one week", ["1W"])
        )
        assert card["as_of"] == "2026-12-23"
        assert "through 2026-12-23" in answer and "+10.00%" in answer
        assert "unverified saved" not in answer
    sent = agents.digest("market_returns", card, answer)
    assert "As of the 2026-12-23 close IST." in sent and agents.HISTORICAL in sent


def test_open_market_returns_keep_the_live_price_and_quote_time():
    started = datetime.now(IST)
    midnight = started.replace(hour=0, minute=0, second=0, microsecond=0)
    history = AsyncMock(
        return_value=[
            bar(midnight - timedelta(days=8), 100),
            bar(midnight - timedelta(days=1), 105),
        ]
    )
    card, answer = asyncio.run(
        price_history.period_returns(
            quoted(history, {"INFY": 110}, is_open=True),
            ["INFY"],
            "Infosys one week",
            ["1W"],
        )
    )
    assert "+10.00%" in answer and "closes through" not in answer
    assert datetime.fromisoformat(card["as_of"]) >= started


def test_returns_with_different_last_bar_dates_are_not_compared(monkeypatch):
    monkeypatch.setattr(store, "now", lambda: NOW)

    async def history(symbol, *_):
        last = 23 if "INFY" in symbol else 22
        return [bar(NOW.replace(day=d), 100) for d in (14, last)]

    with pytest.raises(price_history.Unavailable, match="different dates"):
        asyncio.run(
            price_history.period_returns(
                quoted(history, {"INFY": 100, "TCS": 100}),
                ["INFY", "TCS"],
                "INFY and TCS one week",
                ["1W"],
            )
        )


@pytest.mark.parametrize("check", ["market_returns", "market_candles"])
def test_saved_daily_bars_are_marked_unverified_for_reader_and_model(
    monkeypatch, check
):
    monkeypatch.setattr(store, "now", lambda: NOW)
    saved = [bar(NOW.replace(hour=0, day=d), c) for d, c in [(16, 100), (23, 110)]]
    monkeypatch.setattr(price_history, "_stored_daily", AsyncMock(return_value=saved))
    deps = quoted(AsyncMock(side_effect=MarketSourceUnavailable("kite", "down")), {})
    if check == "market_returns":
        read = price_history.period_returns(deps, ["INFY"], "Infosys one week", ["1W"])
    else:
        question = "INFY daily close from 2026-12-16 to 2026-12-23"
        read = price_history.report(deps, ["INFY"], question, NOW)
    card, answer = asyncio.run(read)
    assert "+10.00%" in answer and "unverified" in card["source"]
    assert price_history.UNVERIFIED in card["warnings"]
    assert "unverified saved" in " ".join(card["rows"][0].values())
    assert price_history.UNVERIFIED in agents.digest(check, card, answer, card["title"])


def test_hourly_rsi_never_uses_daily_data_or_forming_bars(chat):
    ask, history = chat
    history.return_value = [
        bar(NOW - timedelta(days=d), 200 - d) for d in range(20, 0, -1)
    ]
    turn = ask("Show HDFCBANK hourly RSI over the past 90 days")
    assert "RSI14 100.00" in turn["answer"]
    symbol, interval, first, last = history.await_args.args
    assert (symbol, interval) == ("HDFCBANK", "1h")
    assert (
        last.date() == (NOW - timedelta(days=1)).date()
        and (last.date() - first.date()).days == 89
    )


@pytest.mark.parametrize(
    "text,expected",
    [
        ("INFY 3m candles on 2026-12-22", "Supported candle intervals"),
        ("INFY close on 2026-12-26", "before today"),
        ("INFY hourly RSI on 2026-12-22 at 11:00", "full dates"),
    ],
)
def test_scope_not_supported_never_falls_back(chat, text, expected):
    ask, history = chat
    assert expected in ask(text)["answer"]
    history.assert_not_called()


@pytest.mark.parametrize("minutes", [15, 60])
def test_news_follows_filtered_screen_only(chat, monkeypatch, minutes):
    ask, history = chat
    screen = AsyncMock(
        return_value=dict(
            summary="One gainer.",
            card=dict(
                source="Test",
                warnings=[],
                rows=[],
                table=dict(columns=["Stock"], rows=[["INFY"]]),
            ),
        )
    )
    monkeypatch.setattr(analysis, "evaluate", screen)
    query = AsyncMock(
        return_value=[
            dict(
                title="Infosys news",
                symbols=["INFY"],
                url="https://example.org",
                published_at=NOW.isoformat(),
            )
        ]
    )
    monkeypatch.setattr(newsy, "member_headlines", query)
    question = f"How many NIFTY 50 stocks gained in the last {minutes} minutes and what news came out?"
    result = ask(question)
    assert screen.await_args.args[1]["windows"] == [minutes]
    assert "One gainer" in result["answer"] and "24-hour" in result["answer"]
    assert result["card"]["rows"][-1]["value"] == "Infosys news"
    query.assert_awaited_once_with(["INFY"], NOW, with_symbols=True)


def test_no_matching_screen_rows_never_fall_back_to_all_members(chat, monkeypatch):
    ask, history = chat
    monkeypatch.setattr(
        analysis,
        "evaluate",
        AsyncMock(
            return_value={
                "summary": "Zero matches.",
                "card": {"table": {"columns": ["Stock"], "rows": []}},
            }
        ),
    )
    query = AsyncMock()
    monkeypatch.setattr(newsy, "member_headlines", query)
    turn = ask("NIFTY 50 gainers over the last 15 minutes and related news")
    assert "No stocks" in turn["answer"]
    query.assert_not_called()


def test_conflicting_candles_cannot_be_presented_as_an_exact_close(chat):
    ask, history = chat
    day = NOW - timedelta(days=2)
    history.return_value = [bar(day, 101), bar(day, 102)]
    turn = ask("INFY close on 2026-12-22")
    assert "could not be verified" in turn["answer"] and "card" not in turn
