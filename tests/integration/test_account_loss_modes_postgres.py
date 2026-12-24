"""Exercise legacy settings upgrades only on a disposable, unique database."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool


@pytest.mark.skipif(os.getenv("ACCOUNT_LOSS_PG_TEST") != "1", reason="requires disposable PG")
@pytest.mark.parametrize("cap", [None, 0, 1234.56])
def test_legacy_threshold_survives_upgrade(monkeypatch, cap):
    import psycopg2
    from alembic import command
    from alembic.config import Config
    from psycopg2 import sql

    from backend.platform.settings import update_live_settings
    from backend.strategies.daily_loss import account_loss_policy

    name = f"account_loss_{uuid4().hex}"
    admin = psycopg2.connect(host="127.0.0.1", port=15433, user="postgres", password="testonly",
                             dbname="postgres", connect_timeout=5)
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        url = f"postgresql+psycopg2://postgres:testonly@127.0.0.1:15433/{name}"
        engine = create_engine(url, poolclass=NullPool)
        try:
            monkeypatch.setenv("DATABASE_URL", url)
            monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
            config = Config("backend/alembic.ini")
            command.upgrade(config, "20261218_session_decisions")
            with engine.begin() as db:
                db.execute(text("""
                    INSERT INTO platform_live_settings (settings_id, updated_by, account_daily_loss_cap_inr)
                    VALUES (1, 'legacy', :cap)
                """), {"cap": cap})
            command.upgrade(config, "20261218_account_loss_modes")
            factory = sessionmaker(bind=engine)
            policy = account_loss_policy(factory)
            assert policy.mode == ("disabled" if cap is None else "automatic")
            assert policy.blocking_cap() == cap
            for mode, amount in [("automatic", 500), ("alert_only", 500), ("disabled", None)]:
                update_live_settings({}, actor_id="test", session_factory=factory,
                                     account_daily_loss_mode=mode, account_daily_loss_cap_inr=amount)
                restarted = account_loss_policy(sessionmaker(bind=engine))
                assert (restarted.mode, restarted.cap) == (mode, amount)
                assert restarted.blocking_cap() == (500 if mode == "automatic" else None)
            with engine.connect() as db:
                assert db.execute(text("""
                    SELECT previous_account_daily_loss_mode, account_daily_loss_mode
                    FROM platform_live_settings_audit ORDER BY audit_id
                """)).all() == [(policy.mode, "automatic"), ("automatic", "alert_only"), ("alert_only", "disabled")]
        finally:
            engine.dispose()
            with admin.cursor() as cur:
                cur.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
    finally:
        admin.close()
