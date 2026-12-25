"""Overnight gaps, today's change, other markets and contract expiry."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.notifications.repository  # noqa: F401 - registers the delivery tables
from backend.alerts.explain import explain_evidence
from backend.alerts.predicates import Observation
from backend.notifications.message import build_message
from backend.workflows import registry
from backend.workflows.compiler import compile_document
from backend.workflows.expiry import end_finished_alerts
from backend.workflows.parser import parse_workflow_dict
from backend.workflows.repository import (
    AlertSubscription,
    Base,
    SignalEvent,
    SqlAlchemyWorkflowRepository,
)
from backend.workflows.runtime import _previous_close, build_market_session_provider
from backend.workflows.service import EvaluationService
from backend.workflows.trading_time import is_session_break, weekend

IST = timezone(timedelta(hours=5, minutes=30))
BEFORE = datetime(2026, 12, 20, tzinfo=timezone.utc)


def at(day: int, hour: int, minute: int) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=IST).astimezone(timezone.utc)


@pytest.fixture()
def world():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    return factory, SqlAlchemyWorkflowRepository(factory)


def watch(world, *, left="ltp", op="crosses_above", right=None, clock="ltp", timeframe=None,
          key="NSE:RELIANCE", created=BEFORE, **alert):
    factory, repo = world
    exchange, symbol = key.split(":")
    document = {
        "version": 1, "name": "rule", "session": "nse_equity",
        "instruments": [{"symbol": symbol, "exchange": exchange}],
        "stages": [{
            "id": "price", "type": "signal", "clock": clock,
            **({"timeframe": timeframe} if timeframe else {}),
            "conditions": {"all": [{
                "left": {"field": left}, "op": op, "right": right or {"value": 100},
            }]},
        }],
        "alerts": [{"id": "tell", "source": "price", "trigger": "on_transition",
                    "channels": ["phone"], **alert}],
    }
    compiled = compile_document(parse_workflow_dict(document))
    workflow, revision = repo.create_workflow(
        "owner", "rule", compiled.document.to_document_dict(), compiled.canonical_hash,
    )
    activated = repo.activate_revision(workflow.id, revision.id)
    service = EvaluationService(
        repo, factory, owner_id="w", closed_on=lambda _x, day: weekend(_x, day) or day.day == 25,
    )
    service.ensure_subscriptions(activated)
    with factory() as session:
        for row in session.query(AlertSubscription):
            row.created_at = created
        session.commit()
    return workflow, service


def tick(world, service, moment, price, close, epoch="a"):
    [sub] = world[1].list_active_subscriptions()
    return service.handle_observation(
        sub, Observation(ts=moment, epoch_id=epoch, ltp=price, received_at=moment, prev_close=close),
    ).emitted


def bar(world, service, moment, close):
    [sub] = world[1].list_active_subscriptions()
    return service.handle_observation(sub, Observation(
        ts=moment, epoch_id="candle", ltp=close, open=close, high=close, low=close,
        close=close, volume=1, final=True,
    )).emitted


def evidence(world):
    with world[0]() as session:
        return session.query(SignalEvent).order_by(SignalEvent.fired_at.desc()).first().evidence


@pytest.mark.parametrize("epoch", ["a", "restarted"])
def test_a_price_that_opens_past_the_level_fires_once(world, epoch):
    _, service = watch(world)
    assert not tick(world, service, at(23, 15, 29), 99, 97)
    assert tick(world, service, at(24, 9, 15), 105, 99, epoch)
    assert explain_evidence(evidence(world)) == {
        "reasons": ["Price crossed above 100: it was 99, then 105"],
        "others": [],
        "basis": "First price seen that day, against the previous close of 99",
    }
    assert not tick(world, service, at(24, 9, 16), 106, 99, epoch)


def test_an_alert_set_in_the_evening_sees_the_next_opening_gap(world):
    _, service = watch(world, created=at(23, 20, 0))
    assert tick(world, service, at(24, 9, 15), 105, 99)


@pytest.mark.parametrize("price, close", [
    (105, 101),   # already past the level at the previous close
    (99, 98),     # never reached it
    (105, None),  # the feed sent no previous close, so nothing is assumed
])
def test_no_overnight_crossing_is_invented(world, price, close):
    _, service = watch(world)
    tick(world, service, at(23, 15, 29), 98, 97)
    assert not tick(world, service, at(24, 9, 15), price, close)


def test_what_happened_before_the_alert_or_while_paused_does_not_fire(world):
    workflow, service = watch(world, created=at(24, 11, 0))
    assert not tick(world, service, at(24, 11, 1), 105, 99)

    factory, repo = world
    with factory() as session:
        repo.set_workflow_paused(workflow.id, True, db=session)
        repo.set_workflow_paused(workflow.id, False, db=session)
        session.commit()
    [sub] = repo.list_active_subscriptions()
    assert sub.config["watching_since"]  # resumed "now", after that day's open


def test_a_silent_feed_within_the_day_still_fires_nothing(world):
    _, service = watch(world)
    assert not tick(world, service, at(24, 9, 15), 99, 98)
    assert not tick(world, service, at(24, 11, 0), 105, 98)


def test_todays_change_uses_the_exchange_previous_close(world):
    _, service = watch(world, left="change_pct", right={"value": 2}, trigger="once_per_session")
    assert not tick(world, service, at(24, 9, 15), 101, 100)
    assert tick(world, service, at(24, 9, 16), 102.5, 100)
    assert explain_evidence(evidence(world))["reasons"] == [
        "Today's change crossed above 2%: it was 1%, then 2.50%"
    ]
    assert not tick(world, service, at(24, 9, 17), 101, 100)
    assert not tick(world, service, at(24, 9, 18), 103, 100)  # once a day
    assert tick(world, service, at(28, 9, 15), 106, 103)  # opens 2.9% up


@pytest.mark.parametrize("ohlc, expected", [
    ({"close": 99.5}, 99.5), ({"close": 0}, None), ({"close": "x"}, None), (None, None),
])
def test_previous_close_from_a_tick(ohlc, expected):
    assert _previous_close({"ohlc": ohlc}) == expected


@pytest.mark.parametrize("timeframe, before, after, fires", [
    ("15minute", at(23, 15, 15), at(24, 9, 15), True),    # overnight
    ("15minute", at(24, 15, 15), at(28, 9, 15), True),    # holiday, then a weekend
    ("day", at(18, 0, 0), at(21, 0, 0), True),            # Friday to Monday
    ("15minute", at(23, 10, 15), at(23, 12, 15), False),  # candles missing in the day
    ("15minute", at(23, 15, 15), at(24, 9, 45), False),   # first candles missing
    ("15minute", at(22, 15, 15), at(24, 9, 15), False),   # a whole day missing
    ("day", at(21, 0, 0), at(23, 0, 0), False),
])
def test_candles_on_either_side_of_shut_hours_are_neighbours(world, timeframe, before, after, fires):
    _, service = watch(world, left="close", clock="candle_close", timeframe=timeframe)
    assert not bar(world, service, before, 99)
    assert bar(world, service, after, 105) is fires


def test_commodity_evening_close_is_the_end_of_the_day():
    assert is_session_break("MCX", at(22, 23, 45), at(23, 9, 0), 900, weekend)
    assert not is_session_break("MCX", at(22, 17, 0), at(23, 9, 0), 900, weekend)


@pytest.mark.parametrize("exchange", ["NSE", "BSE", "NFO", "BFO"])
def test_shares_futures_and_options_share_the_verified_calendar(exchange):
    assert registry.session_accepts_exchange("nse_equity", exchange)
    # No calendar can be read here, so every one of them stays shut.
    resolve = build_market_session_provider(object())
    active, session_id = resolve("nse_equity", f"{exchange}:X", at(24, 10, 0))
    assert not active and session_id.endswith("calendar_unavailable")


def end(world, service, now, expiry=date(2026, 12, 24)):
    factory, repo = world
    return end_finished_alerts(
        repo, factory, service._resolve_channels, lambda keys: {key: expiry for key in keys}, now=now,
    )


def test_a_contract_alert_ends_with_one_notice(world):
    from backend.notifications.repository import Delivery

    _, service = watch(world, key="NFO:NIFTY26DEC24000CE", message="${symbol} hit ${level}")
    assert end(world, service, at(24, 15, 29)) == 0
    assert end(world, service, at(24, 15, 30)) == 1
    assert end(world, service, at(24, 15, 31)) == 0
    assert world[1].list_active_subscriptions() == []
    with world[0]() as session:
        assert session.query(AlertSubscription).one().state == "expired"
        assert session.query(Delivery).count() == 1
        event = session.query(SignalEvent).one()
    _, body = build_message(
        rule_name="rule", instrument_key="NFO:NIFTY26DEC24000CE", evidence=event.evidence,
        fired_at=event.fired_at, template="${symbol} hit ${level}", event_id=event.id,
    )
    assert "The contract expired on 24 Dec 2026, so this alert has ended" in body
    assert "hit" not in body


def test_a_paused_contract_alert_ends_without_a_message(world):
    from backend.notifications.repository import Delivery

    factory, repo = world
    workflow, service = watch(world, key="BFO:SENSEX26DECFUT")
    with factory() as session:
        repo.set_workflow_paused(workflow.id, True, db=session)
        session.commit()
    assert end(world, service, at(25, 9, 0)) == 1
    with factory() as session:
        assert session.query(SignalEvent).count() == 1
        assert session.query(Delivery).count() == 0


def test_a_chosen_end_date_ends_the_alert_quietly(world):
    _, service = watch(world, expires_at="2026-12-24T10:00:00Z")
    assert end(world, service, at(24, 15, 0)) == 0
    assert end(world, service, at(24, 15, 31)) == 1
    with world[0]() as session:
        assert session.query(SignalEvent).count() == 0


def test_a_snoozed_alert_goes_on_by_itself_and_fires_nothing_it_missed(world):
    from backend.workflows.expiry import resume_snoozed_alerts
    from backend.workflows.repository import snoozed_until

    factory, repo = world
    workflow, _ = watch(world)
    until = at(24, 11, 0)

    def pause(paused, until=None):
        with factory() as session:
            repo.set_workflow_paused(workflow.id, paused, db=session, until=until)
            session.commit()

    def stored():
        with factory() as session:
            return snoozed_until(session, workflow.id)

    pause(True, until)
    assert stored() == until.isoformat() and repo.list_active_subscriptions() == []
    assert resume_snoozed_alerts(repo, factory, now=at(24, 10, 59)) == 0
    assert resume_snoozed_alerts(repo, factory, now=until) == 1
    (sub,) = repo.list_active_subscriptions()
    assert "watching_since" in sub.config and "snoozed_until" not in sub.config and stored() is None
    # Pausing again without a time, or resuming early, forgets the old snooze.
    pause(True, until)
    pause(True)
    assert stored() is None and resume_snoozed_alerts(repo, factory, now=at(25, 11, 0)) == 0
