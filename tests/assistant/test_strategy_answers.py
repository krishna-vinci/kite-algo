import asyncio
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from backend.assistant import journal_review as jr
from backend.assistant import market_history, since_entry, store, strategy_chat
from backend.assistant import strategy_answers as sa
from backend.assistant import strategy_context as sc

NOW = datetime(2026, 12, 21, 8, tzinfo=timezone.utc)
AT = datetime(2026, 12, 21, 4, 30, tzinfo=timezone.utc)  # 10:00 IST


class Db:
    """Returns one queued result per read and keeps the parameters it was given."""

    def __init__(self, *results):
        self.results, self.asked = list(results), []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def begin_nested(self):
        return nullcontext()

    def scalar(self, query, args=None):
        self.asked.append((str(query), args))
        return self.results.pop(0)

    def execute(self, query, args=None):
        self.asked.append((str(query), args))
        rows = self.results.pop(0)
        return SimpleNamespace(mappings=lambda: rows, first=lambda: rows)


@pytest.fixture(autouse=True)
def scope(monkeypatch):
    monkeypatch.setattr(sc, "read_only", lambda db: None)
    monkeypatch.setattr(
        sc, "setup", lambda db, owner, sid: SimpleNamespace(id=sid, account="acct")
    )
    monkeypatch.setattr(jr, "market_context", lambda db, at: "NIFTY 25,000")


def step(symbol, status="filled", requested=10, filled=10, pending=0):
    return dict(
        symbol=symbol,
        side="BUY",
        requested_quantity=requested,
        filled_quantity=filled,
        pending_quantity=pending,
        status=status,
        recorded_at=AT,
    )


def context(outcome="hold", mode="paper", steps=(), **changes):
    decision = outcome and dict(
        evaluation_id="e",
        outcome=outcome,
        explanation=f"{outcome} explanation.",
        decided_at=AT,
        plan_id=None,
    )
    return {
        **dict(
            scope=dict(
                strategy_id="s",
                strategy_name="S",
                mode=mode,
                selection="exact",
                job_id="job",
                run_id="run",
                version_id="v3",
                version_number=3,
                evaluation_id="e",
                day="2026-12-21",
            ),
            decision=decision,
            decisions=[decision] if decision else [],
            notes=[],
            execution=dict(status="x", message="Order state.", steps=list(steps), truncated=False),
            missing=[],
            daily=dict(
                day="2026-12-21", status="hold", message="Day state.", exceptions=[], truncated=False
            ),
            since_entry=None,
            nifty_after=None,
        ),
        **changes,
    }


def ask(ctx, intent, question="", db=None):
    return sa.answer(lambda: db or Db(), "app:a", ctx, intent, question, NOW)


def test_hold_refusal_and_fill_read_differently():
    held, sources = ask(context("hold"), "decision")
    assert held.startswith("Held, 21 Dec 10:00 IST.")
    assert "did not record its own reason" in held and "not a recorded reason" in held
    assert sources[0] == "Practice · version 3"
    assert ask(context("refused"), "decision")[0].startswith("Refused")
    partial = step("TCS", "partial", filled=4, pending=6)
    text, _ = ask(context("proposed", steps=[partial]), "decision")
    assert text.startswith("Proposed a change")
    assert "BUY TCS: 4 filled of 10 requested, 6 pending (partial)" in text
    unknown = step("TCS", "unknown", filled=None, pending=None)
    text, _ = ask(context("proposed", steps=[unknown]), "decision")
    assert "no confirmed fill quantity" in text and "0 filled" not in text


def test_a_follow_up_narrows_to_the_named_symbol():
    ctx = context("proposed", steps=[step("TCS"), step("INFY")])
    text, _ = ask(ctx, "decision", "Did TCS fill?")
    assert "TCS" in text and "INFY" not in text
    text, _ = ask(ctx, "decision", "Did it fill?")
    assert "TCS" in text and "INFY" in text


def test_only_linked_notes_are_reasons():
    notes = [dict(linked=True, text="Trend was weak"), dict(linked=False, text="Unrelated")]
    text, _ = ask(context(notes=notes), "decision")
    assert "Trend was weak" in text and "Unrelated" not in text


def test_exceptions_never_describe_another_run():
    issue = dict(code="refused", at=AT, evaluation_id=None)
    daily = dict(
        day="2026-12-21",
        message="All runs.",
        truncated=False,
        exceptions=[
            dict(issue, job_id="job", message="Ours."),
            dict(issue, job_id="other", message="Theirs."),
        ],
    )
    ctx = context(daily=daily)
    ctx["scope"]["selection"] = "latest"
    text, _ = ask(ctx, "exceptions")
    assert "Ours." in text and "Theirs." not in text and "All runs." not in text
    assert "1 more belong to other runs" in text


