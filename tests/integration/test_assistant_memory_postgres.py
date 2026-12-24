import asyncio
import pytest
import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.app.auth import AppUser, require_app_user
from backend.assistant import (
    memory_learning as learning,
    memory_routes,
    preferences,
    router,
)
from tests.integration.test_assistant_postgres import sessions  # noqa: F401


@pytest.fixture
def client(sessions, monkeypatch):  # noqa: F811
    app = FastAPI()
    app.include_router(memory_routes.build_router(router.memory_owner, router.factory))
    app.dependency_overrides[router.factory] = lambda: sessions
    app.dependency_overrides[require_app_user] = lambda: AppUser("one")
    monkeypatch.setenv("KITE_ASSISTANT_ENABLED", "1")
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_ENABLED", "1")
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_URL", "https://example.test")
    monkeypatch.delenv("KITE_ASSISTANT_MEMORY_REVIEWED", raising=False)
    return TestClient(app, headers={"X-Kite-Assistant": "1"})


def test_reflection_and_corrections(client, monkeypatch):
    def deny(*a, **kw):
        raise AssertionError("Local only")

    monkeypatch.setattr(preferences, "memory", deny)
    lesson = dict(kind="lesson", text="Watch breadth before entry")
    assert client.post("/memory", json=lesson).status_code == 422
    for i in range(2):
        result = client.post(
            "/memory", json=dict(lesson, approved=True, source_id=f"trade-{i}")
        ).json()
    assert result["warning"] and not result["remote_enabled"]
    item = result["items"][0]
    state = client.post("/memory/reflect", json={}).json()
    proposal = next(x for x in state["items"] if x["status"] == "suggested")
    assert item["id"] in proposal["citations"]
    client.post("/memory/" + proposal["id"] + "/approve", json={}).raise_for_status()
    state = client.post(
        "/memory/" + item["id"] + "/edit",
        json={"approved": True, "text": "Watch events instead"},
    ).json()
    assert len(state["items"]) == 2
    assert not any(x["id"] in (item["id"], proposal["id"]) for x in state["items"])
    client.app.dependency_overrides[require_app_user] = lambda: AppUser("two")
    assert not client.get("/memory").json()["items"]
    assert (
        client.post(
            "/memory/" + state["items"][0]["id"] + "/forget", json={}
        ).status_code
        == 404
    )


def test_withdraw_stops_recall_until_approved_again(client, monkeypatch, sessions):  # noqa: F811
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_REVIEWED", "1")
    deleted = []

    async def remote(owner, path, payload=None, **kwargs):
        if payload is None:
            deleted.append(path)
        return {"success": True, "results": []}

    monkeypatch.setattr(preferences, "memory", remote)
    for source in ("one", "two"):
        client.post(
            "/memory",
            json=dict(
                kind="lesson", text="Watch events", source_id=source, approved=True
            ),
        ).raise_for_status()
    state = client.post("/memory/reflect", json={}).json()
    proposal = next(x for x in state["items"] if x["status"] == "suggested")
    assert not proposal["revoked"]
    # Only a saved entry has an approval to withdraw.
    assert (
        client.post("/memory/" + proposal["id"] + "/revoke", json={}).status_code == 422
    )
    state = client.post("/memory/" + proposal["id"] + "/approve", json={}).json()
    lesson = next(x for x in state["items"] if x["source_id"] == "one")
    path = "/memory/" + lesson["id"] + "/revoke"
    client.app.dependency_overrides[require_app_user] = lambda: AppUser("two")
    assert client.post(path, json={}).status_code == 404
    client.app.dependency_overrides[require_app_user] = lambda: AppUser("one")

    state = client.post(path, json={}).json()
    revoked = next(x for x in state["items"] if x["revoked"])
    assert revoked["id"] != lesson["id"] and revoked["text"] == "Watch events"
    assert revoked["created_at"] == lesson["created_at"] and not revoked["synced"]
    assert len(state["items"]) == 2  # The derived principle is gone.
    assert not state["pending_cleanup"]
    assert {"/documents/" + lesson["id"], "/documents/" + proposal["id"]} <= set(
        deleted
    )
    recalled = asyncio.run(learning.recall(sessions, "app:one", "ALL"))
    assert [x["source_id"] for x in recalled] == ["two"]

    state = client.post("/memory/" + revoked["id"] + "/approve", json={}).json()
    restored = next(x for x in state["items"] if x["id"] == revoked["id"])
    assert restored["status"] == "saved" and restored["synced"]
    assert not restored["revoked"]
    assert len(asyncio.run(learning.recall(sessions, "app:one", "ALL"))) == 2


def test_reapproval_without_a_topic_stays_local(client, monkeypatch):
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_REVIEWED", "1")

    async def deny(*args, **kwargs):
        raise AssertionError("Nothing here has a shareable topic")

    monkeypatch.setattr(preferences, "memory", deny)
    item = client.post(
        "/memory", json=dict(kind="principle", text="Be patient", approved=True)
    ).json()["items"][0]
    item = client.post("/memory/" + item["id"] + "/revoke", json={}).json()["items"][0]
    state = client.post("/memory/" + item["id"] + "/approve", json={}).json()
    assert state["warning"] is None and not state["items"][0]["synced"]


