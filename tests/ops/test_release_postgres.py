"""Rehearse compatible migration rollback on a disposable PostgreSQL database."""

from pathlib import Path

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import text

from tests.integration.test_hosted_supervisor_lifecycle_postgres import (
    PG_URL, _seed_job, env, temp_db,  # noqa: F401
)


@pytest.mark.skipif(PG_URL != "postgresql://postgres:testonly@127.0.0.1:15433/kite_test",
                    reason="requires disposable PostgreSQL")
def test_idle_preflight_distinguishes_unsent_from_unsettled(env):
    _, engine = env
    script = (Path(__file__).parents[2] / "scripts/release.sh").read_text()
    query = text(script.split('active=$(psql_ro "', 1)[1].split('")', 1)[0])
    with engine.begin() as db:
        assert db.scalar(query) == 0  # migrated column names
        db.execute(text("""
            CREATE TEMP TABLE kite_write_claims
                (state text, fills_accounted_quantity int, filled_quantity int);
            CREATE TEMP TABLE hosted_execution_requests
                (status text, hold_status text, live_state text);
            INSERT INTO kite_write_claims VALUES ('not_sent',0,0);
            INSERT INTO hosted_execution_requests VALUES ('rejected',NULL,NULL);
        """))
        assert db.scalar(query) == 0
        db.execute(text("""
            INSERT INTO kite_write_claims VALUES ('unknown',0,0), ('terminal',0,1);
            INSERT INTO hosted_execution_requests VALUES
                ('rejected','active',NULL), ('executed',NULL,'working');
        """))
        assert db.scalar(query) == 4


@pytest.mark.skipif(PG_URL != "postgresql://postgres:testonly@127.0.0.1:15433/kite_test",
                    reason="requires disposable PostgreSQL")
def test_release_authority_across_compatible_rollback(env):
    factory, engine = env
    query = text((Path(__file__).parents[2] / "scripts/release_authority.sql").read_text())
    config = Config("backend/alembic.ini")
    _seed_job(factory, autonomous=True)
    lock = text("SELECT pg_try_advisory_lock(hashtext('kite-writer'))")
    with engine.connect() as old, engine.connect() as new:
        assert old.execute(lock).scalar_one()
        assert not new.execute(lock).scalar_one()
        baseline = old.execute(query).one()
        assert baseline[0] == 1
        assert old.scalar(text("SELECT count(*) FROM hosted_execution_grants")) == 1
        old.commit()
        new.commit()
        command.downgrade(config, "20261217_builder_launches")
        assert old.execute(query).one() == baseline
        old.close()
        assert new.execute(query).one()[0] == 0
        assert new.execute(lock).scalar_one()
        new.commit()
        command.upgrade(config, "head")
        assert new.execute(query).one() == baseline
        with engine.connect() as other:
            assert not other.execute(lock).scalar_one()
