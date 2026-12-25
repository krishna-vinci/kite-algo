"""Phase 6 6A.3/6A.4 backend: operator universes, screeners and producers.

The recurring properties, asserted per surface rather than once:

- every route requires a cookie session (401) and is owner-scoped (404 for a
  foreign id, never 403-with-existence-leak);
- every mutation asserts same origin;
- the operator surface does not expose the routes that were deliberately
  excluded — producer VALUE submission (a credential-only operation) and
  `signals/health?purge` (a GET that deletes).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault(
    "DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/kite_algo_test"
)

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from backend.alerts.predicates import Observation  # noqa: E402
from backend.api.routers import alerts_operator as operator_router  # noqa: E402
from backend.api.routers import alerts_operator_platform as platform_router  # noqa: E402
from backend.api.services import alerts_operator as operator_service  # noqa: E402
from backend.app.auth import AppUser  # noqa: E402
from backend.workflows.compiler import compile_document  # noqa: E402
from backend.workflows.parser import parse_workflow_dict  # noqa: E402
from backend.workflows.repository import (  # noqa: E402
    Base,
    SignalEvent,
    SqlAlchemyWorkflowRepository,
)
from backend.workflows.service import EvaluationService  # noqa: E402
from backend.workflows.universes import UniverseService  # noqa: E402
from backend.broker_api.instruments.catalog import (  # noqa: E402
    CatalogUnavailableError,
    InstrumentNotFoundError,
)


class _FakeCatalog:
    """Identity-only stand-in for InstrumentCatalog.resolve_public_key."""

    def __init__(self, keys=("NSE:RELIANCE", "NSE:TCS"), generation="generation-1"):
        self._keys = {str(key).upper() for key in keys}
        self.generation = generation

    def resolve_public_key(self, key):
        cleaned = str(key).upper()
        if cleaned not in self._keys:
            raise InstrumentNotFoundError(f"instrument not found: {key}")
        return SimpleNamespace(
            public_key=cleaned,
            lifecycle_status="active",
            catalog_generation=self.generation,
        )

    def health(self):
        return {"status": "published", "generation": self.generation}


def _unavailable_catalog():
    class _Broken:
        def resolve_public_key(self, key):
            raise CatalogUnavailableError("catalog database down")

        def health(self):
            return {"status": "unavailable"}

    return _Broken()

OPERATOR_SCOPE = "app:admin"
FOREIGN_SCOPE = "kite:someone-else"
BASE = "/api/alerts"
NOW = datetime(2026, 9, 11, 12, 0, tzinfo=timezone.utc)

SCREENER_DOCUMENT = {
    "version": 1,
    "name": "momentum-screen",
    "session": "nse_equity",
    "instruments": ["NSE:RELIANCE", "NSE:TCS"],
    "stages": [{
        "id": "f1", "type": "filter", "clock": "candle_close", "timeframe": "day",
        "conditions": {"all": [
            {"left": {"field": "close"}, "op": "gt", "right": {"value": 1}}
        ]},
    }],
    "alerts": [],
    # Attachments live INSIDE the screener block, matching the document schema.
    "screener": {
        "rank": {"by": {"field": "close"}, "direction": "desc"},
        "top_n": 10,
        "schedule": {"every": "1d"},
        "attachments": [{
            "id": "entry",
            "trigger": "entry",
            "entry_rank": 10,
            "exit_rank": 25,
            "exit_after": 3,
            "channels": ["ops-ntfy"],
        }],
    },
}

PLAIN_DOCUMENT = {
    "version": 1, "name": "plain", "session": "nse_equity",
    "instruments": ["NSE:RELIANCE"],
    "stages": [{
        "id": "px", "type": "signal", "clock": "ltp",
        "conditions": {"all": [
            {"left": {"field": "ltp"}, "op": "crosses_above", "right": {"value": 1}}
        ]},
    }],
    "alerts": [{"id": "a1", "source": "px", "trigger": "on_transition"}],
}


@pytest.fixture()
def session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    engine.dispose()


@pytest.fixture(autouse=True)
def operator_scope_env(monkeypatch):
    monkeypatch.setenv(operator_service.ALERTS_OPERATOR_SCOPES_ENV, OPERATOR_SCOPE)
    monkeypatch.delenv(operator_service.ALERTS_OPERATOR_OWNER_ENV, raising=False)
    yield


def _app(session_factory, monkeypatch, *, authenticated=True, catalog=None):
    from backend.app import auth as auth_module

    user = AppUser(username="admin", role="admin") if authenticated else None
    monkeypatch.setattr(auth_module, "get_optional_app_user", lambda _request: user)
    app = FastAPI()
    app.include_router(platform_router.router, prefix="/api")
    app.dependency_overrides[platform_router._alerts_db] = lambda: session_factory
    # The screener helpers resolve their sessionmaker from app.state (not via
    # Depends), so it must be set here too or they fall back to the real database.
    app.state.alerts_session_factory = session_factory
    app.state.universe_service = UniverseService(
        session_factory, catalog=catalog if catalog is not None else _FakeCatalog()
    )
    return TestClient(app)


def _seed_workflow(session_factory, document, owner=OPERATOR_SCOPE, name=None):
    repository = SqlAlchemyWorkflowRepository(session_factory)
    compiled = compile_document(parse_workflow_dict(document))
    workflow, revision = repository.create_workflow(
        owner, name or document["name"], compiled.document.to_document_dict(),
        compiled.canonical_hash,
    )
    activated = repository.activate_revision(workflow.id, revision.id)
    EvaluationService(repository, session_factory).ensure_subscriptions(activated)
    return workflow, revision


# ---------------------------------------------------------------------------
# authentication and origin, swept over the whole surface
# ---------------------------------------------------------------------------

MUTATIONS = [
    ("POST", f"{BASE}/screeners/preview", {"document": {}}),
    ("POST", f"{BASE}/screeners/past-results", {"document": {}}),
    ("POST", f"{BASE}/universes", {"name": "u", "kind": "explicit", "source_config": {"members": ["NSE:RELIANCE"]}}),
    ("POST", f"{BASE}/universes/preview", {"kind": "explicit", "source_config": {}}),
    ("POST", f"{BASE}/universes/u/resolve", None),
    ("POST", f"{BASE}/screeners/w/runs", None),
    ("POST", f"{BASE}/screeners/w/warm-candles", None),
    ("POST", f"{BASE}/signals/producers", {"name": "p"}),
    ("POST", f"{BASE}/signals/producers/p/revoke", None),
    ("POST", f"{BASE}/signals/producers/p/credentials", None),
    ("POST", f"{BASE}/signals/producers/p/credentials/t/revoke", None),
]

READS = [
    f"{BASE}/universes",
    f"{BASE}/universes/u",
    f"{BASE}/universes/u/revisions",
    f"{BASE}/screeners/w/runs",
    f"{BASE}/screeners/w/data-status",
    f"{BASE}/screeners/w/attachments",
    f"{BASE}/screener-runs/r",
    f"{BASE}/signals/producers",
    f"{BASE}/signals/producers/p",
    f"{BASE}/signals/producers/p/credentials",
    f"{BASE}/signals/values?producer=p",
    f"{BASE}/signals/health",
    f"{BASE}/watchable/positions",
    f"{BASE}/watchable/options/NIFTY",
]


@pytest.mark.parametrize("method,url,body", MUTATIONS)
def test_mutations_require_a_session(session_factory, monkeypatch, method, url, body):
    client = _app(session_factory, monkeypatch, authenticated=False)
    assert client.request(method, url, json=body).status_code == 401


@pytest.mark.parametrize("url", READS)
def test_reads_require_a_session(session_factory, monkeypatch, url):
    client = _app(session_factory, monkeypatch, authenticated=False)
    assert client.get(url).status_code == 401


@pytest.mark.parametrize("method,url,body", MUTATIONS)
def test_mutations_refuse_a_cross_origin_request(session_factory, monkeypatch, method, url, body):
    """Cookie-authenticated mutations must assert same origin (SameSite=None)."""
    client = _app(session_factory, monkeypatch)
    response = client.request(
        method, url, json=body, headers={"Origin": "https://evil.example"}
    )
    assert response.status_code == 403, f"{method} {url} allowed a foreign origin"


def test_the_operator_surface_does_not_offer_value_submission(session_factory, monkeypatch):
    """Submitting a value needs a producer credential, not a browser session."""
    client = _app(session_factory, monkeypatch)
    assert client.post(f"{BASE}/signals/values", json={}).status_code in (404, 405)


def test_signals_health_never_purges(session_factory, monkeypatch):
    """A GET that deletes rows must not exist on the browser surface."""
    client = _app(session_factory, monkeypatch)
    body = client.get(f"{BASE}/signals/health").json()
    assert body["purge_available"] is False
    # A purge parameter is accepted-and-ignored at worst; it must not delete.
    assert client.get(f"{BASE}/signals/health?purge=true").json()["purge_available"] is False


# ---------------------------------------------------------------------------
# universes
# ---------------------------------------------------------------------------


def test_universe_lifecycle_is_owner_scoped(session_factory, monkeypatch):
    client = _app(session_factory, monkeypatch)
    created = client.post(
        f"{BASE}/universes",
        json={
            "name": "majors",
            "kind": "explicit",
            "source_config": {"members": ["NSE:RELIANCE", "NSE:TCS"]},
        },
    ).json()
    assert created["name"] == "majors"
    assert created["kind"] == "explicit"

    listed = client.get(f"{BASE}/universes").json()["universes"]
    assert [u["name"] for u in listed] == ["majors"]

    detail = client.get(f"{BASE}/universes/majors").json()
    assert sorted(detail["source_config"]["members"]) == ["NSE:RELIANCE", "NSE:TCS"]

    resolved = client.post(f"{BASE}/universes/majors/resolve").json()
    assert sorted(resolved["members"]) == ["NSE:RELIANCE", "NSE:TCS"]
    assert resolved["revision"] >= 1

    revisions = client.get(f"{BASE}/universes/majors/revisions").json()
    assert len(revisions["revisions"]) >= 1


def test_a_foreign_universe_is_404_even_though_it_exists(session_factory, monkeypatch):
    """The universe belongs to another scope; the operator must not see it."""
    UniverseService(session_factory).create_universe(
        FOREIGN_SCOPE, "foreign", "explicit", {"members": ["NSE:INFY"]}
    )
    client = _app(session_factory, monkeypatch)
    for url in (f"{BASE}/universes/foreign", f"{BASE}/universes/foreign/revisions"):
        assert client.get(url).status_code == 404, url
    assert client.post(f"{BASE}/universes/foreign/resolve").status_code == 404
    assert client.get(f"{BASE}/universes").json()["universes"] == []


def test_a_duplicate_universe_is_409(session_factory, monkeypatch):
    client = _app(session_factory, monkeypatch)
    payload = {"name": "dup", "kind": "explicit", "source_config": {"members": ["NSE:RELIANCE"]}}
    assert client.post(f"{BASE}/universes", json=payload).status_code == 201
    assert client.post(f"{BASE}/universes", json=payload).status_code == 409


def test_an_unsupported_universe_kind_is_422(session_factory, monkeypatch):
    client = _app(session_factory, monkeypatch)
    response = client.post(
        f"{BASE}/universes",
        json={"name": "bad", "kind": "magic", "source_config": {"members": ["NSE:RELIANCE"]}},
    )
    assert response.status_code == 422


def test_universe_preview_persists_no_universe(session_factory, monkeypatch):
    client = _app(session_factory, monkeypatch)
    body = client.post(
        f"{BASE}/universes/preview",
        json={"kind": "explicit", "source_config": {"members": ["NSE:RELIANCE"]}},
    ).json()
    assert body["members"] == ["NSE:RELIANCE"]
    assert client.get(f"{BASE}/universes").json()["universes"] == []


# ---------------------------------------------------------------------------
# screeners
# ---------------------------------------------------------------------------


def test_a_non_screener_is_409_not_404_for_the_screener_routes(session_factory, monkeypatch):
    """It is readable, so 'not found' would be a lie; it is simply not a screener."""
    workflow, _revision = _seed_workflow(session_factory, PLAIN_DOCUMENT)
    client = _app(session_factory, monkeypatch)
    for url in (
        f"{BASE}/screeners/{workflow.id}/runs",
        f"{BASE}/screeners/{workflow.id}/attachments",
    ):
        assert client.get(url).status_code == 409, url


def test_a_foreign_screener_is_404(session_factory, monkeypatch):
    workflow, _revision = _seed_workflow(
        session_factory, SCREENER_DOCUMENT, owner=FOREIGN_SCOPE
    )
    client = _app(session_factory, monkeypatch)
    assert client.get(f"{BASE}/screeners/{workflow.id}/runs").status_code == 404
    assert client.get(f"{BASE}/screeners/{workflow.id}/attachments").status_code == 404


def test_a_screener_with_no_runs_reports_empty_not_error(session_factory, monkeypatch):
    workflow, _revision = _seed_workflow(session_factory, SCREENER_DOCUMENT)
    client = _app(session_factory, monkeypatch)
    body = client.get(f"{BASE}/screeners/{workflow.id}/runs").json()
    assert body["runs"] == []
    assert "partial" in body["note"]


def test_attachment_baselines_are_routed_and_explain_hysteresis(session_factory, monkeypatch):
    """Previously computed and stored, but never reachable over HTTP.

    This is the inspection value: for each attachment and instrument, whether it
    is currently present, its last rank, and how many consecutive complete runs
    it has been absent — i.e. how close an exit trigger is to firing.
    """
    from backend.workflows.screener_repository import ScreenerAttachmentState

    workflow, revision = _seed_workflow(session_factory, SCREENER_DOCUMENT)
    with session_factory() as session:
        session.add_all([
            ScreenerAttachmentState(
                owner_id=OPERATOR_SCOPE, workflow_id=workflow.id,
                workflow_revision_id=revision.id, attachment_id="entry",
                instrument_key="NSE:RELIANCE", present=True, last_rank=3,
                consecutive_absent=0, updated_at=NOW,
            ),
            ScreenerAttachmentState(
                owner_id=OPERATOR_SCOPE, workflow_id=workflow.id,
                workflow_revision_id=revision.id, attachment_id="entry",
                instrument_key="NSE:TCS", present=False, last_rank=12,
                consecutive_absent=2, updated_at=NOW,
            ),
        ])
        session.commit()

    client = _app(session_factory, monkeypatch)
    body = client.get(f"{BASE}/screeners/{workflow.id}/attachments").json()
    assert body["attachments"][0]["attachment_id"] == "entry"
    assert body["attachments"][0]["hysteresis"]["exit_after"] == 3
    members = {
        member["instrument_key"]: member
        for member in body["attachments"][0]["members"]
    }
    assert members["NSE:RELIANCE"]["present"] is True
    assert members["NSE:RELIANCE"]["last_rank"] == 3
    assert members["NSE:TCS"]["present"] is False
    assert members["NSE:TCS"]["consecutive_absent"] == 2
    # The honesty field: which run the baseline came from.
    assert "last_complete_run_id" in members["NSE:TCS"]
    assert "COMPLETE run" in body["note"]


def test_attachment_baselines_are_owner_scoped(session_factory, monkeypatch):
    """A baseline row belonging to another owner must not be readable."""
    from backend.workflows.screener_repository import ScreenerAttachmentState

    workflow, revision = _seed_workflow(session_factory, SCREENER_DOCUMENT)
    with session_factory() as session:
        session.add(
            ScreenerAttachmentState(
                owner_id=FOREIGN_SCOPE, workflow_id=workflow.id,
                workflow_revision_id=revision.id, attachment_id="entry",
                instrument_key="NSE:HIDDEN", present=True, last_rank=1,
                consecutive_absent=0, updated_at=NOW,
            )
        )
        session.commit()
    client = _app(session_factory, monkeypatch)
    body = client.get(f"{BASE}/screeners/{workflow.id}/attachments").json()
    assert body["attachments"][0]["members"] == []


def test_attachments_can_address_a_specific_revision(session_factory, monkeypatch):
    workflow, revision = _seed_workflow(session_factory, SCREENER_DOCUMENT)
    client = _app(session_factory, monkeypatch)
    assert client.get(
        f"{BASE}/screeners/{workflow.id}/attachments?revision=1"
    ).json()["revision"] == 1
    assert client.get(
        f"{BASE}/screeners/{workflow.id}/attachments?revision=99"
    ).status_code == 404


def test_a_foreign_screener_run_is_404(session_factory, monkeypatch):
    """A run id from another owner must not confirm its existence."""
    from backend.workflows.screener_repository import ScreenerRun

    workflow, revision = _seed_workflow(
        session_factory, SCREENER_DOCUMENT, owner=FOREIGN_SCOPE
    )
    with session_factory() as session:
        session.add(ScreenerRun(
            id="run-foreign", owner_id=FOREIGN_SCOPE, workflow_id=workflow.id,
            workflow_revision_id=revision.id, occurrence_key="foreign:1",
            scheduled_for=NOW, status="complete", created_at=NOW, updated_at=NOW,
        ))
        session.commit()
    client = _app(session_factory, monkeypatch)
    assert client.get(f"{BASE}/screener-runs/run-foreign").status_code == 404


def test_run_members_carry_exclusion_reasons(session_factory, monkeypatch):
    """The operator sees WHY a symbol did not qualify, not just its absence."""
    from backend.workflows.screener_repository import ScreenerRun, ScreenerRunMember

    workflow, revision = _seed_workflow(session_factory, SCREENER_DOCUMENT)
    with session_factory() as session:
        session.add(ScreenerRun(
            id="run-1", owner_id=OPERATOR_SCOPE, workflow_id=workflow.id,
            workflow_revision_id=revision.id, occurrence_key="ops:1",
            scheduled_for=NOW, status="complete", created_at=NOW, updated_at=NOW,
        ))
        session.add_all([
            ScreenerRunMember(
                run_id="run-1", instrument_key="NSE:RELIANCE", passed=True,
                rank=1, score=99.5, values={"close": 3000.0},
            ),
            ScreenerRunMember(
                run_id="run-1", instrument_key="NSE:TCS", passed=False,
                exclusion_reason="insufficient_history", rank=None, score=None,
                values={},
            ),
        ])
        session.commit()
    client = _app(session_factory, monkeypatch)
    body = client.get(f"{BASE}/screener-runs/run-1").json()
    assert body["member_count"] == 2
    by_key = {member["instrument_key"]: member for member in body["members"]}
    assert by_key["NSE:RELIANCE"]["rank"] == 1
    assert by_key["NSE:TCS"]["exclusion_reason"] == "insufficient_history"


# ---------------------------------------------------------------------------
# producers
# ---------------------------------------------------------------------------


def test_producer_lifecycle_and_one_time_credential_reveal(session_factory, monkeypatch):
    client = _app(session_factory, monkeypatch)
    created = client.post(
        f"{BASE}/signals/producers",
        json={"name": "my-scanner", "value_schema": {"fields": {"score": "number"}},
              "default_ttl_s": 600},
    ).json()
    assert created["producer"]["name"] == "my-scanner"
    # The producer view must never carry a secret or a hash.
    assert "secret" not in created["producer"]
    assert "token_hash" not in created["producer"]

    issued = client.post(f"{BASE}/signals/producers/my-scanner/credentials").json()
    assert issued["reveal_once"] is True
    assert issued["secret"]
    assert "cannot be retrieved" in issued["note"]
    assert "PRODUCER credential, not a worker token" in issued["note"]

    # The list must not carry the secret back.
    listed = client.get(f"{BASE}/signals/producers").json()
    assert "secret" not in str(listed["producers"])

    revoked = client.post(
        f"{BASE}/signals/producers/my-scanner/credentials/{issued['token_id']}/revoke"
    ).json()
    assert revoked["revoked"] is True

    assert client.post(f"{BASE}/signals/producers/my-scanner/revoke").json()["producer"]["revoked"] is True


def test_a_foreign_producer_is_404(session_factory, monkeypatch):
    from backend.workflows import external_signals as signals

    session = session_factory()
    try:
        signals.register_producer(
            session, owner_id=FOREIGN_SCOPE, name="foreign-producer",
            value_schema={"fields": {}}, default_ttl_s=600,
        )
        session.commit()
    finally:
        session.close()

    client = _app(session_factory, monkeypatch)
    assert client.get(f"{BASE}/signals/producers/foreign-producer").status_code == 404
    assert client.post(f"{BASE}/signals/producers/foreign-producer/revoke").status_code == 404
    assert client.post(
        f"{BASE}/signals/producers/foreign-producer/credentials"
    ).status_code == 404
    assert client.get(
        f"{BASE}/signals/values?producer=foreign-producer"
    ).status_code == 404
    assert client.get(f"{BASE}/signals/producers").json()["producers"] == []


def test_producer_credentials_are_listed_as_non_secret_metadata(session_factory, monkeypatch):
    """Management needs a token id to revoke; the secret must never appear."""
    client = _app(session_factory, monkeypatch)
    client.post(f"{BASE}/signals/producers", json={"name": "p1"})
    issued = client.post(f"{BASE}/signals/producers/p1/credentials").json()
    assert issued["reveal_once"] is True

    body = client.get(f"{BASE}/signals/producers/p1/credentials").json()
    assert len(body["credentials"]) == 1
    credential = body["credentials"][0]
    assert credential["token_id"] == issued["token_id"]
    assert credential["status"] == "active"
    assert credential["created_at"] is not None
    # The one-time secret must not be recoverable from the list.
    serialized = json.dumps(body)
    assert issued["secret"] not in serialized
    assert "secret" not in credential


def test_a_foreign_producers_credentials_are_404(session_factory, monkeypatch):
    from backend.workflows import external_signals as signals

    session = session_factory()
    try:
        signals.register_producer(
            session,
            owner_id="someone-else",
            name="foreign-producer",
            value_schema={},
            default_ttl_s=600,
        )
        session.commit()
    finally:
        session.close()

    client = _app(session_factory, monkeypatch)
    assert client.get(
        f"{BASE}/signals/producers/foreign-producer/credentials"
    ).status_code == 404


def test_producer_credential_revoke_of_an_unknown_token_is_404(session_factory, monkeypatch):
    client = _app(session_factory, monkeypatch)
    client.post(f"{BASE}/signals/producers", json={"name": "p1"})
    response = client.post(
        f"{BASE}/signals/producers/p1/credentials/does-not-exist/revoke"
    )
    assert response.status_code == 404


def test_values_carry_expiry_and_status(session_factory, monkeypatch):
    """A retained value may already be unusable; the response must say which."""
    from backend.workflows import external_signals as signals

    client = _app(session_factory, monkeypatch)
    client.post(f"{BASE}/signals/producers", json={"name": "feed", "default_ttl_s": 600})
    session = session_factory()
    try:
        producer = signals.get_producer(session, owner_id=OPERATOR_SCOPE, name="feed")
        session.add(signals.ExternalSignalValue(
            id="v-1", producer_id=producer.id, owner_id=OPERATOR_SCOPE,
            instrument_key="NSE:RELIANCE", event_time=NOW, received_at=NOW,
            expires_at=NOW.replace(year=NOW.year + 1), status="accepted",
            value={"score": 7}, content_hash="abc", idempotency_key="k1",
        ))
        session.commit()
    finally:
        session.close()

    body = client.get(f"{BASE}/signals/values?producer=feed").json()
    assert body["total"] == 1
    value = body["values"][0]
    assert value["status"] == "accepted"
    assert value["expires_at"] is not None
    assert value["value"] == {"score": 7}


def test_signals_health_explains_sampling_and_no_fallback(session_factory, monkeypatch):
    client = _app(session_factory, monkeypatch)
    body = client.get(f"{BASE}/signals/health").json()
    assert body["limits"]["max_future_skew_s"] > 0
    assert body["limits"]["max_lateness_s"] > 0
    assert "SAMPLED" in body["note"]
    assert "UNKNOWN rather than false" in body["note"]


# ---------------------------------------------------------------------------
# candle warming: visibility and the bounded operator control
# ---------------------------------------------------------------------------


class _FakeWarmer:
    """Bounded warmer stand-in: records what it was asked to warm."""

    required_bars = 30

    def __init__(self, rows=None):
        self.rows = rows or []
        self.warmed_calls = []

    def data_status(self, members, *, session, as_of=None, required_bars=None):
        self.status_calls = (sorted(members), session)
        return [
            {
                "instrument_key": key,
                "bars": 0,
                "required_bars": self.required_bars,
                "sufficient": False,
                "last_candle_ts": None,
                "warming": True,
            }
            for key in sorted(members)
        ]

    def ensure_members(self, members, *, session, as_of=None, required_bars=None):
        self.warmed_calls.append((sorted(members), session))
        payload = {
            "status": "complete",
            "warmed": len(members),
            "fresh": 0,
            "unavailable": 0,
            "skipped": 0,
            "expired": 0,
            "requested": len(members),
            "required_bars": self.required_bars,
            "catalog_generation": "generation-1",
            "budget_exhausted": False,
            "duration_s": 0.01,
            "members": [{"instrument_key": key, "status": "warmed"} for key in sorted(members)],
        }
        return SimpleNamespace(to_coverage=lambda: payload)


def _install_fake_warmer(monkeypatch, warmer):
    import backend.screeners.candle_warming as warming

    monkeypatch.setattr(warming, "build_screener_warmer", lambda *a, **k: warmer)
    return warmer


def test_screener_data_status_reports_which_members_need_candles(session_factory, monkeypatch):
    workflow, _revision = _seed_workflow(session_factory, SCREENER_DOCUMENT)
    client = _app(session_factory, monkeypatch)
    _install_fake_warmer(monkeypatch, _FakeWarmer())

    response = client.get(f"{BASE}/screeners/{workflow.id}/data-status")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["warming_supported"] is True
    assert body["status"] == "warming"
    assert body["members_needing_candles"] == 2
    assert {row["instrument_key"] for row in body["members"]} == {"NSE:RELIANCE", "NSE:TCS"}
    # What this scan needs, not a fixed number.
    assert body["required_bars"] == 120
    assert "FINAL daily candles" in body["note"]


def test_screener_data_status_is_owner_scoped_and_needs_a_session(session_factory, monkeypatch):
    workflow, _revision = _seed_workflow(
        session_factory, SCREENER_DOCUMENT, owner=FOREIGN_SCOPE, name="foreign-screen"
    )
    authenticated = _app(session_factory, monkeypatch)
    warmer = _install_fake_warmer(monkeypatch, _FakeWarmer())
    assert authenticated.get(f"{BASE}/screeners/{workflow.id}/data-status").status_code == 404
    assert warmer.warmed_calls == []

    anonymous = _app(session_factory, monkeypatch, authenticated=False)
    assert anonymous.get(f"{BASE}/screeners/{workflow.id}/data-status").status_code == 401


def test_warm_candles_runs_the_bounded_warmer_for_this_universe(session_factory, monkeypatch):
    workflow, _revision = _seed_workflow(session_factory, SCREENER_DOCUMENT)
    client = _app(session_factory, monkeypatch)
    warmer = _install_fake_warmer(monkeypatch, _FakeWarmer())

    response = client.post(f"{BASE}/screeners/{workflow.id}/warm-candles")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["status"] == "complete"
    assert body["warmed"] == 2
    assert body["budget_exhausted"] is False
    # bounded: only this universe's members, with the document's session
    assert warmer.warmed_calls == [(["NSE:RELIANCE", "NSE:TCS"], "nse_equity")]


def test_warm_candles_is_owner_scoped(session_factory, monkeypatch):
    workflow, _revision = _seed_workflow(
        session_factory, SCREENER_DOCUMENT, owner=FOREIGN_SCOPE, name="foreign-warm"
    )
    client = _app(session_factory, monkeypatch)
    warmer = _install_fake_warmer(monkeypatch, _FakeWarmer())

    assert client.post(f"{BASE}/screeners/{workflow.id}/warm-candles").status_code == 404
    assert warmer.warmed_calls == []


def test_warm_candles_refuses_non_screener_documents(session_factory, monkeypatch):
    workflow, _revision = _seed_workflow(session_factory, PLAIN_DOCUMENT, name="plain-alert")
    client = _app(session_factory, monkeypatch)
    _install_fake_warmer(monkeypatch, _FakeWarmer())

    response = client.post(f"{BASE}/screeners/{workflow.id}/warm-candles")
    assert response.status_code == 409


def test_candle_warming_works_for_a_screener_without_an_active_revision(
    session_factory, monkeypatch
):
    """Warming/status describe the DEFINITION, so a paused screener still works.

    Regression: these endpoints used the active-revision helper and returned 409
    ("workflow has no active revision") for a screener that is not switched on —
    including the deployed MCX screener, which is exactly when an operator wants
    to know whether its candle data is ready.
    """
    from backend.workflows.repository import SqlAlchemyWorkflowRepository

    repository = SqlAlchemyWorkflowRepository(session_factory)
    compiled = compile_document(parse_workflow_dict(SCREENER_DOCUMENT))
    workflow, _revision = repository.create_workflow(
        OPERATOR_SCOPE,
        "paused-screen",
        compiled.document.to_document_dict(),
        compiled.canonical_hash,
    )  # deliberately never activated
    client = _app(session_factory, monkeypatch)
    warmer = _install_fake_warmer(monkeypatch, _FakeWarmer())

    status = client.get(f"{BASE}/screeners/{workflow.id}/data-status")
    assert status.status_code == 200, status.text
    assert status.json()["members_needing_candles"] == 2

    warmed = client.post(f"{BASE}/screeners/{workflow.id}/warm-candles")
    assert warmed.status_code == 200, warmed.text
    assert warmer.warmed_calls == [(["NSE:RELIANCE", "NSE:TCS"], "nse_equity")]


# ---------------------------------------------------------------------------
# trigger feed and watch again
# ---------------------------------------------------------------------------


ORIGIN = {"Origin": "http://localhost:3000"}
FEED_T0 = datetime(2026, 9, 9, 5, 0, tzinfo=timezone.utc)


def _operator_app(session_factory, monkeypatch):
    client = _app(session_factory, monkeypatch)
    client.app.include_router(operator_router.router, prefix="/api")
    client.app.dependency_overrides[operator_router._alerts_db] = lambda: session_factory
    return client


def _once_document(name="once", **alert):
    document = json.loads(json.dumps(PLAIN_DOCUMENT))
    document["name"] = name
    document["stages"][0]["conditions"]["all"][0]["right"]["value"] = 100
    document["alerts"][0].update({"trigger": "once", **alert})
    return document


def _tick(session_factory, price, at):
    repository = SqlAlchemyWorkflowRepository(session_factory)
    service = EvaluationService(repository, session_factory, owner_id="test-worker")
    return [
        service.handle_observation(sub, Observation(ts=at, epoch_id="e1", ltp=price))
        for sub in repository.list_active_subscriptions()
    ]


def test_trigger_feed_explains_the_alert_and_hides_other_owners(session_factory, monkeypatch):
    client = _app(session_factory, monkeypatch)
    _seed_workflow(session_factory, _once_document())
    _seed_workflow(session_factory, _once_document("theirs"), owner="someone-else")
    _tick(session_factory, 99.0, FEED_T0)
    _tick(session_factory, 101.0, FEED_T0 + timedelta(seconds=5))

    feed = client.get("/api/alerts/triggers").json()
    assert [t["workflow_name"] for t in feed["triggers"]] == ["once"]
    entry = feed["triggers"][0]
    assert entry["instrument_key"] == "NSE:RELIANCE"
    assert entry["reasons"] == ["Price crossed above 100: it was 99, then 101"]
    assert entry["deliveries"] == [] and feed["next_before"] is None


def test_trigger_feed_keeps_one_scan_run_together_across_pages(session_factory, monkeypatch):
    client = _app(session_factory, monkeypatch)
    workflow, _ = _seed_workflow(session_factory, PLAIN_DOCUMENT)

    def _scan(run, at, count):
        return [SignalEvent(
            workflow_id=workflow.id, occurrence_key=f"{run}:{i}", fired_at=at,
            evidence={"message_kind": "screener_attachment", "run_id": run, "attachment_id": "a",
                      "instrument_key": f"NSE:S{i}", "action": "entry", "rank": i,
                      "values": {"close": 10.0 + i}},
        ) for i in range(count)]

    with session_factory() as session:
        session.add_all(_scan("new", FEED_T0 + timedelta(days=1), 5) + _scan("old", FEED_T0, 4))
        session.commit()
    first = client.get("/api/alerts/triggers?limit=2").json()
    assert [(t["kind"], t["member_count"]) for t in first["triggers"]] == [("screener", 5)]
    assert first["triggers"][0]["members"][0]["instrument_key"] == "NSE:S0"
    second = client.get("/api/alerts/triggers", params={"limit": 50, "before": first["next_before"]}).json()
    assert [t["member_count"] for t in second["triggers"]] == [4]
    assert second["next_before"] is None


def test_watch_again_starts_fresh_and_needs_a_new_cross(session_factory, monkeypatch):
    client = _operator_app(session_factory, monkeypatch)
    workflow, _ = _seed_workflow(session_factory, _once_document())
    url = f"/api/alerts/workflows/{workflow.id}/watch-again"
    assert client.post(url, headers=ORIGIN).status_code == 409  # still watching

    _tick(session_factory, 99.0, FEED_T0)
    assert _tick(session_factory, 101.0, FEED_T0 + timedelta(seconds=5))[0].emitted
    assert _tick(session_factory, 99.0, FEED_T0 + timedelta(seconds=6)) == []  # finished

    assert client.post(url, headers=ORIGIN).json()["updated"] == 1
    # Already past the level: the first check only records the price.
    assert not _tick(session_factory, 105.0, FEED_T0 + timedelta(seconds=10))[0].emitted
    assert not _tick(session_factory, 99.0, FEED_T0 + timedelta(seconds=11))[0].emitted
    assert _tick(session_factory, 101.0, FEED_T0 + timedelta(seconds=12))[0].emitted
    with session_factory() as session:
        assert len(session.query(SignalEvent).all()) == 2


def test_watch_again_refuses_a_passed_end_date(session_factory, monkeypatch):
    client = _operator_app(session_factory, monkeypatch)
    workflow, _ = _seed_workflow(
        session_factory, _once_document(expires_at="2026-09-10T00:00:00Z"))
    _tick(session_factory, 99.0, FEED_T0)
    assert _tick(session_factory, 101.0, FEED_T0 + timedelta(seconds=5))[0].emitted
    response = client.post(f"/api/alerts/workflows/{workflow.id}/watch-again", headers=ORIGIN)
    assert response.status_code == 409 and "end date" in response.json()["detail"]


def test_list_reports_the_rule_and_when_it_last_fired(session_factory, monkeypatch):
    client = _operator_app(session_factory, monkeypatch)
    _seed_workflow(session_factory, _once_document())
    _tick(session_factory, 99.0, FEED_T0)
    _tick(session_factory, 101.0, FEED_T0 + timedelta(seconds=5))
    row = client.get("/api/alerts/workflows").json()["workflows"][0]
    assert row["rule_text"] == "Price crosses above 100"
    assert row["last_fired_at"].startswith("2026-09-09T")
    assert row["lifecycle_state"] == "triggered"


def test_saving_an_edit_keeps_a_paused_alert_paused(session_factory, monkeypatch):
    client = _operator_app(session_factory, monkeypatch)
    workflow, _ = _seed_workflow(session_factory, _once_document())
    base = f"/api/alerts/workflows/{workflow.id}"
    client.post(f"{base}/pause", headers=ORIGIN)
    edited = _once_document()
    edited["stages"][0]["conditions"]["all"][0]["right"]["value"] = 120
    saved = client.patch(base, json={"document": edited, "expected_revision": 1}, headers=ORIGIN).json()
    url = f"{base}/activate?revision={saved['revision']}&keep_state=true"
    assert client.post(url, headers=ORIGIN).status_code == 200
    row = client.get("/api/alerts/workflows").json()["workflows"][0]
    assert (row["lifecycle_state"], row["rule_text"]) == ("paused", "Price crosses above 120")
    assert client.post(url, headers=ORIGIN).status_code == 200, "saving again is not an error"


def test_editing_back_to_a_fired_rule_watches_again(session_factory, monkeypatch):
    client = _operator_app(session_factory, monkeypatch)
    workflow, _ = _seed_workflow(session_factory, _once_document())
    base = f"/api/alerts/workflows/{workflow.id}"
    _tick(session_factory, 99.0, FEED_T0)
    assert _tick(session_factory, 101.0, FEED_T0 + timedelta(seconds=5))[0].emitted
    for frequency in ("daily", "once"):
        changed = client.post(f"{base}/notification-frequency", json={"frequency": frequency}, headers=ORIGIN)
        assert changed.json()["activated"] is True
        assert client.get(base).json()["lifecycle_state"] == "active"


def test_keep_reminding_uses_the_trigger_that_repeats(session_factory, monkeypatch):
    client = _operator_app(session_factory, monkeypatch)
    workflow, _ = _seed_workflow(session_factory, _once_document())
    client.post(f"/api/alerts/workflows/{workflow.id}/notification-frequency",
                json={"frequency": "reminder", "reminder_interval_s": 60}, headers=ORIGIN)
    _tick(session_factory, 99.0, FEED_T0)
    assert _tick(session_factory, 101.0, FEED_T0 + timedelta(seconds=5))[0].emitted
    assert not _tick(session_factory, 102.0, FEED_T0 + timedelta(seconds=30))[0].emitted
    assert _tick(session_factory, 102.0, FEED_T0 + timedelta(seconds=70))[0].emitted


# ---------------------------------------------------------------------------
# trying a scan before saving it
# ---------------------------------------------------------------------------


def _install_history(monkeypatch, closes):
    from datetime import datetime, timedelta, timezone
    from backend.api.routers import worker_screeners

    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)

    class History:
        def recent_bars(self, key, timeframe, limit):
            values = closes.get(key, [])
            return [SimpleNamespace(ts=today - timedelta(days=len(values) - i), epoch_id="candle", open=c, high=c, low=c,
                                    close=c, ltp=c, volume=10.0, final=True) for i, c in enumerate(values)][-limit:]

    monkeypatch.setattr(worker_screeners, "_candle_history", lambda request: History())
    monkeypatch.setattr(worker_screeners, "_fundamentals_loader", lambda request: None)


def test_a_scan_can_be_tried_without_saving_anything(session_factory, monkeypatch):
    from backend.workflows.repository import Workflow
    from backend.workflows.screener_repository import ScreenerRun

    client = _app(session_factory, monkeypatch)
    _install_fake_warmer(monkeypatch, warmer := _FakeWarmer())
    _install_history(monkeypatch, {"NSE:RELIANCE": [1, 1, 1, 1, 5, 6], "NSE:TCS": [1] * 6})
    document = {**SCREENER_DOCUMENT, "screener": {"rank": {"by": {"field": "close"}}, "top_n": 10}}
    document["stages"] = [{**document["stages"][0], "conditions": {"all": [
        {"left": {"field": "close"}, "op": "gt", "right": {"value": 2}}]}}]

    today = client.post(f"{BASE}/screeners/preview", json={"document": document})
    assert today.status_code == 200, today.text
    assert [m["instrument_key"] for m in today.json()["members"]] == ["NSE:RELIANCE"]
    assert today.json()["members"][0]["values"]["checks"][0]["rule"] == "close is above 2"

    past = client.post(f"{BASE}/screeners/past-results", json={"document": document, "sessions": 5})
    assert past.status_code == 200, past.text
    assert (past.json()["matches"], past.json()["latest"][0]["after"]["1"]["return_pct"]) == (1, pytest.approx(20.0))

    assert warmer.warmed_calls == []
    with session_factory() as session:
        assert session.query(Workflow).count() == 0 and session.query(ScreenerRun).count() == 0


def test_a_scan_that_cannot_run_says_why(session_factory, monkeypatch):
    client = _app(session_factory, monkeypatch)
    _install_history(monkeypatch, {})
    broken = {**SCREENER_DOCUMENT, "stages": [{**SCREENER_DOCUMENT["stages"][0], "conditions": {"all": [
        {"left": {"indicator": "sma"}, "op": "gt", "right": {"value": 2}}]}}]}
    response = client.post(f"{BASE}/screeners/preview", json={"document": broken})
    assert response.status_code == 422 and "needs a 'period'" in response.text
    company = {**SCREENER_DOCUMENT, "stages": [{**SCREENER_DOCUMENT["stages"][0], "conditions": {"all": [
        {"left": {"field": "fundamentals.pe_ratio"}, "op": "lt", "right": {"value": 20}}]}}]}
    response = client.post(f"{BASE}/screeners/past-results", json={"document": company})
    assert response.status_code == 422 and "looking ahead" in response.text


# ---------------------------------------------------------------------------
# slow scans: a request answers early and the page asks again
# ---------------------------------------------------------------------------


def test_a_slow_scan_answers_early_and_is_collected_later(session_factory, monkeypatch):
    import threading

    from backend.screeners import scan_lane
    from backend.screeners.runner import ScreenerPipeline
    from backend.screeners.scheduler import ScreenerScheduler

    workflow, _revision = _seed_workflow(session_factory, SCREENER_DOCUMENT)
    release = threading.Event()

    def slow(self, document, members, **kwargs):
        release.wait(10)
        return {"status": "complete", "coverage": {"expected": 2}, "data_freshness": {}, "members": []}

    runs = []

    def manual(self, workflow, revision, *, idempotency_key=None, now=None):
        runs.append(idempotency_key)
        return SimpleNamespace(id="run-1", status="complete")

    monkeypatch.setattr(ScreenerPipeline, "evaluate", slow)
    monkeypatch.setattr(ScreenerScheduler, "execute_manual", manual)
    monkeypatch.setattr(scan_lane, "ANSWER_SECONDS", 0.05)
    with _app(session_factory, monkeypatch) as client:
        first = client.post(f"{BASE}/screeners/preview", json={"document": SCREENER_DOCUMENT}).json()
        again = client.get(f"{BASE}/screeners/trials/{first['trial_id']}").json()
        assert again == first and "members" not in first

        # A run behind it waits, and asking again with its key does not add a second one.
        path = f"{BASE}/screeners/{workflow.id}/runs?idempotency_key=k"
        assert [client.post(path).json()["status"] for _ in range(2)] == ["waiting", "waiting"]
        # Other requests are served meanwhile, and a full queue says so.
        assert client.get(f"{BASE}/screeners/{workflow.id}/runs").status_code == 200
        codes = [client.post(f"{BASE}/screeners/preview", json={"document": SCREENER_DOCUMENT}).status_code for _ in range(3)]
        assert codes == [200, 200, 429]

        release.set()
        monkeypatch.setattr(scan_lane, "ANSWER_SECONDS", 5)
        assert client.get(f"{BASE}/screeners/trials/{first['trial_id']}").json()["status"] == "complete"
        assert client.post(path).json() == {"ok": True, "run_id": "run-1", "status": "complete"}
        assert runs == ["k"]
        assert client.get(f"{BASE}/screeners/trials/{first['trial_id']}").status_code == 404
