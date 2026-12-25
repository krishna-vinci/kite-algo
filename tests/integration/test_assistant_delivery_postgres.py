"""Opt-in, grouping and outbox behaviour on the isolated assistant test schema. Nothing is sent."""

import asyncio
from datetime import datetime, timedelta
from importlib import import_module

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.app.auth import AppUser, require_app_user
from backend.assistant import delivery, delivery_routes, router, store
from backend.market.market_hours import IST
from backend.notifications.adapters import DeliveryOutcome
from backend.notifications.repository import Base, SqlAlchemyNotificationRepository
from backend.notifications.worker import DeliveryWorker, make_resolver
from tests.integration.test_assistant_postgres import sessions  # noqa: F401

NOW = datetime(2026, 12, 21, 10, tzinfo=IST)
OWNER = "app:alice"
SCHEMA = import_module("backend.alembic.versions.20261222_assistant_workspace").DELIVERY_SQL


@pytest.fixture
def database(sessions, monkeypatch):  # noqa: F811
    # The shared registry also contains unrelated models depending on import order.
    tables = (
        "workflows", "workflow_revisions", "alert_subscriptions", "signal_events",
        "channel_references", "deliveries", "delivery_attempts",
    )
    Base.metadata.create_all(
        sessions.kw["bind"], tables=[Base.metadata.tables[name] for name in tables]
    )
    with sessions.begin() as db:
        db.execute(text(SCHEMA))
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    monkeypatch.setenv("KITE_ASSISTANT_DELIVERY", "1")
    return sessions


@pytest.fixture
def channel(database):
    repo = SqlAlchemyNotificationRepository(database)
    return str(repo.upsert_channel(OWNER, "phone", "ntfy", {}).id)


def choices(channel=None, **changes):
    return {
        **dict(
            channel_id=channel,
            interrupt="explicit",
            schedule=dict(evening="16:15"),
            quiet=dict(start="21:00", end="07:00"),
            expires_on="2026-12-31",
        ),
        **changes,
    }


def opt_in(database, channel=None, now=NOW, **changes):
    body = delivery.Settings.model_validate(choices(channel, **changes))
    draft = delivery.preview(database, OWNER, body, now)
    return delivery.confirm(database, OWNER, draft["preview_id"], now)


def record(database, key="results", material="published", now=NOW, **changes):
    values = dict(
        event_key=key,
        kind="strategy_event",
        summary=f"Private {material}",
        material=material,
        observed_at=now,
        now=now,
    )
    with database.begin() as db:
        return delivery.record(db, OWNER, **{**values, **changes})


def link(n):
    return dict(ref=f"strategy:{n}", label=f"Strategy {n}", href=f"/strategies/{n}")


def pushes(database):
    with database() as db:
        return list(
            db.scalars(
                text("""
            SELECT e.evidence FROM signal_events e JOIN deliveries d ON d.event_id=e.id
            WHERE e.owner_id=:owner ORDER BY e.fired_at
        """),
                dict(owner=OWNER),
            )
        )


def edit_channel(database, provider="ntfy", destination=None, **changes):
    SqlAlchemyNotificationRepository(database).upsert_channel(
        OWNER, "phone", provider, destination or {}, **changes
    )


def send(database, now):
    """Run the real worker once with a recording adapter."""
    sent = []

    class Recorder:
        async def send(self, destination, subject, body):
            sent.append((subject, body))
            return DeliveryOutcome(status="accepted", detail="ok")

    repo = SqlAlchemyNotificationRepository(database)
    worker = DeliveryWorker(
        repo,
        adapter_factory=lambda provider: Recorder(),
        resolver=make_resolver(repo, lambda subscription_id: None),
    )
    return asyncio.run(worker.run_once(now)), sent


def queue(database, channel, **changes):
    opt_in(database, channel, **changes)
    record(database, "trigger", explicit=True)
    delivery.tick(database, NOW)
    assert len(pushes(database)) == 1


def test_worker_uses_stored_consent_rather_than_app_flags(
    database, channel, monkeypatch
):
    queue(database, channel)
    monkeypatch.delenv("KITE_ASSISTANT_ENABLED")
    monkeypatch.delenv("KITE_ASSISTANT_DELIVERY")
    summary, [(subject, body)] = send(database, NOW + timedelta(minutes=1))
    assert summary["delivered"] == 1
    assert subject == "Kite research: trigger matched" and "Private" not in body


