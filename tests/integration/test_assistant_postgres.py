"""Isolated schema on the disposable local test server, never the application DB."""

import os
from importlib import import_module
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.app.auth import AppUser, require_app_user
from backend.assistant import pi, preferences, router, store
from backend.market.envelope import MarketResult


@pytest.fixture
def sessions():
    if os.getenv("ASSISTANT_TEST_PG") != "1":
        pytest.skip("Set ASSISTANT_TEST_PG=1 to use the disposable PostgreSQL server")
    url = "postgresql://postgres:testonly@127.0.0.1:15433/postgres"
    schema = "assistant_test_" + uuid4().hex
    engine = create_engine(url, connect_args={"options": "-csearch_path=" + schema})
    migration = import_module("backend.alembic.versions.20261220_assistant")
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA " + schema))
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            import_module("backend.alembic.versions.20261220_threads").upgrade()
            import_module("backend.alembic.versions.20261220_learning").upgrade()
    try:
        yield sessionmaker(bind=engine)
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA " + schema + " CASCADE"))
        engine.dispose()


def test_chat_and_preference_boundaries(sessions, monkeypatch):
    app = FastAPI()
    app.include_router(router.router)
    app.dependency_overrides[router.factory] = lambda: sessions
    client = TestClient(app, headers={"X-Kite-Assistant": "1"})
    url = "/api/assistant"
    assert client.get(url + "/status").status_code == 401
    app.dependency_overrides[require_app_user] = lambda: AppUser("test")
    monkeypatch.delenv("KITE_ASSISTANT_ENABLED", raising=False)
    assert client.get(url + "/history").status_code == 404
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    monkeypatch.setattr(router, "get_market_deps", lambda: object())
    calls = []

    async def infer(kind, **kwargs):
        calls.append((kind, kwargs))
        return dict(skill="breadth", scope="NIFTY")

    async def movers(*args):
        return MarketResult(
            {"index": "NIFTY 50", "stocks": [{"change_pct": 1}]},
            "derived",
            store.now().isoformat(),
        )

    monkeypatch.setattr(pi, "request", infer)
    monkeypatch.setattr(router.service.movers, "get_movers", movers)
    body = dict(
        message_id=str(uuid4()), thread_id=str(uuid4()), text="Breadth?", scope="NIFTY"
    )
    assert (
        client.post(
            url + "/turn", json=body, headers={"sec-fetch-site": "cross-site"}
        ).status_code
        == 403
    )
    first = client.post(url + "/turn", json=body)
    assert first.status_code == 200, first.text
    assert "1 of 1" in first.json()["answer"]
    assert client.post(url + "/turn", json=body).json() == first.json()
    assert [kind for kind, _ in calls] == ["interpret", "explain"]
    session = calls[0][1]["session"]
    assert session != body["thread_id"].replace("-", "")
    assert len(bytes.fromhex(session)) == 16
    assert calls[0][1] == dict(
        session=session, text="Breadth?", scope="NIFTY", previous=None
    )
    assert set(calls[1][1]) == {"facts", "question"}
    for key in ("thread_id", "message_id"):
        assert body[key] not in str(calls)
    assert (
        client.post(url + "/turn", json={**body, "owner": "other"}).status_code == 422
    )
    assert client.get(url + "/history").json()["turns"] == [first.json()]
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_ENABLED", "1")
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_URL", "https://example.test")
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_REVIEWED", "1")
    docs = []

    async def memory(owner, path, payload=None):
        docs.append((owner, path, payload))
        if path.endswith("recall"):
            return {"results": [{"document_id": docs[0][2]["items"][0]["document_id"]}]}
        return {"success": True}

    monkeypatch.setattr(preferences, "memory", memory)
    assert client.post(url + "/preferences", json={"scope": "INFY"}).json() == {
        "scopes": ["INFY"]
    }
    import asyncio

    assert asyncio.run(preferences.preference(sessions, "app:test", "INFY"))[0]
    assert client.delete(url + "/preferences/INFY").json() == {"scopes": []}
    assert not asyncio.run(preferences.preference(sessions, "app:test", "INFY"))[0]
    assert len(docs) == 3 and docs[-1][1].startswith("/documents/")
    app.dependency_overrides[require_app_user] = lambda: AppUser("other")
    assert client.get(url + "/history").json() == {"turns": []}
    assert client.delete(url + "/history").status_code == 204
    assert len(store.history(sessions, "app:test")) == 1


