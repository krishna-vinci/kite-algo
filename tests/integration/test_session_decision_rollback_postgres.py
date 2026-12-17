"""Refuse destructive decision downgrades. Disposable local PostgreSQL only."""

import os
import time
from datetime import datetime, timedelta, timezone
from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_platform_telemetry_postgres import pg  # noqa: F401
from tests.integration.test_setup_load_postgres import _dispatch, _setup


@pytest.mark.skipif(os.getenv("SESSION_DECISION_PG_TEST") != "1", reason="disposable PG opt-in")
def test_session_ledger_downgrade_requires_empty_table(pg):
    migration = import_module("backend.alembic.versions.20261218_session_decisions")
    factory, _ = pg
    with factory() as db, Operations.context(MigrationContext.configure(db.connection())):
        migration.downgrade()
        assert db.scalar(text("SELECT to_regclass('public.hosted_session_decisions')")) is None
        db.rollback()

    now = datetime.now(timezone.utc)
    cadence = _setup(factory, 0, now - timedelta(minutes=1))
    _dispatch(cadence, time.perf_counter(), now, 1)
    with pytest.raises(DBAPIError, match="Cannot discard hosted session decisions"):
        with factory.begin() as db, Operations.context(MigrationContext.configure(db.connection())):
            migration.downgrade()
    with factory() as db:
        assert db.scalar(text("SELECT status FROM public.hosted_session_decisions")) == "noop"