def test_missing_and_entry_name_gaps_and_hide_the_run_id():
    card = dict(
        summary="Holding SELL 75 X.",
        rows=[dict(label="Option run", value="secret-id"), dict(label="NIFTY spot", value="up")],
        warnings=["IV is missing."],
    )
    ctx = context(since_entry=card, missing=[dict(code="no_reason", message="No reason.")])
    text, _ = ask(ctx, "missing")
    assert "No reason." in text and "IV is missing." in text
    text, _ = ask(ctx, "entry")
    assert "NIFTY spot: up" in text and "secret-id" not in text
    assert "No option entry" in ask(context(), "entry")[0]
    unread = [dict(code="since_entry_unavailable", message="x")]
    assert "could not be read" in ask(context(missing=unread), "entry")[0]


def holding(symbol, quantity, token, verified=True):
    return dict(
        symbol=symbol, exchange="NSE", product="CNC", quantity=quantity, token=token, verified=verified
    )


def test_unknown_empty_and_unverified_holdings_are_distinct():
    assert "Holdings are unknown" in ask(context(), "positions", db=Db(None))[0]
    assert "no open quantity" in ask(context(), "positions", db=Db(AT, []))[0]
    db = Db(AT, [holding("TCS", 10, 1), holding("BAD", 7, 2, verified=False)])
    text, _ = ask(context(), "positions", db=db)
    assert "TCS (NSE, CNC): +10 units" in text
    assert "BAD (NSE, CNC): quantity not verified" in text
    assert all(a["mode"] == "paper" and a["account"] == "acct" for _, a in db.asked)
    assert "no holdings" in ask(context(mode="dry_run"), "positions")[0]


def test_momentum_uses_exact_closed_sessions_and_the_held_side(monkeypatch):
    days = [date(2026, 11, 1) + timedelta(days=n) for n in range(21)]

    def bars(first, middle, last):
        closes = {days[0]: first, days[-6]: middle, days[-2]: last, days[-1]: last}
        return {day: dict(close=value) for day, value in closes.items()}

    monkeypatch.setattr(market_history, "last_completed", lambda db, now: days[-1])
    monkeypatch.setattr(
        market_history, "_calendar", lambda *a: [SimpleNamespace(session_date=d) for d in days]
    )
    series = {
        "NIFTY 50": bars(100, 100, 110),
        "WEAKCO": bars(100, 95, 90),
        "SHORTCO": bars(100, 105, 120),
        "GAPCO": {days[-1]: dict(close=50)},
    }
    monkeypatch.setattr(market_history, "_candles", lambda *a: series)
    rows = [
        holding("GAPCO", 1, 3),
        holding("WEAKCO", 10, 1),
        holding("SHORTCO", -5, 2),
        holding("BAD", 1, 4, verified=False),
    ]
    text, _ = ask(context(), "momentum", db=Db(AT, rows))
    lines = {line.split()[1]: line for line in text.splitlines() if line.startswith("- ")}
    assert "20-session -10.00%" in lines["WEAKCO"] and "gap to NIFTY -20.00" in lines["WEAKCO"]
    assert "Moving against the holding" in lines["WEAKCO"]
    assert "Moving against the holding" in lines["SHORTCO"]  # A rise hurts a short.
    assert "20-session not available" in lines["GAPCO"] and "Moving" not in lines["GAPCO"]
    assert list(lines)[1:] == ["SHORTCO", "WEAKCO", "GAPCO"]
    assert "1 holdings lack" in text


def test_momentum_without_a_calendar_is_unknown(monkeypatch):
    def fail(*_):
        raise ValueError("No verified completed NSE session")

    monkeypatch.setattr(market_history, "last_completed", fail)
    text, _ = ask(context(), "momentum", db=Db(AT, [holding("TCS", 1, 1)]))
    assert "momentum is unknown" in text