def test_watch_replay_pause_and_owner_fence(sessions):
    owner = "app:alice"
    rule = dict(skill="breadth", scope="NIFTY", below=15, results_only=False)
    watch = store.save_watch(sessions, owner, rule)["id"]
    assert store.save_watch(sessions, owner, rule)["id"] == watch
    job = store.claim(sessions)
    assert job and not store.claim(sessions)
    assert not store.update_watch(sessions, "app:bob", watch, True)
    notices = [("2026-12-21", {"summary": "13 advancing", "card": {}})]
    store.record(sessions, job, "ok", notices + notices)
    store.record(sessions, job, "ok", notices)
    assert len(store.list_watches(sessions, owner)["notifications"]) == 1
    assert store.update_watch(sessions, owner, watch, False)
    late = store.claim(sessions)
    assert store.update_watch(sessions, owner, watch, True)
    store.record(sessions, late, "late", [("next", {})])
    data = store.list_watches(sessions, owner)
    assert data["watches"][0]["paused"] and len(data["notifications"]) == 1
    assert not store.claim(sessions)
    assert store.update_watch(sessions, owner, watch)
    assert store.list_watches(sessions, owner) == {"watches": [], "notifications": []}


def test_local_research_context_is_ephemeral(sessions, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from backend.assistant import recipes, research

    app = FastAPI()
    app.include_router(router.router)
    app.dependency_overrides[router.factory] = lambda: sessions
    app.dependency_overrides[require_app_user] = lambda: AppUser("alice")
    client = TestClient(app, headers={"X-Kite-Assistant": "1"})
    url = "/api/assistant"
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_ENABLED", "1")
    monkeypatch.delenv("KITE_ASSISTANT_MEMORY_REVIEWED", raising=False)
    infer = AsyncMock()
    monkeypatch.setattr(pi, "request", infer)
    calls = []

    async def sample(db, owner, body, now):
        calls.append((owner, body))
        return dict(summary="test", card=dict(rows=[], warnings=[]))

    monkeypatch.setattr(research.specialists, "analyze", sample)
    monkeypatch.setattr(research.journal_review, "review", sample)
    body = dict(kind="company", symbol="INFY")
    for invalid in [
        dict(body, owner="bob"),
        dict(kind="derivatives", strike=25000),
        dict(kind="exposure", account="bob"),
    ]:
        assert client.post(url + "/research", json=invalid).status_code == 422
    assert client.post(url + "/journal", json={"date": "2024-02-01"}).status_code == 422
    assert (
        client.post(
            url + "/research", json=body, headers={"sec-fetch-site": "cross-site"}
        ).status_code
        == 403
    )
    assert not calls
    saved = client.post(
        url + "/memory", json=dict(kind="lesson", text="Check breadth", approved=True)
    ).json()["items"][0]
    reply = client.post(url + "/research", json=body)
    assert "no-store" in reply.headers["Cache-Control"]
    assert "Check breadth" in reply.text
    assert calls == [("app:alice", body)]
    review = {
        "mode": "paper",
        "date": "2024-02-01",
        "question": "What did I know at 10:15?",
    }
    answer = client.post(url + "/journal", json=review)
    assert answer.status_code == 200 and "Check breadth" not in answer.text
    assert calls[-1][1].mode == "paper"
    rule = recipes.parse("INFY company report every morning")
    result = asyncio.run(recipes.evaluate(sessions, "app:alice", rule, store.now()))
    assert result["card"]["rows"] == []
    assert calls[-1] == ("app:alice", body)
    app.dependency_overrides[require_app_user] = lambda: AppUser("bob")
    assert "Check breadth" not in client.post(url + "/research", json=body).text
    app.dependency_overrides[require_app_user] = lambda: AppUser("alice")
    assert (
        client.post(url + "/memory/" + saved["id"] + "/forget", json={}).status_code
        == 200
    )
    assert "Check breadth" not in client.post(url + "/research", json=body).text
    assert client.get(url + "/history").json() == {"turns": []}
    infer.assert_not_called()
