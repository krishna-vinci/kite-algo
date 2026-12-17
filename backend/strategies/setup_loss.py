"""Opt-in setup day stop. Only reconciled live books can drive a reduction."""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, DecimalException

from sqlalchemy import select, text

from .attribution import SqlAttributionStore
from .attribution_models import AccountIngestState, StrategyPositionProjection, StrategyReconciliationState
from .daily_loss import IST, POSITIONS_FRESHNESS, session_date
from .execution_authorization import ExecutionAuthorizationService, setup_loss_stop_supported
from .models import HostedExecutionGrant, HostedStrategy, HostedStrategyVersion, SetupLossBreach

logger = logging.getLogger(__name__)
KEY = "setup_loss_stop"
ZERO = Decimal(0)


def _amount(value, *, positive=False):
    try:
        amount = Decimal(str(value))
    except (DecimalException, ValueError):
        raise ValueError("Invalid loss evidence") from None
    if not amount.is_finite() or amount < 0 or (positive and amount == 0):
        raise ValueError("Invalid loss evidence")
    return amount


def _fresh(at, now):
    return (at is not None and at.tzinfo is not None and session_date(at) == session_date(now)
            and at <= now and now - at <= POSITIONS_FRESHNESS)


def _fill_quantity(row, now):
    at = row["at"]
    if (not row["trade_id"] or not row["order_id"] or not isinstance(at, datetime) or at.utcoffset() is None
            or at > now or type(row["quantity"]) is not int or row["quantity"] <= 0
            or row["side"] not in ("BUY", "SELL")):
        raise ValueError("Unverified execution")
    return row["quantity"] if row["side"] == "BUY" else -row["quantity"]


def _required_positions(fills, adjustments, now):
    """Look up current evidence for carried quantities or today's cash flows."""
    day = session_date(now)
    opening = defaultdict(int)
    required = set()
    for row in fills:
        key = row["instrument_token"], row["product"]
        delta = _fill_quantity(row, now)
        if session_date(row["at"]) < day:
            opening[key] += delta
        else:
            required.add(key)
    for key, delta in adjustments:
        opening[key] += delta
    return required | {key for key, quantity in opening.items() if quantity}


def net_day_pnl(fills, *, now, positions, adjustments=()):
    """Value only this setup's quantities. Charge a partial order once.

    Positions are broker-reconciled marks and verified prior closes. Opening
    splits are in today's units. Signed trades include both buys and sells.
    """
    opening, net, orders = defaultdict(int), defaultdict(int), defaultdict(list)
    cash = ZERO
    seen = set()
    for row in fills:
        key = row["instrument_token"], row["product"]
        at = row["at"]
        if row["trade_id"] in seen:
            raise ValueError("Unverified execution")
        seen.add(row["trade_id"])
        delta = _fill_quantity(row, now)
        net[key] += delta
        if session_date(at) < session_date(now):
            opening[key] += delta
            continue
        position = positions[key]
        if position["at"] < at:
            raise ValueError("Fill newer than reconciliation")
        cash -= delta * _amount(row["price"], positive=True) * _amount(position["multiplier"], positive=True)
        orders[row["order_id"]].append(row)
    for key, delta in adjustments:
        opening[key] += delta
        net[key] += delta
    for key, qty in net.items():
        if not opening[key] and not qty and key not in positions:
            continue
        position = positions[key]
        if not _fresh(position["at"], now):
            raise ValueError("Stale position evidence")
        multiplier = _amount(position["multiplier"], positive=True)
        if opening[key]:
            cash -= opening[key] * _amount(position["adjusted_close"], positive=True) * multiplier
        if qty:
            cash += qty * _amount(position["mark"], positive=True) * multiplier
    for order in orders.values():
        booked = sum((_amount(f["charges"]) for f in order if f["charges_status"] == "reconciled"), ZERO)
        if any(f["charges_status"] != "reconciled" for f in order):
            # The stored cost contract covers the WHOLE order. A missing
            # estimate never degrades to an assumed free trade.
            estimates = [_amount(f["cost"]["total_charges"], positive=True) for f in order if f["cost"]]
            booked = max(booked, max(estimates))
        cash -= booked
    return cash, {key: qty for key, qty in net.items() if qty}


