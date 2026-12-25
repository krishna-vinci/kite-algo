import asyncio
from contextlib import asynccontextmanager
import json
from datetime import datetime, timedelta, timezone

import pytest

from backend.assistant import newsy


class FakeResponse:
    def __init__(self, payload, status=200):
        self.status_code = status
        self.payload = payload
        self.content = json.dumps(payload).encode()
        self.headers = {"content-length": str(len(self.content))}

    async def aiter_bytes(self):
        yield self.content


class FakeClient:
    def __init__(self, calls, response):
        self.calls = calls
        self.response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    @asynccontextmanager
    async def stream(self, method, url, **kwargs):
        assert method == "GET"
        self.calls.append((url, kwargs))
        if isinstance(self.response, Exception):
            raise self.response
        yield self.response


def configure(monkeypatch, tmp_path, response):
    path = tmp_path / "newsy.json"
    path.write_text(
        json.dumps(
            {
                "url": "https://newsy.example.test:8766/mcp",
                "http_headers": {"authorization": "Bearer nsy_synthetic_token"},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("KITE_ASSISTANT_NEWSY_FILE", str(path))
    calls = []
    monkeypatch.setattr(
        newsy.httpx, "AsyncClient", lambda **kwargs: FakeClient(calls, response)
    )
    return calls


def at(now, hours):
    return (now - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")


def test_fetch_news_filters_dedups_sorts_and_caps(monkeypatch, tmp_path):
    now = datetime.now(timezone.utc)
    items = [
        {
            "id": f"r{i}",
            "title": f"Infosys update {i}",
            "link": f"https://example.test/r{i}",
            "published_at": at(now, i),
        }
        for i in range(1, 10)
    ]
    items += [
        {
            "id": "r1",
            "title": "Infosys duplicate id",
            "link": "https://example.test/dup-id",
            "published_at": at(now, 0.5),
        },
        {
            "id": "dup-title",
            "title": "Infosys update 3",
            "link": "https://example.test/dup-title",
            "published_at": at(now, 0.25),
        },
        {
            "id": "near",
            "title": "TCS and INFOSYSX synthetic results",
            "link": "https://example.test/near",
            "published_at": at(now, 0.1),
        },
        {
            "id": "old",
            "title": "Infosys old synthetic item",
            "link": "https://example.test/old",
            "published_at": at(now, 25),
        },
        {
            "id": "future",
            "title": "Infosys future synthetic item",
            "link": "https://example.test/future",
            "published_at": at(now, -1),
        },
        {
            "id": "bad-url",
            "title": "Infosys bad link",
            "link": "javascript:alert(1)",
            "published_at": at(now, 0.2),
        },
        {
            "id": "bad-time",
            "title": "Infosys bad time",
            "link": "https://example.test/bad-time",
            "published_at": "not-a-time",
        },
    ]
    calls = configure(monkeypatch, tmp_path, FakeResponse({"items": items}))

    got = asyncio.run(newsy.fetch_news("INFY"))

    assert [item["id"] for item in got] == [f"r{i}" for i in range(1, 9)]
    assert all(set(item) == {"id", "title", "url", "published_at"} for item in got)
    assert [item["published_at"] for item in got] == sorted(
        (item["published_at"] for item in got), reverse=True
    )
    url, kwargs = calls[0]
    assert url == "https://newsy.example.test:8765/api/external/articles"
    assert kwargs["headers"] == {"Authorization": "Bearer nsy_synthetic_token"}
    assert kwargs["params"]["include_content"] == "false"
    assert kwargs["params"]["limit"] == "30"
    since = datetime.fromisoformat(kwargs["params"]["since"].replace("Z", "+00:00"))
    assert timedelta(hours=23, minutes=59) < now - since <= timedelta(hours=24)


def test_aliases_require_whole_stock_match(monkeypatch, tmp_path):
    now = datetime.now(timezone.utc)
    items = [
        {
            "id": "a",
            "title": "Reliance Industries synthetic results",
            "link": "https://example.test/a",
            "published_at": at(now, 1),
        },
        {
            "id": "b",
            "title": "RIL synthetic board meeting",
            "link": "https://example.test/b",
            "published_at": at(now, 2),
        },
        {
            "id": "x",
            "title": "RelianceX unrelated item",
            "link": "https://example.test/x",
            "published_at": at(now, 3),
        },
        {
            "id": "y",
            "title": "Micro RILX unrelated item",
            "link": "https://example.test/y",
            "published_at": at(now, 4),
        },
    ]
    configure(monkeypatch, tmp_path, FakeResponse({"items": items}))

    got = asyncio.run(newsy.fetch_news("RELIANCE.NS"))

    assert [item["id"] for item in got] == ["a", "b"]


def test_errors_are_sanitized(monkeypatch, tmp_path):
    monkeypatch.delenv("KITE_ASSISTANT_NEWSY_FILE", raising=False)
    with pytest.raises(ValueError, match="^Newsy unavailable$"):
        asyncio.run(newsy.fetch_news("INFY"))

    secret_error = RuntimeError(
        "Bearer nsy_synthetic_token failed at https://private.example"
    )
    configure(monkeypatch, tmp_path, secret_error)
    with pytest.raises(ValueError, match="^Newsy unavailable$") as exc:
        asyncio.run(newsy.fetch_news("INFY"))
    assert "nsy_" not in str(exc.value) and "private.example" not in str(exc.value)

    configure(monkeypatch, tmp_path, FakeResponse({"error": "secret"}, status=500))
    with pytest.raises(ValueError, match="^Newsy unavailable$"):
        asyncio.run(newsy.fetch_news("INFY"))

    configure(monkeypatch, tmp_path, FakeResponse({"items": None}))
    with pytest.raises(ValueError, match="^Newsy unavailable$"):
        asyncio.run(newsy.fetch_news("INFY"))


def test_report_uses_one_sample_for_all_symbols(monkeypatch, tmp_path):
    now = datetime.now(timezone.utc)
    items = [
        dict(
            id=str(i),
            title=title,
            link="https://example.test/test",
            published_at=at(now, 1),
        )
        for i, title in enumerate(
            ["Infosys update", "TCS update", "Infosys update", "TCSX update"]
        )
    ]
    calls = configure(monkeypatch, tmp_path, FakeResponse({"items": items}))
    got = asyncio.run(newsy.member_headlines(["INFY", "TCS"], now))
    assert [r["title"] for r in got] == ["Infosys update", "TCS update"]
    assert len(calls) == 1 and "q" not in calls[0][1]["params"]
    assert calls[0][1]["params"]["category"] == "Markets & Economy"


def test_empty_market_category_falls_back_without_disclosing_holdings(monkeypatch, tmp_path):
    now = datetime.now(timezone.utc)
    calls = configure(monkeypatch, tmp_path, FakeResponse({"items": []}))
    assert asyncio.run(newsy.member_headlines(["INFY", "TCS"], now)) == []
    assert [args["params"].get("category") for _, args in calls] == ["Markets & Economy", None]
    assert all("q" not in args["params"] for _, args in calls)
