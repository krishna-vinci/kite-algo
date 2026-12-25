import asyncio
from datetime import datetime, timezone
import json
from types import SimpleNamespace
import uuid

import pytest

from backend.assistant import notebook_format as nf

NOW = datetime(2024, 12, 20, 12, 0, tzinfo=timezone.utc)


def recipe(sections=("breadth",), schedule="manual", **extra):
    return dict(
        kind="notebook",
        title="Market notes",
        sections=list(sections),
        schedule=schedule,
        **extra,
    )


def suggest(text):
    return asyncio.run(nf.suggest(text))


def report(**changes):
    members = [
        dict(
            symbol=f"S{n:02d}",
            close=100.0 + n,
            change_pct=None if n == 49 else (1.0 if n < 30 else -1.0),
            above_low_40d_pct=None if n == 49 else 50.0 - n,
            in_bank=False,
            profitable=True,
            ema20_rising=True,
            rsi14=50.0,
            factor_date="2024-09-30",
        )
        for n in range(50)
    ]
    return dict(
        dict(
            as_of="2024-12-20",
            index_close=24000.0,
            index_change_pct=0.5,
            pending_close=False,
            members=members,
            breadth=dict(advancing=dict(count=30, known=49)),
            attribution={
                "30": dict(
                    status="complete",
                    covered_sessions=30,
                    index_move=100.0,
                    residual=2.0,
                    leaders=[dict(symbol="S00", points=60.0)],
                    laggards=[dict(symbol="S01", points=-9.0)],
                    points={"S01": -9.0, "S00": 60.0},
                )
            },
        ),
        **changes,
    )


@pytest.fixture
def market(monkeypatch):
    async def get_calendar(deps, **kwargs):
        assert kwargs == dict(countries="IN")
        return SimpleNamespace(to_envelope=lambda: {})

    monkeypatch.setattr(nf.briefs, "calculate", lambda factory, now: report())
    monkeypatch.setattr(nf, "get_market_deps", lambda: None)
    monkeypatch.setattr(nf.calendar, "get_calendar", get_calendar)
    monkeypatch.setattr(
        nf.evidence,
        "events_card",
        lambda envelope, now: dict(
            title="India events",
            as_of=now.isoformat(),
            source="Biquote",
            warnings=[],
            summary="1 event.",
            rows=[dict(label="CPI", value="2024-12-21")],
        ),
    )
    return monkeypatch


def test_validate_keeps_section_order_and_cleans_title():
    result = nf.validate(
        dict(recipe(["low40", "breadth"], "monthly"), title="  My \n notes ")
    )
    assert result == dict(
        kind="notebook",
        title="My notes",
        sections=["low40", "breadth"],
        schedule="monthly",
    )
    for period, schedule in nf.PERIODS.items():
        assert nf.validate(recipe([period], schedule))["sections"] == [period]
        assert nf.validate(recipe([period]))["schedule"] == "manual"


@pytest.mark.parametrize(
    "bad",
    [
        None,
        recipe(owner="x"),
        recipe([]),
        recipe(["breadth", "breadth"]),
        recipe(["breadth", "week"]),
        recipe(["day", "week"]),
        recipe([["breadth"]]),
        recipe(["news"]),
        recipe(["week"], "close"),
        recipe(["day"], "morning"),
        recipe(schedule="interval"),
        dict(recipe(), title=" "),
        dict(recipe(), title="x" * 101),
        dict(recipe(), title="a\x00b"),
        dict(recipe(), kind="brief"),
        recipe(changes_only="yes"),
        recipe(["events"], changes_only=True),
        recipe(["week"], changes_only=True),
    ],
)
def test_validate_rejects(bad):
    with pytest.raises(ValueError):
        nf.validate(bad)


@pytest.mark.parametrize(
    "text,sections,schedule",
    [
        (
            "Every morning show India events, breadth and leaders",
            ["events", "breadth", "leaders"],
            "morning",
        ),
        ("NIFTY 50 breadth every Friday after close", ["breadth"], "weekly"),
        (
            "Stocks near their 40-session low after the market closes",
            ["low40"],
            "close",
        ),
        ("Breadth and leaders but no events", ["breadth", "leaders"], "manual"),
        (
            "Everything except leaders, monthly",
            ["breadth", "events", "low40"],
            "monthly",
        ),
        ("Weekly review of breadth", ["breadth"], "weekly"),
        ("Review my week", ["week"], "manual"),
        ("Monthly journal review", ["month"], "monthly"),
        ("Review my day every evening", ["day"], "close"),
    ],
)
def test_suggest_reads_sections_and_schedule(text, sections, schedule):
    found = suggest(text)["recipe"]
    assert (found["sections"], found["schedule"]) == (sections, schedule)
    assert nf.validate(found) == found


