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
_ENGINE_KWARGS = {"pool_pre_ping": True, "pool_recycle": 3600}
if not DATABASE_URL.strip().lower().startswith("sqlite"):
    _ENGINE_KWARGS.update({"pool_size": 5, "max_overflow": 5})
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
