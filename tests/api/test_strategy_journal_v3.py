from datetime import date
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from backend.api.routers import ALL_ROUTERS, journal
from backend.api.routers.strategies import _strategies_db, require_strategy_owner
from backend.journaling.fill_reassignment import ReassignmentConflict
from backend.journaling.repositories.legacy_repository import JournalRepository


def _client(*, signed_in=True, **methods):
    app = FastAPI()
    for router, prefix in ALL_ROUTERS:
        app.include_router(router, prefix=prefix)
    app.dependency_overrides[_strategies_db] = lambda: None
    app.dependency_overrides[journal.strategy_journal] = lambda: SimpleNamespace(**methods)
    if signed_in:
        app.dependency_overrides[require_strategy_owner] = lambda: "app:owner"
    return TestClient(app)


def test_day_and_performance_route_contract():
    def day(**kwargs):
        assert kwargs == {"owner": "app:owner", "environment": "paper", "day": date(2026, 12, 16)}
        return {"summary": {"win_rate": 0.6}}

    def performance(**kwargs):
        assert kwargs["environment"] == "live"
        if kwargs["start"] > kwargs["end"]:
            raise ValueError("from must be on or before to")
        if kwargs.get("strategy_id") == "missing":
            raise LookupError("Strategy not found")
        return {"metrics": {"win_rate": 0.6}, "group": kwargs.get("group")}

    client = _client(day=day, performance=performance)
    assert client.get("/api/journal/v3/day?environment=paper&date=2026-12-16").json()["summary"]["win_rate"] == 0.6
    assert client.get("/api/journal/v3/day?environment=dry_run&date=2026-12-16").status_code == 422
    assert client.get("/api/strategies/hs_1/performance?environment=live&from=2026-12-01&to=2026-12-16").json()["metrics"]["win_rate"] == 0.6
    assert client.get("/api/strategies/missing/performance?environment=live&from=2026-12-01&to=2026-12-16").status_code == 404
    assert client.get("/api/analytics/strategies?environment=live&from=2026-12-01&to=2026-12-16&group=template").json()["group"] == "template"
    assert client.get("/api/analytics/strategies?environment=live&from=2026-12-01&to=2026-12-16&group=idea").json()["group"] == "idea"
    assert client.get("/api/analytics/strategies?environment=live&from=2026-12-17&to=2026-12-16").status_code == 422


def test_reassignment_uses_authenticated_actor_and_defaults_to_dry_run(monkeypatch):
    def fake_reassign(factory, **kwargs):
        assert kwargs["actor"] == "app:owner"
        if not kwargs["dry_run"]:
            raise ReassignmentConflict("Fill already has an audited reassignment")
        return kwargs

    monkeypatch.setattr(journal, "reassign_live_fill", fake_reassign)
    path = "/api/journal/fills/1325330/reassign"
    request = {
        "order_id": "261216150351646", "from_option_run_id": "opt-B", "to_option_run_id": "opt-C",
        "to_leg_id": "hedge", "reason": "duplicate staged exit", "actor": "ignored",
    }
    assert _client(signed_in=False).post(path, json=request).status_code == 401
    assert _client().post(path, json=request).json()["dry_run"] is True
    assert _client().post(path, json={**request, "dry_run": False}).status_code == 409


def test_episodes_alias_and_invalid_template_lookup(monkeypatch):
    class FakeService:
        def resolve_v2_environment_id(self, **kwargs):
            assert kwargs["environment_id"] == "env-1"
            return "env-1"

        def list_v2_episodes(self, **kwargs):
            assert kwargs["environment_id"] == "env-1"
            return [{"episode_id": "e1"}]

    monkeypatch.setattr(journal, "require_app_user", lambda request: None)
    monkeypatch.setattr(journal, "get_journal_service", lambda request: FakeService())
    client = _client()
    for path in ("/api/journal/episodes?environment_id=env-1", "/api/journal/v2/episodes?environment_id=env-1"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.json() == {"items": [{"episode_id": "e1"}], "count": 1}
    repository = JournalRepository(
        session_factory=lambda: (_ for _ in ()).throw(AssertionError("non-UUID lookup must not open the database"))
    )
    assert repository.get_strategy_template("source:live-projector") is None


def test_archive_route_validation_and_errors():
    def archive(**kwargs):
        if kwargs["trade_id"] == "00000000-0000-4000-8000-000000000001":
            raise LookupError("Trade not found")
        if kwargs["trade_id"] == "00000000-0000-4000-8000-000000000002":
            raise ValueError("Only prior-day closed or cancelled trades can be archived")
        assert kwargs == {
            "owner": "app:owner", "environment": "paper",
            "trade_id": "00000000-0000-4000-8000-000000000003", "reason": "September test run",
        }
        return {"trade_id": kwargs["trade_id"], "status": "archived"}

    client = _client(archive=archive)
    ok = client.post(
        "/api/journal/v3/trades/00000000-0000-4000-8000-000000000003/archive?environment=paper",
        json={"reason": "September test run"},
    )
    assert ok.status_code == 200 and ok.json()["status"] == "archived"
    missing = client.post(
        "/api/journal/v3/trades/00000000-0000-4000-8000-000000000001/archive?environment=paper",
        json={"reason": "old"},
    )
    assert missing.status_code == 404
    today = client.post(
        "/api/journal/v3/trades/00000000-0000-4000-8000-000000000002/archive?environment=paper",
        json={"reason": "old"},
    )
    assert today.status_code == 409
    blank = client.post(
        "/api/journal/v3/trades/00000000-0000-4000-8000-000000000003/archive?environment=paper",
        json={"reason": "   "},
    )
    assert blank.status_code == 422
