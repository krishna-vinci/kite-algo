import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.assistant import market_context, pi, service, session_questions, store, watches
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


def test_window_follows_the_question_until_replaced_or_instrument_changes(monkeypatch):
    evaluate = AsyncMock(return_value={"summary": "15m"})
    infer = AsyncMock(return_value=None)
    monkeypatch.setattr(service.analysis, "evaluate", evaluate)
    monkeypatch.setattr(pi, "parse", infer)
    history = []
    thread = uuid4()

    def ask(text, scope="NIFTY"):
        msg = Message(message_id=uuid4(), thread_id=thread, text=text, scope=scope)
        reply = asyncio.run(service.answer(msg, history, None, None, "app:test"))
        history.append(reply)
        return reply

    assert ask("NIFTY 50 gainers in the last 15 minutes")["recipe"]["windows"] == [15]
    evaluate.return_value = {"summary": "losers"}
    changed = ask("and losers?")["recipe"]
    assert changed["direction"] == "losers" and changed["windows"] == [15]
    evaluate.return_value = {"summary": "45m"}
    assert ask("make it 45 minutes")["recipe"]["windows"] == [45]
    infer.assert_not_awaited()
    assert "recipe" not in ask("and gainers?", "INFY")
    assert evaluate.await_count == 3
    assert infer.await_args.args[1] is None


@pytest.fixture
def notices(monkeypatch):
    """Ask at 00:30 IST on 24 Dec, still 23 Dec in UTC. No model may be called."""
    now = datetime.fromisoformat("2026-12-23T19:00:00+00:00")
    rows = [
        dict(day=day, title=title, url=f"https://zerodha.com/{i}")
        for i, (day, title) in enumerate([
            ("2026-12-24", "Infy ex-date and margin"),
            ("2026-12-24", "INFY  ex-date and margin"),
            ("2026-12-23", "INFYBEES launch"),
            ("2026-12-22", "Change in F&O lot sizes"),
            ("2026-12-25", "Dated after today"),
        ])
    ]
    feed = AsyncMock(return_value=MarketResult(rows, "zerodha", now.isoformat()))
    infer = AsyncMock(return_value=None)
    monkeypatch.setattr(market_context.zerodha, "get_feed", feed)
    monkeypatch.setattr(pi, "parse", infer)
    monkeypatch.setattr(store, "now", lambda: now)
    monkeypatch.setattr(service.analysis_parser, "parse_question", lambda *args: None)

    def ask(text, **kwargs):
        msg = Message(message_id=uuid4(), thread_id=uuid4(), text=text, scope="NIFTY", **kwargs)
        return asyncio.run(service.answer(msg, [], None, None, "app:test"))

    return SimpleNamespace(ask=ask, feed=feed, infer=infer, rows=rows, now=now)


@pytest.mark.parametrize("text,expected", [
    ("Show Zerodha bulletins", ("bulletin", None, False)),
    ("  any BROKER notices about INFY? ", ("bulletin", "INFY", False)),
    ("Show exchange circulars for F&O", ("circulars", "F&O", False)),
    ("Zerodha disclosures", ("disclosures", None, False)),
    ("Zerodha broker incident archive", ("disclosures", None, False)),
    ("Zerodha bulletins today", ("bulletin", None, True)),
    ("Zerodha bulletins for today", ("bulletin", None, True)),
    ("Today's Zerodha bulletins about NIFTY 50", ("bulletin", "NIFTY 50", True)),
    ("Zerodha bulletins about Sun Pharma today", ("bulletin", "Sun Pharma", True)),
    # Generic, company, exchange-specific and status questions keep their route.
    ("Any news about INFY?", None),
    ("INFY disclosures", None),
    ("Show bulletins", None),
    ("Show NSE circulars", None),
    ("Is Zerodha down?", None),
    # So do other dates, schedules and conditions.
    ("Zerodha bulletins yesterday", None),
    ("Zerodha bulletins for 5 Dec", None),
    ("Zerodha bulletins on 2026-12-14", None),
    ("Zerodha bulletins for this week", None),
    ("Zerodha bulletins on Sun", None),
    ("Zerodha bulletins about INFY every morning", None),
    ("Tell me when Zerodha bulletins mention INFY", None),
    ("Zerodha bulletins about INFY or TCS", None),
    ("Zerodha bulletins about " + "x" * 200, None),
])
def test_notice_requests_are_matched_in_full(text, expected):
    assert market_context.notice_request(text) == expected


