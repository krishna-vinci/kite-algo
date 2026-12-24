"""Read-only owner screens: the Kite portfolio and one row per strategy.

The web app's Home, Portfolio and Strategies pages each need several facts at
once. Serving them here means one request per page instead of several per
strategy, and one shared Kite read however many tabs are open.

Nothing in this module writes to the database or places a broker order.
"""

from __future__ import annotations

import logging
import threading
import time as clock
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from sqlalchemy import bindparam, func, select, text

from backend.broker_api.core.timestamps import parse_kite_timestamp
from backend.strategies import daily_loss
from backend.strategies.attribution import SqlAttributionStore
from backend.strategies.attribution_models import (
    StrategyPlanOptionRun,
    StrategyPositionProjection,
    StrategyProjectionState,
    StrategyRunBinding,
    StrategyScheduleOccurrence,
)
from backend.strategies.models import (
    HostedExecutionRequest,
    HostedStrategy,
    HostedStrategySchedule,
    StrategyJob,
    StrategyJobLog,
)

logger = logging.getLogger(__name__)


#: How long one Kite read is shared between callers.
PORTFOLIO_TTL_SECONDS = 10.0

#: Delivery shares are one security on both exchanges: Kite may list a share
#: bought on NSE under BSE, so ownership is matched by symbol across the two.
_EQUITY_EXCHANGES = {"NSE", "BSE"}


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime) and value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat() if isinstance(value, datetime) else str(value)


def _broker_time(value: Any) -> Optional[str]:
    return _iso(parse_kite_timestamp(value))


