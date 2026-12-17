"""Independent, coalesced setup monitoring. No broker writes outside the reducer."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import select, text, update

from backend.execution.reduction.models import ReductionAuthority, ReductionTarget
from backend.platform.owner_alerts import alert_owner, alert_owner_nowait
from .attribution_models import StrategyRunBinding
from .models import HostedExecutionGrant, SetupLossBreach, StrategyJob
from .setup_loss import KEY, _authority, _risk_day, observe, read_book

logger = logging.getLogger(__name__)


def _scopes(factory):
    with factory() as db:
        grants = db.scalars(select(HostedExecutionGrant).where(
            HostedExecutionGrant.execution_environment == "live", HostedExecutionGrant.status == "active",
        ))
        scopes = {(g.account_id, g.strategy_id) for g in grants if KEY in g.policy_snapshot}
        scopes.update(db.execute(select(SetupLossBreach.account_id, SetupLossBreach.strategy_id).where(
            SetupLossBreach.resolved_at.is_(None),
        )).all())
        return scopes


def _in_session(now):
    from .daily_loss import IST, session_date
    from .market_session import verified_session_window

    window = verified_session_window("NSE", session_date(now))
    return window and window[0] <= now.astimezone(IST).time() < window[1]


def _unresolved_stops(factory):
    with factory() as db:
        return db.execute(select(SetupLossBreach.strategy_id, SetupLossBreach.operation_id).where(
            SetupLossBreach.resolved_at.is_(None),
        )).all()


def _record(factory, operation, **fields):
    with factory() as db:
        db.execute(update(SetupLossBreach).where(SetupLossBreach.operation_id == operation).values(**fields))
        db.commit()


def _targets(factory, account, strategy, stop, now):
    """One attributable setup only. Never dismantle an option structure or a hedge."""
    with factory() as db:
        from .execution_authorization import ExecutionAuthorizationService

        ExecutionAuthorizationService(factory).lock_strategy(db, strategy)
        day = _risk_day(db, account, now)
        breach = db.scalar(select(SetupLossBreach).where(
            SetupLossBreach.account_id == account, SetupLossBreach.strategy_id == strategy,
            SetupLossBreach.operation_id == stop.operation,
        ))
        if not breach:
            raise ValueError("Unknown stop")
        _, quantities = read_book(db, factory, account, strategy, now)
        mis = {token: qty for (token, product), qty in quantities.items() if product == "MIS"}
        if not mis:
            return []
        if day != breach.risk_day:
            raise ValueError("Earlier unresolved stop requires review")
        grant = db.get(HostedExecutionGrant, breach.grant_id)
        _authority(db, factory, grant, now)
        run = db.scalar(select(StrategyJob.run_id).join(
            StrategyRunBinding, StrategyRunBinding.strategy_run_id == StrategyJob.run_id
        ).where(
            StrategyJob.owner_id == grant.owner_id, StrategyJob.strategy_id == strategy,
            StrategyJob.execution_mode == "live", StrategyJob.account_scope == account,
            StrategyJob.version_id == grant.version_id, StrategyJob.handoff_at >= grant.issued_at,
            StrategyRunBinding.owner_id == grant.owner_id, StrategyRunBinding.account_id == account,
            StrategyRunBinding.strategy_id == strategy, StrategyRunBinding.execution_environment == "live",
        ).order_by(StrategyJob.handoff_at.desc(), StrategyJob.id.desc()).limit(1))
        if not run:
            raise ValueError("No verified grant run")
        rows = db.execute(text("""
            SELECT p.*, i.instrument_type FROM public.strategy_position_projection p
            LEFT JOIN public.instrument_catalog_records i ON CAST(i.instrument_id AS text) = p.identity_key
            WHERE p.strategy_id=:strategy AND p.account_id=:account
              AND p.execution_environment='live' AND p.net_quantity <> 0
        """), {"strategy": strategy, "account": account}).mappings().all()
        return _verified_targets(account, strategy, run, rows, mis)


def _verified_targets(account, strategy, run, rows, mis):
    if (any(r["instrument_type"] not in ("EQ", "FUT") for r in rows)
            or {r["instrument_token"]: r["net_quantity"] for r in rows if r["product"] == "MIS"} != mis
            or (len(rows) > 1 and any(r["instrument_type"] == "FUT" for r in rows))):
        raise ValueError("Unknown or hedged book")
    return [
        ReductionTarget(account, r["exchange"], r["tradingsymbol"], r["instrument_token"],
                        "MIS", None, strategy, run, "BUY" if r["net_quantity"] < 0 else "SELL")
        for r in rows if r["product"] == "MIS"
    ]


async def reconcile_stop(factory, executor, account, strategy, stop, clock):
    """Resolve the scoped MIS obligation after reconciliation."""
    from backend.api.services.interval_protection import _orders_pending

    scope = dict(account_id=account, strategy_id=strategy, execution_environment="live")
    if await asyncio.to_thread(_orders_pending, factory, scope):
        return False
    targets = await asyncio.to_thread(_targets, factory, account, strategy, stop, clock())
    if not targets:
        attempts = await asyncio.to_thread(executor.store.owner_attempts, stop.operation, KEY)
        if any(not op["accounting_complete"] for op in attempts):
            return False
        if not stop.resolved:
            await asyncio.to_thread(_record, factory, stop.operation, resolved_at=clock())
        return True
    if stop.resolved:
        await asyncio.to_thread(_record, factory, stop.operation, resolved_at=None)
    authority = ReductionAuthority(KEY, stop.operation, stop.operation, "host:protection", "Setup daily loss stop")
    # Re-read the grant, inventory and pending work on the next pass. A
    # reducer result alone is never a flatness certificate.
    await executor.reduce(targets[0], authority)
    return False


class SetupLossMonitor:
    def __init__(self, factory, executor, ticks, clock=lambda: datetime.now(timezone.utc)):
        self.factory = factory
        self.executor = executor
        self.ticks = ticks
        self.clock = clock
        self.wakeup = asyncio.Event()
        self.enabled = False

    def wake(self, *_):
        if self.enabled:
            self.wakeup.set()

    async def scan(self):
        scopes = await asyncio.to_thread(_scopes, self.factory)
        if not scopes:
            self.enabled = False
            return
        try:
            self.enabled = bool(await asyncio.to_thread(_in_session, self.clock()))
        except Exception as exc:
            self.enabled = False
            logger.warning("Setup stop session evidence unavailable (%s)", type(exc).__name__)
        if not self.enabled:
            for strategy, operation in await asyncio.to_thread(_unresolved_stops, self.factory):
                alert_owner_nowait(
                    key=f"setup-stop-outside-session:{operation}", title="Setup stop pending outside a verified session",
                    message=f"Check current Kite positions and working orders for {strategy}. The setup's MIS close has not been reconciled.",
                )
            return
        for account, strategy in scopes:
            try:
                stop = await asyncio.to_thread(
                    observe, self.factory, account, strategy, self.clock(), ticks=self.ticks,
                )
                if not stop.operation:
                    continue
                settled = await reconcile_stop(self.factory, self.executor, account, strategy, stop, self.clock)
                if not stop.notified and await alert_owner(
                    key=f"setup-stop:{stop.operation}", title="Setup daily loss stop",
                    message=(f"New exposure blocked for {strategy}. "
                             + ("This setup's MIS reduction is reconciled. Check its other positions separately."
                                if settled else "Checking authorized MIS reductions.")),
                ):
                    await asyncio.to_thread(_record, self.factory, stop.operation, notified_at=self.clock())
                if not settled:
                    alert_owner_nowait(
                        key=f"setup-residual:{stop.operation}", title="Setup stop awaiting reconciliation",
                        message=f"Check open inventory and working orders for {strategy}.",
                    )
            except Exception as exc:
                logger.warning("Setup stop review unavailable (%s)", type(exc).__name__)
                alert_owner_nowait(
                    key=f"setup-stop-unverified:{strategy}", title="Setup loss evidence unavailable",
                    message=f"Verify setup {strategy}, its grant, reconciliation and any residual inventory.",
                )

    async def run(self):
        while True:
            self.wakeup.clear()
            try:
                await self.scan()
            except Exception as exc:
                logger.warning("Setup loss sweep failed (%s)", type(exc).__name__)
            await asyncio.sleep(1)
            try:
                await asyncio.wait_for(self.wakeup.wait(), timeout=4)
            except asyncio.TimeoutError:
                pass