def test_notices_filter_titles_locally_without_a_model(notices):
    turn = notices.ask("Any broker notices about INFY?")
    card = turn["card"]
    assert turn["skill"] == "notices" and "watch" not in turn and "summary" not in card
    assert card["rows"] == [
        dict(label="Published 24 Dec 2026", value="Infy ex-date and margin", url="https://zerodha.com/0")
    ]
    assert "1 of 3 titles in the copy retrieved 24 Dec 00:30 IST" in turn["answer"]
    assert "“INFY”" in turn["answer"]
    assert "22 Dec 2026 to 24 Dec 2026" in card["warnings"][0]
    assert "effective dates may differ" in card["warnings"][0]
    # Only the feed name goes out, never the user's words.
    notices.feed.assert_awaited_once_with(None, "bulletin")

    today = notices.ask("Zerodha bulletins today")
    assert "published today, 24 Dec IST" in today["answer"] and len(today["card"]["rows"]) == 1
    lots = notices.ask("Show exchange circulars for F&O")
    assert [row["value"] for row in lots["card"]["rows"]] == ["Change in F&O lot sizes"]
    assert notices.feed.await_args.args == (None, "circulars")
    none = notices.ask("Zerodha bulletins about TCS")
    assert none["card"]["rows"] == [] and "not an all-clear" in none["answer"]
    notices.infer.assert_not_awaited()


def test_notices_state_incident_history_staleness_and_gaps(notices):
    notices.feed.return_value = MarketResult(
        [dict(notices.rows[2], title=f"Order delay {i}") for i in range(12)],
        "zerodha", notices.now.isoformat(), True, ["private upstream details"],
    )
    turn = notices.ask("Zerodha disclosures")
    warnings = " ".join(turn["card"]["warnings"])
    assert "Past incidents at Zerodha as a broker" in warnings
    assert "Not live service status or company disclosures" in warnings
    assert "Stale copy. Last retrieved 24 Dec 00:30 IST." in warnings
    assert "may be incomplete" in warnings and "private" not in str(turn)
    assert len(turn["card"]["rows"]) == 10 and "Showing the newest 10" in turn["answer"]

    notices.feed.side_effect = TimeoutError("private upstream details")
    turn = notices.ask("Show Zerodha bulletins")
    assert "source unavailable. Nothing was checked" in turn["answer"]
    assert turn["skill"] == "notices" and "card" not in turn and "private" not in str(turn)
    notices.infer.assert_not_awaited()


@pytest.mark.parametrize("stale", [False, True])
@pytest.mark.parametrize("other", [[], ["private upstream details"]])
def test_only_a_separate_problem_adds_the_incomplete_warning(notices, stale, other):
    from backend.market.cache import MarketCache

    # The cache's real fallback, so a change to its wording is noticed here.
    record = dict(v=notices.rows, at="2026-12-23T18:45:00Z", w=other)
    saved = MarketCache._fallback(record, "zerodha", "private reason")
    notices.feed.return_value = MarketResult(
        saved.data, "zerodha", saved.as_of, stale, saved.warnings if stale else other
    )
    turn = notices.ask("Show Zerodha bulletins")
    warnings = turn["card"]["warnings"]
    assert any("may be incomplete" in w for w in warnings) is bool(other)
    assert any("Stale copy. Last retrieved 24 Dec 00:15 IST." in w for w in warnings) is stale
    assert ("in the stale copy retrieved 24 Dec 00:15 IST" in turn["answer"]) is stale
    assert "private" not in str(turn) and "last good value" not in str(turn)


