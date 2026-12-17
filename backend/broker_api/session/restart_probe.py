"""Short-lived, account-specific broker evidence for a proven hosted child death."""

import asyncio
import math
from datetime import datetime, timezone
from threading import Lock
from time import monotonic

from sqlalchemy import text

from backend.app.database import SessionLocal
from backend.platform import trading_readiness
from backend.platform.status import redis_market_status

from .kite_session import build_kite_client, make_account_id

_lock = Lock()
_generation = 0
_evidence = None
_probe = asyncio.Lock()
_transport = Lock()


def invalidate():
    global _generation, _evidence
    with _lock:
        _generation += 1
        _evidence = None


def _session(db):
    # Match the Go reader's system row version. Never publish the credential or a digest.
    return db.execute(text("""
        SELECT broker_user_id, access_token, xmin::text FROM public.kite_sessions
        WHERE session_id='system' FOR SHARE
    """)).one_or_none()


def _refresh(account):
    with SessionLocal() as db:
        row = _session(db)
    if not row or make_account_id(row[0]) != account or not row[1]:
        return None
    kite = build_kite_client(row[1], session_id="system")
    if kite.profile().get("user_id") != row[0]:
        return None
    # These are read-only transport and shape checks. The lifecycle independently
    # reconciles the durable book, trades, claims and current authorization.
    if not isinstance(kite.orders(), list) or not isinstance(kite.holdings(), list):
        return None
    net = kite.positions().get("net")
    if not isinstance(net, list):
        return None
    for pos in net:
        if type(pos.get("quantity")) is not int:
            return None
        if pos["quantity"]:
            mark = float(pos["last_price"])
            if not math.isfinite(mark) or mark <= 0:
                return None
    equity = kite.margins()["equity"]
    if equity.get("enabled") is not True or not math.isfinite(float(equity["net"])):
        return None
    return row[2]


def _bounded_refresh(account):
    # A timeout cancels the waiter, but cannot stop the synchronous broker client.
    if not _transport.acquire(blocking=False):
        return None
    try:
        return _refresh(account)
    finally:
        _transport.release()


def _stream_ttl(status, version, now):
    if not status or not version or status.get("session_version") != version:
        return False
    if (status.get("system_session_id") != "system" or status.get("status") != "healthy"
            or status.get("token_store_available") is not True or not status.get("shards")):
        return False
    updated, tick = (datetime.fromisoformat(status[key]) for key in ("updated_at", "last_tick_at"))
    if not (0 <= (now - updated).total_seconds() <= 10 and 0 <= (now - tick).total_seconds() <= 15):
        return False
    ages = []
    for shard in status["shards"]:
        if shard.get("connected") is not True or shard.get("status") != "connected":
            return 0
        if shard["tokens"] == 0:
            continue
        if not shard.get("feed_epoch") or shard["sequence"] < 1 or not shard.get("last_published_tick_at"):
            return 0
        stamp = datetime.fromisoformat(shard["last_published_tick_at"])
        if not datetime.fromisoformat(shard["last_connect_at"]) <= stamp <= updated:
            return 0
        ages.append((now - stamp).total_seconds())
    return max(0, 15 - max(ages)) if ages else 0


def session_restart_ready(account_scope, *, db):
    with _lock:
        evidence = _evidence
    if not evidence or evidence[0] != account_scope or monotonic() >= evidence[2]:
        return False
    if not trading_readiness.entry_gate_cached()[0]:
        return False
    row = _session(db)
    with _lock:
        return bool(_evidence is evidence and row and make_account_id(row[0]) == account_scope
                    and row[2] == evidence[1] and monotonic() < evidence[2])


async def prepare_session_restart(account_scope):
    """Fence the result against rotation, expiry, timeout and a stale stream."""
    global _evidence
    try:
        async with asyncio.timeout(5), _probe:
            with _lock:
                epoch = _generation
                _evidence = None
            started = monotonic()
            if not (await trading_readiness.entry_gate())[0]:
                return False
            version = await asyncio.to_thread(_bounded_refresh, account_scope)
            status = await redis_market_status()
            now = datetime.now(timezone.utc)
            ttl = _stream_ttl(status, version, now)
            if not ttl:
                return False
            with _lock:
                if epoch != _generation:
                    return False
                _evidence = (account_scope, version, min(started + 15, monotonic() + ttl))
                return True
    except Exception:
        return False