def _authority(db, factory, grant, now):
    auth = ExecutionAuthorizationService(factory)
    strategy = db.get(HostedStrategy, grant.strategy_id)
    version = db.get(HostedStrategyVersion, grant.version_id)
    if (strategy.owner_id != grant.owner_id or version.strategy_id != strategy.id
            or grant.policy_snapshot.get(KEY) != {"policy_version": 1, "exit_product": "MIS"}
            or "shared_options_funding" in grant.policy_snapshot):
        raise ValueError("Setup stop grant binding changed")
    current = auth.policy_snapshot(db, strategy)
    result = auth.evaluate(
        strategy_id=strategy.id, mode=strategy.authorization_mode, account_id=grant.account_id,
        environment="live", version_id=version.id, source_sha256=version.source_sha256,
        policy_hash=auth.policy_hash_for(current), grant_id=grant.grant_id, now=now, session=db,
    )
    if not result["authorized"] or current["admission"]["account_id"] != grant.account_id:
        raise ValueError("Setup stop authority unavailable")
    return _amount(current["admission"]["daily_loss_budget_inr"])


def _risk_day(db, account, now):
    from .market_session import verified_session_window

    day = session_date(now)
    window = verified_session_window("NSE", day)
    cursor = db.get(AccountIngestState, account)
    if (not window or not window[0] <= now.astimezone(IST).time() < window[1]
            or not cursor or cursor.status != "idle" or not _fresh(cursor.last_complete_ingest_at, now)
            or cursor.last_complete_ingest_at < datetime.combine(day, window[0], IST)):
        raise ValueError("Unverified trading session or account ingest")
    return day


def _position(row, reconciliation, now):
    """Only unit-multiplier Indian cash/equity derivatives are supported."""
    if (row["exchange"] not in {"NSE", "BSE", "NFO", "BFO"}
            or row["last_updated_source"] != "reconcile" or not _fresh(row["last_reconciled_at"], now)
            or reconciliation is None or reconciliation.divergence_class != "aligned"
            or not _fresh(reconciliation.last_checked_at, now)
            or reconciliation.residual_quantity
            or reconciliation.attributed_quantity + reconciliation.manual_quantity != row["net_quantity"]
            or reconciliation.broker_quantity != row["net_quantity"]):
        raise ValueError("Unreconciled position")
    result = {"at": row["last_reconciled_at"], "mark": row["last_price"], "multiplier": 1}
    # A raw close is insufficient. Verify its basis against the broker's
    # independently reported day MTM and the observed opening inventory.
    opening = row["net_quantity"] - row["buy_quantity"] + row["sell_quantity"]
    if opening and row["close_price"] is not None and row["m2m"] is not None:
        close = _amount(row["close_price"], positive=True)
        value = row["net_quantity"] * _amount(row["last_price"], positive=True) if row["net_quantity"] else ZERO
        gross = value - opening * close + _amount(row["sell_value"]) - _amount(row["buy_value"])
        if abs(gross - Decimal(str(row["m2m"]))) <= Decimal("0.01"):
            result["adjusted_close"] = close
    return result