@pytest.mark.parametrize(
    "revoke",
    [
        lambda db, channel: delivery.disable(db, OWNER),
        lambda db, channel: opt_in(db, channel),
        # The version is 1 again here, but it is a different confirmation.
        lambda db, channel: (delivery.disable(db, OWNER), opt_in(db, channel)),
        lambda db, channel: edit_channel(db, enabled=False),
        lambda db, channel: edit_channel(db, secret_env="OTHER_TOPIC_URL"),
        lambda db, channel: edit_channel(db, destination={"url_env": "OTHER"}),
        lambda db, channel: edit_channel(db, "telegram", {"chat_id": "1"}),
    ],
    ids=["opt-out", "edit", "new-opt-in", "disabled", "secret", "target", "provider"],
)
def test_worker_drops_queued_push_after_consent_changes(database, channel, revoke):
    queue(database, channel)
    revoke(database, channel)
    summary, sent = send(database, NOW + timedelta(minutes=1))
    assert summary["failed"] == 1 and sent == []


@pytest.mark.parametrize(
    "quiet,minutes", [(None, 120), (dict(start="10:30", end="11:30"), 30)]
)
def test_worker_drops_late_and_quiet_hour_pushes(database, channel, quiet, minutes):
    queue(database, channel, quiet=quiet)
    summary, sent = send(database, NOW + timedelta(minutes=minutes))
    assert summary["expired"] == 1 and sent == []


def test_strategy_news_change_keeps_confirmed_push_and_future_delivery(database, channel):
    queue(database, channel)
    repo = SqlAlchemyNotificationRepository(database)
    repo.set_preferences(OWNER, channel, {"strategy": "problems"})
    summary, sent = send(database, NOW + timedelta(minutes=1))
    assert summary["delivered"] == len(sent) == 1
    later = NOW + timedelta(minutes=2)
    record(database, "another", now=later, explicit=True)
    delivery.tick(database, later)
    assert len(pushes(database)) == 2


def test_destination_quiet_hours_group_triggers_until_both_windows_end(database, channel):
    repo = SqlAlchemyNotificationRepository(database)
    repo.set_preferences(OWNER, channel, {"quiet_from": "20:00", "quiet_to": "06:00"})
    opt_in(database, channel)
    night = NOW.replace(hour=20)
    for key in ("one", "two"):
        record(database, key, now=night, explicit=True)
    delivery.tick(database, night)
    delivery.tick(database, NOW.replace(day=22, hour=6))
    assert pushes(database) == []
    morning = NOW.replace(day=22, hour=7)
    delivery.tick(database, morning)
    delivery.tick(database, morning + timedelta(seconds=30))
    [push] = pushes(database)
    assert push["subject"] == "Kite research: 2 updates"
    assert len(send(database, morning + timedelta(minutes=1))[1]) == 1


def test_new_destination_quiet_start_expires_queued_push(database, channel):
    queue(database, channel)
    repo = SqlAlchemyNotificationRepository(database)
    repo.set_preferences(OWNER, channel, {"quiet_from": "10:15", "quiet_to": "11:00"})
    summary, sent = send(database, NOW.replace(minute=15))
    assert summary["expired"] == 1 and not sent


def test_quiet_digest_stays_in_app_without_a_late_push(database, channel):
    opt_in(database, channel, interrupt="none")
    repo = SqlAlchemyNotificationRepository(database)
    repo.set_preferences(OWNER, channel, {"quiet_from": "16:00", "quiet_to": "16:30"})
    record(database)
    evening = NOW.replace(hour=16, minute=15)
    delivery.tick(database, evening)
    delivery.tick(database, evening + timedelta(minutes=15))
    view = delivery.listing(database, OWNER, evening + timedelta(minutes=15))
    assert view["status"] == "Ready" and len(view["digests"]) == 1
    assert pushes(database) == []


def test_retargeted_channel_needs_a_new_confirmation(database, channel):
    opt_in(database, channel)
    body = delivery.Settings.model_validate(choices(channel))
    draft = delivery.preview(database, OWNER, body, NOW)
    edit_channel(database, secret_env="OTHER_TOPIC_URL")
    record(database, "trigger", explicit=True)
    delivery.tick(database, NOW)
    assert pushes(database) == []
    view = delivery.listing(database, OWNER, NOW)
    assert view["status"] == "Channel unavailable"
    with pytest.raises(delivery.Stale):
        delivery.confirm(database, OWNER, draft["preview_id"], NOW)
    view = opt_in(database, channel)
    assert not {"consent", "channel_fingerprint"} & (
        view["settings"].keys() | draft["settings"].keys()
    )
    delivery.tick(database, NOW)
    assert len(pushes(database)) == 1


