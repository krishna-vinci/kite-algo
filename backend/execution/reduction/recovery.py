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


async def recovery_loop(executor, account_close=None, kill_switch=None, *, owner_exit=None):
    async def recover_reductions():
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

    regular = None
    next_regular = 0.0
    next_owner = 0.0
    clock = asyncio.get_running_loop().time

    def schedule_next(_):
        nonlocal next_regular
        next_regular = clock() + 15

    try:
        while True:
            regular_due = clock() >= next_regular
            if regular_due:
                next_regular = float("inf")
                regular = asyncio.create_task(recover_reductions())
                regular.add_done_callback(schedule_next)
            if owner_exit is not None and (clock() >= next_owner or owner_exit.wake.is_set()):
                owner_exit.wake.clear()
                try:
                    active = await owner_exit.poll()
                except Exception:
                    logger.exception("Owner option exit recovery failed")
                    active = True
                next_owner = clock() + (1 if active else 15)
            delay = min(15, max(0.0, next_regular - clock()))
            if owner_exit is None:
                await asyncio.sleep(delay)
            else:
                try:
                    await asyncio.wait_for(owner_exit.wake.wait(), timeout=min(delay, max(0.0, next_owner - clock())))
                except asyncio.TimeoutError:
                    pass
    finally:
        if regular is not None:
            regular.cancel()
            await asyncio.gather(regular, return_exceptions=True)
        if owner_exit is not None:
            await owner_exit.stop()
