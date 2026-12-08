import asyncio
import logging
import os
import re
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

import httpx
import psycopg2
import pytz
from fastapi import Depends, HTTPException, Request, Response
from kiteconnect import KiteConnect
from psycopg2.extras import execute_values
from pydantic import BaseModel

from backend.database_url import resolve_database_url
from sqlalchemy import (
    BigInteger,
    Column,
    Date,
    DateTime,
    Float,
    Integer,
    String,
    create_engine,
)
from sqlalchemy.engine import make_url
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import Session, sessionmaker

from backend.app.auth import require_app_user
from backend.app.database import database

from backend.broker_api.session.kite_auth import login_headless
from backend.broker_api.session.kite_session import (
    KiteSession,
    build_kite_client,
    get_kite,
    get_system_access_token,
    rotate_broker_access_token,
    upsert_kite_session,
)
from backend.broker_api.instruments.catalog import CatalogRefreshPublisher, RefreshFailure
from backend.shared.advisory_lock import try_session_lock

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

from backend.app.config import get_scheduler_ntfy_url


SCHEDULER_NTFY_URL = get_scheduler_ntfy_url()


async def send_ntfy_notification(message: str, title: str = "Kite App Notification", tags: Optional[List[str]] = None):
    """Sends a notification to the configured ntfy topic when enabled."""
    if not SCHEDULER_NTFY_URL:
        logger.info("Skipping ntfy notification because SCHEDULER_NTFY_URL is unset")
        return
    try:
        headers = {"Title": title}
        if tags:
            headers["Tags"] = ",".join(tags)
        async with httpx.AsyncClient() as client:
            response = await client.post(SCHEDULER_NTFY_URL, content=message, headers=headers)
            response.raise_for_status()
            logger.info(f"ntfy notification sent: {message}")
    except httpx.RequestError as e:
        logger.error(f"ntfy notification failed (request error): {e}")
    except httpx.HTTPStatusError as e:
        logger.error(f"ntfy notification failed (HTTP error): {e.response.status_code} - {e.response.text}")
    except Exception as e:
        logger.error(f"ntfy notification failed (unexpected error): {e}")

# ───────── DATABASE SETUP ─────────
DATABASE_URL = resolve_database_url()

# synchronous engine + session
engine       = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base         = declarative_base()

# module-level session storage
sessions: Dict[str, str] = {}

# ───────── ORM MODELS ─────────

def run_headless_login_and_persist_system_token(db: Session) -> str:
    """
    Perform headless login and upsert the access_token to KiteSession with session_id='system'.
    Caller is responsible for committing the transaction.
    Returns the redacted fingerprint (last 6 chars) of the access_token.
    """
    kite, at = login_headless()
    profile = kite.profile()
    broker_user_id = str(profile.get("user_id") or "").strip() or None
    rotated_sessions = rotate_broker_access_token(db, at, broker_user_id=broker_user_id)
    fp = at[-6:] if isinstance(at, str) else ""
    logger.info("System access_token refreshed and propagated (..%s, updated_sessions=%s)", fp, rotated_sessions)
    return fp


# ───────── ORM MODEL FOR INSTRUMENTS ─────────
class KiteInstrument(Base):
    __tablename__ = "kite_instruments"
    instrument_token = Column(BigInteger, primary_key=True)
    exchange_token = Column(BigInteger)
    tradingsymbol = Column(String, index=True)
    name = Column(String)
    last_price = Column(Float)
    expiry = Column(Date)
    strike = Column(Float)
    tick_size = Column(Float)
    lot_size = Column(Integer)
    instrument_type = Column(String, index=True)  # EQ, FUT, CE, PE, etc.
    segment = Column(String, index=True)          # EQ, NFO-FUT, NFO-OPT, etc.
    exchange = Column(String, index=True)         # NSE, NFO, BSE, BFO, MCX, etc.
    underlying = Column(String, index=True, nullable=True) # Underlying symbol for derivatives
    option_type = Column(String(2), nullable=True) # CE, PE, or NULL
    last_updated = Column(DateTime, default=datetime.utcnow)