def test_expired_owner_data_is_purged(database):
    opt_in(database, expires_on="2026-12-21")
    record(database)
    delivery.tick(database, NOW.replace(hour=16, minute=15))
    delivery.tick(database, NOW + timedelta(days=6))
    view = delivery.listing(database, OWNER, NOW + timedelta(days=6))
    assert view["status"] == "Expired" and view["events"] and view["digests"]
    later = NOW + timedelta(days=8)
    delivery.tick(database, later)
    view = delivery.listing(database, OWNER, later)
    assert view["events"] == view["digests"] == [] and view["settings"]


def test_all_held_triggers_arrive_in_one_push(database, channel):
    opt_in(database, channel)
    night = NOW.replace(hour=22)
    for n in range(25):
        record(database, f"trigger-{n}", now=night, explicit=True)
    delivery.tick(database, night)
    morning = NOW.replace(day=22, hour=7)
    delivery.tick(database, morning)
    delivery.tick(database, morning + timedelta(seconds=30))
    [push] = pushes(database)
    assert push["subject"] == "Kite research: 25 updates"


def test_first_digest_skips_backlog_and_moved_slot_runs_tomorrow(database):
    opt_in(database, schedule={})
    record(database, "old")
    opt_in(database)
    record(database, "new")
    delivery.tick(database, NOW.replace(hour=16, minute=15))
    now = NOW.replace(hour=16, minute=20)
    [digest] = delivery.listing(database, OWNER, now)["digests"]
    assert digest["total"] == 1
    body = delivery.Settings.model_validate(choices(schedule=dict(evening="18:00")))
    [upcoming] = delivery.preview(database, OWNER, body, now)["next_digests"]
    assert upcoming["at"] == NOW.replace(day=22, hour=18)


def test_preview_confirm_owner_fences_and_opt_out(database, channel, monkeypatch):
    app = FastAPI()
    app.include_router(delivery_routes.build_router(router.active, router.factory))
    app.dependency_overrides[router.factory] = lambda: database
    app.dependency_overrides[require_app_user] = lambda: AppUser("alice")
    monkeypatch.setattr(store, "now", lambda: NOW)
    client = TestClient(app, headers={"X-Kite-Assistant": "1"})
    url = "/delivery"
    first = client.get(url).json()
    assert first["status"] == "Off" and not first["active"]
    assert first["channels"] == [{"id": channel, "name": "phone"}]
    assert record(database) is None

    for bad in (
        choices("missing"),
        choices(channel, expires_on="2026-12-20"),
        choices(channel, expires_on="2029-01-01"),
    ):
        assert client.post(url + "/preview", json=bad).status_code == 422
    draft = client.post(url + "/preview", json=choices(channel)).json()
    assert draft["channels"] == ["in_app", "ntfy"] and draft["sample"]["subject"]
    assert not client.get(url).json()["active"]
    body = {"preview_id": draft["preview_id"]}
    app.dependency_overrides[require_app_user] = lambda: AppUser("bob")
    assert client.post(url + "/confirm", json=body).status_code == 409
    assert client.get(url).json()["channels"] == []
    app.dependency_overrides[require_app_user] = lambda: AppUser("alice")
    saved = client.post(url + "/confirm", json=body)
    assert saved.status_code == 200 and saved.json()["version"] == 1
    assert client.post(url + "/confirm", json=body).status_code == 409

    # Two edits from the same version: only the first can be confirmed.
    drafts = [
        client.post(url + "/preview", json=choices(channel)).json() for _ in range(2)
    ]
    codes = [
        client.post(
            url + "/confirm", json={"preview_id": d["preview_id"]}
        ).status_code
        for d in drafts
    ]
    assert codes == [200, 409]

    event = record(database)
    read = {"event_id": event, "revision": 1}
    assert client.get(url).json()["unread"] == 1
    assert client.post(url + "/read", json=read).status_code == 204
    assert client.get(url).json()["unread"] == 0
    assert client.delete(url).status_code == 204
    assert client.delete(url).status_code == 204
    assert client.get(url).json()["events"] == []
    assert client.post(url + "/read", json=read).status_code == 404
    monkeypatch.delenv("KITE_ASSISTANT_DELIVERY")
    assert client.get(url).status_code == 404