@pytest.mark.parametrize("stale", [False, True])
def test_a_copy_from_before_midnight_never_answers_for_today(notices, stale):
    # One second before midnight in India. The question comes at 00:30 IST on 24 Dec.
    notices.feed.return_value = MarketResult(
        notices.rows, "zerodha", "2026-12-23T18:29:59+00:00", stale, []
    )
    turn = notices.ask("Zerodha bulletins about INFY today")
    assert "today’s notices, 24 Dec IST, were not checked" in turn["answer"]
    assert "retrieved 23 Dec 23:59 IST, before today" in turn["answer"]
    assert "of 3 titles" not in turn["answer"]
    assert turn["card"]["rows"] == []
    assert turn["card"]["as_of"] == "2026-12-23T23:59:59+05:30"
    assert any("Stale copy" in w for w in turn["card"]["warnings"]) is stale
    # The same copy still answers a question that is not about today.
    assert "1 of 3 titles" in notices.ask("Zerodha bulletins about INFY")["answer"]


def test_a_copy_from_midnight_on_answers_for_today(notices):
    notices.feed.return_value = MarketResult(
        notices.rows, "zerodha", "2026-12-23T18:30:00+00:00", True, []
    )
    turn = notices.ask("Zerodha bulletins today")
    assert "1 of 3 titles in the stale copy retrieved 24 Dec 00:00 IST" in turn["answer"]
    assert "not checked" not in turn["answer"]
    assert len(turn["card"]["rows"]) == 1
    assert any("Stale copy. Last retrieved 24 Dec 00:00 IST." in w for w in turn["card"]["warnings"])


def test_brief_names_zerodha_in_its_warnings_beside_the_other_calendar(notices, monkeypatch):
    from backend.assistant import briefs
    from backend.market.cache import MarketCache

    # The real calendar code runs on one raw event, so the brief gets what production gives it.
    biquote = AsyncMock(return_value=[
        dict(id=7, name="Infrastructure output", countryCode="IN", importance="HIGH",
             timeMode="exact", time="2026-12-24T05:00:00Z"),
    ])
    deps = SimpleNamespace(cache=MarketCache(None), biquote=SimpleNamespace(events=biquote))

    def feed(deps, name):
        if name == "india":
            raise TimeoutError("private upstream details")
        return MarketResult(notices.rows, "zerodha", "2026-12-23T15:00:00+00:00", True, [])

    notices.feed.side_effect = feed
    monkeypatch.setattr(briefs.newsy, "member_headlines", AsyncMock(return_value=[]))
    monkeypatch.setattr(briefs, "intraday", AsyncMock(return_value=[]))
    report = dict(
        members=[dict(symbol="INFY", in_bank=False)], breadth=dict(qualified=dict(known=50))
    )
    card = asyncio.run(briefs.context(report, deps, notices.now))
    # A failure inside the calendar step is swallowed into this warning, so rule it out first.
    assert "India event calendar unavailable." not in card["warnings"]
    biquote.assert_awaited_once_with({"from": "2026-12-24", "to": "2026-12-24", "countries": "IN"})
    heading = next(i for i, row in enumerate(card["rows"]) if row["label"].startswith("India events · "))
    assert "1 exact upcoming India event" in card["rows"][heading]["value"]
    assert card["rows"][heading + 1] == dict(label="Infrastructure output", value="2026-12-24 10:30 IST")
    assert "India calendar unavailable." not in card["warnings"]
    assert [w for w in card["warnings"] if w.startswith("Zerodha")] == [
        "Zerodha: India calendar unavailable.",
        "Zerodha: Broker bulletins stale. Last retrieved 23 Dec 20:30 IST.",
    ]
    assert "private" not in str(card)
    # The assistant card has one calendar and reads these openings, so they stay as they are.
    alone = asyncio.run(market_context.snapshot(None, notices.now))
    assert [w.split()[0] for w in alone["warnings"]] == ["India", "Broker"]


def test_notices_leave_private_and_unrelated_questions_alone(notices):
    assert "Ask Journal" in notices.ask("Any broker notices about my holdings?")["answer"]
    notices.infer.assert_not_awaited()
    assert notices.ask("Any news about INFY?")["skill"] == "unsupported"
    notices.infer.assert_awaited_once()
    notices.ask("Show Zerodha bulletins", skill="news")  # a chosen tool is not overridden
    assert notices.infer.await_count == 2
    notices.feed.assert_not_awaited()