def test_performance_counts_only_trades_tied_to_this_run(monkeypatch):
    monkeypatch.setattr(since_entry, "_job", lambda db, job: {"id": job})
    monkeypatch.setattr(since_entry, "_links", lambda db, job, row: {"mine"})
    seen, loaded = [], []
    trades = [dict(option_run_id="mine"), dict(option_run_id="other"), dict(option_run_id=None)]

    def load(db, **options):
        loaded.append(options)
        return trades, []

    def metrics(found):
        seen.extend(found)
        return dict(trades=1, wins=1, net=50, charges=5, max_drawdown=0, excluded=0)

    monkeypatch.setattr(jr, "load_trades", load)
    monkeypatch.setattr(jr, "metrics", metrics)
    monkeypatch.setattr(jr, "exclusions", lambda found: {})
    text, _ = ask(context(), "performance")
    assert seen == [dict(option_run_id="mine")]
    assert (loaded[0]["strategy_id"], loaded[0]["environment"]) == ("s", "paper")
    assert "net ₹50.00" in text and "small sample" in text
    monkeypatch.setattr(since_entry, "_links", lambda *a: set())
    text, _ = ask(context(), "performance")
    assert "result is unknown" in text and "₹" not in text and len(loaded) == 1


SOURCE = '''
STOP_PCT = 2.5
API_KEY = "abcd1234efgh"
raise_if_run = open("/does/not/exist")
def decide(ret, api_key):
    if api_key == "abcd1234efgh":
        return 1
    if ret < -STOP_PCT:
        return exit_all("a long private message 123")
'''


def test_rules_come_from_text_with_lines_and_no_secrets():
    db = Db(SOURCE)
    text, _ = ask(context(), "rules", db=db)
    assert "Line 2: STOP_PCT = 2.5" in text
    assert "Line 8: if ret < -STOP_PCT then return exit_all('[text]')" in text
    assert "abcd1234" not in text and "api_key" not in text.lower() and "private" not in text
    assert db.asked[0][1] == dict(version="v3", sid="s", owner="app:a")
    assert "could not be read as Python" in ask(context(), "rules", db=Db("def ("))[0]
    assert "No saved code" in ask(context(), "rules", db=Db(None))[0]


GUARDS = '''
def decide(ctx, target, held):
    if target == held:
        return
    if not ctx.ready:
        return
    for row in ctx.rows:
        if row.price is None:
            continue
        if score(row) > row.limit:
            exit_all(row)
'''


def test_rules_are_restated_from_recognized_code_only():
    text, _ = ask(context(), "rules", db=Db(GUARDS))
    prose = "\n".join(line for line in text.splitlines() if line.startswith("• "))
    assert "Returns early if target equals held (line 3), or if ctx.ready is false" in prose
    assert "Skips to the next item if row.price has no value (line 8)" in prose
    assert "not restated here: 1" in prose and "score" not in prose
    assert "Line 3: if target == held then return" in text and "not proof" in text


DUMP = dict(
    answer="Conditions in the saved code:\n- Line 3: if target == held then return\n"
    "- Line 9: if side == '[text]' then return\nThis is what the code says."
    "\n\nGeneral AI context · Decay is gradual.\n\nYour note · secret lesson",
    sources=["Practice · version 3", "Saved code", "Approved strategy memory"],
    intent="rules",
    as_of="2026-12-20T04:30:00+00:00",
)


@pytest.mark.parametrize(
    "question",
    ["Summarise properly", "summarize that please", "Explain that in simple words", "tl;dr"],
)
def test_a_summary_reads_only_the_earlier_answer(question):
    offer = dict(answer="Save this note?", sources=[], intent="unsupported", preview={})
    offer["preview"] = dict(kind="memory", label="private")
    refusal = dict(answer="I couldn't answer.", sources=[], intent="unsupported")
    turn = sa.follow_up(question, [DUMP, refusal, offer])
    assert "Returns early if target equals held (line 3), or if side equals hidden text" in turn["answer"]
    assert "- Line 3: if target == held then return" in turn["answer"]
    assert not any(word in turn["answer"] for word in ("secret", "Decay", "private", "Save"))
    assert turn["as_of"] == DUMP["as_of"] and turn["engine"] == "local"
    assert turn["sources"] == ["Practice · version 3", "Saved code"]
    again = sa.follow_up(question, [DUMP, turn])
    assert again["answer"] == turn["answer"]


def test_a_summary_is_not_a_new_subject_or_a_guess():
    for question in ("summarise my positions", "short version 4 rules", "sell it and summarise", "why?"):
        assert sa.follow_up(question, [DUMP]) is None
    assert "no earlier answer" in sa.follow_up("summarise", [])["answer"]
    failed = dict(answer="Not read.", sources=[], intent="positions")
    assert "no earlier answer" in sa.follow_up("summarise", [DUMP, failed])["answer"]
    notes = dict(answer="secret", sources=[sa.MEMORY], intent="memory")
    assert "secret" not in sa.follow_up("summarise", [notes])["answer"]


