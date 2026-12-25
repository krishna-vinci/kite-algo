"""Quiet hours, the daily message and urgent alerts."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from backend.notifications.adapters import DeliveryOutcome
from backend.notifications.preferences import KEY, clean, hold_until, quiet_until
from backend.notifications.repository import HELD, Delivery, SqlAlchemyNotificationRepository
from backend.notifications.worker import DeliveryWorker, make_resolver
from backend.workflows.worker_entry import build_subscription_loader
from tests.notifications.test_delivery_worker import (  # noqa: F401 - fixtures
    FakeAdapter, _install_fake, _restore_adapter_registry, _seed_event, session_factory,
)

IST = ZoneInfo("Asia/Kolkata")
NIGHT = {"quiet_from": "22:00", "quiet_to": "07:00"}


def ist(day, hour, minute=0):
    return datetime(2026, 9, day, hour, minute, tzinfo=IST).astimezone(timezone.utc)


# -- the choice ------------------------------------------------------------


@pytest.mark.parametrize("raw, message", [
    ({"quiet_from": "22:00"}, "both a start and an end"),
    ({"quiet_from": "9", "quiet_to": "10:00"}, "HH:MM"),
    ({"quiet_from": "09:00", "quiet_to": "09:00"}, "same time"),
    ({**NIGHT, "daily_at": "23:00"}, "outside the quiet hours"),
    ({"strategy": "everything"}, "strategy news"),
])
def test_a_choice_that_cannot_work_is_refused(raw, message):
    with pytest.raises(ValueError, match=message):
        clean(raw)


def test_only_what_was_chosen_is_stored():
    assert clean({"quiet_from": "", "daily_at": None, "strategy": "off"}) == {}
    assert clean({**NIGHT, "daily_at": "18:00", "strategy": "problems"}) == {**NIGHT, "daily_at": "18:00", "strategy": "problems"}


def test_when_a_message_may_go_out():
    assert quiet_until(NIGHT, ist(8, 21, 59)) is None
    assert quiet_until(NIGHT, ist(8, 22)) == ist(9, 7) == quiet_until(NIGHT, ist(9, 6, 59))
    assert quiet_until(NIGHT, ist(9, 7)) is None
    lunch = {"quiet_from": "12:00", "quiet_to": "13:00"}
    assert (quiet_until(lunch, ist(8, 12, 30)), quiet_until(lunch, ist(8, 23))) == (ist(8, 13), None)
    assert hold_until({"daily_at": "18:00"}, ist(8, 10)) == ist(8, 18)
    assert hold_until({"daily_at": "18:00"}, ist(8, 18)) == ist(9, 18)
    assert hold_until(None, ist(8, 23)) is None


# -- sending ----------------------------------------------------------------


@pytest.fixture()
def world(session_factory):  # noqa: F811
    repo = SqlAlchemyNotificationRepository(session_factory)
    adapter = _install_fake("fake-quiet", FakeAdapter())
    sender = DeliveryWorker(repo, resolver=make_resolver(repo, build_subscription_loader(session_factory)))
    channel = {}

    def fire(name, when, *, urgent=False, expires_at=None):
        event, channels = _seed_event(
            session_factory, repo, occurrence=name, channel_specs=[("fake-quiet", "phone")],
            fired_at=when, expires_at=expires_at, workflow_name=name)
        channel.update(id=channels["phone"].id)
        if urgent:
            from backend.workflows.repository import AlertSubscription

            with session_factory() as session:
                row = session.get(AlertSubscription, event.subscription_id)
                row.config = {**row.config, "urgent": True}
                session.commit()
        return event

    def prefer(preferences):
        repo.upsert_channel("owner-1", "phone", "fake-quiet", {"chat_id": "4242"})
        phone = repo.list_channels("owner-1")[0]
        assert repo.set_preferences("someone-else", phone.id, preferences) is None
        assert repo.set_preferences("owner-1", phone.id, preferences)

    def rows():
        with session_factory() as session:
            return session.query(Delivery).order_by(Delivery.created_at).all()

    return SimpleNamespace(
        repo=repo, adapter=adapter, fire=fire, prefer=prefer, rows=rows, session_factory=session_factory,
        poll=lambda when: asyncio.run(sender.run_once(now=when)),
    )


def test_quiet_hours_hold_normal_messages_and_let_urgent_ones_through(world):
    world.prefer(NIGHT)
    world.fire("first", ist(8, 22, 30))
    world.fire("urgent-one", ist(8, 23), urgent=True)
    assert world.poll(ist(8, 23)) == {"claimed": 2, "delivered": 1, "retrying": 0, "failed": 0, "expired": 0, "fenced": 0, "held": 1}
    assert [call["subject"] for call in world.adapter.calls] == ["[Alert] urgent-one:breakout: NSE:RELIANCE"]
    held = next(row for row in world.rows() if row.status == "pending")
    assert (held.attempts, held.last_error, held.lease_until) == (0, HELD, None)
    assert world.poll(ist(9, 6, 59))["claimed"] == 0
    assert world.poll(ist(9, 7))["delivered"] == 1
    # One waiting message looks like any other.
    assert world.adapter.calls[-1]["subject"] == "[Alert] first:breakout: NSE:RELIANCE"
    assert world.poll(ist(9, 7, 1))["claimed"] == 0


def test_the_daily_message_has_everything_that_waited_once(world):
    world.prefer({"daily_at": "18:00"})
    for index in range(12):  # more than one claim takes
        # An alert that has ended meanwhile still happened.
        world.fire(f"alert-{index:02}", ist(8, 10, index), expires_at=ist(8, 15).isoformat())
        world.poll(ist(8, 10, index))
    assert world.adapter.calls == []
    summary = world.poll(ist(8, 18))
    assert summary["delivered"] == 12 and len(world.adapter.calls) == 1
    call = world.adapter.calls[0]
    assert call["subject"] == "12 alerts since 08 Sep 10:00 IST"
    assert call["body"].splitlines()[0] == "08 Sep 10:00  alert-00:breakout: NSE:RELIANCE"
    assert call["body"].count("breakout: NSE:RELIANCE") == 12 and "event_id" not in call["body"]
    assert KEY in call["destination"]  # providers ignore it
    assert world.poll(ist(8, 18, 1))["claimed"] == 0


def test_a_failed_bundle_is_tried_again_as_one(world):
    world.prefer({"daily_at": "18:00"})
    for name in ("one", "two"):
        world.fire(name, ist(8, 10))
    world.poll(ist(8, 10))
    world.adapter._script = [DeliveryOutcome(status="retryable", detail="busy"), None]
    assert world.poll(ist(8, 18))["retrying"] == 2
    assert world.poll(ist(8, 18, 5))["delivered"] == 2
    assert [call["subject"] for call in world.adapter.calls] == ["2 alerts since 08 Sep 10:00 IST"] * 2
    assert {row.attempts for row in world.rows()} == {2}


def test_quiet_hours_that_began_again_keep_holding(world):
    world.prefer(NIGHT)
    world.fire("first", ist(8, 23))
    world.poll(ist(8, 23))
    assert world.poll(ist(9, 22, 30))["held"] == 1  # the server was off all day
    assert world.adapter.calls == [] and world.poll(ist(10, 7))["delivered"] == 1


def test_changing_the_address_keeps_the_choice(world):
    world.prefer(NIGHT)
    channel = world.repo.upsert_channel("owner-1", "phone", "fake-quiet", {"chat_id": "99"})
    assert channel.destination == {"chat_id": "99", KEY: NIGHT}


def test_a_waiting_scan_names_its_stocks():
    from backend.notifications.message import build_bundle_message, build_screener_group_message

    member = {"instrument_key": "NSE:INFY", "action": "entry", "rank": 2, "prev_rank": 5,
              "values": {"close": 1583.8, "change_pct": 1.234}}
    _, body = build_screener_group_message(
        screener_name="Evening scan", evidence={"members": [member, {"instrument_key": "NSE:TCS", "action": "exit"}]},
        event_id="e", ist_str="2026-12-24 15:30:00 IST")
    assert body.splitlines() == [
        "Evening scan: 2 changes", "Joined the list:", "- INFY 1,583.80 (+1.23%), place 2 (was 5)",
        "Left the list:", "- TCS", "Run of 2026-12-24 15:30:00 IST", "event_id: e"]
    _, bundle = build_bundle_message([{"subject": "[Scan] Evening scan: 2 changes", "body": body, "fired_at": ist(8, 15, 30)}])
    assert bundle == "08 Sep 15:30  Evening scan: 2 changes\n    INFY, TCS"
