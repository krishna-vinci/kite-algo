"""Journal-backed per-strategy P&L for the Strategies page and dock."""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from backend.journaling.periods import day_bounds_utc
from backend.journaling.strategy_journal import StrategyJournal, load_trades
from backend.journaling.strategy_replay import ZERO, local_day


def sum_pnl(values):
    values = list(values)
    return None if any(value is None for value in values) else sum(values, ZERO)


def _prior_cutoff(now):
    day_start, _ = day_bounds_utc(local_day(now))
    return day_start - timedelta(microseconds=1)


def _is_active(trade):
    return trade["status"] in {"open", "unreconciled"}


def pnl_from_trades(trades, prior_trades):
    outcomes = [trade["pnl"] for trade in trades]
    active = [trade["pnl"] for trade in trades if _is_active(trade)]
    total = sum_pnl(outcome["gross"] for outcome in outcomes)
    if active:
        # The prior IST close is the basis for overnight day P&L.
        prior_gross = sum_pnl(trade["pnl"]["gross"] for trade in prior_trades)
        today = None if total is None or prior_gross is None else total - prior_gross
        as_of = None if any(outcome["as_of"] is None for outcome in active) else min(
            outcome["as_of"] for outcome in active
        )
    else:
        today = sum_pnl(outcome["day"]["gross"] for outcome in outcomes)
        as_of = max((outcome["as_of"] for outcome in outcomes if outcome["as_of"] is not None), default=None)
    return {
        "today": today, "total": total,
        "realized": sum_pnl(outcome["realized"] for outcome in outcomes),
        "unrealized": sum_pnl(outcome["unrealized"] for outcome in active),
        "as_of": as_of,
        "charges": sum_pnl(outcome["charges"] for outcome in outcomes),
        "net": sum_pnl(outcome["net"] for outcome in outcomes),
    }


def strategy_pnl(strategy_id: str, environment: str, *, session_factory=None, now=None, open_costs=None) -> dict:
    journal = StrategyJournal(session_factory)
    now = now or journal.clock()
    with journal.session_factory() as db:
        trades, _ = load_trades(
            db, environment=environment, strategy_id=strategy_id, cutoff=now, open_costs=open_costs,
            observations="latest",
        )
        prior = []
        if any(_is_active(trade) for trade in trades):
            prior, _ = load_trades(
                db, environment=environment, strategy_id=strategy_id,
                cutoff=_prior_cutoff(now), historical=True, observations="latest",
            )
    return pnl_from_trades(trades, prior)


def strategy_pnl_by_setup(db, *, owner, environment, now, idea_id=None, summary_only=False, open_costs_by_setup=None):
    """Setup summaries need the latest P&L, detailed trades also need the intratrade path."""
    current, _ = load_trades(
        db, environment=environment, owner=owner, idea_id=idea_id, cutoff=now,
        observations="latest" if summary_only else True, open_costs_by_setup=open_costs_by_setup,
    )
    trades = defaultdict(list)
    for trade in current:
        trades[trade["strategy_id"]].append(trade)
    prior = defaultdict(list)
    if any(_is_active(trade) for trade in current):
        rows, _ = load_trades(
            db, environment=environment, owner=owner, idea_id=idea_id,
            cutoff=_prior_cutoff(now), historical=True, observations="latest",
        )
        for trade in rows:
            prior[trade["strategy_id"]].append(trade)
    return {sid: (pnl_from_trades(rows, prior[sid]), rows) for sid, rows in trades.items()}