def test_chat_summarises_without_a_model_or_a_record_read(monkeypatch):
    saved = []
    monkeypatch.setattr(strategy_chat, "_context", lambda *a: dict(context(), as_of=NOW, scheduled=None))
    monkeypatch.setattr(store, "reserve", lambda *a: ("stamp", None))
    monkeypatch.setattr(store, "history", lambda *a: [dict(DUMP, question="rules")])
    monkeypatch.setattr(store, "finish", lambda *a: saved.append(a) or True)
    monkeypatch.setattr(strategy_chat.strategy_ai, "plan", None)
    monkeypatch.setattr(sa, "answer", None)
    body = strategy_chat.Question(mode="paper", message_id=uuid4(), question="Summarise properly")
    turn = asyncio.run(strategy_chat.ask(None, "app:a", "s", body))
    assert "target equals held" in turn["answer"] and turn["as_of"] == DUMP["as_of"]
    assert len(saved) == 1


def test_settings_show_only_listed_plain_values():
    row = SimpleNamespace(
        job_id="job",
        params_snapshot=dict(
            lots=0, api_key="abc", webhook="https://x", product="CNC", expiry="token abc", legs=[1]
        ),
        risk_policy=dict(limits=dict(max_loss_inr=5000)),
        max_duration_s=3600,
    )
    db = Db(row)
    text, _ = ask(context(), "settings", db=db)
    assert "Run: lots = 0" in text and "Risk: max loss inr = 5000" in text
    assert "Run: product = CNC" in text and "60 minutes" in text
    assert "4 other settings" in text
    assert not any(word in text for word in ("abc", "https", "webhook", "api"))
    args = db.asked[0][1]
    assert (args["job"], args["version"], args["mode"]) == ("job", "v3", "paper")


def move(at=AT):
    return dict(
        message=None,
        start=dict(at=at, level=25000.0),
        points=[
            dict(minutes=15, status="ready", level=25100.0, change_pct=0.4),
            dict(minutes=60, status="missing", level=None, change_pct=None),
        ],
    )


def test_scenario_is_a_proxy_and_names_missing_points():
    db = Db(24900)
    text, _ = ask(context(nifty_after=move()), "scenario", "What if I waited 30 minutes?", db)
    assert "+15 min: 25,100.00 (+0.40%)" in text
    assert "+30 min: 24,900.00 (-0.40%)" in text
    assert "+60 min: no price recorded" in text and "NIFTY proxy only" in text
    assert db.asked[0][1]["bar"] == AT + timedelta(minutes=29)
    text, _ = ask(context(nifty_after=move()), "scenario", db=Db(None))
    assert "+30 min: no price recorded during market hours" in text
    recent, db = move(NOW - timedelta(minutes=20)), Db()
    text, _ = ask(context(nifty_after=recent), "scenario", db=db)
    assert "+30 min: not finished yet" in text and not db.asked


def test_scenario_without_a_sound_start_gives_no_numbers(monkeypatch):
    refused = dict(message="No NIFTY 50 price is recorded.", start=None, points=[])
    monkeypatch.setattr(sc, "_optional_nifty_after", lambda *a: refused)
    text, _ = ask(context("proposed"), "scenario")
    assert "cannot be compared" in text and "%" not in text
    assert "No decision" in ask(context(None), "scenario")[0]


@pytest.mark.parametrize(
    "question,minutes",
    [
        ("wait 30 min", {30}),
        ("after 45m or 2 hours", {45, 120}),
        ("half an hour later", {30}),
        ("0 minutes or 900 minutes", set()),
        ("buy 30 lots", set()),
    ],
)
def test_asked_minutes(question, minutes):
    assert sa._asked_minutes(question) == minutes


def test_market_is_background_and_survives_missing_prices(monkeypatch):
    monkeypatch.setattr(sa, "_returns", lambda *a: 1 / 0)
    text, _ = ask(context(), "market")
    assert "NIFTY 25,000" in text and "daily prices are not available" in text
    assert "not a recorded reason" in text


def test_refused_scope_stays_refused_and_other_failures_say_nothing(monkeypatch):
    text, sources = ask(context(), "rules", db=Db())  # The read itself fails.
    assert "could not be read" in text and sources == []

    def refuse(*_):
        raise HTTPException(404, "Strategy not found")

    monkeypatch.setattr(sc, "setup", refuse)
    with pytest.raises(HTTPException):
        ask(context(), "rules")


@pytest.mark.parametrize("intent", ["memory", "unsupported"])
def test_unanswered_intents_read_nothing(intent):
    text, sources = sa.answer(None, "app:a", context(), intent, "x", NOW)
    assert "cannot be answered" in text and sources == []
