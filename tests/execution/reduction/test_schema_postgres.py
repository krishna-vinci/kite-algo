"""Exercise the A1 migration on a scratch database on the disposable server."""

import asyncio
import os
from functools import partial
from pathlib import Path
from uuid import uuid4

import dotenv
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool


ADMIN_URL = "postgresql://postgres:testonly@127.0.0.1:15433/postgres"
PREVIOUS = "20261207_000058"
REVISION = "20261207_000059"
TABLES = (
    "kite_write_claims", "reduction_operations", "reduction_operation_orders",
    "kite_write_budget",
)

pytestmark = pytest.mark.skipif(
    os.getenv("A1_SCHEMA_PG_TEST") != "1", reason="disposable PostgreSQL test not enabled"
)


@pytest.fixture(scope="module")
def scratch():
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    name = f"a1_schema_{uuid4().hex}"
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(admin.url.set(database=name), poolclass=NullPool)
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE "{name}"'))
        admin.dispose()


@pytest.fixture
def migration_config(scratch, monkeypatch):
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("DATABASE_URL", scratch.url.render_as_string(hide_password=False))
    return Config("backend/alembic.ini")


def _constraint_names(conn):
    return conn.execute(text("""
        SELECT conrelid::regclass::text, conname FROM pg_constraint
        WHERE conrelid IN (
            'kite_write_claims'::regclass, 'reduction_operations'::regclass,
            'reduction_operation_orders'::regclass, 'kite_write_budget'::regclass
        )
        UNION ALL
        SELECT tablename, indexname FROM pg_indexes
        WHERE schemaname = 'public' AND tablename IN :tables
        ORDER BY 1, 2
    """), {"tables": TABLES}).all()


def test_reduction_schema_upgrade_constraints_and_downgrade(scratch, migration_config):
    if _current_revision(scratch) == REVISION:
        command.downgrade(migration_config, PREVIOUS)
    command.upgrade(migration_config, PREVIOUS)
    command.upgrade(migration_config, REVISION)
    with scratch.begin() as conn:
        operation = text("""
            INSERT INTO reduction_operations
                (op_id, chain_key, account_id, exchange, tradingsymbol, instrument_token, product,
                 authority_kind, operation_id, actor, reason, close_side, fingerprint, rounds_used, state)
            VALUES (:id, 'chain', 'kite:account', 'NSE', 'ITC', 408065, 'MIS',
                    'owner_flatten', 'flatten', 'owner', 'test', 'SELL', 'fingerprint', :rounds, 'open')
        """)
        claim = text("""
            INSERT INTO kite_write_claims
                (claim_id, account_id, exchange, tradingsymbol, product, side, quantity,
                 purpose, client_order_ref, state, source)
            VALUES (:id, 'kite:account', 'NSE', 'ITC', 'MIS', 'SELL', 1,
                    'reduction', 'RX123', 'pending', 'reduction')
        """)
        order = text("""
            INSERT INTO reduction_operation_orders (op_id, round_no, slice_no, claim_id, tag, qty)
            VALUES ('operation', 1, 1, 'claim', 'RX123', 1)
        """)
        conn.execute(operation, {"id": "operation", "rounds": 3})
        conn.execute(claim, {"id": "claim"})
        conn.execute(order)
        assert conn.execute(text(
            "SELECT created_at IS NOT NULL AND updated_at IS NOT NULL FROM reduction_operation_orders"
        )).scalar_one()
        for statement, values, name in (
            (operation, {"id": "other", "rounds": 4}, "ck_reduction_operations_rounds_used"),
            (operation, {"id": "other", "rounds": 0}, "uq_reduction_operations_chain_key"),
            (claim, {"id": "other"}, "kite_write_claims_ref"),
        ):
            with pytest.raises(IntegrityError) as error, conn.begin_nested():
                conn.execute(statement, values)
            assert error.value.orig.diag.constraint_name == name
        migrated_names = _constraint_names(conn)

    command.downgrade(migration_config, PREVIOUS)
    with scratch.begin() as conn:
        for table in TABLES:
            assert conn.execute(text("SELECT to_regclass(:name)"), {"name": table}).scalar() is None
        ddl = Path("backend/schema.sql").read_text().split("-- Release A1 reduction executor", 1)[1]
        ddl = ddl.split("-- Durable physical order membership", 1)[0]
        conn.exec_driver_sql(ddl)
        assert _constraint_names(conn) == migrated_names
        conn.rollback()
    command.upgrade(migration_config, REVISION)


