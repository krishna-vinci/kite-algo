"""Shared per-strategy P&L with a fallback for unavailable journal reads."""

from contextvars import ContextVar
from datetime import datetime, timezone
from dataclasses import dataclass, field
import logging

from sqlalchemy import select

from backend.journaling.strategy_pnl import pnl_from_trades, strategy_pnl, strategy_pnl_by_setup
from backend.options.protection.policy_edit import number
from backend.platform.owner_views import strategy_fills, trade_results
from backend.strategies.attribution_models import StrategyPositionProjection
from backend.strategies.market_session import IST
from backend.strategies.models import HostedStrategy

logger = logging.getLogger(__name__)


@dataclass
class StrategyPnlContext:
    session_factory: object
    ticks: dict
    now: datetime
    averages: dict = field(default_factory=dict)
    summaries: dict = field(default_factory=dict)

    def preload(self, owner, modes):
        """Read the same owner-scoped journal snapshot as the strategy list once per mode."""
        for mode in modes:
            costs = {}
            try:
                with self.session_factory() as db:
                    summaries = strategy_pnl_by_setup(
                        db, owner=owner, environment=mode, now=self.now, summary_only=True,
                        open_costs_by_setup=costs,
                    )
            except Exception:
                # The existing single-setup reader can still recover unaffected rows.
                logger.warning("Could not batch strategy P&L for %s", mode, exc_info=True)
                continue
            empty = pnl_from_trades([], [])
            for sid, averages in costs.items():
                self.averages[sid, mode] = averages
                self.summaries[sid, mode] = summaries[sid][0] if sid in summaries else empty


# The overview supplies its session factory and one shared mark snapshot.
pnl_context = ContextVar("strategy_pnl_context", default=None)


def mark(ticks, token, field="last_price"):
    tick = ticks.get(token) or {}
    value = number(tick.get(field) if field == "last_price" else (tick.get("ohlc") or {}).get("close"))
    return value if value is not None and value > 0 else None


def _marked(positions, ticks, field):
    pnl = 0.0
    for (token, _), (quantity, average) in positions.items():
        value = mark(ticks, token, field)
        if value is None:
            return None
        pnl += quantity * (value - average)
    return pnl


def get_strategy_pnl(strategy_id, environment):
    """Return gross today/total and the realized/unrealized split in INR."""
    context = pnl_context.get()
    costs = {} if context is not None else None
    try:
        result = context.summaries.get((strategy_id, environment)) if context is not None else None
        if result is None:
            result = strategy_pnl(
                strategy_id, environment,
                session_factory=context.session_factory if context is not None else None,
                now=context.now if context is not None else None,
                open_costs=costs,
            )
            if context is not None:
                context.averages[(strategy_id, environment)] = costs
    except Exception:
        logger.warning("Journal P&L could not be read for strategy %s", strategy_id, exc_info=True)
        return _legacy_strategy_pnl(strategy_id, environment, context)
    return {key: result[key] for key in ("today", "total", "realized", "unrealized", "as_of")}


def _legacy_strategy_pnl(strategy_id, environment, context):
    if context is None:
        from backend.app.bootstrap import market_data_runtime
        from backend.app.database import SessionLocal

        factory, ticks, now = SessionLocal, getattr(market_data_runtime, "latest_ticks", {}), datetime.now(timezone.utc)
    else:
        factory, ticks, now = context.session_factory, context.ticks, context.now
    unavailable = dict(today=None, total=None, realized=None, unrealized=None, as_of=now)
    try:
        with factory() as db:
            strategy = db.get(HostedStrategy, strategy_id)
            if strategy is None:
                return unavailable
            holdings = db.execute(
                select(StrategyPositionProjection.instrument_token, StrategyPositionProjection.product,
                       StrategyPositionProjection.net_quantity)
                .where(StrategyPositionProjection.strategy_id == strategy_id,
                       StrategyPositionProjection.execution_environment == environment,
                       StrategyPositionProjection.net_quantity != 0)
            ).all()
        fills = strategy_fills(factory, strategy, environment=environment)
        result = trade_results(fills, rounded=False)
        if {key: value[0] for key, value in result["open"].items()} != {
            (token, product): quantity for token, product, quantity in holdings
        }:
            return unavailable
        if context is not None:
            context.averages[(strategy_id, environment)] = {
                key: round(value[1], 4) for key, value in result["open"].items()
            }
        today = now.astimezone(IST).date()
        prior = trade_results(
            (fill for fill in fills if fill.effective_at.astimezone(IST).date() < today),
            rounded=False,
        )
        unrealized = _marked(result["open"], ticks, "last_price")
        carried = _marked(prior["open"], ticks, "close")
        total = None if unrealized is None else round(result["realized_pnl"] + unrealized, 2)
        return {
            "today": None if total is None or carried is None else round(total - prior["realized_pnl"] - carried, 2),
            "total": total, "realized": result["realized_pnl"],
            "unrealized": None if unrealized is None else round(unrealized, 2), "as_of": now,
        }
    except Exception:
        logger.warning("P&L could not be read for strategy %s", strategy_id, exc_info=True)
        return unavailable
