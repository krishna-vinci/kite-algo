"""Setup and password change on the disposable local test server, never the application DB."""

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

from backend.api.routers.auth import router
from backend.app import admin_credentials, admin_setup
from backend.app.middleware import setup_middleware

ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture
def engine(monkeypatch):
    if os.getenv("ADMIN_AUTH_TEST_PG") != "1":
        pytest.skip("Set ADMIN_AUTH_TEST_PG=1 to use the disposable PostgreSQL server")
    url = "postgresql://postgres:testonly@127.0.0.1:15433/postgres"
    schema = "admin_auth_test_" + uuid4().hex
    engine = create_engine(url, connect_args={"options": "-csearch_path=" + schema})
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA " + schema))
        with Operations.context(MigrationContext.configure(conn)):
            import_module("backend.alembic.versions.20261225_admin_credential").upgrade()
    admin_credentials.reset_cache()
    monkeypatch.setattr(admin_credentials, "_session", sessionmaker(bind=engine))
    monkeypatch.setenv("APP_JWT_SECRET", "synthetic-jwt-secret-for-tests-only")
    monkeypatch.setenv("APP_ADMIN_USERNAME", "owner")
    # Set empty rather than deleted so a later load_dotenv cannot fill them.
    for name in ("APP_ENV", "APP_ALLOW_INSECURE_DEV_AUTH", "APP_ADMIN_PASSWORD", "APP_ADMIN_PASSWORD_HASH",
                 "APP_ADMIN_PASSWORD_HASH_B64", "APP_ADMIN_PASSWORD_HASH_FILE"):
        monkeypatch.setenv(name, "")
    try:
        yield engine
    finally:
        admin_credentials.reset_cache()
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA " + schema + " CASCADE"))
        engine.dispose()


def _client():
    app = FastAPI()
    setup_middleware(app)
    app.include_router(router, prefix="/api")
    return TestClient(app)


def test_setup_is_single_use_and_change_revokes_other_sessions(engine):
    first, second = _client(), _client()
    assert first.get("/api/auth/setup-status").json()["setup_required"] is True
    code = admin_credentials.issue_setup_code()
    body = {"code": code, "password": "synthetic-first-password"}
    assert first.post("/api/auth/setup", json=body).status_code == 403  # no Origin
    assert first.post("/api/auth/setup", json={**body, "code": "wrong"}, headers=ORIGIN).status_code == 403
    assert first.post("/api/auth/setup", json=body, headers=ORIGIN).status_code == 200
    assert second.post("/api/auth/setup", json=body, headers=ORIGIN).status_code == 403
    assert admin_credentials.issue_setup_code() is None
    with engine.connect() as conn:
        stored = str(conn.execute(text("SELECT * FROM app_admin_credential")).first())
    assert code not in stored and body["password"] not in stored

    login = {"username": "owner", "password": body["password"]}
    assert second.post("/api/auth/login", json=login).status_code == 200
    change = {"current_password": body["password"], "new_password": "synthetic-second-password"}
    assert first.post("/api/auth/password", json=change).status_code == 403
    assert first.post("/api/auth/password", json=change, headers={"Origin": "http://evil.invalid"}).status_code == 403
    wrong = {**change, "current_password": "nope"}
    assert first.post("/api/auth/password", json=wrong, headers=ORIGIN).status_code == 400
    assert first.post("/api/auth/password", json=change, headers=ORIGIN).status_code == 200

    assert first.get("/api/auth/me").status_code == 200
    admin_credentials.reset_cache()  # as another process would after the cache expires
    assert second.get("/api/auth/me").status_code == 401
    assert second.post("/api/auth/refresh").status_code == 401
    assert second.post("/api/auth/login", json=login).status_code == 401


def test_expired_code_is_refused(engine):
    code = admin_credentials.issue_setup_code()
    with engine.begin() as conn:
        conn.execute(text("UPDATE app_admin_credential SET setup_expires_at = now() - interval '1 second'"))
    body = {"code": code, "password": "synthetic-first-password"}
    assert _client().post("/api/auth/setup", json=body, headers=ORIGIN).status_code == 403


def test_legacy_password_blocks_setup_until_changed_then_stops_working(engine, monkeypatch, capsys):
    monkeypatch.setenv("APP_ADMIN_PASSWORD", "synthetic-legacy-password")
    assert admin_setup.main() == 1
    assert capsys.readouterr().out == ""
    client = _client()
    assert client.get("/api/auth/setup-status").json()["setup_required"] is False
    login = {"username": "owner", "password": "synthetic-legacy-password"}
    assert client.post("/api/auth/login", json=login).status_code == 200
    change = {"current_password": login["password"], "new_password": "synthetic-second-password"}
    assert client.post("/api/auth/password", json=change, headers=ORIGIN).status_code == 200
    assert client.post("/api/auth/login", json=login).status_code == 401
    assert admin_credentials.replace_password("stale", 0) is None


def test_missing_credential_storage_cannot_restore_legacy_sign_in(engine, monkeypatch):
    monkeypatch.setenv("APP_ADMIN_PASSWORD", "legacy-synthetic-only")
    with engine.begin() as db:
        db.execute(text("ALTER TABLE app_admin_credential RENAME TO unavailable_credential"))
    response = _client().post("/api/auth/login", json={"username": "owner", "password": "legacy-synthetic-only"})
    assert response.status_code == 503 and not response.cookies