def _current_revision(engine):
    from alembic.runtime.migration import MigrationContext

    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


@pytest.mark.asyncio
async def test_writer_lock_handoff_after_postgres_terminates_session(scratch, migration_config):
    from backend.broker_api.orders.writer import KiteWriter, connect_writer_database

    command.upgrade(migration_config, REVISION)
    connect = partial(connect_writer_database, scratch.url.render_as_string(hide_password=False))
    first = KiteWriter(retry_seconds=0.01)
    second = KiteWriter(retry_seconds=0.01)
    first_pid = None

    async def connect_first():
        nonlocal first_pid
        connection = await connect()
        first_pid = connection.get_server_pid()
        return connection

    async def wait_for_owner(writer):
        async with asyncio.timeout(3):
            while not writer.owns_writer_lock():
                await asyncio.sleep(0.01)

    first.start(connect_first)
    try:
        await wait_for_owner(first)
        assert await first.execute("place_order", "one", lambda: "fake-order-1") == "fake-order-1"
        second.start(connect)
        with scratch.begin() as conn:
            assert conn.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": first_pid}).scalar_one()

        await wait_for_owner(second)
        assert await second.execute("cancel_order", "two", lambda: "fake-order-2") == "fake-order-2"
        await second.stop()
        with scratch.begin() as conn:
            assert conn.execute(text("SELECT count FROM public.kite_write_budget")).scalar_one() == 2
            assert conn.execute(text("SELECT pg_try_advisory_xact_lock(hashtext('kite-writer'))")).scalar_one()
    finally:
        await first.stop()
        await second.stop()


def test_account_close_schema_unique_open_parent_and_schema_parity(scratch, migration_config):
    revision = "20261207_000061"
    prior = "20261207_000060"

    def names(conn):
        return conn.execute(text("""
            SELECT conname FROM pg_constraint
            WHERE conrelid = 'public.account_close_operations'::regclass
              OR (conrelid = 'public.reduction_operations'::regclass
                  AND conname = 'ck_reduction_operations_retained_own_qty')
            UNION ALL
            SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'account_close_operations'
            ORDER BY 1
        """)).scalars().all()

    command.upgrade(migration_config, revision)
    with scratch.begin() as conn:
        insert = text("""
            INSERT INTO account_close_operations
                (operation_id, account_id, actor, reason, trading_day, state, manifest, created_at, updated_at)
            VALUES (:id, 'kite:test', 'app:owner', 'test', CURRENT_DATE, :state, '{}'::jsonb, now(), now())
        """)
        conn.execute(insert, {"id": "ac_a", "state": "working"})
        with pytest.raises(IntegrityError) as error, conn.begin_nested():
            conn.execute(insert, {"id": "ac_b", "state": "open"})
        assert error.value.orig.diag.constraint_name == "account_close_open_account"
        conn.execute(insert, {"id": "ac_c", "state": "blocked"})
        migrated = names(conn)

    command.downgrade(migration_config, prior)
    with scratch.begin() as conn:
        assert conn.execute(text("SELECT to_regclass('account_close_operations')")).scalar_one() is None
        # Exercise only the account-close DDL against its predecessor schema.
        schema = Path("backend/schema.sql").read_text()
        start = schema.index("-- Durable owner-confirmed account close.")
        end = schema.index("CREATE TABLE IF NOT EXISTS public.strategy_position_conversions", start)
        ddl = schema[start:end]
        conn.exec_driver_sql(ddl)
        conn.exec_driver_sql(ddl)
        assert names(conn) == migrated
        conn.rollback()
    command.downgrade(migration_config, REVISION)
