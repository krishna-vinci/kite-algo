from datetime import datetime, timedelta, timezone

import pytest

from backend.assistant import delivery
from backend.market.market_hours import IST

NOW = datetime(2026, 12, 21, 10, tzinfo=IST)
VALID = dict(
    channel_id="c1",
    interrupt="explicit",
    schedule=dict(morning="08:45", evening="16:15"),
    quiet=dict(start="21:00", end="07:00"),
    expires_on="2026-12-31",
)


@pytest.mark.parametrize(
    "change",
    [
        dict(schedule=dict(morning="12:00")),
        dict(schedule=dict(morning="06:59")),
        dict(schedule=dict(intraday="09:00")),
        dict(schedule=dict(evening="21:00")),
        dict(schedule=dict(evening="24:00")),
        dict(quiet=dict(start="21:00", end="21:00")),
        dict(interrupt="none", schedule={}),
        dict(owner="app:bob"),
    ],
)
def test_invalid_settings_are_refused(change):
    with pytest.raises(ValueError):
        delivery.Settings.model_validate({**VALID, **change})


def test_every_choice_must_be_explicit():
    assert delivery.Settings.model_validate(VALID).schedule.intraday is None
    for field in VALID:
        with pytest.raises(ValueError):
            delivery.Settings.model_validate(
                {k: v for k, v in VALID.items() if k != field}
            )


def test_quiet_hours_use_ist_and_cross_midnight():
    quiet = VALID["quiet"]
    for hour, expected in ((20, False), (21, True), (2, True), (7, False)):
        moment = NOW.replace(hour=hour).astimezone(timezone.utc)
        assert delivery.in_quiet(quiet, moment) is expected
    assert not delivery.in_quiet(None, NOW)
    assert delivery.in_quiet(dict(start="09:00", end="11:00"), NOW)


def test_digest_window_and_next_times():
    settings = delivery.Settings.model_validate(VALID).model_dump(mode="json")
    before = NOW - timedelta(days=1)
    at = NOW.replace(hour=8, minute=45)
    assert delivery.due_digests(settings, before, at) == [("morning", at)]
    assert delivery.due_digests(settings, before, at - timedelta(seconds=1)) == []
    assert delivery.due_digests(settings, before, at + delivery.GRACE) == []
    # Confirming after today's time does not send a digest immediately.
    assert delivery.due_digests(settings, NOW, NOW) == []
    assert [d["slot"] for d in delivery.next_digests(settings, NOW)] == [
        "evening",
        "morning",
    ]
    # A slot that already ran today is next due tomorrow, even if moved later.
    evening = next(
        d
        for d in delivery.next_digests(settings, NOW, {"evening"})
        if d["slot"] == "evening"
    )
    assert evening["at"] == NOW.replace(day=22, hour=16, minute=15)
    settings["expires_on"] = "2026-12-21"
    assert [d["slot"] for d in delivery.next_digests(settings, NOW)] == ["evening"]


def test_push_deadline_is_the_earliest_consent_limit():
    def deadline(hour, minute=0, **changes):
        settings = delivery.Settings.model_validate({**VALID, **changes})
        fired = NOW.replace(hour=hour, minute=minute).astimezone(timezone.utc)
        return delivery._push_deadline(settings.model_dump(mode="json"), fired)

    midnight = NOW.replace(day=22, hour=0)
    assert deadline(10) == NOW.replace(hour=12)
    assert deadline(20, 30) == NOW.replace(hour=21)
    assert deadline(21) is None and deadline(2) is None
    assert deadline(23, quiet=None) == midnight + timedelta(hours=1)
    assert deadline(23, quiet=None, expires_on="2026-12-21") == midnight
    early = dict(start="01:00", end="07:00")
    assert deadline(23, 30, quiet=early) == midnight + timedelta(hours=1)


def test_push_is_ascii_titled_and_generic_by_default():
    private = dict(
        kind="exposure",
        explicit=False,
        links=[dict(ref=f"watch:{i}") for i in range(4)],
        public_summary=None,
        summary="INFY loss 45000",
    )
    title, body = delivery.push_text([private])
    assert title.isascii() and "INFY" not in body and "45000" not in body
    assert "Portfolio research updated. Linked to 4 items." in body
    title, body = delivery.push_text([private] * 7, "morning")
    assert title == "Kite morning digest: 7 updates" and "And 2 more." in body


def job(recipe, workflow="w1"):
    return dict(owner="app:alice", id=workflow, recipe=recipe)


def test_run_grouping_and_unsaved_results():
    def event(recipe, run="r1", slot=NOW, workflow="w1", **result):
        result = {"summary": "Private finding", **result}
        return delivery._run_event(
            job(recipe, workflow), run, slot, result, slot, None
        )

    brief = dict(kind="brief", schedule="morning", title="A", request="a")
    first = event(brief)
    second = event({**brief, "schedule": "close", "request": "b"}, workflow="w2")
    assert first["event_key"] == second["event_key"]
    assert first["links"][0]["ref"] != second["links"][0]["ref"]
    assert first["public_summary"] and not first["explicit"]

    green = dict(kind="divergence", minutes=5)
    later = event(green, slot=NOW + timedelta(minutes=5), matched=True)
    assert later["explicit"]
    assert later["material"] != event(green, matched=True)["material"]

    analysis = dict(kind="analysis", request="a", retention=0)
    unsaved = event(analysis, run=None, matched=True)
    assert unsaved["explicit"] and unsaved["public_summary"] is None
    assert "Private" not in unsaved["summary"]
    assert unsaved["links"][0]["href"] == "/alerts/screeners?workflow=w1"
    other = event({**analysis, "request": "b"}, run=None)
    assert unsaved["event_key"] != other["event_key"]


def test_one_article_groups_across_stocks_without_leaking_them():
    def event(symbol):
        payload = dict(
            summary=f"{symbol} · Merger", card=dict(rows=[dict(value="Merger")])
        )
        rule = dict(skill="news", scope=symbol, below=None)
        return delivery._watch_event(
            dict(owner="app:alice", id=symbol, rule=rule), "n1", payload, NOW
        )

    a, b = event("INFY"), event("TCS")
    assert a["event_key"] == b["event_key"] and a["material"] == b["material"]
    assert a["explicit"] and a["public_summary"] is None
    a["links"].extend(dict(ref=f"strategy:{i}") for i in range(4))
    assert "Linked to" not in delivery.push_text([a])[1]


def test_calendar_event_names_stay_in_the_app():
    payload = dict(summary="Third-party name\nhttps://x.test", card=dict(rows=[]))

    def event(**rule):
        return delivery._watch_event(
            dict(owner="app:alice", id="w", rule=rule), "e1", payload, NOW
        )

    calendar = event(skill="events", scope="IN", below=None)
    assert calendar["public_summary"] is None
    calendar["links"] = [1]
    assert "Third-party" not in delivery.push_text([calendar])[1]
    assert event(skill="breadth", scope="NIFTY", below=15)["public_summary"]


@pytest.mark.parametrize("href", ["https://x.test", "//x.test", "/\\x.test", "x"])
def test_links_stay_inside_the_app(href):
    with pytest.raises(ValueError):
        delivery._links([dict(ref="a", label="a", href=href)])


def test_disabled_hooks_never_touch_the_database(monkeypatch):
    monkeypatch.delenv("KITE_ASSISTANT_DELIVERY", raising=False)
    assert delivery.record_run(None, {}, None, None, {}, NOW) is None
    assert delivery.record_watch(None, {}, "", {}, NOW) is None
    assert delivery.tick(None, NOW) is None
