"""Authorization and store tests for the hosted-strategy foundation API.

Uses a bounded ``httpx`` ASGI transport rather than ``TestClient`` (the
TestClient's portal can hang under the shared test process) with a minimal app
that mounts only this router — no lifespan, no background tasks.

Pinned properties:

- every route requires an app session; a worker bearer token does not open it;
- the owner is server-derived; a body ``owner_id`` is rejected (no actor-supplied
  owner identity);
- cross-owner ids are 404, never 403-with-existence-leak;
- unsafe methods enforce the same-origin assertion;
- invalid schemas / oversized payloads are 422;
- source is stored, never imported or executed;
- there is no lifecycle mutation route in this slice.
"""

from __future__ import annotations

import hashlib
import os

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.api.routers import strategies as strategies_router, strategy_ideas  # noqa: E402
from backend.app.auth import AppUser
from backend.strategies import models  # noqa: F401 (table registration)
from backend.workflows.repository import Base

BASE = "/api/strategies"


@pytest.fixture()
def session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture(autouse=True)
def account_policy(monkeypatch):
    """Authorize exactly the paper account used by the fixtures (default-deny)."""
    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:paper")
    yield


def _app(session_factory, monkeypatch, user):
    from backend.app import auth as auth_module

    monkeypatch.setattr(auth_module, "get_optional_app_user", lambda _request: user)
    app = FastAPI()
    app.include_router(strategies_router.router, prefix="/api")
    app.include_router(strategy_ideas.router, prefix="/api")
    app.dependency_overrides[strategies_router._strategies_db] = lambda: session_factory
    return app


def _client(session_factory, monkeypatch, username="admin"):
    user = AppUser(username=username, role="admin") if username else None
    app = _app(session_factory, monkeypatch, user)
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


VALID_CREATE = {
    "name": "intraday-fut",
    "execution_mode": "paper",
    "job_kind": "finite",
    "account_scope": "kite:paper",
    "max_duration_s": 21600,
    "progress_deadline_s": 600,
    "stale_exit_policy": "exit_on_worker_still",  # replaced below
}


def _payload(**overrides):
    body = dict(VALID_CREATE)
    body["stale_exit_policy"] = "exit_on_worker_stale"
    body.update(overrides)
    return body


async def _create(client, **overrides):
    response = await client.post(BASE, json=_payload(**overrides))
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------------------
# authentication / authorization
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_every_route_requires_a_session(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch, username=None) as client:
        assert (await client.get(BASE)).status_code == 401
        assert (await client.post(BASE, json=_payload())).status_code == 401


@pytest.mark.asyncio
async def test_a_worker_bearer_token_does_not_open_the_surface(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch, username=None) as client:
        response = await client.get(BASE, headers={"Authorization": "Bearer kwa_something"})
        assert response.status_code == 401