@pytest.mark.parametrize(
    "text,words",
    [
        ("Breadth with material changes since yesterday", ["Material changes"]),
        (
            "Breadth, news and FII flows at 9:20 am, email me",
            ["News", "FII", "clock times", "in the app only"],
        ),
        ("Breadth every 5 minutes if below 20", ["every 5 minutes", "Conditions"]),
        ("Breadth every morning and after close", ["Only one schedule"]),
        ("Bank Nifty breadth with moonphase", ["NIFTY 50 only", "moonphase"]),
        (
            "Breadth and my trades this week",
            ["Journal reviews", "last completed session"],
        ),
        ("Breadth near 52-week highs", ["40-session low is available"]),
    ],
)
def test_suggest_lists_gaps(text, words):
    result = suggest(text)
    assert result["recipe"]["sections"] == ["breadth"]
    for word in words:
        assert any(word in gap for gap in result["gaps"]), (word, result["gaps"])


def test_suggest_does_not_invent_gaps():
    assert suggest("Give us breadth every morning")["gaps"] == []
    assert suggest("Summarize NIFTY 50 breadth every morning")["gaps"] == []
    gaps = suggest("Leaders over 30 sessions")["gaps"]
    assert len(gaps) == 1 and "30 sessions" in gaps[0]


def test_suggest_title_and_unusable_requests():
    named = suggest('A notebook called "Open Notes" with breadth every morning')
    assert named == dict(
        recipe=dict(
            kind="notebook",
            title="Open Notes",
            sections=["breadth"],
            schedule="morning",
        ),
        gaps=[],
    )
    for text in ("", "x" * 801, "hello there", "crude oil news", "journal review"):
        with pytest.raises(ValueError):
            suggest(text)


def test_evaluate_builds_public_turns_in_order(market):
    result = asyncio.run(
        nf.evaluate(
            None, "owner", recipe(["events", "low40", "leaders", "breadth"]), NOW
        )
    )
    json.dumps(result, allow_nan=False)
    turns = result["snapshots"]
    assert [t["scope"] for t in turns] == ["IN", "NIFTY", "NIFTY", "NIFTY"]
    assert (
        len({t["message_id"] for t in turns}) == 4
        and len({t["thread_id"] for t in turns}) == 1
    )
    for turn in turns:
        assert (
            uuid.UUID(turn["message_id"]).version
            == uuid.UUID(turn["thread_id"]).version
            == 4
        )
        assert turn["created_at"] == NOW.isoformat()
        assert {"text", "answer", "skill"} <= turn.keys()
        assert {"title", "as_of", "source", "warnings", "rows"} <= turn["card"].keys()
        assert all(isinstance(row["value"], str) for row in turn["card"]["rows"])
    assert "summary" not in turns[0]["card"]
    assert turns[1]["card"]["table"]["rows"][0] == ["S48", 148.0, 2.0]
    assert turns[2]["card"]["table"] == dict(
        columns=["Symbol", "Points (30)"], rows=[["S00", 60.0], ["S01", -9.0]]
    )
    assert "30 of 49" in turns[3]["answer"] and "19 declined" in turns[3]["answer"]
    # The stock with no history is a gap, never a zero.
    assert len(turns[3]["card"]["table"]["rows"]) == 49
    assert any("1 of 50" in gap for gap in result["gaps"])


def test_evaluate_skips_unavailable_sources(market):
    def missing(factory, now):
        raise ValueError("private detail")

    market.setattr(nf.briefs, "calculate", missing)
    result = asyncio.run(nf.evaluate(None, "owner", recipe(["breadth", "events"]), NOW))
    assert [t["skill"] for t in result["snapshots"]] == ["notebook"]
    assert len(result["gaps"]) == 1 and "private detail" not in result["gaps"][0]

    async def broken(deps, **kwargs):
        raise TimeoutError

    partial = report()
    partial["attribution"]["30"].update(status="partial", covered_sessions=12)
    market.setattr(nf.briefs, "calculate", lambda factory, now: partial)
    market.setattr(nf.calendar, "get_calendar", broken)
    result = asyncio.run(nf.evaluate(None, "owner", recipe(["leaders", "events"]), NOW))
    assert result["snapshots"] == []
    assert (
        "12 of 30" in result["gaps"][0]
        and "India events unavailable" in result["gaps"][1]
    )