def test_provider_failure_and_revocation(client, monkeypatch, sessions):  # noqa: F811
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_REVIEWED", "1")
    calls = []
    fail = True

    async def remote(owner, path, payload=None, **kwargs):
        calls.append((owner, path, payload, kwargs))
        if payload is None and fail:
            raise httpx.ConnectError("offline")
        return {"success": True}

    monkeypatch.setattr(preferences, "memory", remote)
    lesson = dict(
        kind="lesson",
        text="OI changed when account private-id held 326 contracts",
        scope="NIFTY",
        source_id="secret-trade",
        approved=True,
    )
    item = client.post("/memory", json=lesson).json()["items"][0]
    assert (
        item["synced"]
        and "private-id" not in str(calls)
        and "secret-trade" not in str(calls)
    )
    result = client.post("/memory/" + item["id"] + "/forget", json={}).json()
    assert result["pending_cleanup"] == 1 and not result["items"]
    assert not asyncio.run(learning.recall(sessions, "app:one", "NIFTY"))
    fail = False
    asyncio.run(learning.maintain(sessions))
    assert client.get("/memory").json()["pending_cleanup"] == 0


def test_forgotten_proposal_and_local_consent_survive_restart(
    client,
    monkeypatch,
    sessions,  # noqa: F811
):  # noqa: F811
    async def deny(*args, **kwargs):
        raise AssertionError("Local approvals must stay local")

    monkeypatch.setattr(preferences, "memory", deny)
    asyncio.run(preferences.remember(sessions, "app:one", "TCS"))
    for source in ("one", "two"):
        client.post(
            "/memory",
            json=dict(
                kind="lesson", text="Watch events", source_id=source, approved=True
            ),
        ).raise_for_status()
    state = client.post("/memory/reflect", json={}).json()
    proposal = next(x for x in state["items"] if x["status"] == "suggested")
    client.post("/memory/" + proposal["id"] + "/approve", json={}).raise_for_status()
    client.post("/memory/" + proposal["id"] + "/forget", json={}).raise_for_status()
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_REVIEWED", "1")
    asyncio.run(learning.maintain(sessions))
    assert asyncio.run(preferences.preference(sessions, "app:one", "TCS"))[0]
    assert len(client.post("/memory/reflect", json={}).json()["items"]) == 2


def test_legacy_outage_never_restores_preference(sessions, monkeypatch):  # noqa: F811
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_ENABLED", "1")
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_URL", "https://example.test")
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_REVIEWED", "1")

    async def remote(owner, path, payload=None):
        if payload is None:
            raise httpx.ConnectError("offline")
        return {"success": True}

    monkeypatch.setattr(preferences, "memory", remote)
    asyncio.run(preferences.remember(sessions, "app:user", "TCS"))
    asyncio.run(preferences.forget(sessions, "app:user", "TCS"))
    assert asyncio.run(preferences.preference(sessions, "app:user", "TCS")) == (
        False,
        None,
    )
    assert learning.listing(sessions, "app:user")["pending_cleanup"] == 1


def test_scoped_recall_and_reflection_only_share_labels(client, monkeypatch, sessions):  # noqa: F811
    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_REVIEWED", "1")
    calls, ids = [], []

    async def remote(owner, path, payload=None, **kwargs):
        calls.append((path, payload))
        assert kwargs["journal"]
        if path == "/memories":
            ids.append(payload["items"][0]["document_id"])
            return {"success": True}
        if path == "/reflect":
            assert (
                set(payload["tags"]) == set(ids)
                and payload["tags_match"] == "any_strict"
            )
            return {
                "structured_output": {"topic": "volatility"},
                "text": "untrusted prose",
            }
        assert path == "/memories/recall" and "volatility" in payload["query"]
        return {"results": [{"document_id": x} for x in ("invalid", *ids)]}

    monkeypatch.setattr(preferences, "memory", remote)
    for i in range(2):
        client.post(
            "/memory",
            json=dict(
                approved=True,
                kind="lesson",
                text=f"private {i} breadth versus IV 3894",
                scope="private-strategy",
                source_id=f"private-source-{i}",
            ),
        ).raise_for_status()
    state = client.post("/memory/reflect", json={}).json()
    draft = next(r for r in state["items"] if r["status"] == "suggested")
    assert "Did volatility" in draft["text"] and "untrusted" not in str(state)
    assert set(draft["citations"]) == set(ids)
    client.post("/memory/reflect", json={}).raise_for_status()
    assert [path for path, _ in calls].count("/reflect") == 1
    items = asyncio.run(
        learning.recall(sessions, "app:one", "private-strategy", "derivatives")
    )
    assert [item["id"] for item in items] == ids
    assert (
        "private" not in str(calls) and "3894" not in calls[0][1]["items"][0]["content"]
    )


def test_slow_remote_save_survives_response_and_concurrent_forget(
    client,
    monkeypatch,
    sessions,  # noqa: F811
):
    from backend.assistant.memory_routes import New

    monkeypatch.setenv("KITE_ASSISTANT_MEMORY_REVIEWED", "1")
    owner = "app:one"
    release = asyncio.Event()
    calls = []

    async def delayed(who, path, payload=None, **kwargs):
        calls.append(path)
        if payload:
            await release.wait()
        return {"success": True}

    monkeypatch.setattr(preferences, "memory", delayed)

    async def check():
        values = New(kind="lesson", text="Check breadth", approved=True)
        state = await learning.change(sessions, owner, "save", None, values)
        saved = state["items"][0]
        assert not saved["synced"] and calls == ["/memories"]
        learning._change(sessions, owner, "forget", saved["id"], None)
        release.set()
        await learning.maintain(sessions)
        await learning.maintain(sessions)
        state = learning.listing(sessions, owner)
        assert not state["items"] and not state["pending_cleanup"]
        assert calls == ["/memories", "/documents/" + saved["id"]]

    asyncio.run(check())