@pytest.fixture
def sessions(monkeypatch):
    """A calendar imported for 10 to 31 Dec 2026, plus one later holiday. No model may be called."""
    from backend.broker_api.market.exchange_calendar import CalendarUnavailable

    regular, closed = ("REGULAR", "09:15:00", "15:30:00"), ("HOLIDAY", None, None)
    rows = {
        f"2026-12-{day}": closed if datetime(2026, 12, day).weekday() >= 5 else regular
        for day in range(10, 32)
    }
    rows |= {
        "2026-12-25": closed,
        "2026-12-27": ("SPECIAL", "18:00:00", "19:00:00"),
        "2027-01-26": closed,
    }
    calls, conn, infer = [], Mock(), AsyncMock(return_value=None)
    damage = Mock()  # may alter a reply before it is returned

    def read(connection, *, exchange, segment, from_date, to_date):
        assert (connection, exchange, segment) == (conn, "NSE", "CM")
        calls.append((from_date.isoformat(), to_date.isoformat()))
        span = range((to_date - from_date).days + 1)
        days = [(from_date + timedelta(days=n)).isoformat() for n in span]
        # Like the real read, one missing day fails the whole range.
        if not all(day in rows for day in days):
            raise CalendarUnavailable("CALENDAR_RANGE_UNCOVERED")
        found = dict(
            exchange="NSE",
            segment="CM",
            source_as_of="2026-01-02T04:00:00+00:00",
            sessions=[
                dict(session_date=day, session_type=rows[day][0], opens_at=rows[day][1],
                     closes_at=rows[day][2], verified=True)
                for day in days
            ],
        )
        damage(found)
        return found

    connect = Mock(return_value=conn)
    monkeypatch.setattr("backend.app.database.get_db_connection", connect)
    monkeypatch.setattr("backend.broker_api.market.exchange_calendar.get_calendar_sessions", read)
    monkeypatch.setattr(pi, "parse", infer)
    monkeypatch.setattr(service.analysis_parser, "parse_question", lambda *args: None)

    def ask(text, now="2026-12-24T10:00:00+05:30", **kwargs):
        calls.clear()
        monkeypatch.setattr(store, "now", lambda: datetime.fromisoformat(now))
        msg = Message(message_id=uuid4(), thread_id=uuid4(), text=text, scope="NIFTY", **kwargs)
        return asyncio.run(service.answer(msg, [], None, None, "app:test"))

    return SimpleNamespace(
        ask=ask, calls=calls, conn=conn, connect=connect, infer=infer, rows=rows, damage=damage
    )


@pytest.mark.parametrize("text,day,expected", [
    ("Is NSE open tomorrow?", "2026-12-25", "no session on Fri 25 Dec 2026 (market holiday)"),
    ("is today a market holiday", "2026-12-24", "Thu 24 Dec 2026: Regular session, 09:15 to 15:30 IST"),
    ("NSE trading hours today", "2026-12-24", "Thu 24 Dec 2026: Regular session, 09:15 to 15:30 IST"),
    ("Is NSE open on 2027-01-26?", "2027-01-26", "no session on Tue 26 Jan 2027 (market holiday)"),
    ("Is the market open on 2026-12-26?", "2026-12-26", "no session on Sat 26 Dec 2026 (weekend)"),
    # A session on a Sunday comes from its row, not from the weekday.
    ("Is 2026-12-27 a trading day?", "2026-12-27", "Sun 27 Dec 2026: Special session, 18:00 to 19:00 IST"),
])
def test_session_questions_read_one_exact_date(sessions, text, day, expected):
    turn = sessions.ask(text)
    assert turn["skill"] == "sessions" and expected in turn["answer"]
    assert "NSE cash" in turn["answer"] and "not live market status" in turn["answer"]
    assert turn["card"]["as_of"] == "2026-01-02T04:00:00+00:00" and "watch" not in turn
    assert sessions.calls == [(day, day)]
    sessions.conn.close.assert_called_once()
    sessions.infer.assert_not_awaited()


