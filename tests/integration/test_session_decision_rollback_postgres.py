"""Refuse destructive decision downgrades. Disposable local PostgreSQL only."""

import os
from datetime import datetime, timedelta, timezone
from importlib import import_module

import pytest
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_hosted_live_phase2b_routes_postgres import PG_ADMIN, pg  # noqa: F401
from tests.integration.test_setup_load_postgres import _setup


@pytest.mark.skipif(
    os.getenv("SESSION_DECISION_PG_TEST") != "1"
    or PG_ADMIN != "postgresql://postgres:testonly@127.0.0.1:15433/postgres",
    reason="disposable PG opt-in",
)
@pytest.mark.parametrize("status", ["noop", "pending"])
def test_session_ledger_downgrade_requires_empty_table(pg, status):
    from kite_algo_worker.decisions import decide

    migration = import_module("backend.alembic.versions.20261218_session_decisions")
    factory = pg["factory"]
    if status == "noop":
        with factory() as db, Operations.context(MigrationContext.configure(db.connection())):
            migration.downgrade()
            assert db.scalar(text("SELECT to_regclass('public.hosted_session_decisions')")) is None
            db.rollback()

    now = datetime.now(timezone.utc)
    ctx = _setup(factory, 0, now - timedelta(minutes=1)).ctx
    trigger = dict(trigger_key="tick:1", snapshot={}, watermark={"slot": 1})
    proposal = {"target_kind": "single_instrument", "payload": {"target_quantity": 2}}
    decision = decide(ctx, **trigger, callback=lambda _: {
        "next_state": {"count": 1}, "proposal": proposal if status == "pending" else None,
    })
    assert decision["status"] == status
    scope = {"run": ctx.run_id, "option": "rollback-spread", "claim": "rollback-short-exit"}
    with factory.begin() as db:
        head = db.scalar(text("SELECT version_num FROM public.alembic_version"))
        db.execute(text("""
            UPDATE public.algo_worker_tokens SET status='revoked' WHERE token_id=:run;
            INSERT INTO public.option_run_states (strategy_run_id, strategy_name, product, status)
            VALUES (:option, 'Synthetic spread', 'NRML', 'exiting');
            INSERT INTO public.option_protection_owners
                (option_run_id, strategy_id, account_id, execution_environment,
                 owner_run_id, policy_version, policy, action_state)
            VALUES (:option, :run, 'kite:paper', 'paper', :run, '1', '{}', 'unresolved');
            INSERT INTO public.kite_write_claims
                (claim_id, account_id, exchange, tradingsymbol, product, side, quantity,
                 purpose, client_order_ref, state, source)
            VALUES (:claim, 'kite:paper', 'NFO', 'TEST', 'NRML', 'BUY', 1,
                    'reduction', :claim, 'unknown', 'test');
        """), scope)

    # Try the real Alembic downgrade across all newer revisions. A refusal
    # must preserve both the outbox and the changes attempted before the guard.
    with pytest.raises(DBAPIError, match="Cannot discard hosted session decisions"):
        command.downgrade(Config("backend/alembic.ini"), migration.down_revision)
    with pytest.raises(HTTPException) as retired:
        decide(ctx, **trigger, callback=lambda _: pytest.fail("retired worker reached evaluation"))
    assert retired.value.detail["rejection_reason"] == "DECISION_AUTHORITY_LOST"
    with factory() as db:
        assert db.scalar(text("SELECT version_num FROM public.alembic_version")) == head
        assert db.scalar(text("SELECT to_regclass('public.setup_loss_breaches')")) is not None
        assert db.execute(text("""
            SELECT status, decision_hash FROM public.hosted_session_decisions
            WHERE evaluation_id=:evaluation
        """), {"evaluation": decision["evaluation_id"]}).one() == (status, decision["decision_hash"])
        assert db.execute(text("""
            SELECT owner_run_id, state, action_state FROM public.option_protection_owners
            WHERE option_run_id=:option
        """), scope).one() == (ctx.run_id, "active", "unresolved")
        assert db.scalar(text("SELECT state FROM public.kite_write_claims WHERE claim_id=:claim"), scope) == "unknown"
        assert db.scalar(text("SELECT count(*) FROM public.hosted_execution_requests")) == 0