def test_four_strategies_interrupt_once_and_material_change_reopens(database, channel):
    opt_in(database, channel, interrupt="all")
    ids = {record(database, links=[link(n)]) for n in range(4)}
    assert len(ids) == 1
    delivery.tick(database, NOW)
    delivery.tick(database, NOW)
    [push] = pushes(database)
    # Grouping and setup counts are private to the authenticated evidence view.
    assert "Linked to" not in push["text"] and "Private" not in push["text"]
    [event] = delivery.listing(database, OWNER, NOW)["events"]
    assert len(event["links"]) == 4 and event["revision"] == 1

    later = NOW + timedelta(minutes=5)
    record(database, now=later, links=[link(0)])
    delivery.tick(database, later)
    assert len(pushes(database)) == 1

    later += timedelta(minutes=5)
    record(database, material="revised", now=later)
    record(database, material="published", now=later, observed_at=NOW)
    delivery.tick(database, later)
    assert len(pushes(database)) == 2
    [event] = delivery.listing(database, OWNER, later)["events"]
    assert event["revision"] == 2 and event["unread"]
    assert event["summary"] == "Private revised" and len(event["links"]) == 4


def test_explicit_triggers_survive_grouping_and_quiet_hours(database, channel):
    opt_in(database, channel)
    record(database, "ambient")
    delivery.tick(database, NOW)
    assert pushes(database) == []
    record(database, "ambient", explicit=True)
    delivery.tick(database, NOW)
    assert len(pushes(database)) == 1

    night = NOW.replace(hour=22)
    record(database, "a", now=night, explicit=True)
    record(database, "b", now=night, explicit=True)
    delivery.tick(database, night)
    assert len(pushes(database)) == 1
    # Editing settings overnight keeps the held triggers.
    opt_in(database, channel, now=night)
    delivery.tick(database, NOW.replace(day=22, hour=7))
    assert len(pushes(database)) == 2
    assert pushes(database)[-1]["subject"] == "Kite research: 2 updates"


def test_digest_is_grouped_once_and_does_not_repeat_pushes(database, channel):
    opt_in(database, channel)
    record(database, "one")
    record(database, "many", links=[link(1), link(2)])
    record(database, "trigger", explicit=True)
    delivery.tick(database, NOW)
    evening = NOW.replace(hour=16, minute=15)
    delivery.tick(database, evening)
    delivery.tick(database, evening + timedelta(minutes=1))
    [digest] = delivery.listing(database, OWNER, evening)["digests"]
    assert digest["total"] == 3 and digest["items"][0]["explicit"]
    assert len(digest["items"][1]["links"]) == 2
    assert [p["subject"] for p in pushes(database)] == [
        "Kite research: trigger matched",
        "Kite evening digest: 2 updates",
    ]
    tomorrow = evening + timedelta(days=1)
    delivery.tick(database, tomorrow)
    assert len(delivery.listing(database, OWNER, tomorrow)["digests"]) == 1
    assert len(pushes(database)) == 2


def test_in_app_only_expiry_and_no_backlog_when_push_is_added(database, channel):
    opt_in(database)
    record(database, "old", explicit=True)
    delivery.tick(database, NOW)
    assert pushes(database) == []
    opt_in(database, channel, interrupt="all")
    delivery.tick(database, NOW)
    assert pushes(database) == []
    after = NOW + timedelta(days=11)
    assert record(database, "late", now=after) is None
    view = delivery.listing(database, OWNER, after)
    assert view["status"] == "Expired" and view["settings"]


def test_unavailable_channel_keeps_the_digest_in_app(database, channel):
    opt_in(database, channel)
    record(database)
    SqlAlchemyNotificationRepository(database).upsert_channel(
        OWNER, "phone", "ntfy", {}, enabled=False
    )
    evening = NOW.replace(hour=16, minute=15)
    delivery.tick(database, evening)
    view = delivery.listing(database, OWNER, evening)
    assert view["status"] == "Channel unavailable" and len(view["digests"]) == 1
    assert pushes(database) == []


def test_run_hook_hides_unsaved_results_and_never_breaks_the_caller(database):
    opt_in(database)
    job = dict(
        owner=OWNER, id="w1", recipe=dict(kind="analysis", request="a", retention=0)
    )
    result = dict(summary="Private finding", matched=True)
    with database.begin() as db:
        assert delivery.record_run(db, job, None, NOW, result, NOW)
        assert delivery.record_run(db, job, None, NOW, {}, NOW) is None
        assert db.scalar(text("SELECT 1")) == 1
    with database() as db:
        stored = db.scalar(
            text("SELECT row_to_json(e)::text FROM assistant_delivery_events e")
        )
    assert "Private" not in stored