def test_session_dates_use_ist_and_never_infer_missing_rows(sessions):
    # 00:30 IST on 25 Dec is still 24 Dec in UTC.
    sessions.ask("NSE trading hours today", now="2026-12-24T19:00:00+00:00")
    assert sessions.calls == [("2026-12-25", "2026-12-25")]
    turn = sessions.ask("Is NSE open on 2027-01-02?")  # a Saturday without a row
    assert sessions.calls == [("2027-01-02", "2027-01-02")]
    assert "No verified NSE cash calendar entry for Sat 2 Jan 2027" in turn["answer"]
    assert "weekend" not in turn["answer"] and "card" not in turn
    turn = sessions.ask("Is NSE open on 2027-02-30?")
    assert "not a valid date" in turn["answer"] and not sessions.calls

    sessions.connect.side_effect = RuntimeError("private database details")
    turn = sessions.ask("Is NSE open tomorrow?")
    assert "could not be read" in turn["answer"] and "private" not in str(turn)
    sessions.infer.assert_not_awaited()


NEXT_SESSION = "When is the next NSE trading session?"


def test_next_session_uses_one_bounded_read_when_the_range_is_covered(sessions):
    fortnight = [("2026-12-10", "2026-12-23")]
    before = sessions.ask(NEXT_SESSION, now="2026-12-10T09:14:00+05:30")
    assert "opens on Thu 10 Dec 2026" in before["answer"] and sessions.calls == fortnight
    # At the open, that session is no longer next.
    opened = sessions.ask(NEXT_SESSION, now="2026-12-10T09:15:00+05:30")
    assert "opens on Fri 11 Dec 2026" in opened["answer"] and sessions.calls == fortnight
    weekend = sessions.ask(NEXT_SESSION, now="2026-12-11T16:00:00+05:30")
    assert "opens on Mon 14 Dec 2026" in weekend["answer"] and len(sessions.calls) == 1

    for day in range(10, 24):
        sessions.rows[f"2026-12-{day}"] = ("HOLIDAY", None, None)
    none = sessions.ask(NEXT_SESSION, now="2026-12-10T08:00:00+05:30")
    assert "no session opening in the next 14 days" in none["answer"] and "card" not in none
    assert sessions.calls == fortnight


def test_next_session_reads_single_days_only_up_to_a_gap(sessions):
    def days(*names):
        return [(name, name) for name in names]

    # The fortnight runs into January, which is not imported. The holiday and Saturday have no session.
    found = sessions.ask(NEXT_SESSION, now="2026-12-24T09:15:00+05:30")
    assert "opens on Sun 27 Dec 2026. Special session, 18:00 to 19:00 IST" in found["answer"]
    assert sessions.calls == [
        ("2026-12-24", "2027-01-06"),
        *days("2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27"),
    ]
    ended = sessions.ask(NEXT_SESSION, now="2026-12-31T16:00:00+05:30")
    assert "entry for Fri 1 Jan 2027, so I can’t confirm the next session" in ended["answer"]
    assert sessions.calls == [("2026-12-31", "2027-01-13"), *days("2026-12-31", "2027-01-01")]
    assert "card" not in ended
    # A gap is never skipped, even when the day after it has a session.
    del sessions.rows["2026-12-28"]
    gap = sessions.ask(NEXT_SESSION, now="2026-12-27T19:30:00+05:30")
    assert "entry for Mon 28 Dec 2026" in gap["answer"] and "29 Dec" not in gap["answer"]
    assert sessions.calls[1:] == days("2026-12-27", "2026-12-28")