@pytest.mark.asyncio
async def test_body_owner_identity_is_rejected(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        response = await client.post(BASE, json={**_payload(), "owner_id": "app:someone-else"})
        assert response.status_code == 422  # extra="forbid": no actor-supplied owner


@pytest.mark.asyncio
async def test_cross_owner_ids_are_404(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch, username="admin") as client:
        created = await _create(client)
    async with _client(session_factory, monkeypatch, username="other") as client:
        assert (await client.get(f"{BASE}/{created['strategy_id']}")).status_code == 404
        assert (await client.get(f"{BASE}/{created['strategy_id']}/versions")).status_code == 404
        assert (await client.get(BASE)).json()["strategies"] == []


@pytest.mark.asyncio
async def test_unsafe_method_enforces_same_origin(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        response = await client.post(
            BASE, json=_payload(), headers={"Origin": "http://evil.example"}
        )
        assert response.status_code == 403
        # A same-origin (or absent) origin is allowed.
        assert (await client.post(BASE, json=_payload())).status_code == 200


@pytest.mark.asyncio
async def test_unauthorized_account_scope_is_403_and_writes_nothing(session_factory, monkeypatch):
    monkeypatch.setenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", "kite:some-other-account")
    async with _client(session_factory, monkeypatch) as client:
        response = await client.post(BASE, json=_payload())  # well-shaped kite:paper
        assert response.status_code == 403
        assert (await client.get(BASE)).json()["strategies"] == []


@pytest.mark.asyncio
async def test_default_deny_when_no_account_policy_is_configured(session_factory, monkeypatch):
    monkeypatch.delenv("HOSTED_STRATEGY_ACCOUNT_SCOPES", raising=False)
    async with _client(session_factory, monkeypatch) as client:
        assert (await client.post(BASE, json=_payload())).status_code == 403


@pytest.mark.asyncio
async def test_malformed_scope_is_422_before_authorization(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        response = await client.post(BASE, json=_payload(account_scope="not-a-scope"))
        assert response.status_code == 422


# ---------------------------------------------------------------------------
# store behaviour
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_list_get_roundtrip_and_template_id(session_factory, monkeypatch):
    # Journal P&L uses PostgreSQL-qualified views. This SQLite setup has no trades.
    monkeypatch.setattr("backend.api.services.strategy_ideas.strategy_pnl_by_setup", lambda *a, **kw: {})
    async with _client(session_factory, monkeypatch) as client:
        created = await _create(client)
        assert created["template_id"] == f"hosted:{created['strategy_id']}"
        assert created["owner_id"] == "app:admin"
        listed = (await client.get(BASE)).json()["strategies"]
        assert [item["strategy_id"] for item in listed] == [created["strategy_id"]]
        fetched = (await client.get(f"{BASE}/{created['strategy_id']}")).json()
        assert fetched["name"] == "intraday-fut"
        ideas = (await client.get("/api/strategy-ideas?status=active")).json()["items"]
        assert [(i["name"], i["kind"], i["setup_count"]) for i in ideas] == [("intraday-fut", "code", 1)]
        detail = (await client.get("/api/strategy-ideas/" + ideas[0]["id"])).json()
        assert [s["id"] for s in detail["setups"]] == [created["strategy_id"]]
    async with _client(session_factory, monkeypatch, username="other") as client:
        assert (await client.get("/api/strategy-ideas?status=all")).json()["items"] == []


@pytest.mark.asyncio
async def test_idea_name_conflict_does_not_save_an_invisible_setup(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        response = await client.post("/api/strategy-ideas", json={"name": "intraday-fut", "kind": "code"})
        assert response.status_code == 201
        assert (await client.post(BASE, json=_payload())).status_code == 409
        assert (await client.get(BASE)).json()["strategies"] == []
        assert (await client.get("/api/strategy-ideas")).json()["items"][0]["setup_count"] == 0


@pytest.mark.asyncio
async def test_duplicate_name_conflicts(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        await _create(client)
        assert (await client.post(BASE, json=_payload())).status_code == 409


@pytest.mark.asyncio
async def test_update_and_disable_are_owner_scoped_and_origin_guarded(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch, username="admin") as client:
        created = await _create(client)
        sid = created["strategy_id"]
        evil = await client.patch(
            f"{BASE}/{sid}", json={"status": "disabled"}, headers={"Origin": "http://evil.example"}
        )
        assert evil.status_code == 403
        updated = await client.patch(f"{BASE}/{sid}", json={"status": "disabled", "description": "hi"})
        assert updated.status_code == 200
        assert updated.json()["status"] == "disabled" and updated.json()["description"] == "hi"
        assert (await client.patch(f"{BASE}/{sid}", json={"status": "nonsense"})).status_code == 422
    async with _client(session_factory, monkeypatch, username="other") as client:
        assert (await client.patch(f"{BASE}/{sid}", json={"status": "active"})).status_code == 404


@pytest.mark.asyncio
async def test_versions_are_numbered_and_have_no_update_route(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        created = await _create(client)
        sid = created["strategy_id"]
        source = "print('hi')\n"
        v1 = await client.post(f"{BASE}/{sid}/versions", json={"source": source})
        v2 = await client.post(f"{BASE}/{sid}/versions", json={"source": source + "#2\n"})
        assert (v1.status_code, v2.status_code) == (200, 200)
        assert (v1.json()["version"], v2.json()["version"]) == (1, 2)
        assert v1.json()["source_sha256"] == hashlib.sha256(source.encode()).hexdigest()
        versions = (await client.get(f"{BASE}/{sid}/versions")).json()["versions"]
        assert [v["version"] for v in versions] == [1, 2]
        # Immutability: there is no update route.
        assert (await client.put(f"{BASE}/{sid}/versions/1", json={"source": "x"})).status_code == 405


@pytest.mark.asyncio
async def test_source_is_stored_not_executed(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        created = await _create(client)
        hostile = "import sys\nraise SystemExit('must never run')\n"
        response = await client.post(
            f"{BASE}/{created['strategy_id']}/versions", json={"source": hostile}
        )
        assert response.status_code == 200
        assert response.json()["source"] == hostile


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_invalid_schema_is_rejected(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        created = await _create(client)
        response = await client.post(
            f"{BASE}/{created['strategy_id']}/versions",
            json={"source": "x", "parameters_schema": {"type": "nonsense"}},
        )
        assert response.status_code == 422


@pytest.mark.asyncio
async def test_remote_ref_schema_is_rejected(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        created = await _create(client)
        response = await client.post(
            f"{BASE}/{created['strategy_id']}/versions",
            json={"source": "x", "parameters_schema": {"$ref": "https://evil.example/s.json"}},
        )
        assert response.status_code == 422


@pytest.mark.asyncio
async def test_account_scope_mode_mismatch_is_rejected(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        response = await client.post(BASE, json=_payload(account_scope="kite:live-account"))
        assert response.status_code == 422


@pytest.mark.asyncio
async def test_unknown_mode_and_kind_are_rejected(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        assert (await client.post(BASE, json=_payload(execution_mode="live"))).status_code == 422
        assert (await client.post(BASE, json=_payload(job_kind="scheduled"))).status_code == 422


@pytest.mark.asyncio
async def test_missing_explicit_policy_is_rejected(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        body = _payload()
        del body["stale_exit_policy"]
        assert (await client.post(BASE, json=body)).status_code == 422


@pytest.mark.asyncio
async def test_there_is_no_lifecycle_route_in_this_slice(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        created = await _create(client)
        sid = created["strategy_id"]
        for suffix in ("start", "stop", "cancel", "flatten"):
            assert (await client.post(f"{BASE}/{sid}/{suffix}")).status_code in (404, 405)


# ---------------------------------------------------------------------------
# capability snapshot
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_version_defaults_to_data_only_capabilities(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        created = await _create(client)
        response = await client.post(
            f"{BASE}/{created['strategy_id']}/versions", json={"source": "x"}
        )
        assert response.status_code == 200
        snapshot = response.json()["capabilities_snapshot"]
        assert snapshot["capabilities"] == {"trade": False, "notify": False, "data": True}
        assert snapshot["schema_version"] == 2


@pytest.mark.asyncio
async def test_version_accepts_explicit_capabilities(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        created = await _create(client)
        response = await client.post(
            f"{BASE}/{created['strategy_id']}/versions",
            json={"source": "x", "capabilities": {"trade": True, "notify": True}},
        )
        assert response.status_code == 200
        assert response.json()["capabilities_snapshot"]["capabilities"] == {
            "trade": True,
            "notify": True,
            "data": True,
        }


@pytest.mark.asyncio
async def test_version_rejects_unknown_or_non_boolean_capabilities(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        created = await _create(client)
        sid = created["strategy_id"]
        assert (
            await client.post(
                f"{BASE}/{sid}/versions",
                json={"source": "x", "capabilities": {"heartbeat": True}},
            )
        ).status_code == 422
        assert (
            await client.post(
                f"{BASE}/{sid}/versions",
                json={"source": "x", "capabilities": {"trade": "yes"}},
            )
        ).status_code == 422


# ---------------------------------------------------------------------------
# per-version risk policy (B2.5)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_version_declares_and_returns_a_risk_policy(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        created = await _create(client)
        sid = created["strategy_id"]
        response = await client.post(
            f"{BASE}/{sid}/versions",
            json={
                "source": "x",
                "risk_policy": {
                    "max_loss_inr": 25000,
                    "notional_limit_inr": 500000,
                    "protection": {"stop_required": True},
                    "allowed_structure_families": ["vertical_spread"],
                    "naked_permitted": False,
                },
            },
        )
        assert response.status_code == 200, response.text
        declared = response.json()["risk_policy"]
        assert declared["max_loss_inr"] == 25000.0
        assert declared["allowed_structure_families"] == ["vertical_spread"]
        assert declared["naked_permitted"] is False

        # A version that declares no policy reports none, not an empty object.
        silent = await client.post(f"{BASE}/{sid}/versions", json={"source": "y"})
        assert silent.status_code == 200
        assert silent.json()["risk_policy"] is None


@pytest.mark.asyncio
async def test_version_refuses_an_invalid_risk_policy_by_name(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        created = await _create(client)
        sid = created["strategy_id"]
        refused = await client.post(
            f"{BASE}/{sid}/versions",
            json={"source": "x", "risk_policy": {"max_loss_inr": -1}},
        )
        assert refused.status_code == 422
        assert "risk_policy.max_loss_inr" in str(refused.json()["detail"])

        unknown = await client.post(
            f"{BASE}/{sid}/versions",
            json={"source": "x", "risk_policy": {"allowed_structure_families": ["unknown-family"]}},
        )
        assert unknown.status_code == 422
        assert "allowed_structure_families" in str(unknown.json()["detail"])

        # An invalid version is never stored: the strategy still has no versions.
        assert (await client.get(f"{BASE}/{sid}/versions")).json()["versions"] == []


@pytest.mark.asyncio
async def test_hosted_options_expose_only_authorized_account_scopes(session_factory, monkeypatch):
    monkeypatch.setattr(strategies_router, "authorized_account_scopes", lambda: ["kite:paper"])
    monkeypatch.setenv("HOSTED_LIVE_ENABLED", "false")
    async with _client(session_factory, monkeypatch) as client:
        response = await client.get("/api/strategies/options")
    assert response.status_code == 200
    body = response.json()
    assert body["account_scopes"] == ["kite:paper"]
    assert set(body["execution_modes"]) == {"paper", "dry_run"}
    assert "live" not in body["account_scopes"]
    assert body["stale_exit_policies"]


async def _add_daily_schedule(client, strategy_id):
    version = await client.post(f"{BASE}/{strategy_id}/versions", json={"source": "print('ready')\n"})
    response = await client.put(f"{BASE}/{strategy_id}/schedule", json={
        "version_id": version.json()["version_id"], "execution_mode": "paper", "job_kind": "finite",
        "schedule_kind": "daily", "at_time": "10:00", "params": {},
    })
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_overview_and_archive_lifecycle(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        strategy = await _create(client)
        sid = strategy["strategy_id"]
        await _add_daily_schedule(client, sid)
        rows = (await client.get(f"{BASE}/overview")).json()["strategies"]
        assert [(row["strategy_id"], row["tab"], row["type"]) for row in rows] == [(sid, "scheduled", "code")]
        archived = await client.post(f"{BASE}/{sid}/archive")
        assert archived.status_code == 200
        assert archived.json()["archived_at"] and not archived.json()["schedule_enabled"]
        assert (await client.post(f"{BASE}/{sid}/archive")).json() == archived.json()
        rows = (await client.get(f"{BASE}/overview")).json()["strategies"]
        assert rows[0]["tab"] == "archived"
        resp = await client.post(f"{BASE}/{sid}/schedule/enabled", json={"enabled": True})
        assert resp.status_code == 409 and resp.json()["detail"]["code"] == "STRATEGY_ARCHIVED"
        resp = await client.patch(f"{BASE}/{sid}", json={"status": "active"})
        assert resp.status_code == 409 and resp.json()["detail"]["code"] == "STRATEGY_ARCHIVED"
        restored = await client.post(f"{BASE}/{sid}/unarchive")
        assert restored.json() == {"strategy_id": sid, "archived_at": None, "schedule_enabled": False}
        assert (await client.post(f"{BASE}/{sid}/schedule/enabled", json={"enabled": True})).status_code == 200


@pytest.mark.asyncio
async def test_status_separates_running_waiting_and_stale_approvals(session_factory, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    from backend.strategies.models import HostedExecutionRequest, StrategyJob

    monkeypatch.setattr("backend.api.services.strategy_ideas.strategy_pnl_by_setup", lambda *a, **kw: {})
    async with _client(session_factory, monkeypatch) as client:
        sid = (await _create(client))["strategy_id"]
        version = (await client.post(f"{BASE}/{sid}/versions", json={"source": "print('ready')\n"})).json()
        launched = await client.post(f"{BASE}/{sid}/jobs", json={
            "version_id": version["version_id"], "idempotency_key": "status-test",
        })
        assert launched.status_code == 200, launched.text
        idea_id = (await client.get("/api/strategy-ideas")).json()["items"][0]["id"]

        async def read():
            row = (await client.get(f"{BASE}/overview")).json()["strategies"][0]
            detail = (await client.get(f"/api/strategy-ideas/{idea_id}")).json()
            return row, detail["setups"][0], detail["idea"]["books"][0]

        def set_job(**values):
            with session_factory.begin() as db:
                job = db.query(StrategyJob).filter_by(strategy_id=sid).one()
                for key, value in values.items():
                    setattr(job, key, value)
                return job.id

        def ask(request_id, environment="paper", status="awaiting_approval"):
            with session_factory.begin() as db:
                db.add(HostedExecutionRequest(
                    request_id=request_id, owner_id="app:admin", strategy_id=sid, canonical_strategy_id=sid,
                    account_id="kite:paper", execution_environment=environment, strategy_run_id="", job_id=job_id,
                    version_id=version["version_id"], source_sha256="x", policy_hash="x", plan_id=str(uuid4()),
                    plan_hash="x", authorization_mode="approval_based", status=status,
                    idempotency_key=request_id, request_hash="x",
                ))

        # A busy job is not an approval, and another book's request never leaks into this one.
        job_id = set_job(status="running", run_id=None, lease_until=datetime.now(timezone.utc) + timedelta(hours=1))
        ask("other-book", environment="live")
        row, setup, book = await read()
        assert row["state"] == "running" and row["pending_approval"] is None
        assert (setup["state"], setup["needs_approval"], book["approvals_waiting"]) == ("running", False, 0)
        assert row["authorization_mode"] == setup["authorization_mode"] == "approval_based"

        ask("ask")
        row, setup, book = await read()
        assert row["state"] == "waiting_approval" and "ask" not in row["blocked_approvals"]
        assert (setup["state"], setup["needs_approval"], book["approvals_waiting"]) == ("waiting", True, 1)

        # The worker died first: the request stays visible, but nobody is invited to approve it.
        set_job(status="failed", lease_until=None)
        row, setup, book = await read()
        assert row["needs_action"]["code"] == "APPROVAL_STALE" and row["state"] == "error"
        assert row["pending_approval"]["request_id"] == "ask"
        assert row["blocked_approvals"]["ask"] == row["needs_action"]["text"]
        assert setup["attention"]["code"] == "APPROVAL_STALE"
        assert (setup["needs_approval"], book["approvals_waiting"], book["needs_attention"]) == (False, 0, 1)

        ask("lost", status="dispatch_unresolved")
        row, setup, _ = await read()
        assert row["needs_action"]["code"] == setup["attention"]["code"] == "ORDER_OUTCOME_UNKNOWN"


@pytest.mark.asyncio
async def test_bulk_actions_keep_independent_results(session_factory, monkeypatch):
    from backend.strategies.attribution_models import StrategyPositionProjection

    async with _client(session_factory, monkeypatch) as client:
        sid = (await _create(client))["strategy_id"]
        other = (await _create(client, name="Flat strategy"))["strategy_id"]
        await _add_daily_schedule(client, sid)
        with session_factory.begin() as db:
            db.add(StrategyPositionProjection(
                account_id="kite:paper", strategy_id=sid, execution_environment="paper",
                identity_kind="raw", identity_key="test", product="CNC", instrument_token=1,
                exchange="NSE", tradingsymbol="NIFTYBEES", net_quantity=1, projection_version=1,
            ))
        for action, enabled in [("pause", False), ("resume", True)]:
            response = await client.post(f"{BASE}/bulk", json={"action": action, "strategy_ids": [sid, other]})
            assert response.status_code == 200
            success, missing = response.json()["results"]
            assert success["ok"] and success["schedule_enabled"] is enabled
            assert not missing["ok"] and missing["code"] == "SCHEDULE_NOT_FOUND"
        response = await client.post(f"{BASE}/bulk", json={
            "action": "archive", "strategy_ids": [sid, other, "foreign", other],
        })
        assert response.status_code == 200
        assert [(r["ok"], r["code"]) for r in response.json()["results"]] == [
            (False, "STRATEGY_HOLDS_POSITIONS"), (True, None), (False, "STRATEGY_NOT_FOUND"),
        ]


@pytest.mark.asyncio
async def test_archive_refuses_a_queued_job(session_factory, monkeypatch):
    async with _client(session_factory, monkeypatch) as client:
        sid = (await _create(client))["strategy_id"]
        version = await client.post(f"{BASE}/{sid}/versions", json={"source": "print('ready')\n"})
        job = await client.post(f"{BASE}/{sid}/jobs", json={
            "version_id": version.json()["version_id"], "idempotency_key": "queued-test",
        })
        assert job.status_code == 200, job.text
        response = await client.post(f"{BASE}/{sid}/archive")
        assert response.status_code == 409 and response.json()["detail"]["code"] == "STRATEGY_JOB_ACTIVE"


@pytest.mark.asyncio
async def test_edit_exits_audit_stale_digest_and_live_protection_reload(session_factory, monkeypatch):
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock

    from sqlalchemy import text

    from backend.api.services import protection_runtime
    from backend.options.execution.durable_store import DurableOptionRunStore
    from backend.options.execution.models import OptionRunState
    from backend.options.protection.evaluator import trailing_state_key
    from backend.options.protection.ownership import OptionProtectionOwnerStore
    from backend.options.strategy.ready_made import ExitsRequest, _whole_strategy_rules
    from backend.strategies.attribution_models import StrategyPlanOptionRun

    async with _client(session_factory, monkeypatch) as client:
        sid = (await _create(client))["strategy_id"]
        run_id, worker_id = "opt_run_test", "worker_test"
        block = {"rules": _whole_strategy_rules(ExitsRequest(
            max_loss_inr=100, trailing_pct={"activate_pct": 30, "giveback_pct": 15},
        ), debit_spread=False)}
        trail = trailing_state_key(block["rules"][0])
        peak = {"generation": 1, "best": 22, "activated": False, "trail_by": 15, "stop_level": 7}
        now = datetime.now(timezone.utc)
        run = OptionRunState(
            strategy_run_id=run_id, strategy_name="One-off", product="NRML", status="entered",
            legs=[{"leg_id": "leg", "tradingsymbol": "NIFTYTEST", "instrument_token": 100,
                   "transaction_type": "BUY", "quantity": 65, "lot_size": 65, "exchange": "NFO", "strike": 25500}],
            trades=[{"leg_id": "leg", "transaction_type": "BUY", "quantity": 65, "price": 10}],
            completed_legs=["leg"],
            protection={"structure_id": "buy_call", "structure_digest": "structure", "underlying": "NIFTY",
                        "expiry": "2026-12-22", "protection_policy": block},
            metadata={"strategy_id": sid, "account_id": "kite:paper", "execution_environment": "paper",
                      "protection_metrics": {"strategy_mtm": -40, "index_ltp": 25700, "premium_change_pct": -6},
                      "protection_metric_observations": {
                          "index_ltp": {"available": True, "observed_at": now.isoformat()},
                      }},
        )
        with session_factory.begin() as db:
            db.execute(text("ATTACH DATABASE ':memory:' AS public"))
            db.execute(text("""
                CREATE TABLE public.option_run_states (
                    strategy_run_id TEXT PRIMARY KEY, strategy_name TEXT, product TEXT, status TEXT, legs TEXT,
                    protection TEXT, metadata TEXT, orders TEXT, trades TEXT, completed_legs TEXT,
                    failed_legs TEXT, pending_legs TEXT, updated_at TIMESTAMP
                )
            """))
            db.execute(text("CREATE TABLE public.option_protection_owners AS SELECT * FROM main.option_protection_owners"))
            db.execute(text("CREATE TABLE public.option_protection_owner_events AS SELECT * FROM main.option_protection_owner_events"))
            db.execute(text("""
                CREATE TABLE public.algo_worker_runs (strategy_run_id TEXT, runtime_state_json TEXT)
            """))
            db.add(StrategyPlanOptionRun(
                plan_id="plan-test", option_run_id=run_id, worker_run_id=worker_id, strategy_id=sid,
                account_id="kite:paper", execution_environment="paper", phase="entry",
            ))
            db.execute(text("""
                INSERT INTO public.option_run_states
                VALUES (:run_id, '', 'NRML', 'entered', '[]', '{}', '{"trailing_stops":{}}', '[]',
                        '[]', '[]', '[]', '[]', CURRENT_TIMESTAMP)
            """), {"run_id": run_id})
        store = DurableOptionRunStore(session_factory=session_factory)
        owners = OptionProtectionOwnerStore(session_factory=session_factory)
        store.save_run(run)
        store.update_trailing_stops(run_id, {trail: peak}, generation=1)
        owners.claim(run, worker_id, run.protection)

        url = f"{BASE}/{sid}/option-runs/{run_id}/exits"
        first = (await client.get(url)).json()
        assert first["exits"]["max_loss_inr"] == 100
        assert next(rule for rule in first["rules"] if rule["rule"] == "trailing_stop")["best"] == 22

        # Use a real store for the loop's rule reads and a stub only at the
        # quote, runtime-persistence and order boundaries.
        async def metrics(*args, **kwargs):
            return {"strategy_mtm": -40, "index_ltp": 25700, "open_quantity": 65}, {}

        monkeypatch.setattr(protection_runtime, "derive_live_option_protection_metrics", metrics)
        fake_order = AsyncMock(return_value={"submitted": True, "complete": True})
        runtime = protection_runtime.WorkerProtectionRuntime(
            repo=object(), pnl_loader=AsyncMock(), exit_submitter=AsyncMock(), option_run_store=store,
            owner_store=owners, structure_exit_submitter=fake_order,
        )
        monkeypatch.setattr(runtime, "_persist_state", AsyncMock(return_value={}))
        # Reuse the live evaluator path without any real broker or quote I/O.
        worker = {"strategy_run_id": worker_id, "account_scope": "kite:paper", "execution_mode": "dry_run"}

        async def protection_pass():
            return await runtime._evaluate_option_owner_run(worker, {}, {}, owners.read(run_id), now=now)

        assert await protection_pass() is False
        fake_order.assert_not_awaited()

        invalid = await client.put(url, json={"evidence_digest": first["evidence_digest"], "exits": {
            **first["exits"], "index_lower": 25701,
        }})
        assert invalid.status_code == 422 and invalid.json()["detail"]["code"] == "READY_MADE_EXIT_INVALID"

        edited = await client.put(url, json={"evidence_digest": first["evidence_digest"], "exits": {
            **first["exits"], "max_loss_inr": 30,
        }})
        assert edited.status_code == 200, edited.text
        changed = edited.json()
        assert changed["evidence_digest"] != first["evidence_digest"]
        assert next(rule for rule in changed["rules"] if rule["rule"] == "max_loss_inr")["distance"] == -10
        assert store.get_run(run_id).metadata["trailing_stops"][trail] == peak
        audit = store.get_run(run_id).metadata["exit_policy_edit_history"][-1]
        assert audit["actor"] == "app:admin" and audit["old"] == block
        assert audit["new"]["exits"]["max_loss_inr"] == 30

        stale = await client.put(url, json={"evidence_digest": first["evidence_digest"], "exits": first["exits"]})
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "OPTION_EXITS_STALE"

        edited_again = await client.put(url, json={"evidence_digest": changed["evidence_digest"], "exits": {
            **changed["exits"], "trailing_pct": {"activate_pct": 35, "giveback_pct": 15},
        }})
        assert edited_again.status_code == 200
        assert next(rule for rule in edited_again.json()["rules"] if rule["rule"] == "trailing_stop")["best"] is None
        assert await protection_pass() is True
        assert fake_order.await_args.args[1]["details"]["option_rule"]["threshold"] == -30

        ranged = await client.put(url, json={"evidence_digest": edited_again.json()["evidence_digest"], "exits": {
            **edited_again.json()["exits"], "index_lower": 25600, "index_upper": 25800,
        }})
        assert ranged.status_code == 200, ranged.text
        rules = {rule["rule"]: rule for rule in ranged.json()["rules"]}
        assert rules["index_lower_boundary"]["distance"] == 100
        assert rules["index_lower_boundary"]["live_value"] == 25700
        assert rules["index_upper_boundary"]["distance"] == 100
        assert ranged.json()["exits"]["index_lower"] == 25600
        assert ranged.json()["exits"]["index_upper"] == 25800

        view = (await client.get(f"{BASE}/overview")).json()["strategies"][0]
        assert view["state"] == "holding" and view["template_key"] == "nifty_buy_call"
        assert view["option_run_id"] == run_id
        assert view["holds_text"] == "Buy call, 1 lot"
        assert view["holdings"][0]["quantity"] == 65
        assert view["nearest_exit"]["rule"] == "max_loss_inr"
        assert view["nearest_exit"]["distance"] == -10


@pytest.mark.asyncio
async def test_sdk_import_binds_the_review_to_first_practice_version(session_factory, monkeypatch):
    import json
    from kite_algo_worker.handoff import make_draft

    async with _client(session_factory, monkeypatch) as client:
        sid = (await _create(client))["strategy_id"]
        path = f"{BASE}/{sid}/versions"
        draft = make_draft("def main(ctx):\n    return 0\n")
        version = json.loads(draft["payload"])
        version.pop("target")
        version.update(sdk_payload=draft["payload"], sdk_sha256=draft["sha256"])
        for change in ({"source": version["source"] + "#"}, {"sdk_sha256": None},
                       {"capabilities": {"data": True, "trade": True}}):
            assert (await client.post(path, json={**version, **change})).status_code == 422
        saved = await client.post(path, json=version)
        assert saved.status_code == 200, saved.text
        assert saved.json()["source"] == version["source"]
        assert (await client.post(path, json=version)).status_code == 409
        assert len((await client.get(path)).json()["versions"]) == 1
