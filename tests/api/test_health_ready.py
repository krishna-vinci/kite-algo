from __future__ import annotations

import os

os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("APP_ALLOW_INSECURE_DEV_AUTH", "true")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from tests.support.test_support import install_dependency_stubs  # noqa: E402

install_dependency_stubs(stub_kite_orders=False)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend import main as backend_main  # noqa: E402


def test_health_ready_reports_ok_without_auth(monkeypatch):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    monkeypatch.setattr(backend_main, "SessionLocal", sessionmaker(bind=engine))

    response = TestClient(backend_main.app).get("/api/health/ready")

    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_health_ready_reports_503_when_session_factory_fails(monkeypatch):
    def failing_session_factory():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(backend_main, "SessionLocal", failing_session_factory)

    response = TestClient(backend_main.app).get("/api/health/ready")

    assert response.status_code == 503
    assert response.json() == {"ok": False}
