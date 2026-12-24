"""Owner-confirmed preferences are authoritative. Recall never applies arbitrary text."""

import asyncio
from hashlib import sha256
import os
from pathlib import Path
from urllib.parse import urlsplit
from ipaddress import ip_address
from uuid import uuid4

import httpx
from sqlalchemy import text

from backend.assistant.store import now


def enabled():
    return os.getenv("KITE_ASSISTANT_MEMORY_ENABLED") == "1"


def remote_enabled():
    """Operator attests that the provider and retention policy were reviewed."""
    if not enabled() or os.getenv("KITE_ASSISTANT_MEMORY_REVIEWED") != "1":
        return False
    try:
        url = urlsplit(os.getenv("KITE_ASSISTANT_MEMORY_URL", ""))
        if (
            not url.hostname
            or url.username
            or url.password
            or url.path not in ("", "/")
            or url.fragment
            or url.query
        ):
            return False
        if url.scheme == "https":
            return True
        return url.scheme == "http" and (
            url.hostname == "localhost" or ip_address(url.hostname).is_private
        )
    except ValueError:
        return False


def saved(factory, owner):
    with factory() as db:
        return dict(
            db.execute(
                text("SELECT scope,id FROM assistant_preferences WHERE owner=:owner"),
                {"owner": owner},
            ).all()
        )


def _save(factory, owner, scope):
    with factory.begin() as db:
        return db.scalar(
            text("""
            INSERT INTO assistant_preferences(owner,scope,id,created_at,shared) VALUES(:owner,:scope,:id,:stamp,:shared)
            ON CONFLICT(owner,scope) DO UPDATE SET shared=assistant_preferences.shared OR excluded.shared RETURNING id
        """),
            dict(
                owner=owner,
                scope=scope,
                id=uuid4().hex,
                stamp=now(),
                shared=remote_enabled(),
            ),
        )


def _forget(factory, owner, scope):
    with factory.begin() as db:
        row = db.execute(
            text(
                "DELETE FROM assistant_preferences WHERE owner=:owner AND scope=:scope RETURNING id,shared"
            ),
            dict(owner=owner, scope=scope),
        ).first()
        if row and row.shared:
            db.execute(
                text(
                    "INSERT INTO assistant_memory_cleanup VALUES (:owner,:id,false) ON CONFLICT DO NOTHING"
                ),
                dict(owner=owner, id=row.id),
            )
            return row.id


_configured = set()


async def memory(owner, path, payload=None, *, journal=False):
    if not remote_enabled():
        raise ValueError("Remote memory disabled")
    bank = ("kite-journal-" if journal else "kite-assistant-") + sha256(
        owner.encode()
    ).hexdigest()[:24]
    url = (
        os.environ["KITE_ASSISTANT_MEMORY_URL"].rstrip("/")
        + "/v1/default/banks/"
        + bank
        + path
    )
    token = os.getenv("KITE_ASSISTANT_MEMORY_TOKEN")
    if token_file := os.getenv("KITE_ASSISTANT_MEMORY_TOKEN_FILE"):
        try:
            token = Path(token_file).read_text(encoding="utf-8").strip()
        except OSError:
            raise ValueError("Memory credential unavailable") from None
        if not token or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError("Invalid memory credential")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    # Synchronous retention and reflection involve inference. Interactive
    # recall and save paths have their own short budgets and local fallback.
    timeout = {"/memories": 90, "/reflect": 180}.get(path, 6)
    async with httpx.AsyncClient(
        timeout=timeout, trust_env=False, headers=headers
    ) as client:
        if payload is None:
            response = await client.delete(url)
            if response.status_code != 404:
                response.raise_for_status()
            return {}
        if path == "/memories":
            # The application has already reduced each lesson to safe labels.
            # Avoid extracting them again or generating uncited observations.
            root = url.removesuffix(path)
            if root not in _configured:
                profile = await client.put(
                    root,
                    json={
                        "name": "Kite Journal" if journal else "Kite Research",
                        "retain_extraction_mode": "verbatim",
                        "enable_observations": False,
                        "enable_reranking": False,
                    },
                )
                profile.raise_for_status()
                _configured.add(root)
        response = await client.post(url, json=payload)
        response.raise_for_status()
        return response.json()


async def remember(factory, owner, scope):
    document = await asyncio.to_thread(_save, factory, owner, scope)
    if not remote_enabled():
        return
    # A failed sync is reported to the owner. Repeated saves target the same document.
    result = await memory(
        owner,
        "/memories",
        {
            "async": False,
            "items": [
                {
                    "document_id": document,
                    "content": f"For {scope} news, prefer published results over meeting notices.",
                    "tags": [scope],
                    "update_mode": "replace",
                }
            ],
        },
    )
    if not isinstance(result, dict) or result.get("success") is not True:
        raise ValueError("Memory unavailable")
    # A forget may finish while the original provider request is in flight.
    current = await asyncio.to_thread(_current, factory, owner, scope)
    if not current or current.id != document:
        await asyncio.to_thread(_queue_cleanup, factory, owner, document)


def _queue_cleanup(factory, owner, document):
    with factory.begin() as db:
        db.execute(
            text(
                "INSERT INTO assistant_memory_cleanup VALUES (:owner,:id,false) ON CONFLICT DO NOTHING"
            ),
            dict(owner=owner, id=document),
        )


async def forget(factory, owner, scope):
    from backend.assistant.memory_learning import cleanup

    document = await asyncio.to_thread(_forget, factory, owner, scope)
    if document and remote_enabled():
        await cleanup(factory, owner, document, False)


def _current(factory, owner, scope):
    with factory() as db:
        return db.execute(
            text(
                "SELECT id,shared FROM assistant_preferences WHERE owner=:owner AND scope=:scope"
            ),
            dict(owner=owner, scope=scope),
        ).first()


async def preference(factory, owner, scope):
    if not enabled():
        return False, None
    row = await asyncio.to_thread(_current, factory, owner, scope)
    if not row:
        return False, None
    document = row.id
    if not row.shared or not remote_enabled():
        return True, "Using saved results preference locally"
    try:
        async with asyncio.timeout(2):
            data = await memory(
                owner,
                "/memories/recall",
                {
                    "query": f"News preference for {scope}",
                    "tags": [scope],
                    "budget": "low",
                    "max_tokens": 128,
                },
            )
            confirmed = any(r.get("document_id") == document for r in data["results"])
    except (
        httpx.HTTPError,
        ValueError,
        KeyError,
        TimeoutError,
        TypeError,
        AttributeError,
    ):
        confirmed = False
    if row != await asyncio.to_thread(_current, factory, owner, scope):
        return False, None
    return (
        True,
        "Remembered results preference"
        if confirmed
        else "Using saved results preference locally",
    )
