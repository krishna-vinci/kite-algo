"""Fresh broker and durable evidence for a single queued basket reduction."""

import asyncio

from sqlalchemy import bindparam, text

from backend.execution.reduction.positions import cnc_sellable, peer_quantity, read_positions

from . import admission
from .writer import OrderNotSent


def _check_claim_and_fills(factory, account, key, ref, side, fills):
    with factory() as db:
        claims = admission.open_claims(
            db, account_id=account, exchange=key[0], tradingsymbol=key[1], product=key[2],
        )
        # The writer already owns one pending claim. A different or additional
        # claim, even a terminal one awaiting fills, makes the old size unsafe.
        if (len(claims) != 1 or claims[0]["client_order_ref"] != ref or claims[0]["state"] != "pending"
                or claims[0]["side"] != side or claims[0]["broker_order_id"] or claims[0]["filled_quantity"]):
            raise OrderNotSent(409, "EXIT_CLAIM_CHANGED")
        if not fills:
            return
        # Compare all of today's filled orders in a single read. An order
        # closed manually in Kite may not have a platform claim at all.
        rows = db.execute(text("""
            SELECT p.order_id, p.last_seen_filled_quantity
            FROM public.order_state_projection p
            WHERE p.account_id = :account AND p.order_id IN :ids
              AND p.terminal AND NOT p.dirty_for_trade_sync AND NOT p.needs_reconcile
              AND p.last_seen_filled_quantity = (
                  SELECT COALESCE(SUM(f.quantity), 0) FROM public.order_trade_fills f
                  WHERE f.account_id = p.account_id AND f.order_id = p.order_id AND f.applied_to_position
              )
        """).bindparams(bindparam("ids", expanding=True)), {"account": account, "ids": list(fills)})
        if {oid: quantity for oid, quantity in rows} != fills:
            raise OrderNotSent(409, "ORDER_FILLS_NOT_ACCOUNTED")


async def check_available_exit(factory, kite, account, key, side, quantity, token, *,
                               run_id=None, strategy_id=None, bracket_entry=None, sibling_id=None):
    """Allow outstanding entry units, but never race a second close."""
    try:
        orders = await asyncio.to_thread(kite.orders)
        if not isinstance(orders, list):
            raise ValueError("Missing orders")
        opposite = "BUY" if side == "SELL" else "SELL"
        siblings = []
        for order in orders:
            if not order.get("tradingsymbol"):
                raise ValueError("Missing order symbol")
            if order["tradingsymbol"] != key[1]:
                continue
            if not order.get("exchange") or not order.get("product"):
                raise ValueError("Missing order coordinate")
            if (order["exchange"], order["tradingsymbol"], order["product"]) != key:
                continue
            if bracket_entry and order.get("order_id") == bracket_entry:
                if (token is not None or order.get("transaction_type") != opposite or order.get("status") != "COMPLETE"
                        or order.get("filled_quantity", 0) < quantity):
                    raise OrderNotSent(409, "BRACKET_EXIT_CHANGED")
                token = order["instrument_token"]
            if sibling_id and order.get("order_id") == sibling_id:
                siblings.append(order)
                continue
            if (order.get("status") not in admission.TERMINAL_ORDER_STATUSES
                    and order.get("transaction_type") != opposite):
                raise OrderNotSent(409, "BROKER_ORDER_WORKING")
        if bracket_entry and not token:
            raise OrderNotSent(409, "BRACKET_EXIT_CHANGED")
        if sibling_id and (len(siblings) != 1 or siblings[0].get("filled_quantity") != 0
                           or siblings[0].get("transaction_type") != side or siblings[0].get("instrument_token") != token):
            raise OrderNotSent(409, "BRACKET_EXIT_CHANGED")
    except OrderNotSent:
        raise
    except Exception as exc:
        raise OrderNotSent(409, "ORDER_BOOK_UNAVAILABLE") from exc
    try:
        peers = await asyncio.to_thread(peer_quantity, factory, account, key, side, run_id=run_id, strategy_id=strategy_id)
        positions = await read_positions(kite)
        row = positions.get(key)
        if int(token) <= 0 or (row and int(token) != row.instrument_token):
            raise ValueError("Wrong instrument")
        available = (row.quantity if side == "SELL" else -row.quantity) if row else 0
        if key[2] == "CNC" and key[0] in ("NSE", "BSE") and side == "SELL" and not bracket_entry:
            available = await cnc_sellable(kite, key[0], key[1], int(token), positions, required_quantity=quantity + peers)
    except Exception as exc:
        raise OrderNotSent(409, "Kite positions could not be verified") from exc
    if available < quantity + peers:
        raise OrderNotSent(409, "Kite shows less of this position than the exit would close")


async def check_exit_at_handoff(session_factory, kite, account_id, order, *, instrument_token):
    """Return the snapshots so the caller can also prove run-specific ownership."""
    key = order.exchange.value, order.tradingsymbol, order.product.value
    ref = (order.attribution or {}).get("client_order_ref")
    side = order.transaction_type.value
    if not ref or type(instrument_token) is not int or instrument_token <= 0:
        raise OrderNotSent(409, "EXIT_IDENTITY_UNAVAILABLE")
    try:
        orders = await asyncio.to_thread(kite.orders)
        if not isinstance(orders, list):
            raise OrderNotSent(409, "ORDER_BOOK_UNAVAILABLE")
        fills = {}
        for row in orders:
            if not isinstance(row, dict) or not row.get("tradingsymbol"):
                raise OrderNotSent(409, "ORDER_BOOK_UNAVAILABLE")
            if row["tradingsymbol"] != key[1]:
                continue
            if not row.get("exchange") or not row.get("product"):
                raise OrderNotSent(409, "ORDER_BOOK_UNAVAILABLE")
            if (row["exchange"], row["tradingsymbol"], row["product"]) != key:
                continue
            if ref in admission._tags(row) or row.get("status") not in admission.TERMINAL_ORDER_STATUSES:
                raise OrderNotSent(409, "BROKER_ORDER_WORKING")
            oid, filled = row.get("order_id"), row.get("filled_quantity")
            if (not oid or oid in fills or row.get("instrument_token") != instrument_token
                    or type(filled) is not int or filled < 0 or row.get("pending_quantity") != 0):
                raise OrderNotSent(409, "ORDER_FILL_EVIDENCE_MISSING")
            if filled:
                fills[oid] = filled
        await asyncio.to_thread(_check_claim_and_fills, session_factory, account_id, key, ref, side, fills)
        positions = await read_positions(kite)
        position = positions.get(key)
        if (not position or position.instrument_token != instrument_token
                or (position.quantity if side == "SELL" else -position.quantity) < order.quantity):
            raise OrderNotSent(409, "EXIT_POSITION_CHANGED")
        return positions, orders
    except OrderNotSent:
        raise
    except Exception as exc:
        raise OrderNotSent(409, "EXIT_EVIDENCE_UNAVAILABLE") from exc