@pytest.mark.parametrize("text", ["Is today a trading day?", NEXT_SESSION])
@pytest.mark.parametrize("damage", [
    lambda found: found.update(exchange="BSE"),
    lambda found: found.update(segment="FO"),
    lambda found: found["sessions"].pop(),
    lambda found: found["sessions"][0].update(session_date="2026-12-09"),
    lambda found: found["sessions"][0].update(verified=False),
    lambda found: found["sessions"][0].update(session_type="UNKNOWN"),
    lambda found: found["sessions"][0].update(session_type="HOLIDAY"),  # still has hours
    lambda found: found["sessions"][0].update(opens_at=None),
    lambda found: found["sessions"][0].update(closes_at="09:15:00"),
])
def test_session_answers_refuse_unexpected_or_malformed_replies(sessions, text, damage):
    sessions.damage.side_effect = damage
    # After the close, the next session is tomorrow's, but a bad row for today is not skipped.
    turn = sessions.ask(text, now="2026-12-10T16:00:00+05:30")
    assert "could not be read. Nothing was checked" in turn["answer"] and "card" not in turn
    assert len(sessions.calls) == 1
    sessions.conn.close.assert_called_once()


@pytest.mark.parametrize("text", [
    "Is NSE open?",
    "Is NSE open now?",
    "Is BSE open tomorrow?",
    "Is MCX open today?",
    "Is NSE F&O open tomorrow?",
    "Is tomorrow a settlement holiday?",
    "Is INFY open tomorrow?",
    "Is NSE open next Monday?",
    "Is NSE open on 26 January?",
    "Is NSE open tomorrow and should I buy INFY?",
    "NSE trading hours",
])
def test_other_session_questions_keep_their_route(text):
    assert session_questions.wanted(text) is None


def test_session_lookup_runs_after_private_gates_and_never_for_a_chosen_tool(sessions):
    assert "Ask Journal" in sessions.ask("Is NSE open tomorrow for my orders?")["answer"]
    sessions.infer.assert_not_awaited()
    sessions.ask("Is NSE open tomorrow?", skill="news")
    sessions.ask("Any news about INFY?")
    assert sessions.infer.await_count == 2
    sessions.connect.assert_not_called()


def test_public_context_route_keeps_owner_and_assistant_gates(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.assistant import router

    app = FastAPI()
    app.include_router(router.router)
    feeds = AsyncMock(side_effect=TimeoutError("private details"))
    monkeypatch.setattr(router.market_context.zerodha, "get_feed", feeds)
    app.dependency_overrides[router.get_market_deps] = lambda: None
    client = TestClient(app)
    url = "/api/assistant/market-context"
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    assert client.get(url).status_code == 401
    app.dependency_overrides[router.require_app_user] = lambda: SimpleNamespace(username="test")
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "0")
    assert client.get(url).status_code == 404
    feeds.assert_not_awaited()
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    response = client.get(url)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json()["as_of"] is None
    assert response.json()["rows"] == []
    assert response.json()["warnings"] == ["India calendar unavailable.", "Broker bulletins unavailable."]
    assert "private details" not in response.text


@pytest.mark.parametrize("text,destination", [
    ("Show me my alerts", "alerts"),
    ("Pause all my screeners", "screeners"),
    ("What scheduled reports do I have?", "updates"),
    ("Show my rankings", "rankings"),
    ("Pause it", None),
    ("How much did I make on that straddle?", "tools"),
    ("What changed?", None),
])
def test_private_and_management_questions_stay_local(monkeypatch, text, destination):
    request = AsyncMock(return_value={})
    monkeypatch.setattr(pi, "request", request)
    msg = Message(text=text, scope="NIFTY", thread_id=uuid4(), message_id=uuid4())
    result = asyncio.run(service.answer(msg, [], None, None, "app:test"))
    request.assert_not_called()
    assert result.get("open") == destination
    assert result["answer"] and not result.get("watch") and not result.get("workflow_request")


def test_missing_provider_only_routes_exact_checks(monkeypatch):
    monkeypatch.setattr(pi, "request", AsyncMock(return_value={}))

    def parse(text):
        return asyncio.run(pi.parse(question().model_copy(update={"text": text}), None))

    assert parse("Show Nifty 50 market breadth?").scope == "NIFTY"
    assert parse("Bank Nifty breadth").scope == "BANKNIFTY"
    assert parse("Latest news").scope == "INFY"
    assert parse("India economic events").skill == "events"
    assert parse("Nifty breadth in the last hour") is None
    assert parse("notify me about news every morning") is None
