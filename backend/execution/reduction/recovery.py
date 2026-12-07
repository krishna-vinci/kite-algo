"""Reduction operation locking and background recovery."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from backend.broker_api.orders.writer import connect_writer_database
from backend.app.monitor import heartbeat

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lock_operation(session_factory, chain_key):
    with session_factory() as db:
        url = db.get_bind().url.render_as_string(hide_password=False)
    conn = await connect_writer_database(url)
    try:
        acquired = await conn.fetchval("SELECT pg_try_advisory_lock(hashtextextended($1, 0))",
                                       f"reduction:{chain_key}")
        yield conn if acquired else None
    finally:
        try:
            await conn.close(timeout=3)
        except Exception:
            conn.terminate()
            logger.warning("Reduction lock connection did not close cleanly")


async def recovery_loop(executor, account_close=None, kill_switch=None):
    while True:
        try:
            counts = await executor.recover()
            heartbeat("reduction_executor", detail="Reconciled reduction operations", meta=counts)
            if kill_switch is not None:
                try:
                    await kill_switch.recover()
                except Exception:
                    logger.exception("Kill switch recovery failed")
            if account_close is not None:
                await account_close.recover()
        except Exception:
            logger.exception("Reduction recovery failed")
        await asyncio.sleep(15)