def test_changes_only_keeps_old_recipe_shape():
    assert nf.validate(recipe(changes_only=False)) == recipe()
    kept = recipe(["events", "low40"], changes_only=True)
    assert nf.validate(kept) == kept


@pytest.mark.parametrize(
    "text,only,gap",
    [
        ("Breadth every morning, only material changes since yesterday", True, None),
        ("Breadth, changes only", True, None),
        ("Breadth without email only material changes", True, "Notes are saved"),
        ("Only changes in breadth since the previous session", True, None),
        ("Breadth, changes only, every Friday", True, "last two closes"),
        ("Breadth, not only changes", False, None),
        ("Breadth changes", False, "Ask for changes only"),
        ("India events, changes only", False, "Changes only needs"),
        ("Review my week, changes only", False, "Changes only needs"),
    ],
)
def test_suggest_changes_only(text, only, gap):
    result = suggest(text)
    assert result["recipe"].get("changes_only", False) is only
    assert ("changes_only" in result["recipe"]) is only
    if gap:
        assert any(gap in g for g in result["gaps"]), result["gaps"]
    else:
        assert result["gaps"] == []


def complete(up=30, **changes):
    data = report(**changes)
    for n, member in enumerate(data["members"]):
        member.update(
            advancing=n < up,
            change_pct=1.0 if n < up else -1.0,
            above_low_40d_pct=50.0 - n,
        )
    data["breadth"] = dict(advancing=dict(count=up, known=50))
    return data


def changes_only(market, before, sections):
    def previous(factory, day, now):
        assert day.isoformat() == "2024-12-20"
        if isinstance(before, Exception):
            raise before
        return before

    market.setattr(nf.briefs, "calculate", lambda factory, now: complete(36))
    market.setattr(nf.changes, "previous", previous)
    return asyncio.run(
        nf.evaluate(None, "owner", recipe(sections, changes_only=True), NOW)
    )


def test_evaluate_shows_changed_sections_and_events(market):
    result = changes_only(
        market, complete(as_of="2024-12-19"), ["breadth", "leaders", "events"]
    )
    breadth, events = result["snapshots"]
    assert breadth["card"]["rows"][0] == dict(
        label="Change since 2024-12-19", value="Advancing stocks 30 to 36"
    )
    assert "Advancing stocks 30 to 36" in breadth["answer"]
    assert "unfiltered" in events["text"] and "unfiltered" in events["card"]["title"]
    assert "Changed, Breadth." in result["summary"]
    assert "No material changes in Leaders" in result["summary"]
    assert result["gaps"] == []


def test_evaluate_reports_no_material_changes(market):
    before = complete(34, as_of="2024-12-19")
    result = changes_only(market, before, ["breadth", "leaders", "low40"])
    assert result["snapshots"] == result["gaps"] == []
    assert "No material changes in Breadth" in result["summary"]
    assert "2024-12-20 close with 2024-12-19" in result["summary"]


def test_evaluate_never_calls_missing_data_unchanged(market):
    partial = complete(as_of="2024-12-19")
    partial["members"][3]["advancing"] = None
    for before, reason in (
        (partial, "49 of 50"),
        (ValueError("No close report was recorded."), "No close report"),
        (RuntimeError("private detail"), "could not be read"),
    ):
        result = changes_only(market, before, ["breadth", "events"])
        assert [t["scope"] for t in result["snapshots"]] == ["IN"]
        assert len(result["gaps"]) == 1 and reason in result["gaps"][0]
        assert "No material changes" not in result["summary"]
        assert "No result for Breadth" in result["summary"]


def test_evaluate_reads_previous_close_only_when_asked(market):
    market.setattr(
        nf.changes, "previous", lambda *args: pytest.fail("No read expected")
    )
    result = asyncio.run(nf.evaluate(None, "owner", recipe(), NOW))
    assert "1 of 1 sections available" in result["summary"]


def test_evaluate_never_handles_period_reviews(market):
    market.setattr(
        nf.briefs, "calculate", lambda *args: pytest.fail("No read expected")
    )
    with pytest.raises(ValueError):
        asyncio.run(nf.evaluate(None, "owner", recipe(["week"]), NOW))
