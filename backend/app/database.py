# database.py

import os
import psycopg2
from dotenv import load_dotenv

from sqlalchemy import create_engine, MetaData
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from databases import Database  # if you still use it elsewhere
import logging

from backend.database_url import resolve_database_url

# Configure logging for database operations
logging.basicConfig(level=logging.WARNING, format='%(asctime)s - %(levelname)s - %(message)s')

# Load environment variables from .env file
load_dotenv()

# the Base for all ORM models
Base = declarative_base()
metadata = MetaData()
_SCHEMA_APPLIED: bool = False

def create_tables_if_not_exists(conn):
    """Executes the schema.sql to create tables if they don't exist."""
    try:
        with open("backend/schema.sql", "r") as f:
            schema_sql = f.read()
        with conn.cursor() as cur:
            cur.execute(schema_sql)
        conn.commit()
        logging.info("Database schema checked and tables created/updated if necessary.")
    except FileNotFoundError:
        logging.error("schema.sql not found. Cannot create tables.")
    except Exception as e:
        logging.error(f"Error creating tables: {e}")
        conn.rollback() # Rollback in case of error
        raise
    
    _ensure_option_strategy_runs_compatibility(conn)
    _ensure_option_run_states_compatibility(conn)


def _ensure_option_strategy_runs_compatibility(conn):
    """Backfill additive columns for older option_strategy_runs tables."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                ALTER TABLE public.option_strategy_runs
                ADD COLUMN IF NOT EXISTS algo_instance_id TEXT
                """
            )
        conn.commit()
        logging.info("Option strategy run compatibility checks applied successfully.")
    except Exception as e:
        logging.error(f"Error applying option strategy compatibility checks: {e}")
        conn.rollback()
        raise


def _ensure_option_run_states_compatibility(conn):
    """Ensure canonical option run state table exists in older environments."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS public.option_run_states (
                    strategy_run_id TEXT PRIMARY KEY,
                    strategy_name TEXT NOT NULL,
                    product VARCHAR(8) NOT NULL CHECK (product IN ('MIS', 'NRML')),
                    status VARCHAR(64) NOT NULL,
                    legs JSONB NOT NULL DEFAULT '[]'::jsonb,
                    protection JSONB,
                    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
                    orders JSONB NOT NULL DEFAULT '[]'::jsonb,
                    trades JSONB NOT NULL DEFAULT '[]'::jsonb,
                    completed_legs JSONB NOT NULL DEFAULT '[]'::jsonb,
                    failed_legs JSONB NOT NULL DEFAULT '[]'::jsonb,
                    pending_legs JSONB NOT NULL DEFAULT '[]'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_option_run_states_status
                ON public.option_run_states(status)
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_option_run_states_updated
                ON public.option_run_states(updated_at DESC)
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_option_run_states_product
                ON public.option_run_states(product)
                """
            )
        conn.commit()
        logging.info("Option run state compatibility checks applied successfully.")
    except Exception as e:
        logging.error(f"Error applying option run state compatibility checks: {e}")
        conn.rollback()
        raise

def get_db_connection():
    """Establishes and returns a database connection, ensuring tables exist."""
    try:
        conn = psycopg2.connect(
            dbname=os.getenv("DB_NAME"),
            user=os.getenv("DB_USER"),
            password=os.getenv("DB_PASSWORD"),
            host=os.getenv("DB_HOST"),
            port=os.getenv("DB_PORT")
        )
        global _SCHEMA_APPLIED
        if not _SCHEMA_APPLIED:
            create_tables_if_not_exists(conn)
            _SCHEMA_APPLIED = True
        return conn
    except Exception as e:
        logging.error(f"Error connecting to the database or creating tables: {e}")
        raise

DATABASE_URL = resolve_database_url()

# synchronous SQLAlchemy. PostgreSQL accepts connection-pool tuning; SQLite
# (tests/dev fallback) uses SingletonThreadPool and rejects pool_size/
# max_overflow, so those kwargs must stay dialect-gated or import fails.
# UUID keys are mapped as text. SQLAlchemy's batched INSERT cannot match those rows
# again and fails as soon as one flush adds two of them, so it stays off.
POSTGRES_ENGINE_OPTIONS = {"pool_pre_ping": True, "use_insertmanyvalues": False}
_ENGINE_KWARGS = {"pool_pre_ping": True, "pool_recycle": 3600}
if not DATABASE_URL.strip().lower().startswith("sqlite"):
    _ENGINE_KWARGS.update({**POSTGRES_ENGINE_OPTIONS, "pool_size": 5, "max_overflow": 5})
engine = create_engine(DATABASE_URL, **_ENGINE_KWARGS)
SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine
)

def get_db():
    """Dependency to get a DB session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# async Database client (if you still need it)
database = Database(DATABASE_URL)

# ───────── User Settings ─────────
import json


def _ensure_user_settings_table(db_session) -> None:
    """Ensure the user_settings table exists before accessing it."""
    from sqlalchemy import text

    db_session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS public.user_settings (
                owner_id VARCHAR(255) PRIMARY KEY DEFAULT 'default',
                settings_json JSONB,
                last_updated TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            )
            """
        )
    )
    db_session.commit()

def get_user_settings(db_session, owner_id: str = "default") -> dict:
    """Fetches user settings JSON from the database."""
    from sqlalchemy import text
    try:
        _ensure_user_settings_table(db_session)
        stmt = text("SELECT settings_json FROM user_settings WHERE owner_id = :owner_id")
        result = db_session.execute(stmt, {"owner_id": owner_id}).fetchone()
        if result and result[0]:
            return result[0]
    except Exception as e:
        logging.error(f"Error fetching user settings for {owner_id}: {e}")
    return {}

def update_user_settings(db_session, settings: dict, owner_id: str = "default"):
    """Upserts user settings JSON to the database."""
    from sqlalchemy import text
    try:
        _ensure_user_settings_table(db_session)
        stmt = text("""
            INSERT INTO user_settings (owner_id, settings_json, last_updated)
            VALUES (:owner_id, :settings, NOW())
            ON CONFLICT (owner_id) DO UPDATE SET
                settings_json = EXCLUDED.settings_json,
                last_updated = NOW();
        """)
        db_session.execute(stmt, {"owner_id": owner_id, "settings": json.dumps(settings)})
        db_session.commit()
    except Exception as e:
        logging.error(f"Error updating user settings for {owner_id}: {e}")
        db_session.rollback()
        raise

async def get_nifty50_instruments():
    """
    Fetches Nifty50 instruments from the database.
    """
    from databases import Database
    DATABASE_URL = resolve_database_url()
    database = Database(DATABASE_URL)
    await database.connect()
    query = """
        SELECT instrument_token, tradingsymbol, sector
        FROM kite_ticker_tickers
        WHERE source_list='Nifty50' AND instrument_token IS NOT NULL;
    """
    results = await database.fetch_all(query)
    await database.disconnect()
    return results
