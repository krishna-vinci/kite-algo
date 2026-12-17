"""Read-only evidence for hosted CNC sales, after the writer's account check."""

from __future__ import annotations

import asyncio
from datetime import date, datetime

from sqlalchemy import text

from backend.broker_api.orders.writer import OrderNotSent
from backend.execution.reduction.positions import read_positions
from backend.platform.owner_alerts import alert_owner_nowait
from backend.strategies.market_session import IST

AUTHORITY_REQUIRED = "Authorize today's delivery sale in Kite and review the strategy before retrying"
INVENTORY_CONFLICT = "Reconcile the strategy's delivery inventory with Kite before selling"
PENDING_ORDER = "Review the conflicting order or GTT in Kite before selling"
UNKNOWN = "Kite delivery evidence could not be verified"


def _units(row, key):
    value = row[key]
    if type(value) is not int or value < 0:
        raise ValueError(key)
    return value


def _authorized_day(raw):
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    stamp = datetime.fromisoformat(str(raw))
    return (stamp.astimezone(IST) if stamp.tzinfo else stamp).date()


def _check_orders(orders, gtts, symbol):
    if not isinstance(orders, list) or not isinstance(gtts, list):
        raise ValueError("order inventory unavailable")

    def conflicts(order):
        if not order.get("tradingsymbol") or not order.get("exchange"):
            raise ValueError("unidentified order")
        return order["tradingsymbol"] == symbol and order["exchange"] in ("NSE", "BSE")

    for order in orders:
        if order["status"] not in ("COMPLETE", "CANCELLED", "REJECTED") and conflicts(order):
            raise OrderNotSent(409, PENDING_ORDER)
    for trigger in gtts:
        if trigger["status"] in ("cancelled", "deleted", "expired", "disabled"):
            continue
        children = trigger["orders"]
        if not isinstance(children, list) or not children or any(conflicts(order) for order in children):
            raise OrderNotSent(409, PENDING_ORDER)


def _check_holding(row, positions, *, exchange, symbol, token, quantity, attributed, today, peer_units=0):
    if (row["exchange"] != exchange or row["tradingsymbol"] != symbol or _units(row, "instrument_token") != token
            or row.get("product", "CNC") != "CNC" or row.get("discrepancy")
            or row.get("short_quantity") or (row.get("mtf") or {}).get("quantity")):
        raise OrderNotSent(409, INVENTORY_CONFLICT)
    settled = _units(row, "quantity")
    delivered = _units(row, "realised_quantity")
    unsettled = _units(row, "t1_quantity")
    pledged = _units(row, "collateral_quantity")
    used = _units(row, "used_quantity")
    opening = _units(row, "opening_quantity")
    # Delivery is shared across venues. A buy today never proves a settled unit.
    sold = bought = 0
    for venue in ("NSE", "BSE"):
        pos = positions.get((venue, symbol, "CNC"))
        if pos is None:
            continue
        if ((venue == exchange and pos.instrument_token != token)
                or min(pos.day_buy_quantity, pos.day_sell_quantity) < 0
                or pos.quantity != pos.day_buy_quantity - pos.day_sell_quantity):
            raise OrderNotSent(409, INVENTORY_CONFLICT)
        sold += pos.day_sell_quantity
        bought += pos.day_buy_quantity
    # Kite may already have deducted some day sales from quantity.
    deducted = opening - settled - unsettled
    if not 0 <= deducted <= sold or opening + bought - sold != attributed:
        raise OrderNotSent(409, INVENTORY_CONFLICT)
    debit = max(used, sold)
    # Quantity is not proof of Demat delivery. Without a per-owner settlement
    # ledger, preserve the other strategies' entire attributed inventory.
    if min(settled, delivered) - pledged - (debit - deducted) < quantity + peer_units:
        raise OrderNotSent(409, INVENTORY_CONFLICT)
    try:
        if (_authorized_day(row["authorised_date"]) == today
                and _units(row, "authorised_quantity") >= quantity + debit):
            return
    except (KeyError, TypeError, ValueError):
        pass
    raise OrderNotSent(409, AUTHORITY_REQUIRED)


def _attributed_inventory(factory, account, strategy, symbol, quantity, exchange, token, instrument_id):
    with factory() as db:
        rows = db.execute(text("""
            SELECT strategy_id, net_quantity, unresolved_reason, canonical_instrument_id, exchange, instrument_token
            FROM public.strategy_position_projection
            WHERE account_id = :account AND execution_environment = 'live'
              AND product = 'CNC' AND tradingsymbol = :symbol AND exchange IN ('NSE','BSE')
              AND net_quantity <> 0
        """), {"account": account, "symbol": symbol}).mappings().all()
    if any(
        r["net_quantity"] < 0 or r["unresolved_reason"]
        or str(r["canonical_instrument_id"]) != str(instrument_id)
        or (r["exchange"], r["instrument_token"]) != (exchange, token)
        for r in rows
    ):
        raise OrderNotSent(409, INVENTORY_CONFLICT)
    owned = sum(r["net_quantity"] for r in rows if r["strategy_id"] == strategy)
    if owned < quantity:
        raise OrderNotSent(409, INVENTORY_CONFLICT)
    total = sum(r["net_quantity"] for r in rows)
    return total, total - owned


async def require_sale(kite, factory, plan, *, exchange, symbol, token, instrument_id, quantity, clock):
    """Only fresh, unambiguous authority can permit a strategy delivery sale."""
    try:
        async with asyncio.timeout(3):
            positions = await read_positions(kite)
            holdings = await asyncio.to_thread(kite.holdings)
            if not isinstance(holdings, list):
                raise ValueError("holdings unavailable")
            rows = [row for row in holdings if row["tradingsymbol"] == symbol and row["exchange"] in ("NSE", "BSE")]
            if len(rows) != 1 or token <= 0:
                raise OrderNotSent(409, INVENTORY_CONFLICT)
            if rows[0].get("isin") and any(
                row is not rows[0] and row.get("isin") == rows[0]["isin"] for row in holdings
            ):
                raise OrderNotSent(409, INVENTORY_CONFLICT)
            orders = await asyncio.to_thread(kite.orders)
            gtts = await asyncio.to_thread(kite.get_gtts)
            _check_orders(orders, gtts, symbol)
            attributed, peer_units = await asyncio.to_thread(
                _attributed_inventory, factory, plan["account_id"], plan["strategy_id"], symbol, quantity,
                exchange, token, instrument_id,
            )
            _check_holding(
                rows[0], positions, exchange=exchange, symbol=symbol, token=token, quantity=quantity,
                attributed=attributed, today=clock().astimezone(IST).date(), peer_units=peer_units,
            )
    except Exception as exc:
        reason = exc.detail if isinstance(exc, OrderNotSent) else UNKNOWN
        alert_owner_nowait(
            key=f"delivery-blocked:{plan['plan_id']}:{symbol}", title="Delivery sale needs your review",
            message=f"{exchange}:{symbol}. {reason}. Dependent purchases remain blocked.", tags=["warning"],
        )
        raise OrderNotSent(409, reason) from exc