def _number(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------------------
# Portfolio
# ---------------------------------------------------------------------------


def _coordinate(exchange: Any, symbol: Any, product: Any) -> tuple:
    product = str(product or "").upper()
    exchange = str(exchange or "").upper()
    if product == "CNC" and exchange in _EQUITY_EXCHANGES:
        exchange = "NSE/BSE"
    return exchange, str(symbol or "").upper(), product


def _live_ownership(session: Any, account_id: str) -> Dict[tuple, List[Dict[str, Any]]]:
    """What each strategy's own book holds, by symbol and product."""
    rows = session.execute(
        select(StrategyPositionProjection, HostedStrategy.name)
        .outerjoin(HostedStrategy, HostedStrategy.id == StrategyPositionProjection.strategy_id)
        .where(
            StrategyPositionProjection.account_id == account_id,
            StrategyPositionProjection.execution_environment == "live",
            StrategyPositionProjection.net_quantity != 0,
        )
        .order_by(StrategyPositionProjection.strategy_id)
    ).all()
    owned: Dict[tuple, List[Dict[str, Any]]] = defaultdict(list)
    for row, name in rows:
        owned[_coordinate(row.exchange, row.tradingsymbol, row.product)].append(
            {
                "strategy_id": str(row.strategy_id),
                "name": str(name or row.strategy_id),
                "quantity": int(row.net_quantity),
            }
        )
    return owned


def _take(owners: List[Dict[str, Any]], quantity: int) -> List[Dict[str, Any]]:
    """Assign up to ``quantity`` of the strategies' unassigned units to one row.

    The owner lists are consumed, so shares already shown against today's
    position are not shown a second time against the holding.
    """
    taken: List[Dict[str, Any]] = []
    left = abs(quantity)
    for owner in owners:
        same_side = (owner["quantity"] > 0) == (quantity > 0)
        if not left or not owner["quantity"] or not same_side:
            continue
        units = min(left, abs(owner["quantity"]))
        sign = 1 if quantity > 0 else -1
        taken.append({**owner, "quantity": units * sign})
        owner["quantity"] -= units * sign
        left -= units
    return taken


def build_portfolio(kite: Any, *, account_id: str, session_factory: Callable[[], Any]) -> Dict[str, Any]:
    """Funds, holdings, positions and today's orders, with who owns each row."""
    from backend.broker_api.account.portfolio_snapshot import build_portfolio_snapshot
    from backend.broker_api.mutual_funds.snapshot import mutual_fund_cache

    snapshot = build_portfolio_snapshot(kite, account_id)
    orders = list(kite.orders() or [])
    store = SqlAttributionStore(session_factory)
    with session_factory() as session:
        owned = _live_ownership(session, account_id)
        order_runs, _anomalies = store.resolve_owned_orders(account_id=account_id, db=session)
        strategies = {
            str(run): {"strategy_id": str(strategy_id), "name": str(name or strategy_id)}
            for run, strategy_id, name in session.execute(
                select(StrategyRunBinding.strategy_run_id, StrategyRunBinding.strategy_id, HostedStrategy.name)
                .outerjoin(HostedStrategy, HostedStrategy.id == StrategyRunBinding.strategy_id)
                .where(StrategyRunBinding.account_id == account_id)
            )
        }

    positions = []
    for row in snapshot["net_positions"]:
        quantity = int(row["quantity"] or 0)
        owners = owned.get(_coordinate(row["exchange"], row["tradingsymbol"], row["product"]), [])
        taken = _take(owners, quantity)
        positions.append(
            {
                "symbol": row["tradingsymbol"],
                "exchange": row["exchange"],
                "product": row["product"],
                "quantity": quantity,
                "average_price": _number(row["average_price"]),
                "last_price": _number(row["last_price"]),
                "pnl": _number(row["pnl"]),
                # Kite's ``m2m`` is the position's P&L for today (marked from the previous close).
                "day_pnl": _number(row.get("m2m")),
                "bought_today": int(row["day_buy_quantity"] or 0),
                "sold_today": int(row["day_sell_quantity"] or 0),
                "strategies": taken,
            }
        )

    holdings = []
    for row in snapshot["holdings"]:
        # ``t1_quantity`` is bought but not yet delivered; the owner holds both.
        quantity = int(row["quantity"] or 0) + int(row["t1_quantity"] or 0)
        owners = owned.get(_coordinate(row["exchange"], row["tradingsymbol"], "CNC"), [])
        last_price = _number(row["last_price"])
        close_price = _number(row["close_price"])
        holdings.append(
            {
                "symbol": row["tradingsymbol"],
                "exchange": row["exchange"],
                "quantity": quantity,
                "unsettled_quantity": int(row["t1_quantity"] or 0),
                "average_price": _number(row["average_price"]),
                "last_price": last_price,
                "value": round(quantity * last_price, 2),
                "pnl": _number(row["pnl"]),
                "day_change": round(quantity * (last_price - close_price), 2) if close_price else 0.0,
                "day_change_percent": _number(row["day_change_percentage"]),
                "strategies": _take(owners, quantity),
            }
        )

    equity = dict((snapshot["funds"] or {}).get("equity") or {})
    available = dict(equity.get("available") or {})
    return {
        "as_of": snapshot["retrieved_at"],
        "stale": False,
        "funds": {
            "available": _number(available.get("live_balance")),
            "opening": _number(available.get("opening_balance")),
            "collateral": _number(available.get("collateral")),
            "used": _number(dict(equity.get("utilised") or {}).get("debits")),
        },
        "holdings": sorted(holdings, key=lambda item: -item["value"]),
        "mutual_funds": mutual_fund_cache.read(kite, account_id),
        "positions": positions,
        "orders": sorted(
            (
                {
                    "order_id": str(row.get("order_id")),
                    "placed_at": _broker_time(row.get("order_timestamp")),
                    "symbol": row.get("tradingsymbol"),
                    "exchange": row.get("exchange"),
                    "product": row.get("product"),
                    "side": row.get("transaction_type"),
                    "order_type": row.get("order_type"),
                    "quantity": int(row.get("quantity") or 0),
                    "filled_quantity": int(row.get("filled_quantity") or 0),
                    "average_price": _number(row.get("average_price")),
                    "price": _number(row.get("price")),
                    "trigger_price": _number(row.get("trigger_price")),
                    "status": row.get("status"),
                    "message": row.get("status_message"),
                    "strategy": strategies.get(order_runs.get(str(row.get("order_id")), "")),
                }
                for row in orders
            ),
            key=lambda item: item["placed_at"] or "",
            reverse=True,
        ),
    }


class PortfolioCache:
    """One shared Kite read. If Kite fails, the last good answer is returned as stale."""

    def __init__(self, ttl_seconds: float = PORTFOLIO_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._account: Optional[str] = None
        self._value: Optional[Dict[str, Any]] = None
        self._tried_at = float("-inf")

    def peek_holdings(self, account_id: str) -> Optional[Dict[str, Any]]:
        """Read only cached equity holdings without initiating or waiting on a Kite read."""
        if not account_id or not self._lock.acquire(blocking=False):
            return None
        try:
            if self._account != account_id or self._value is None:
                return None
            return {
                "as_of": self._value["as_of"],
                "stale": self._value["stale"],
                "holdings": [
                    {key: row[key] for key in ("exchange", "symbol", "quantity")}
                    for row in self._value["holdings"]
                ],
            }
        finally:
            self._lock.release()

    def read(self, account_id: str, build: Callable[[], Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        with self._lock:
            if self._account != account_id:
                self._account, self._value, self._tried_at = account_id, None, float("-inf")
            if clock.monotonic() - self._tried_at < self._ttl:
                return self._value
            try:
                self._value = build()
            except Exception:  # noqa: BLE001 - an unreachable broker is reported, not raised
                logger.warning("portfolio could not be read from Kite", exc_info=True)
                if self._value is not None:
                    self._value = {**self._value, "stale": True}
            self._tried_at = clock.monotonic()
            return self._value


portfolio_cache = PortfolioCache()


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------


def _latest_per_strategy(session: Any, model: Any, order_column: Any, ids: Sequence[str]) -> Dict[str, Any]:
    ranked = (
        select(
            model,
            func.row_number()
            .over(partition_by=model.strategy_id, order_by=order_column.desc())
            .label("position"),
        )
        .where(model.strategy_id.in_(ids))
        .subquery()
    )
    key = list(model.__table__.primary_key.columns)[0].name
    rows = session.execute(
        select(model).join(ranked, getattr(model, key) == ranked.c[key]).where(ranked.c.position == 1)
    ).scalars()
    return {str(row.strategy_id): row for row in rows}


def _last_log_lines(session: Any, job_ids: Iterable[str]) -> Dict[str, str]:
    """The last non-empty line each run printed. Stored logs are already redacted."""
    ids = list(job_ids)
    if not ids:
        return {}
    newest = (
        select(StrategyJobLog.job_id, func.max(StrategyJobLog.id).label("id"))
        .where(StrategyJobLog.job_id.in_(ids))
        .group_by(StrategyJobLog.job_id)
        .subquery()
    )
    lines: Dict[str, str] = {}
    for job_id, content in session.execute(
        select(StrategyJobLog.job_id, StrategyJobLog.content).join(newest, StrategyJobLog.id == newest.c.id)
    ):
        kept = [line.strip() for line in str(content or "").splitlines() if line.strip()]
        if kept:
            lines[str(job_id)] = kept[-1][:300]
    return lines


def _job_view(job: Any, lines: Mapping[str, str]) -> Dict[str, Any]:
    return {
        "job_id": str(job.id),
        "strategy_id": str(job.strategy_id),
        "status": str(job.status),
        "execution_mode": str(job.execution_mode),
        "scheduled": bool(job.occurrence_key) and not str(job.occurrence_key).startswith("manual:"),
        "occurrence_key": job.occurrence_key,
        "replacement_blocked": bool(job.recovery_required_at and not job.reconciled_at),
        "started_at": _iso(job.created_at),
        "finished_at": _iso(job.completion_at),
        "last_line": lines.get(str(job.id)),
    }


def trade_results(fills: Iterable[daily_loss.FillFact], *, rounded=True) -> Dict[str, Any]:
    """Average-cost result over a strategy's own fills, before charges."""
    quantity: Dict[tuple, int] = defaultdict(int)
    average: Dict[tuple, float] = defaultdict(float)
    realized = 0.0
    count = 0
    for fill in sorted(fills, key=lambda item: (item.effective_at, not (item.quantity_adjustment or item.conversion), item.order_id)):
        key = (fill.instrument_token, fill.product)
        held, delta = quantity[key], fill.signed_quantity
        if fill.conversion:
            quantity[key], average[key] = daily_loss.conversion_cost(held, average[key], fill)
            continue
        if fill.quantity_adjustment:
            if held > 0:
                average[key] = daily_loss.adjusted_average(held, average[key], delta)
                quantity[key] = held + delta
            continue
        count += 1
        if held == 0 or (held > 0) == (delta > 0):
            total = abs(held) + abs(delta)
            average[key] = (abs(held) * average[key] + abs(delta) * fill.price) / total if total else 0.0
        else:
            closed = min(abs(held), abs(delta))
            realized += (fill.price - average[key]) * closed * (1 if held > 0 else -1)
            if abs(delta) > abs(held):
                average[key] = fill.price
        quantity[key] = held + delta
    return {
        "fills": count,
        "realized_pnl": round(realized, 2),
        "open": {key: (held, round(average[key], 4) if rounded else average[key]) for key, held in quantity.items() if held},
    }


def strategy_fills(
    session_factory: Callable[[], Any], strategy: Any, *, environment: str | None = None,
) -> List[daily_loss.FillFact]:
    """The fills the strategy's own book is built from, in its configured mode."""
    account = str(strategy.default_account_scope)
    environment = environment or str(strategy.default_execution_mode)
    store = SqlAttributionStore(session_factory)
    with session_factory() as session:
        runs = store.bound_run_ids(
            account_id=account, strategy_id=str(strategy.id), execution_environment=environment, db=session
        )
        if not runs:
            return []
        if environment != "live":
            return daily_loss._paper_fills(session, account_scope=account, bound_run_ids=runs, strategy_id=str(strategy.id))
        orders, _anomalies = store.resolve_owned_orders(account_id=account, db=session)
        return daily_loss._live_fills(
            session, account_id=account, bound_run_ids=runs, owned_orders=orders, strategy_id=str(strategy.id)
        )


def _results_or_none(session_factory: Callable[[], Any], strategy: Any) -> Optional[Dict[str, Any]]:
    try:
        return trade_results(strategy_fills(session_factory, strategy))
    except Exception:  # noqa: BLE001 - an unreadable result is shown as unknown
        logger.warning("results could not be read for %s", strategy.id, exc_info=True)
        return None


def _option_attention(session: Any, ids: Sequence[str]) -> Dict[str, int]:
    """Option runs the owner must act on. Read only for strategies that have any."""
    from backend.options.execution.repair import REPAIRABLE_RUN_STATUSES

    edges = session.execute(
        select(StrategyPlanOptionRun.strategy_id, StrategyPlanOptionRun.option_run_id)
        .where(StrategyPlanOptionRun.strategy_id.in_(ids))
        .distinct()
    ).all()
    if not edges:
        return {}
    statuses = dict(
        session.execute(
            text(
                "SELECT strategy_run_id, status FROM public.option_run_states WHERE strategy_run_id IN :ids"
            ).bindparams(bindparam("ids", expanding=True)),
            {"ids": [str(run) for _strategy, run in edges]},
        ).all()
    )
    needs_owner = {str(getattr(value, "value", value)) for value in REPAIRABLE_RUN_STATUSES} | {"cleanup_required"}
    counts: Dict[str, int] = defaultdict(int)
    for strategy_id, run in edges:
        if statuses.get(str(run)) in needs_owner:
            counts[str(strategy_id)] += 1
    return counts


def pending_practice_books(session, ids):
    state = StrategyProjectionState
    return set(session.execute(
        select(state.strategy_id, state.account_id).where(
            state.strategy_id.in_(ids), state.execution_environment == "paper",
            state.last_rebuild_at.is_(None),
        )
    ))


def strategies_overview(
    owner: str,
    *,
    session_factory: Callable[[], Any],
    next_run: Callable[[Any], Optional[datetime]],
    recent_limit: int = 20,
) -> Dict[str, Any]:
    """One row per strategy plus the latest runs across all of them."""
    with session_factory() as session:
        strategies = list(
            session.execute(
                select(HostedStrategy)
                .where(HostedStrategy.owner_id == owner)
                .order_by(HostedStrategy.created_at.desc())
            ).scalars()
        )
        ids = [str(row.id) for row in strategies]
        if not ids:
            return {"strategies": [], "recent_runs": []}
        latest_jobs = _latest_per_strategy(session, StrategyJob, StrategyJob.created_at, ids)
        recent = list(
            session.execute(
                select(StrategyJob)
                .where(StrategyJob.strategy_id.in_(ids))
                .order_by(StrategyJob.created_at.desc())
                .limit(recent_limit)
            ).scalars()
        )
        lines = _last_log_lines(
            session, {str(job.id) for job in [*latest_jobs.values(), *recent]}
        )
        schedules = {
            str(row.strategy_id): row
            for row in session.execute(
                select(HostedStrategySchedule).where(HostedStrategySchedule.strategy_id.in_(ids))
            ).scalars()
        }
        occurrences = _latest_per_strategy(
            session, StrategyScheduleOccurrence, StrategyScheduleOccurrence.due_at, ids
        )
        requests = _latest_per_strategy(session, HostedExecutionRequest, HostedExecutionRequest.created_at, ids)
        waiting: Dict[str, Dict[str, int]] = defaultdict(dict)
        for strategy_id, status, count in session.execute(
            select(HostedExecutionRequest.strategy_id, HostedExecutionRequest.status, func.count())
            .where(
                HostedExecutionRequest.strategy_id.in_(ids),
                HostedExecutionRequest.status.in_(("awaiting_approval", "dispatch_unresolved")),
            )
            .group_by(HostedExecutionRequest.strategy_id, HostedExecutionRequest.status)
        ):
            waiting[str(strategy_id)][str(status)] = int(count)
        option_attention = _option_attention(session, ids)
        pending = pending_practice_books(session, ids)
        book: Dict[tuple, List[Any]] = defaultdict(list)
        for row in session.execute(
            select(StrategyPositionProjection).where(
                StrategyPositionProjection.strategy_id.in_(ids),
                StrategyPositionProjection.net_quantity != 0,
            )
        ).scalars():
            book[(str(row.strategy_id), str(row.execution_environment))].append(row)

    names = {str(row.id): str(row.name) for row in strategies}
    views = []
    for strategy in strategies:
        sid = str(strategy.id)
        schedule, request, missed = schedules.get(sid), requests.get(sid), occurrences.get(sid)
        job = latest_jobs.get(sid)
        updating = strategy.default_execution_mode == "paper" and (sid, strategy.default_account_scope) in pending
        results = _results_or_none(session_factory, strategy) if job is not None and not updating else None
        holding = book[(sid, str(strategy.default_execution_mode))]
        # Shares the broker squared off, or the owner adjusted by hand, leave fills
        # that no longer pair up. A result built from them would be wrong.
        held = {(int(row.instrument_token), str(row.product)): int(row.net_quantity) for row in holding}
        opened = (results or {}).get("open", {})
        paired = results is not None and {key: value[0] for key, value in opened.items()} == held
        following = (
            next_run(schedule) if schedule is not None and schedule.enabled
            and (schedule.schedule_kind != "interval" or schedule.manual_paused_at is None) else None
        )
        views.append(
            {
                "strategy_id": sid,
                "name": str(strategy.name),
                "description": strategy.description,
                "enabled": str(strategy.status) == "active",
                "mode": str(strategy.default_execution_mode),
                "approval": str(strategy.authorization_mode or "approval_based"),
                "created_at": _iso(strategy.created_at),
                "last_run": _job_view(job, lines) if job is not None else None,
                "last_request": (
                    {
                        "status": str(request.status),
                        "refusal_code": request.refusal_code,
                        "at": _iso(request.created_at),
                        "job_id": request.job_id,
                    }
                    if request is not None
                    else None
                ),
                "awaiting_approval": waiting[sid].get("awaiting_approval", 0),
                "unresolved": waiting[sid].get("dispatch_unresolved", 0),
                "option_runs_needing_owner": option_attention.get(sid, 0),
                "schedule": (
                    {
                        "enabled": bool(schedule.enabled),
                        "paused": schedule.manual_paused_at is not None,
                        "kind": str(schedule.schedule_kind),
                        "at_time": str(schedule.at_time),
                        "window_end": schedule.window_end,
                        "interval_minutes": schedule.interval_minutes,
                        "exchange": schedule.exchange,
                        "next_run_at": _iso(following),
                        "last_occurrence": (
                            {
                                "due_at": _iso(missed.due_at),
                                "occurrence_key": missed.occurrence_key,
                                "status": str(missed.status),
                                "skip_reason": missed.skip_reason,
                            }
                            if missed is not None
                            else None
                        ),
                    }
                    if schedule is not None
                    else None
                ),
                "holdings_updating": updating,
                "holding": [
                    {
                        "symbol": str(row.tradingsymbol),
                        "exchange": str(row.exchange),
                        "product": str(row.product),
                        "quantity": int(row.net_quantity),
                        "problem": row.unresolved_reason,
                        "average_price": (
                            opened[(int(row.instrument_token), str(row.product))][1] if paired else None
                        ),
                    }
                    for row in holding
                ],
                "fills": results["fills"] if results else None,
                "realized_pnl": results["realized_pnl"] if paired else None,
            }
        )
    return {
        "strategies": views,
        "recent_runs": [{**_job_view(job, lines), "strategy_name": names[str(job.strategy_id)]} for job in recent],
    }


# Only interpret the rules of the reviewed NIFTY 500 example. A renamed setup
# still works, while an edited strategy cannot inherit an old explanation.
def _portfolio_reason(decision, held):
    from backend.strategies import portfolio_versions
    if not decision or decision.source_sha256 not in (portfolio_versions.ORIGINAL, portfolio_versions.MONTHLY):
        return None
    state = decision.next_state or {}
    target = state.get("target") or {}
    # A membership removal reuses old signals. A proposed target may also
    # differ from the actual book after a refusal or partial fill.
    if not target.get("month") or target.get("day") != decision.day:
        return None
    momentum, pullbacks = target["momentum"], target["pullback"]
    quantities = {key: momentum.get(key, 0) + pullbacks.get(key, 0) for key in target["tokens"]}
    if quantities != held:
        return None
    return {
        "day": target["day"],
        "breadth": target["breadth"],
        "momentum_fraction": target["exposure"],
        "trend_sessions": 200 if state["before"].get("exposure") == 1 else 150,
        "ranks": {key: i for i, key in enumerate(target["ranking"], 1) if key in momentum},
        "pullbacks": list(pullbacks),
    }


def practice_holdings(db, strategy):
    """Only completed cash-session candles can stand in for a live quote."""
    scope = dict(owner=strategy.owner_id, sid=strategy.id, account=strategy.default_account_scope)
    rows = db.execute(text("""
        SELECT p.exchange || ':' || p.tradingsymbol AS key, p.instrument_token, p.net_quantity,
               p.product, bar.close, bar.session_date
        FROM public.strategy_position_projection p
        LEFT JOIN LATERAL (
            SELECT c.close, s.session_date
            FROM public.historical_candles c
            JOIN public.exchange_calendar_sessions s
              ON s.exchange=p.exchange AND s.segment='CM'
             AND s.session_date=CAST(c.ts AT TIME ZONE 'Asia/Kolkata' AS date)
             AND s.calendar_version=(SELECT max(calendar_version)
                 FROM public.exchange_calendar_source_documents WHERE exchange=p.exchange AND segment='CM')
            WHERE c.instrument_token=p.instrument_token AND c.interval='day' AND c.close>0
              AND c.ts BETWEEN now() - interval '30 days' AND now()
              AND s.verified AND s.session_type IN ('REGULAR','SPECIAL')
              AND c.updated_at BETWEEN
                  ((s.session_date + s.closes_at) AT TIME ZONE 'Asia/Kolkata') + interval '15 minutes' AND now()
            ORDER BY c.ts DESC LIMIT 1
        ) bar ON true
        WHERE p.strategy_id=:sid AND p.account_id=:account AND p.execution_environment='paper'
          AND p.net_quantity<>0 AND p.identity_kind='canonical' AND p.unresolved_reason IS NULL
    """), scope).mappings().all()
    decision = db.execute(text("""
        SELECT d.next_state, v.source_sha256,
               CAST(CAST(d.decision_time AT TIME ZONE 'Asia/Kolkata' AS date) AS text) AS day
        FROM public.hosted_session_decisions d
        JOIN public.hosted_strategy_versions v ON v.strategy_id=d.strategy_id AND v.id=d.version_id
        WHERE d.strategy_id=:sid AND d.owner_id=:owner AND d.account_id=:account
          AND d.execution_environment='paper' AND d.status IN ('delivered','noop')
        ORDER BY d.revision DESC LIMIT 1
    """), scope).mappings().first()
    return {
        "marks": {r.key: {"token": r.instrument_token, "close": r.close, "day": r.session_date} for r in rows},
        "reason": _portfolio_reason(decision, {r.key: r.net_quantity for r in rows if r.product == "CNC"}),
    }


def strategy_trades(session_factory: Callable[[], Any], strategy: Any) -> List[Dict[str, Any]]:
    """The strategy's own fills, newest first."""
    fills = [fill for fill in strategy_fills(session_factory, strategy) if not fill.conversion]
    symbols: Dict[int, tuple] = {}
    if fills:
        with session_factory() as session:
            symbols = {
                int(token): (symbol, exchange)
                for token, symbol, exchange in session.execute(
                    text(
                        "SELECT instrument_token, tradingsymbol, exchange FROM public.kite_instruments"
                        " WHERE instrument_token IN :tokens"
                    ).bindparams(bindparam("tokens", expanding=True)),
                    {"tokens": sorted({fill.instrument_token for fill in fills})},
                )
            }
    trades = []
    for fill in fills:
        symbol, exchange = symbols.get(fill.instrument_token, (None, None))
        trades.append(
            {
                "order_id": fill.order_id,
                "at": _iso(fill.effective_at),
                "symbol": symbol,
                "exchange": exchange,
                "product": fill.product,
                "side": "BUY" if fill.signed_quantity > 0 else "SELL",
                "quantity": abs(fill.signed_quantity),
                "price": fill.price,
            }
        )
    return sorted(trades, key=lambda item: item["at"], reverse=True)


__all__ = [
    "PortfolioCache",
    "build_portfolio",
    "portfolio_cache",
    "strategies_overview",
    "strategy_trades",
    "trade_results",
]