def get_db() -> Session:
    """
    Dependency: yields a SQLAlchemy Session and closes it after use.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def get_psql_conn():
    """
    Fallback raw psycopg2 connection for ad-hoc queries.
    """
    url = make_url(DATABASE_URL).set(drivername="postgresql")
    return psycopg2.connect(url.render_as_string(hide_password=False))

KITE_INSTRUMENT_IMPORT_EXCHANGES = ["NSE", "NFO", "BSE", "BFO", "CDS", "BCD", "MCX"]



_INSTRUMENT_MAINTENANCE_LOCK = 700100201
_instrument_maintenance_task: Optional[asyncio.Task] = None


def _run_locked_instrument_job(operation: Callable, args: tuple):
    lock = try_session_lock(engine, _INSTRUMENT_MAINTENANCE_LOCK)
    if lock is None:
        raise HTTPException(status_code=409, detail="Instrument maintenance is already running")
    try:
        return operation(*args)
    finally:
        lock.close()


def _instrument_job_done(task: asyncio.Task) -> None:
    global _instrument_maintenance_task
    if _instrument_maintenance_task is task:
        _instrument_maintenance_task = None
    if not task.cancelled():
        task.exception()  # Retrieve errors even if the requesting task was cancelled.


async def _submit_instrument_job(operation: Callable, *args):
    global _instrument_maintenance_task
    if _instrument_maintenance_task is not None and not _instrument_maintenance_task.done():
        raise HTTPException(status_code=409, detail="Instrument maintenance is already running")
    task = asyncio.create_task(asyncio.to_thread(_run_locked_instrument_job, operation, args))
    _instrument_maintenance_task = task
    task.add_done_callback(_instrument_job_done)
    # The worker owns its connections and must finish even if the caller disconnects.
    return await asyncio.shield(task)


async def sync_and_reindex_orchestrator(
    refresh_from_broker: bool,
    backfill_only_nulls: bool,
    reindex: bool,
) -> Dict[str, Any]:
    return await _submit_instrument_job(
        _sync_instruments, refresh_from_broker, backfill_only_nulls,
    )


def _sync_instruments(refresh_from_broker: bool, backfill_only_nulls: bool) -> Dict[str, Any]:
    refreshed_count = None
    catalog_generation = None
    legacy_import_errors = {}
    if refresh_from_broker:
        logger.info("Initiating instruments refresh from broker (orchestrator)...")
        refreshed_count = 0
        with SessionLocal() as session:
            access_token = get_system_access_token(session)
        if access_token:
            kite = build_kite_client(access_token, session_id="system")
            refresh_results = _import_all_instruments(kite)
            catalog_generation = refresh_results["catalog_generation"]
            refreshed_count = sum(row.get("imported", 0) for row in refresh_results["results"])
            legacy_import_errors = refresh_results["legacy_import_errors"]
            logger.info("Instruments refresh completed. Total imported: %s.", refreshed_count)
        else:
            logger.warning("No system access token found for instrument refresh. Skipping.")

    with SessionLocal() as session:
        backfilled_counts = _parse_and_backfill_underlying(session, only_nulls=backfill_only_nulls)

    # Keep the job locked through the generation acknowledgement.
    go_reload: Dict[str, Any]
    try:
        runtime_url = os.getenv("MARKET_RUNTIME_HTTP_URL", "http://market-runtime:8780")
        with httpx.Client(timeout=30) as client:
            resp = client.post(f"{runtime_url}/internal/market-runtime/instruments/refresh")
        if resp.status_code == 200:
            payload = resp.json() if resp.content else {}
            go_generation = payload.get("generation")
            go_count = payload.get("count")
            go_reload = {
                "notified": True,
                "status": "ok",
                "generation": go_generation,
                "count": go_count,
                "matches_publication": (
                    None if not go_generation or not catalog_generation
                    else go_generation == catalog_generation
                ),
            }
            logger.info("Go instrument store reloaded generation=%s count=%s", go_generation, go_count)
            if catalog_generation and go_generation != catalog_generation:
                logger.warning(
                    "Go cache generation %s does not match published catalog generation %s",
                    go_generation, catalog_generation,
                )
        else:
            go_reload = {"notified": True, "status": f"http_{resp.status_code}"}
            logger.warning("Go instrument store refresh returned %s", resp.status_code)
    except Exception as exc:
        go_reload = {"notified": False, "status": "unreachable", "error": str(exc)}
        logger.warning("Failed to notify Go market-runtime of instrument refresh: %s", exc)

    return {
        "refreshed": refreshed_count,
        "catalog_generation": catalog_generation,
        "legacy_import_errors": legacy_import_errors,
        "go_reload": go_reload,
        "backfilled": backfilled_counts["processed"],
        "updated": backfilled_counts["updated"],
        "skipped": backfilled_counts["skipped"],
    }


######kite

# ─────────── Login endpoint ───────────
def headless_login(request: Request, response: Response, db: Session = Depends(get_db)):
    require_app_user(request)
    try:
        kite, at = login_headless()
    except ValueError as e:
        raise HTTPException(400, str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"An unexpected error occurred: {e}")

    profile = kite.profile()
    broker_user_id = str(profile.get("user_id") or "").strip() or None

    sid = str(uuid.uuid4())
    upsert_kite_session(db, sid, at, broker_user_id=broker_user_id)
    db.commit()

    # Also persist/refresh system token so app startup and jobs use a consistent source
    rotate_broker_access_token(db, at, broker_user_id=broker_user_id)
    db.commit()
    logger.info("System access token upserted via login (..%s)", (at[-6:] if isinstance(at, str) else ""))

    # Determine if the request is over HTTPS (directly or via reverse proxy)
    forwarded_proto = request.headers.get("x-forwarded-proto")
    scheme = forwarded_proto or request.url.scheme
    is_secure = scheme == "https"

    # For cross-origin XHR/fetch with cookies, browsers require SameSite=None and Secure when using HTTPS.
    # In dev over plain HTTP across devices, some browsers will block SameSite=None without Secure.
    # We still set the cookie for completeness, and also return session_id for header-based auth as a fallback.
    response.set_cookie(
        "kite_session_id",
        sid,
        httponly=True,
        secure=is_secure,
        samesite="none" if is_secure else "lax",
        path="/",
    )

    # Also return session_id so the frontend can send it in the X-Session-ID header (dev-friendly)
    return {"session_id": sid, "profile": profile, "authenticated": True}


# ─────────── Logout endpoint ───────────
def logout(response: Response, request: Request, db: Session = Depends(get_db)):
    require_app_user(request)
    sid = request.cookies.get("kite_session_id")
    if sid:
        db.query(KiteSession).filter_by(session_id=sid).delete()
        db.commit()
    response.delete_cookie("kite_session_id", path="/")
    return {"message": "Logged out"}









def profile(request: Request, db: Session = Depends(get_db)):
    require_app_user(request)
    try:
        kite = get_kite(request, db)
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
        access_token = get_system_access_token(db)
        if not access_token:
            raise
        kite = build_kite_client(access_token, session_id="system")
    return kite.profile()


def holdings(kite: KiteConnect = Depends(get_kite)):
    return kite.holdings()

def get_margins(kite: KiteConnect = Depends(get_kite)):
    try:
        margins = kite.margins()
        
        # Filter for the essential fields
        essential_margins = {
            "equity": {
                "net": margins["equity"]["net"],
                "opening_balance": margins["equity"]["available"]["opening_balance"],
                "m2m_unrealised": margins["equity"]["utilised"]["m2m_unrealised"],
                "m2m_realised": margins["equity"]["utilised"]["m2m_realised"],
            },
            "commodity": {
                "net": margins["commodity"]["net"],
                "opening_balance": margins["commodity"]["available"]["opening_balance"],
                "m2m_unrealised": margins["commodity"]["utilised"]["m2m_unrealised"],
                "m2m_realised": margins["commodity"]["utilised"]["m2m_realised"],
            }
        }
        return essential_margins
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

 # ─────────── Instruments import functionality ───────────
def batch_upsert_instruments(records: list, batch_size: int = 1000):
    """Batch upsert instruments using psycopg2 for performance"""
    if not records:
        return 0
    
    conn = get_psql_conn()
    total_upserted = 0
    
    try:
        with conn.cursor() as cur:
            upsert_query = """
                INSERT INTO kite_instruments (
                    instrument_token, exchange_token, tradingsymbol, name, last_price,
                    expiry, strike, tick_size, lot_size, instrument_type, segment, exchange, last_updated
                ) VALUES %s
                ON CONFLICT (instrument_token) DO UPDATE SET
                    exchange_token = EXCLUDED.exchange_token,
                    tradingsymbol = EXCLUDED.tradingsymbol,
                    name = EXCLUDED.name,
                    last_price = EXCLUDED.last_price,
                    expiry = EXCLUDED.expiry,
                    strike = EXCLUDED.strike,
                    tick_size = EXCLUDED.tick_size,
                    lot_size = EXCLUDED.lot_size,
                    instrument_type = EXCLUDED.instrument_type,
                    segment = EXCLUDED.segment,
                    exchange = EXCLUDED.exchange,
                    last_updated = NOW()
            """
            
            for i in range(0, len(records), batch_size):
                batch = records[i:i + batch_size]
                values = []
                for record in batch:
                    values.append((
                        int(record['instrument_token']) if record['instrument_token'] else None,
                        int(record['exchange_token']) if record['exchange_token'] else None,
                        record['tradingsymbol'],
                        record.get('name', ''),
                        float(record['last_price']) if record['last_price'] else None,
                        record['expiry'] if record['expiry'] else None,
                        float(record['strike']) if record['strike'] else None,
                        float(record['tick_size']) if record['tick_size'] else None,
                        int(record['lot_size']) if record['lot_size'] else None,
                        record.get('instrument_type', ''),
                        record.get('segment', ''),
                        record.get('exchange', ''),
                        datetime.utcnow()
                    ))
                
                execute_values(cur, upsert_query, values, page_size=batch_size)
                conn.commit()
                total_upserted += len(batch)
                logger.info(f"Upserted batch {i//batch_size + 1}: {len(batch)} instruments (total: {total_upserted})")
        
        return total_upserted
    except Exception as e:
        conn.rollback()
        logger.error(f"Batch upsert failed: {e}", exc_info=True)
        raise
    finally:
        conn.close()

async def import_instruments_for_exchange(exchange: str, kite: KiteConnect):
    """Import instruments for a specific exchange."""
    return await _submit_instrument_job(_import_instruments_for_exchange, exchange, kite)


def _import_instruments_for_exchange(exchange: str, kite: KiteConnect):
    try:
        instruments = kite.instruments(exchange)
        count = batch_upsert_instruments(instruments, batch_size=1000)
        return {"message": f"Imported {count} instruments for exchange {exchange}"}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to import instruments: {exc}") from exc


async def import_all_instruments(kite: KiteConnect = Depends(get_kite)):
    """Download, validate, and publish all configured exchange masters."""
    return await _submit_instrument_job(_import_all_instruments, kite)


def _import_all_instruments(kite: KiteConnect):
    results = []
    exchange_records = {}
    failures = []

    for exchange in KITE_INSTRUMENT_IMPORT_EXCHANGES:
        try:
            exchange_records[exchange] = kite.instruments(exchange)
        except Exception as e:
            failures.append(RefreshFailure(exchange, str(e)))

    refresh = CatalogRefreshPublisher().publish(exchange_records, failures)
    legacy_import_errors = {}
    for exchange in refresh.accepted_exchanges:
        records = exchange_records[exchange]
        try:
            count = batch_upsert_instruments(records, batch_size=1000)
            results.append({
                "exchange": exchange,
                "message": f"Imported {count} instruments for exchange {exchange}",
                "imported": count,
            })
        except Exception as exc:
            logger.exception("Legacy instrument import failed for %s", exchange)
            legacy_import_errors[exchange] = str(exc)
            results.append({"exchange": exchange, "error": str(exc)})
    for failure in failures:
        results.append({"exchange": failure.exchange, "error": failure.reason, "retained": True})

    return {
        "message": "Imported all instruments",
        "catalog_generation": refresh.generation_id,
        "catalog_status": refresh.status,
        "catalog": refresh.to_dict(),
        "legacy_import_errors": legacy_import_errors,
        "results": results,
    }

def _parse_and_backfill_underlying(session: Session, only_nulls: bool = True) -> Dict[str, int]:
    """
    Internal helper to populate 'underlying' and 'option_type' columns in 'kite_instruments'.
    
    Args:
        session: SQLAlchemy DB session.
        only_nulls: If True, only backfill records where 'underlying' is NULL.
                    If False, process all records.
                    
    Returns:
        A dictionary with counts: {"processed": int, "updated": int, "skipped": int}.
    """
    processed_count = 0
    updated_count = 0
    skipped_count = 0

    try:
        if only_nulls:
            instruments_to_process = session.query(KiteInstrument).filter(KiteInstrument.underlying == None).all()
            logger.info(f"Starting backfill for {len(instruments_to_process)} instruments where underlying is NULL.")
        else:
            instruments_to_process = session.query(KiteInstrument).all()
            logger.info(f"Starting full backfill for {len(instruments_to_process)} instruments.")
        
        # Regex to extract underlying symbol from tradingsymbol for stock derivatives
        underlying_symbol_regex = re.compile(r"^([A-Z0-9.&-]+?)(?:\d{2}(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]?\d*|(?:\d{2}[JFMASOND][\dCEPE]*))", re.IGNORECASE)

        for instrument in instruments_to_process:
            processed_count += 1
            tradingsymbol = instrument.tradingsymbol
            current_underlying = instrument.underlying
            current_option_type = instrument.option_type

            new_underlying = None
            new_option_type = None

            # Handle Equity (underlying is tradingsymbol, no option type)
            if instrument.instrument_type == "EQ":
                new_underlying = tradingsymbol
                new_option_type = None
            # Handle Futures
            elif instrument.instrument_type == "FUT":
                match = underlying_symbol_regex.match(tradingsymbol)
                if match:
                    new_underlying = match.group(1)
                else:
                    first_digit_idx = re.search(r"\d", tradingsymbol)
                    if first_digit_idx:
                        new_underlying = tradingsymbol[:first_digit_idx.start()]
                    else:
                        new_underlying = tradingsymbol
                new_option_type = None
            # Handle Options (CE/PE)
            elif instrument.instrument_type in {"CE", "PE"}:
                match = underlying_symbol_regex.match(tradingsymbol)
                if match:
                    new_underlying = match.group(1)
                else:
                    first_digit_idx = re.search(r"\d", tradingsymbol)
                    if first_digit_idx:
                        new_underlying = tradingsymbol[:first_digit_idx.start()]
                    else:
                        new_underlying = tradingsymbol
                new_option_type = instrument.instrument_type
            
            # Only update if values have changed or are newly determined
            if (new_underlying and new_underlying.upper() != current_underlying) or \
               (new_option_type != current_option_type):
                instrument.underlying = new_underlying.upper() if new_underlying else None
                instrument.option_type = new_option_type
                updated_count += 1
            else:
                skipped_count += 1
        
        session.commit()
        logger.info(f"Backfill completed: Processed {processed_count}, Updated {updated_count}, Skipped {skipped_count} instruments.")
        return {"processed": processed_count, "updated": updated_count, "skipped": skipped_count}

    except Exception as e:
        session.rollback()
        logger.error(f"Error during underlying and option_type backfill: {e}", exc_info=True)
        raise e # Re-raise to be handled by the calling endpoint

# ─────────── Daily update functionality ───────────
async def schedule_daily_instruments_update():
    """Schedules the daily instruments maintenance orchestrator."""
    IST = pytz.timezone('Asia/Kolkata')
    while True:
        try:
            now_utc = datetime.utcnow().replace(tzinfo=pytz.utc)
            now_ist = now_utc.astimezone(IST)

            # 08:20 IST: after the 08:00 headless login, so the broker refresh
            # runs on today's token (yesterday's expires around 06:00).
            next_run_ist = now_ist.replace(hour=8, minute=20, second=0, microsecond=0)
            if now_ist >= next_run_ist:
                next_run_ist += timedelta(days=1)

            # Convert next_run_ist to UTC for comparison and sleep calculation
            next_run_utc = next_run_ist.astimezone(pytz.utc)
            delay = (next_run_utc - now_utc).total_seconds()

            logger.info(f"Next daily instruments maintenance orchestrator run scheduled for {next_run_ist.strftime('%Y-%m-%d %H:%M:%S %Z%z')}")
            await asyncio.sleep(delay)

            # Run the daily maintenance task.
            # The task itself handles logging and notifications for its own success/failure.
            await update_all_instruments_daily()

        except Exception as e:
            logger.error(f"Error in daily maintenance scheduler loop: {e}", exc_info=True)
            await send_ntfy_notification(f"Daily maintenance scheduler failed: {e}", title="Scheduler Failure", tags=["failure", "instruments", "scheduler"])
            # Wait for 1 hour before retrying the scheduler logic
            await asyncio.sleep(60 * 60)

async def update_all_instruments_daily():
    """
    Runs unified instruments maintenance: optional refresh from broker, backfill underlying/option_type, and Meilisearch reindex via sync_and_reindex_orchestrator().
    """
    logger.info("Daily instruments maintenance job started.")
    try:
        counts = await sync_and_reindex_orchestrator(
            refresh_from_broker=True,
            backfill_only_nulls=True,
            reindex=False,
        )
    except Exception as exc:
        if isinstance(exc, HTTPException) and exc.status_code == 409:
            logger.info("Daily instruments maintenance skipped because another refresh is running.")
            return
        logger.exception("Error during daily instruments maintenance")
        await send_ntfy_notification(
            f"Daily instrument maintenance failed: {exc}",
            title="Scheduler Failure",
            tags=["failure", "instruments"],
        )
    else:
        if counts.get("legacy_import_errors"):
            logger.error("Daily instruments maintenance legacy import errors: %s", counts["legacy_import_errors"])
            await send_ntfy_notification(
                f"Daily instrument maintenance finished with legacy import errors. Details: {counts}",
                title="Scheduler Failure",
                tags=["failure", "instruments"],
            )
        else:
            logger.info("Daily instruments maintenance completed. Counts: %s", counts)
            await send_ntfy_notification(
                f"Daily instrument maintenance finished. Details: {counts}",
                title="Scheduler Success",
                tags=["success", "instruments"],
            )

class ResolveItem(BaseModel):
    exchange: Optional[str] = None
    tradingsymbol: str

class ResolveRequest(BaseModel):
    items: List[ResolveItem]

async def instruments_resolve(req: ResolveRequest):
    """
    Resolve {exchange, tradingsymbol} pairs against the active published catalog.
    If exchange is 'INDICES' or missing, restrict resolution to index rows.
    Response: { data: [ {found: bool, instrument?} ] }
    """
    out: List[Dict[str, Any]] = []
    for item in req.items:
        ex = (item.exchange or "").strip().upper()
        ts = item.tradingsymbol.strip()
        row = None

        if ex in ("", "INDICES"):
            row = await database.fetch_one(
                "SELECT broker_token AS instrument_token, tradingsymbol, name, exchange, instrument_type, segment "
                "FROM public.instrument_catalog_published_v "
                "WHERE broker = 'kite' AND lifecycle_status = 'active' "
                "AND broker_token IS NOT NULL AND segment = 'INDICES' "
                "AND lower(tradingsymbol) = lower(:ts) LIMIT 1",
                {"ts": ts}
            )
        else:
            row = await database.fetch_one(
                "SELECT broker_token AS instrument_token, tradingsymbol, name, exchange, instrument_type, segment "
                "FROM public.instrument_catalog_published_v "
                "WHERE broker = 'kite' AND lifecycle_status = 'active' "
                "AND broker_token IS NOT NULL AND upper(exchange) = :ex "
                "AND lower(tradingsymbol) = lower(:ts) LIMIT 1",
                {"ex": ex, "ts": ts}
            )

        if row:
            out.append({"found": True, "instrument": dict(row)})
        else:
            out.append({"found": False, "instrument": None, "reason": "Not found"})

    return {"data": out}
