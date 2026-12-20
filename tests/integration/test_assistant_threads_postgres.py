"""Owner-scoped saved research and resumable history on disposable PostgreSQL."""

from datetime import datetime, timedelta, timezone
from importlib import import_module
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.app.auth import AppUser, require_app_user
from backend.assistant import router, store, threads
from tests.integration.test_assistant_postgres import sessions  # noqa: F401

NOW = datetime(2026, 12, 21, 6, tzinfo=timezone.utc)


@pytest.fixture
def client(sessions, monkeypatch):  # noqa: F811
    with sessions.begin() as db:
        with Operations.context(MigrationContext.configure(db.connection())):
            for revision in ("research_rules", "daily_briefs"):
                import_module(f"backend.alembic.versions.20261220_{revision}").upgrade()
    app = FastAPI()
    app.include_router(threads.build_router(router.active, router.factory))
    app.dependency_overrides[router.factory] = lambda: sessions
    app.dependency_overrides[require_app_user] = lambda: AppUser("alice")
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    monkeypatch.setenv("KITE_ASSISTANT_WATCHES", "1")
    return TestClient(app, headers={"X-Kite-Assistant": "1"})


def save(factory, thread, scope="INFY", **extra):
    request = SimpleNamespace(message_id=uuid4(), thread_id=thread)
    stamp, _ = store.reserve(factory, "app:alice", request)
    return store.finish(
        factory,
        "app:alice",
        request.message_id,
        stamp,
        dict(text="Look into this", scope=scope, **extra),
    )


def test_resume_rename_clear_and_reject_late_thread_reply(sessions, client):  # noqa: F811
    first, second = uuid4(), uuid4()
    path = f"/threads/{first}"
    assert save(sessions, first)
    assert client.patch(path, json={"title": " Earnings "}).status_code == 200
    assert save(sessions, first, "TCS")
    for _ in range(41):
        assert save(sessions, second)
    assert len(store.history(sessions, "app:alice")) == 40
    assert len(client.get(f"/threads/{second}").json()["turns"]) == 40
    assert len(client.get(path).json()["turns"]) == 2
    thread = client.get("/threads").json()["threads"][1]
    assert (thread["id"], thread["title"], thread["scope"]) == (
        str(first),
        "Earnings",
        "TCS",
    )
    client.app.dependency_overrides[require_app_user] = lambda: AppUser("bob")
    assert client.get("/threads").json()["threads"] == []
    assert client.get(path).status_code == 404
    assert client.patch(path, json={"title": "bad"}).status_code == 404
    assert client.delete(path).status_code == 404
    client.app.dependency_overrides[require_app_user] = lambda: AppUser("alice")
    pending = SimpleNamespace(thread_id=first, message_id=uuid4())
    stamp, _ = store.reserve(sessions, "app:alice", pending)
    assert client.delete(path).status_code == 200
    assert not store.finish(
        sessions,
        "app:alice",
        pending.message_id,
        stamp,
        {"text": "late", "scope": "INFY"},
    )
    assert client.get(path).status_code == 404
    store.clear(sessions, "app:alice")
    assert client.get("/threads").json()["threads"] == []


def test_today_read_only_seen_monotonic_and_private(sessions, client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(store, "now", lambda: NOW)
    empty = client.get("/today").json()
    assert empty["warnings"] and empty["previous_visit"] is None
    assert client.get("/today").json()["previous_visit"] is None
    assert client.post("/today/seen", json={"as_of": empty["as_of"]}).status_code == 200
    assert (
        client.post(
            "/today/seen", json={"as_of": (NOW + timedelta(days=1)).isoformat()}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/today/seen", json={"as_of": (NOW - timedelta(days=1)).isoformat()}
        ).status_code
        == 200
    )
    monkeypatch.setattr(store, "now", lambda: NOW + timedelta(hours=1))
    assert save(
        sessions,
        uuid4(),
        "NIFTY",
        skill="nifty",
        report={"as_of": "2026-12-18"},
        answer="Private brief",
        card={"title": "News"},
    )
    store.save_watch(sessions, "app:alice", dict(scope="INFY", skill="news"))
    store.record(
        sessions,
        store.claim(sessions),
        "ok",
        [("a", {"summary": "New result", "card": {"title": "INFY"}})],
    )
    with sessions.begin() as db:
        db.execute(
            text("""
            INSERT INTO assistant_workflows(owner,id,recipe,next_run) VALUES
            ('app:alice','job','{"title":"Morning","kind":"brief"}',:next);
            INSERT INTO assistant_workflow_runs(owner,id,workflow_id,version,recipe,logical_at,summary,result,notice)
            VALUES ('app:alice','run','job',1,'{}',:at,'Morning complete','{}',true)
        """),
            dict(at=store.now(), next=NOW + timedelta(days=1)),
        )
    home = client.get("/today").json()
    assert home["summary"] == "Private brief" and home["card"]["title"] == "News"
    assert home["previous_visit"] == empty["as_of"] and home["changes"]
    assert {n["summary"] for n in home["notices"]} == {"New result", "Morning complete"}
    assert home["next_runs"][0]["title"] == "Morning"
    client.app.dependency_overrides[require_app_user] = lambda: AppUser("bob")
    other = client.get("/today").json()
    assert (
        other["previous_visit"] is None
        and not other["notices"]
        and not other["next_runs"]
    )
    assert "Private brief" not in str(other)


def test_since_visit_uses_receipt_time_and_complete_coverage(
    sessions, client, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(store, "now", lambda: NOW)
    with sessions.begin() as db:
        db.execute(
            text("""
            INSERT INTO assistant_daily_briefs VALUES ('2026-12-18',:at,1,'Saved Friday close',
                '{"as_of":"2026-12-18","calculation_version": 1,"breadth":{
                  "advancing":{"known": 50,"count": 24},"qualified":{"known": 49,"count": 15}}}')
        """),
            dict(at=NOW - timedelta(days=2)),
        )
    old = client.get("/today").json()
    assert old["summary"] == "Saved Friday close" and old["warnings"]
    assert client.post("/today/seen", json={"as_of": old["as_of"]}).status_code == 200
    monkeypatch.setattr(store, "now", lambda: NOW + timedelta(hours=6))
    with sessions.begin() as db:
        db.execute(
            text("""
            INSERT INTO assistant_workflows(owner,id,recipe)
            VALUES ('app:alice','news','{"kind":"brief"}');
            INSERT INTO assistant_workflow_runs(owner,id,workflow_id,version,recipe,logical_at,summary,result,notice)
            VALUES ('app:alice','run','news',1,'{"kind":"brief"}',:due,'Monday close',
                '{"observed_at":"2026-12-21T11:45:00Z","report":{"as_of":"2026-12-21","calculation_version": 1,
                "breadth":{"advancing":{"known": 50,"count": 30},"qualified":{"known": 50,"count": 18}}}}',true)
        """),
            dict(due=NOW - timedelta(minutes=1)),
        )
    changes = client.get("/today").json()["changes"]
    assert "1 new alert." in changes
    assert "Advancing stocks changed from 24 to 30 of 50." in changes
    assert not any("Qualified" in line for line in changes)