def read_book(db, factory, account, strategy, now, *, ticks=None):
    from backend.journaling.repositories.strategy_trades import load_strategy_evidence
    from .corporate_actions import open_case

    store = SqlAttributionStore(factory)
    _, anomalies = store.resolve_owned_orders(account_id=account, db=db)
    if anomalies:
        raise ValueError("Ambiguous order attribution")
    [(scope, _, _, _, fills, _, changes)] = list(load_strategy_evidence(
        db, environment="live", cutoff=now, strategy_id=strategy,
    ))
    if scope != account:
        raise ValueError("Unexpected account")
    conversions, actions = changes[strategy]
    adjustments = []
    for fact in conversions:
        if session_date(fact.effective_at) >= session_date(now):
            raise ValueError("Intraday conversion basis unavailable")
        adjustments.append(((fact.instrument_token, fact.product), fact.signed_quantity))
    for action in actions:
        info = action["detail"]
        adjustments.append(((info["instrument_token"], "CNC"), info["quantity_delta"]))
    relevant = _required_positions(fills, adjustments, now)
    positions = {}
    for row in db.execute(text("""
        SELECT * FROM public.account_positions WHERE account_id=:account
    """), {"account": account}).mappings():
        key = row["instrument_token"], row["product"]
        if key not in relevant:
            continue
        if row["product"] == "CNC" and open_case(db, account, strategy, row["tradingsymbol"]):
            raise ValueError("Unresolved corporate action")
        aligned = db.get(StrategyReconciliationState, (account, key[0], row["exchange"], row["tradingsymbol"], key[1]))
        positions[key] = _position(row, aligned, now)
        if ticks:
            from backend.options.protection.live_metrics import _tick_time, _validated_price

            tick = ticks.get(key[0])
            mark = _validated_price(key[0], tick, now, 5)
            exchange_at = _tick_time(tick, "exchange_timestamp") if mark else None
            if exchange_at and exchange_at >= positions[key]["at"]:
                positions[key]["mark"] = mark
    net, quantities = net_day_pnl(fills, positions=positions, adjustments=adjustments, now=now)
    rows = db.scalars(select(StrategyPositionProjection).where(
        StrategyPositionProjection.account_id == account,
        StrategyPositionProjection.strategy_id == strategy,
        StrategyPositionProjection.execution_environment == "live",
        StrategyPositionProjection.net_quantity != 0,
    )).all()
    if (any(r.identity_kind != "canonical" or r.unresolved_reason for r in rows)
            or len(rows) != len(quantities)
            or {(r.instrument_token, r.product): r.net_quantity for r in rows} != quantities):
        raise ValueError("Setup inventory and fills disagree")
    return net, quantities


@dataclass(frozen=True)
class StopCheck:
    active: bool = False
    refusal: str | None = None
    operation: str | None = None
    grant_id: str | None = None
    notified: bool = False
    resolved: bool = False


def _breach(db, account, strategy):
    return db.scalar(select(SetupLossBreach).where(
        SetupLossBreach.account_id == account, SetupLossBreach.strategy_id == strategy,
    ).order_by(SetupLossBreach.risk_day.desc()).limit(1))


def _latched(row):
    return StopCheck(True, "SETUP_DAILY_LOSS_LATCHED", row.operation_id, row.grant_id,
                     bool(row.notified_at), bool(row.resolved_at))


def observe(factory, account, strategy, now, *, ticks=None):
    """Used both before an increase and on independent monitor observations."""
    with factory() as db:
        previous = _breach(db, account, strategy)
        if previous:
            if previous.risk_day >= session_date(now) or not previous.resolved_at:
                return _latched(previous)
            _risk_day(db, account, now)
        grant = db.execute(select(HostedExecutionGrant).where(
            HostedExecutionGrant.account_id == account, HostedExecutionGrant.strategy_id == strategy,
            HostedExecutionGrant.execution_environment == "live", HostedExecutionGrant.status == "active",
        )).scalar_one_or_none()
        if grant is None or KEY not in grant.policy_snapshot:
            return StopCheck()
        if not setup_loss_stop_supported():
            raise ValueError("Setup protection monitor is disabled")
        threshold = _authority(db, factory, grant, now)
        day = _risk_day(db, account, now)
        net, _ = read_book(db, factory, account, strategy, now, ticks=ticks)
        if net > -threshold:
            return StopCheck(True)
        # A decision refused by the caller can roll its transaction back.
        # Commit the latch separately so a rebound cannot erase the breach.
        from sqlalchemy.dialects.postgresql import insert

        db.execute(insert(SetupLossBreach).values(
            account_id=account, strategy_id=strategy, risk_day=day, grant_id=grant.grant_id,
            operation_id=str(uuid.uuid4()), threshold_inr=float(threshold), net_inr=float(net), breached_at=now,
        ).on_conflict_do_nothing(index_elements=["account_id", "strategy_id", "risk_day"]))
        result = _latched(_breach(db, account, strategy))
        db.commit()
        return result


def admission_check(factory, account, strategy, now):
    try:
        return observe(factory, account, strategy, now)
    except Exception as exc:
        logger.warning("Setup loss evidence unavailable (%s)", type(exc).__name__)
        return StopCheck(True, "SETUP_DAILY_LOSS_UNAVAILABLE")
