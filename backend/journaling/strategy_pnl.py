"""Journal-backed per-strategy P&L for the Strategies page and dock."""

from __future__ import annotations

from datetime import timedelta

from backend.journaling.periods import day_bounds_utc
from backend.journaling.strategy_journal import StrategyJournal, load_trades
from backend.journaling.strategy_replay import ZERO, local_day


def _sum(values):
    values = list(values)
    return None if any(value is None for value in values) else sum(values, ZERO)


def strategy_pnl(strategy_id: str, environment: str, *, session_factory=None, now=None, open_costs=None) -> dict:
    journal = StrategyJournal(session_factory)
    now = now or journal.clock()
    with journal.session_factory() as db:
        trades, _ = load_trades(
            db, environment=environment, strategy_id=strategy_id, cutoff=now, open_costs=open_costs,
        )
        outcomes = [trade["pnl"] for trade in trades]
        active = [trade["pnl"] for trade in trades if trade["status"] in {"open", "unreconciled"}]
        total = _sum(outcome["gross"] for outcome in outcomes)
        realized = _sum(outcome["realized"] for outcome in outcomes)
        unrealized = _sum(outcome["unrealized"] for outcome in active) if active else ZERO
        charges = _sum(outcome["charges"] for outcome in outcomes)
        net = _sum(outcome["net"] for outcome in outcomes)
        if active:
            # Overnight positions: today is the change from the prior IST close,
            # matching the platform get_strategy_pnl contract.
            day_start, _ = day_bounds_utc(local_day(now))
            prior_trades, _ = load_trades(
                db, environment=environment, strategy_id=strategy_id,
                cutoff=day_start - timedelta(microseconds=1), historical=True,
            )
            prior_gross = _sum(trade["pnl"]["gross"] for trade in prior_trades)
            today = None if total is None or prior_gross is None else total - prior_gross
        else:
            today = _sum(outcome["day"]["gross"] for outcome in outcomes)
    active_as_of = [outcome["as_of"] for outcome in active]
    if active:
        as_of = None if any(value is None for value in active_as_of) else min(active_as_of)
    else:
        as_of = max((outcome["as_of"] for outcome in outcomes if outcome["as_of"] is not None), default=None)
    return {
        "today": today, "total": total, "realized": realized, "unrealized": unrealized,
        "as_of": as_of, "charges": charges, "net": net,
    }
