"""Persist alert-only transitions independently of execution and readiness."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, update

from backend.platform import owner_alerts
from backend.platform.models import LIVE_SETTINGS_SINGLETON_ID, PlatformLiveSetting
from backend.platform.settings import platform_session_factory
from backend.platform.status import platform_account_scope
from backend.strategies.daily_loss import account_day_pnl_inr, account_loss_policy

logger = logging.getLogger(__name__)


def _claim(factory):
    policy = account_loss_policy(factory)
    if policy.mode != "alert_only":
        return None
    account = platform_account_scope(factory)
    pnl = account_day_pnl_inr(account_id=account, session_factory=factory) if account else None
    state = policy.risk_view(pnl)["state"]
    now = datetime.now(timezone.utc)
    table = PlatformLiveSetting
    # At most one process owns a transition. A crashed sender leaves a short
    # lease, never a successful delivery marker. No lock spans the network call.
    claim = update(table).where(
        table.settings_id == LIVE_SETTINGS_SINGLETON_ID,
        table.account_daily_loss_mode == policy.mode,
        table.account_daily_loss_cap_inr == policy.cap,
        table.loss_alert_state.is_distinct_from(state),
        or_(table.loss_alert_claimed_at.is_(None), table.loss_alert_claimed_at < now - timedelta(minutes=1)),
    )
    if state == "ok":
        claim = claim.where(table.loss_alert_state.is_not(None))
    with factory() as db:
        if db.execute(claim.values(loss_alert_claimed_at=now)).rowcount != 1:
            return None
        db.commit()
    return now, state, policy.cap, pnl


def _delivered(factory, claimed_at, state):
    with factory() as db:
        db.execute(update(PlatformLiveSetting).where(
            PlatformLiveSetting.settings_id == LIVE_SETTINGS_SINGLETON_ID,
            PlatformLiveSetting.loss_alert_claimed_at == claimed_at,
        ).values(loss_alert_state=state, loss_alert_claimed_at=None))
        db.commit()


async def monitor_account_loss(session_factory=None):
    """Retry unsuccessful transitions after lease expiry, including after restart."""
    factory = platform_session_factory(session_factory)
    claim = await asyncio.to_thread(_claim, factory)
    if claim is None:
        return
    claimed_at, state, cap, pnl = claim
    title = {
        "breached": "Account daily loss threshold reached",
        "pnl_unavailable": "Account day P&L unavailable",
        "ok": "Account day P&L recovered",
    }[state]
    amount = "unavailable" if pnl is None else f"INR {pnl:.2f}"
    # Persistent deduplication replaces the in-memory cooldown for this stream.
    await owner_alerts._send(
        f"Day P&L {amount}. Loss threshold INR {cap:.2f}. Alert only. New exposure remains subject to other controls.",
        title=title,
        tags=["white_check_mark" if state == "ok" else "warning"],
    )
    await asyncio.to_thread(_delivered, factory, claimed_at, state)


async def monitor_loop(interval):
    while True:
        try:
            await monitor_account_loss()
        except Exception as exc:
            logger.warning("Account loss alert monitor failed (%s)", type(exc).__name__)
        await asyncio.sleep(interval)
