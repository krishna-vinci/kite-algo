"""Only the private Pi endpoint sees the question. No browser headers or account data."""

import os
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field


class Intent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    skill: Literal["breadth", "news", "events", "nifty", "workflow", "unsupported"]
    scope: str = Field(pattern=r"^[A-Z0-9][A-Z0-9&.-]{0,29}$")
    detail: Literal["overview", "advances", "declines", "results", "changes"] = (
        "overview"
    )
    follow: bool = False
    workflow: str | None = Field(None, min_length=1, max_length=300)
    below: int | None = Field(None, ge=1, le=50)


async def request(kind, **values):
    secret = os.getenv("KITE_ASSISTANT_SECRET", "")
    origin = os.getenv("KITE_ASSISTANT_PI_URL", "http://frontend-next:3000").rstrip("/")
    parsed = urlsplit(origin)
    local = parsed.hostname in {"localhost", "127.0.0.1"}
    if (
        len(secret) < 32
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path
        or not (
            parsed.scheme == "https"
            or (local and parsed.scheme == "http")
            or origin == "http://frontend-next:3000"
        )
    ):
        return {}
    try:
        async with httpx.AsyncClient(
            timeout=2 if kind == "status" else 17, trust_env=False
        ) as client:
            response = await client.post(
                origin + "/internal/assistant/infer",
                json=dict(kind=kind, **values),
                headers={"Authorization": "Bearer " + secret},
            )
            data = response.json() if response.status_code == 200 else {}
            return data if isinstance(data, dict) else {}
    except (httpx.HTTPError, ValueError):
        return {}


async def parse(message, previous):
    if message.skill:
        return Intent(skill=message.skill, scope=message.scope)
    prior = (
        {"skill": previous["skill"], "scope": previous["scope"]}
        if previous
        and previous["skill"]
        in ("breadth", "news", "events", "nifty", "company", "derivatives")
        else None
    )
    data = await request(
        "interpret",
        session=message.thread_id.hex,
        text=message.text,
        scope=message.scope,
        previous=prior,
    )
    try:
        return Intent.model_validate(data)
    except ValueError:
        return None


async def labels(items):
    if not items:
        return []
    result = await request("classify", titles=[r["title"] for r in items])
    values = result.get("labels")
    if not isinstance(values, list) or len(values) != len(items):
        return [None] * len(items)
    return [v if v in ("results", "meeting", "other") else None for v in values]
