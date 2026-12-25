"""The daily check finds a missed, false or repeated alert, and stays quiet on a good day."""

from datetime import date, datetime, time, timedelta

import pytest

from backend.notifications.repository import Delivery, DeliveryAttempt, SqlAlchemyNotificationRepository
from backend.workflows.repository import AlertSubscription, SignalEvent
from backend.workflows.trial_check import check_day, price_findings
from tests.workflows.test_market_alerts import IST, at, tick, watch, world  # noqa: F401 - fixture

DAY = date(2026, 12, 24)
NOW = at(24, 18, 0)


def rows(day, closes, *, minutes=15, spread=0.0):
    start = datetime.combine(date(2026, 12, day), time(9, 15), IST)
    return [
        {"date": start + timedelta(minutes=minutes * index), "open": close, "high": close + spread, "low": close - spread,
         "close": close, "volume": 1}
        for index, close in enumerate(closes)
    ]


def check(world, candles):  # noqa: F811
    return check_day(
        world[0], DAY, lambda *_args: candles, hours=lambda day: (time(9, 15), time(15, 30)) if day.weekday() < 5 else None,
        now=NOW)


def record(world, *moments, occurrence="x"):  # noqa: F811
    with world[0]() as session:
        sub = session.query(AlertSubscription).one()
        for index, moment in enumerate(moments):
            session.add(SignalEvent(
                subscription_id=sub.id, workflow_id="w", occurrence_key=f"{occurrence}{index}", fired_at=moment, evidence={}))
        session.commit()


def test_a_candle_alert_is_worked_out_again_from_the_final_candles(world):  # noqa: F811
    watch(world, left="close", clock="candle_close", timeframe="15minute")
    candles = rows(23, [99] * 25) + rows(24, [99, 105, 106, 98, 101])
    assert check(world, candles)["problems"] == [
        "rule (NSE:RELIANCE): did not fire for the candle from 09:30:00",
        "rule (NSE:RELIANCE): did not fire for the candle from 10:15:00"]
    record(world, at(24, 9, 30), at(24, 10, 15))
    assert check(world, candles)["problems"] == []
    record(world, at(24, 10, 0), occurrence="false")
    assert check(world, candles)["problems"] == [
        "rule (NSE:RELIANCE): fired for the candle from 10:00:00, which does not meet the rule"]


def test_a_repeated_record_is_found(world):  # noqa: F811
    watch(world, left="close", clock="candle_close", timeframe="15minute")
    record(world, at(24, 9, 30), at(24, 9, 30))
    result = check(world, rows(24, [99, 105]))
    assert "rule (NSE:RELIANCE): recorded 2 times for 09:30:00" in result["problems"]


def test_a_fixed_price_alert_agrees_with_what_the_worker_recorded(world):  # noqa: F811
    _, service = watch(world)
    assert not tick(world, service, at(24, 9, 16), 99, 98)
    assert tick(world, service, at(24, 9, 18), 100, 98)
    problems = check(world, rows(24, [99, 99, 99, 100, 99], minutes=1))["problems"]
    assert [text for text in problems if "message" not in text] == []


@pytest.mark.parametrize("before, today, spread, message", [
    ([99], [99, 99], 0.5, None),
    ([99], [99, 99], 1.5, "passed 100 in the minute from 09:15:00"),
    ([99], [104, 104], 0.5, "passed 100 in the minute from 09:15:00"),  # opened past it
    ([104], [104, 104], 0.5, None),                                     # already past it
    ([], [104, 99, 101], 0.0, "passed 100 in the minute from 09:17:00"),
])
def test_a_silent_fixed_price_alert(before, today, spread, message):
    minutes = rows(23, before, minutes=1) + rows(24, today, minutes=1, spread=spread)
    found = price_findings("crosses_above", 100, minutes, at(21, 9, 0), at(24, 0, 0), [])
    assert [message in text for text in found] == ([True] if message else [])


def test_a_price_alert_that_fired_without_the_price():
    minutes = rows(24, [99, 99, 99, 99, 99, 101], minutes=1)
    found = price_findings("gte", 100, minutes, at(21, 9, 0), at(24, 0, 0), [at(24, 9, 16), at(24, 9, 20)])
    assert found == ["fired at 09:16:00, but the price did not reach 100 then"]


def test_messages_that_failed_repeated_or_wait_are_found(world):  # noqa: F811
    watch(world, left="close", clock="candle_close", timeframe="15minute")
    record(world, at(24, 9, 30))
    phone = SqlAlchemyNotificationRepository(world[0]).upsert_channel("owner", "phone", "telegram", {})
    with world[0]() as session:
        event = session.query(SignalEvent).one()
        event.created_at = at(24, 9, 45)
        session.add(Delivery(id="d", event_id=event.id, channel_id=phone.id, status="delivered", delivered_at=at(24, 9, 50)))
        session.add_all([DeliveryAttempt(delivery_id="d", attempt_no=n, outcome="accepted", detail="") for n in (1, 2)])
        session.commit()
    candles = rows(23, [99]) + rows(24, [99, 105])

    def change(**values):
        with world[0]() as session:
            for name, value in values.items():
                setattr(session.get(Delivery, "d"), name, value)
            session.commit()
        return [text for text in check(world, candles)["problems"] if "message" in text]

    assert change() == ["message to phone for 09:30:00 was sent 2 times", "the slowest message took 300 s after its alert was recorded"]
    assert "message to phone for 09:30:00 is still waiting" in change(status="pending", delivered_at=None)
    assert "message to phone for 09:30:00 was not sent: refused" in change(status="failed", last_error="refused")
    # Kept back on purpose for the evening message.
    assert change(status="pending", last_error="held", next_attempt_at=at(24, 20, 0)) == [
        "message to phone for 09:30:00 was sent 2 times"]


def test_an_alert_it_cannot_repeat_is_listed_not_passed(world):  # noqa: F811
    watch(world, left="close", clock="candle_close", timeframe="15minute")
    result = check(world, rows(23, [99]))
    assert (result["problems"], result["not_checked"]) == ([], ["rule (NSE:RELIANCE): Kite has no candles for the day"])


def test_a_scan_that_did_not_run_or_failed_is_found(world):  # noqa: F811
    from backend.workflows.screener_repository import ScreenerRun

    factory, repo = world
    workflow, revision = repo.create_workflow("owner", "Evening scan", {
        "version": 1, "name": "Evening scan", "session": "nse_equity", "instruments": ["NSE:A"],
        "stages": [{"id": "s", "type": "filter", "clock": "candle_close", "timeframe": "day",
                    "conditions": {"all": [{"left": {"field": "close"}, "op": "gt", "right": {"value": 1}}]}}],
        "alerts": [], "screener": {"schedule": {"every": "1d", "at": "session_close"}},
    }, "hash")
    repo.activate_revision(workflow.id, revision.id)
    ScreenerRun.metadata.create_all(factory.kw["bind"])
    with factory() as session:
        session.get(type(revision), revision.id).activated_at = at(21, 9, 0)
        session.commit()
    assert check(world, [])["problems"] == ["Evening scan: did not run at 15:30:00"]
    with factory() as session:
        session.add(ScreenerRun(
            owner_id="owner", workflow_id=workflow.id, workflow_revision_id=revision.id, occurrence_key="k",
            scheduled_for=at(24, 15, 30), status="partial", failure_reason="2 stocks without prices"))
        session.commit()
    assert check(world, [])["problems"] == ["Evening scan: run at 15:30:00 ended as partial: 2 stocks without prices"]
