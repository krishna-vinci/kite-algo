"""Strategy starts, stops and failures reach only destinations that asked, once."""

import asyncio
from datetime import timedelta

import pytest

from backend.notifications.preferences import KEY
from backend.notifications.repository import SqlAlchemyNotificationRepository
from backend.notifications.strategy_news import StrategyNews
from backend.notifications.worker import make_resolver
from backend.strategies.models import StrategyJob
from backend.workflows.repository import SignalEvent
from tests.platform.test_owner_views import NOW, OWNER, _strategy, session_factory  # noqa: F401 - fixture


def _job(name, **state):
    return StrategyJob(**{
        "id": name, "strategy_id": "hs_1", "version_id": "v", "owner_id": OWNER, "account_scope": "A",
        "job_kind": "finite", "execution_mode": "live", "status": "stopped", "attempt": 1, "occurrence_key": name,
        "max_duration_s": 900, "progress_deadline_s": 300, "created_at": NOW, "updated_at": NOW, **state})


def test_strategy_news_is_sent_once_and_only_when_asked_for(session_factory):  # noqa: F811
    with session_factory() as session:
        _strategy(session, name="Gold rotation")
        session.add_all([
            _job("running", status="running"),
            _job("done", completion_state="exited", exit_code=0, completion_at=NOW),
            _job("broken", completion_state="exited", exit_code=1, completion_at=NOW),
            _job("stuck", status="recovery_required", completion_state="exited", exit_code=0, completion_at=NOW),
            # Ended last week and tidied up now: not news.
            _job("old", completion_state="exited", exit_code=1, completion_at=NOW - timedelta(days=7)),
            _job("queued", status="queued"),
        ])
        session.commit()
    repo = SqlAlchemyNotificationRepository(session_factory)
    news = StrategyNews(session_factory, clock=lambda: NOW)
    phone = repo.upsert_channel(OWNER, "phone", "ntfy", {})
    assert news.run_once() == 0  # nobody asked
    repo.set_preferences(OWNER, phone.id, {"strategy": "problems"})
    assert news.run_once() == 2 and news.run_once() == 0
    repo.set_preferences(OWNER, phone.id, {"strategy": "all"})
    assert news.run_once() == 2 and news.run_once() == 0
    with session_factory() as session:
        events = {event.id: event.evidence["subject"] for event in session.query(SignalEvent)}
    resolve = make_resolver(repo, lambda _id: None)
    urgent = sorted(
        (events[delivery.event_id], resolve(delivery.id)["urgent"]) for delivery in repo.list_deliveries_for_events(list(events)))
    # Only a failure may break quiet hours.
    assert urgent == [("[Strategy] Gold rotation failed", True)] * 2 + [
        ("[Strategy] Gold rotation started", False), ("[Strategy] Gold rotation stopped", False)]


def test_looking_for_news_never_stops_the_sender(session_factory):  # noqa: F811
    news = StrategyNews(session_factory, clock=lambda: NOW)
    calls = []

    def broken():
        calls.append(1)
        raise RuntimeError("no database")

    news.run_once = broken
    asyncio.run(news.poll())
    asyncio.run(news.poll())  # not due again yet
    assert calls == [1]
