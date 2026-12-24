"""Durable admission and reconciliation for account-scoped Kite placements."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from backend.broker_api.orders.autoslice import autoslice_parent_id
from backend.broker_api.orders.writer import OrderNotSent
from backend.broker_api.session.kite_session import get_client_account_id, make_account_id

CNC_SETTLED_ORDER = """
    product = 'CNC' AND (state = 'terminal' OR NOT autoslice) AND (
        SELECT COALESCE(SUM(f.quantity), 0)
        FROM public.order_trade_fills f
        WHERE f.account_id = kite_write_claims.account_id AND f.applied_to_position
          AND f.order_id IN (SELECT kite_write_claims.broker_order_id UNION ALL
                             SELECT o.broker_order_id FROM public.kite_write_claim_orders o
                             WHERE o.claim_id = kite_write_claims.claim_id)
    ) >= GREATEST(filled_quantity, COALESCE((
        SELECT p.last_seen_filled_quantity FROM public.order_state_projection p
        WHERE p.account_id = kite_write_claims.account_id AND p.order_id = kite_write_claims.broker_order_id
          AND p.terminal
    ), CASE WHEN state = 'terminal' THEN filled_quantity ELSE quantity END))
"""
OPEN_CLAIMS = f"""(
    state IN ('pending', 'unknown') OR (state IN ('placed', 'working') AND NOT ({CNC_SETTLED_ORDER}))
    OR (state = 'terminal' AND fills_accounted_quantity < filled_quantity AND NOT ({CNC_SETTLED_ORDER}))
)"""
_IST = ZoneInfo("Asia/Kolkata")
TERMINAL_ORDER_STATUSES = frozenset({"COMPLETE", "CANCELLED", "REJECTED", "LAPSED"})


class CoordinateWorking(OrderNotSent):
    def __init__(self, claims=()):
        super().__init__(409, {"code": "COORDINATE_WORKING", "claims": list(claims)})


def system_account(db):
    return make_account_id(db.execute(text(
        "SELECT broker_user_id FROM public.kite_sessions WHERE session_id = 'system'"
    )).scalar_one_or_none())


def verify_account(db, account_id, attributed_account=None):
    if not account_id or account_id != system_account(db) or (
        attributed_account is not None and attributed_account != account_id
    ):
        raise OrderNotSent(409, "ACCOUNT_NOT_RECONCILED")


def open_claims(db, *, account_id, exchange, tradingsymbol, product):
    return db.execute(text(f"""
        SELECT claim_id, state, side, quantity, source, product, client_order_ref, broker_order_id, filled_quantity, fills_accounted_quantity, purpose
        FROM public.kite_write_claims
        WHERE account_id = :account_id AND exchange = :exchange AND tradingsymbol = :tradingsymbol
          AND product = :product AND {OPEN_CLAIMS}
        ORDER BY created_at
    """), dict(account_id=account_id, exchange=exchange, tradingsymbol=tradingsymbol, product=product)).mappings().all()


def strategy_cnc_order_open(db, coordinate, strategy_id, side=None):
    return db.execute(text("""
        SELECT 1
        FROM public.kite_write_claims c
        JOIN public.live_order_intents prior ON prior.account_id = c.account_id
            AND prior.client_order_ref = c.client_order_ref
        JOIN public.strategy_run_bindings owner ON owner.strategy_run_id = prior.strategy_run_id
            AND owner.account_id = prior.account_id AND owner.execution_environment = 'live'
            AND owner.strategy_id = :strategy_id
        LEFT JOIN public.strategy_projection_state book ON book.account_id = owner.account_id
            AND book.strategy_id = owner.strategy_id AND book.execution_environment = 'live'
        LEFT JOIN public.order_state_projection broker ON broker.account_id = c.account_id
            AND broker.order_id = c.broker_order_id AND broker.terminal
        CROSS JOIN LATERAL (
            SELECT COALESCE(SUM(quantity), 0) AS quantity, MAX(applied_at) AS applied_at
            FROM public.order_trade_fills
            WHERE account_id = c.account_id AND applied_to_position AND applied_at IS NOT NULL
              AND order_id IN (SELECT c.broker_order_id UNION ALL
                               SELECT o.broker_order_id FROM public.kite_write_claim_orders o WHERE o.claim_id = c.claim_id)
        ) fills
        WHERE c.account_id = :account_id AND c.tradingsymbol = :tradingsymbol
          AND c.exchange IN ('NSE', 'BSE') AND c.product = 'CNC'
          AND (CAST(:side AS text) IS NULL OR c.side = :side) AND (
            c.state IN ('pending', 'unknown')
            OR (c.state IN ('placed', 'working') AND broker.order_id IS NULL
                AND (c.autoslice OR fills.quantity < c.quantity))
            OR (c.state IN ('placed', 'working', 'terminal')
                AND (fills.quantity < GREATEST(c.filled_quantity, broker.last_seen_filled_quantity)
                     OR (fills.quantity > 0 AND COALESCE(book.last_rebuild_at, '-infinity') < fills.applied_at)))
        )
        LIMIT 1
    """), {**coordinate, "side": side, "strategy_id": strategy_id}).first() is not None


def lock_fill_evidence(db, account_id, *, shared=False):
    lock = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    db.execute(text(f"SELECT {lock}(hashtextextended(:key, 0))"), {"key": f"fill-evidence:{account_id}"})


def _blocks_write(db, row, *, account_id, purpose, priority, source, side, tag):
    if purpose == "reduction" or row["state"] in ("pending", "unknown"):
        return True
    if purpose == "entry" and row["purpose"] != "entry":
        return True
    exit_order = purpose == "other" and priority == "reduction"
    if row["fills_accounted_quantity"] < row["filled_quantity"]:
        if not (exit_order and row["state"] == "terminal" and row["side"] != side):
            return True
    if not exit_order:
        return False
    if row["side"] != side:
        return row["purpose"] != "entry" and is_strategy_mis_exit(row["product"], source)
    # Broker REST can lag an accepted exit. Only an unfilled sibling of
    # this same bracket may share the exit side with a working order.
    if source == row["source"] == "bracket_exit" and row["broker_order_id"] and not row["filled_quantity"]:
        return not db.scalar(text("""
            SELECT 1 FROM public.live_order_intents i
            JOIN public.bracket_intents b ON b.bracket_intent_id=i.bracket_intent_id
              AND b.strategy_run_id=i.strategy_run_id AND b.account_id=i.account_id
            WHERE i.account_id=:account AND i.client_order_ref=:tag
              AND :oid IN (b.config_json #>> '{stoploss,broker_order_id}', b.config_json #>> '{target,broker_order_id}')
        """), {"account": account_id, "tag": tag, "oid": row["broker_order_id"]})
    return True


def claim_write(db, *, account_id, exchange, tradingsymbol, product, side, quantity,
                purpose, client_order_ref, source, autoslice=False, priority="normal"):
    coordinate = dict(account_id=account_id, exchange=exchange, tradingsymbol=tradingsymbol, product=product)
    lock_key = "coord:" + ":".join(coordinate.values())
    try:
        db.execute(text("SET LOCAL lock_timeout = '2s'"))
        if purpose == "entry":
            db.execute(text("SELECT pg_advisory_xact_lock_shared(hashtextextended(:key, 0))"),
                       {"key": f"account-close-entry:{account_id}"})
            if db.execute(text("""
                SELECT 1 FROM public.account_close_operations
                WHERE account_id = :account AND state IN ('open', 'working')
            """), {"account": account_id}).first():
                raise OrderNotSent(503, "ACCOUNT_CLOSE_IN_PROGRESS")
            from backend.platform.settings import live_entry_lanes_open

            try:
                lanes_open = live_entry_lanes_open(db)
            except Exception as exc:
                raise OrderNotSent(503, "LIVE_LANES_CLOSED") from exc
            if not lanes_open:
                raise OrderNotSent(503, "LIVE_LANES_CLOSED")
        if product in ("MIS", "CNC") and exchange in ("NSE", "BSE"):
            from backend.strategies.conversion import pending
            from backend.strategies.corporate_actions import lock_share

            lock_share(db, account_id, tradingsymbol)
            if pending(db, account_id, symbol=tradingsymbol):
                raise OrderNotSent(409, "CONVERSION_IN_PROGRESS")
        if product == "CNC" and exchange in ("NSE", "BSE"):
            from backend.strategies.corporate_actions import check_send

            strategy = db.execute(text("""
                SELECT b.strategy_id FROM public.live_order_intents i
                JOIN public.strategy_run_bindings b ON b.account_id = i.account_id
                    AND b.strategy_run_id = i.strategy_run_id AND b.execution_environment = 'live'
                WHERE i.account_id = :account AND i.client_order_ref = :tag
            """), {"account": account_id, "tag": client_order_ref}).scalar_one_or_none()
            check_send(db, account_id, strategy, tradingsymbol)
            if strategy and strategy_cnc_order_open(db, coordinate, strategy, side):
                raise OrderNotSent(409, "An earlier order for this share is still open")
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": lock_key})
        blocking = [dict(row) for row in open_claims(db, **coordinate) if _blocks_write(
            db, row, account_id=account_id, purpose=purpose, priority=priority,
            source=source, side=side, tag=client_order_ref,
        )]
        if blocking:
            raise CoordinateWorking(blocking)
        claim_id = db.execute(text("""
            INSERT INTO public.kite_write_claims
                (claim_id, account_id, exchange, tradingsymbol, product, side, quantity, purpose,
                 client_order_ref, state, source, autoslice)
            VALUES (:claim_id, :account_id, :exchange, :tradingsymbol, :product, :side, :quantity, :purpose,
                    :tag, 'pending', :source, :autoslice)
            ON CONFLICT (account_id, client_order_ref) DO NOTHING RETURNING claim_id
        """), dict(**coordinate, claim_id="kwc_" + uuid.uuid4().hex, side=side, quantity=quantity,
                   purpose=purpose, tag=client_order_ref, source=source, autoslice=autoslice)).scalar_one_or_none()
        if not claim_id:
            raise CoordinateWorking()
        return claim_id
    except DBAPIError as exc:
        if getattr(exc.orig, "pgcode", None) == "55P03":
            raise CoordinateWorking() from exc
        raise


def require_pending_exit(db, *, account_id, claim_id, req, tag, purpose, source):
    """At handoff the exact queued claim must still own this send."""
    claims = open_claims(db, account_id=account_id, exchange=req.exchange.value,
                         tradingsymbol=req.tradingsymbol.upper(), product=req.product.value)
    own = next((row for row in claims if row["claim_id"] == claim_id), None)
    if (not own or own["state"] != "pending" or own["client_order_ref"] != tag
            or own["side"] != req.transaction_type.value or own["quantity"] != req.quantity
            or own["purpose"] != purpose or own["broker_order_id"] or own["filled_quantity"]
            or own["source"] != source or any(row["claim_id"] != claim_id and _blocks_write(
                db, row, account_id=account_id, purpose=purpose, priority="reduction",
                source=source, side=req.transaction_type.value, tag=tag,
            ) for row in claims)):
        raise OrderNotSent(409, "EXIT_CLAIM_CHANGED")


def is_strategy_mis_exit(product, source):
    return product == "MIS" and source in {"hosted_adapter", "worker_exit"}


def mark_claim(db, claim_id, *, state, broker_order_id=None, broker_status=None,
               filled_quantity=None, fills_accounted_quantity=None):
    db.execute(text("""
        UPDATE public.kite_write_claims SET state = :state,
            broker_order_id = COALESCE(broker_order_id, :broker_id),
            broker_status = COALESCE(:status, broker_status),
            filled_quantity = GREATEST(filled_quantity, COALESCE(:filled, 0)),
            fills_accounted_quantity = GREATEST(fills_accounted_quantity, COALESCE(:accounted, 0)),
            updated_at = NOW()
        WHERE claim_id = :claim_id AND (
            state = 'pending'
            OR (state = 'unknown' AND :state IN ('unknown', 'placed', 'working', 'terminal', 'not_sent', 'rejected'))
            OR (state = 'placed' AND :state IN ('placed', 'working', 'terminal'))
            OR (state = 'working' AND :state IN ('working', 'terminal'))
            OR (state = 'terminal' AND :state = 'terminal')
        )
    """), dict(claim_id=claim_id, state=state, broker_id=broker_order_id, status=broker_status,
               filled=filled_quantity, accounted=fills_accounted_quantity))

    if state == "unknown":
        lost = db.execute(text("""
            UPDATE public.kite_write_claims SET receipt_kind = 'lost'
            WHERE claim_id = :id AND autoslice AND receipt_kind IS NULL
              AND state IN ('unknown', 'placed', 'working')
            RETURNING claim_id
        """), {"id": claim_id}).scalar_one_or_none()
        if lost:
            _refresh_totals(db, claim_id)


_RECOVER_PENDING = """
    UPDATE public.kite_write_claims
    SET state = CASE WHEN state = 'pending' THEN 'unknown' ELSE state END,
        receipt_kind = CASE WHEN autoslice AND receipt_kind IS NULL THEN 'lost' ELSE receipt_kind END,
        updated_at = NOW()
    WHERE state = 'pending'
       OR (autoslice AND receipt_kind IS NULL AND state IN ('unknown', 'placed', 'working'))
    RETURNING claim_id, receipt_kind
"""


def _refresh_lost_receipts(session_factory, recovered):
    lost = [row["claim_id"] for row in recovered if row["receipt_kind"] == "lost"]
    if lost:
        with session_factory.begin() as db:
            for claim_id in lost:
                _refresh_totals(db, claim_id)


async def recover_pending(conn, session_factory):
    """Fence stale pending rows on the same physical session as the writer lock."""
    import asyncio

    recovered = await conn.fetch(_RECOVER_PENDING)
    await asyncio.to_thread(_refresh_lost_receipts, session_factory, recovered)


def _order_id(value):
    return value.strip() if isinstance(value, str) else ""


@dataclass(frozen=True)
class AutosliceReceipt:
    parent_id: str
    children: tuple[str, ...]
    kind: str


def parse_autoslice_receipt(payload):
    """Kite returns a parent order_id and a children array of order_id or error objects."""
    parent = _order_id(payload.get("order_id")) if isinstance(payload, Mapping) else ""
    children = payload.get("children") if isinstance(payload, Mapping) else payload
    if not isinstance(children, list) or not children:
        return AutosliceReceipt(parent, (), "unverified")
    ids = []
    accepted = errors = 0
    for child in children:
        order_id = _order_id(child.get("order_id")) if isinstance(child, Mapping) else ""
        error = child.get("error") if isinstance(child, Mapping) else None
        if order_id:
            ids.append(order_id)
            if "error" not in child:
                accepted += 1
        elif isinstance(error, Mapping) and (
            type(error.get("code")) is int and _order_id(error.get("error_type"))
            and _order_id(error.get("message")) and "data" in error
        ):
            errors += 1
    unique = tuple(dict.fromkeys(ids))
    if not parent or len(unique) != accepted or accepted + errors != len(children):
        kind = "unverified"
    elif not unique:
        kind = "rejected"
    else:
        kind = "partial" if errors else "complete"
    return AutosliceReceipt(parent, unique, kind)


def _link_order(db, row, order_id):
    return db.execute(text("""
        INSERT INTO public.kite_write_claim_orders (claim_id, account_id, broker_order_id)
        VALUES (:claim, :account, :order)
        ON CONFLICT (account_id, broker_order_id) DO UPDATE
        SET claim_id = EXCLUDED.claim_id
        WHERE kite_write_claim_orders.claim_id = EXCLUDED.claim_id
        RETURNING claim_id
    """), {"claim": row["claim_id"], "account": row["account_id"], "order": order_id}).scalar_one_or_none()


def _locked_claim(db, claim_id):
    return db.execute(text("""
        SELECT * FROM public.kite_write_claims WHERE claim_id = :id FOR UPDATE
    """), {"id": claim_id}).mappings().one_or_none()


def record_accepted(db, claim_id, order_id, receipt=None):
    row = _locked_claim(db, claim_id)
    if row is None or row["state"] in ("not_sent", "rejected"):
        return
    if row["broker_order_id"] and row["broker_order_id"] != order_id:
        return
    mark_claim(db, claim_id, state="placed", broker_order_id=order_id)
    if receipt is None:
        _link_order(db, row, order_id)
        return
    for child in receipt.children:
        _link_order(db, row, child)
    db.execute(text("""
        UPDATE public.kite_write_claims SET receipt_kind = :kind WHERE claim_id = :id
    """), {"id": claim_id, "kind": receipt.kind})
    _refresh_totals(db, claim_id)


def _tags(payload):
    tags = payload.get("tags")
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except ValueError:
            tags = [tags]
    return {_order_id(payload.get("tag")) or None} | set(
        value for value in (tags if isinstance(tags, list) else []) if isinstance(value, str)
    )


def _number(value):
    if type(value) is int and value >= 0:
        return value
    return None


def _order_claim(db, account_id, order_id, parent_id, tags):
    return db.execute(text("""
        SELECT c.* FROM public.kite_write_claims c
        WHERE c.account_id = :account AND c.state NOT IN ('rejected', 'not_sent')
          AND (
            c.broker_order_id IN (:order, :parent)
            OR EXISTS (
                SELECT 1 FROM public.kite_write_claim_orders o WHERE o.claim_id = c.claim_id
                  AND o.account_id = :account AND o.broker_order_id = :order
            )
            OR (c.state IN ('pending', 'unknown') AND c.client_order_ref = ANY(:tags))
          )
        ORDER BY c.claim_id FOR UPDATE OF c
    """), {"account": account_id, "order": order_id, "parent": parent_id, "tags": list(tags - {None})}).mappings().all()


def _is_new_order(claim, payload):
    """An order seen only by tag must not predate the durable claim."""
    value = payload.get("order_timestamp")
    try:
        placed_at = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    if placed_at.tzinfo is None:
        placed_at = placed_at.replace(tzinfo=_IST)
    return placed_at >= claim["created_at"].replace(microsecond=0)


def _adopt_live_intent(db, claim, broker_id):
    intent = db.execute(text("""
        UPDATE public.live_order_intents
        SET broker_order_id = :order, status = 'placed', updated_at = NOW()
        WHERE account_id = :account AND client_order_ref = :tag AND broker_order_id IS NULL
          AND status IN ('pending', 'failed')
        RETURNING strategy_run_id, basket_execution_id, basket_leg_index
    """), {"order": broker_id, "account": claim["account_id"], "tag": claim["client_order_ref"]}).one_or_none()
    if intent:
        from backend.broker_api.orders.worker_execution_links import worker_execution_links_store

        worker_execution_links_store.upsert_order_link(
            strategy_run_id=str(intent.strategy_run_id), account_id=claim["account_id"],
            broker_order_id=broker_id, client_order_ref=claim["client_order_ref"],
            basket_execution_id=intent.basket_execution_id, basket_leg_index=intent.basket_leg_index, db=db,
        )


def observe_order(db, row):
    """Attach broker evidence and update the aggregate without rolling back a terminal claim."""
    payload = getattr(row, "payload_json", None)
    if not isinstance(payload, Mapping):
        return
    status = str(getattr(row, "status", "") or "").upper()
    if not status or status == "UNKNOWN":
        return
    parent = autoslice_parent_id(payload)
    tags = _tags(payload)
    matches = _order_claim(db, row.account_id, row.order_id, parent, tags)
    if len(matches) != 1:
        return
    claim = matches[0]
    claim_id = claim["claim_id"]
    if any(str(getattr(row, field) or "").upper() != claim[coordinate] for field, coordinate in (
        ("exchange", "exchange"), ("tradingsymbol", "tradingsymbol"),
        ("product", "product"), ("transaction_type", "side"),
    )):
        return
    broker_id = parent or row.order_id
    if claim["broker_order_id"] and parent and claim["broker_order_id"] != parent:
        return
    if not claim["broker_order_id"] and not _is_new_order(claim, payload):
        return
    if claim["state"] in ("pending", "unknown"):
        mark_claim(db, claim_id, state="placed", broker_order_id=broker_id)
    _adopt_live_intent(db, claim, claim["broker_order_id"] or broker_id)
    if not parent and (claim["autoslice"] or "autoslice" in tags):
        known_child = db.execute(text("""
            SELECT 1 FROM public.kite_write_claim_orders
            WHERE claim_id = :id AND account_id = :account AND broker_order_id = :order
        """), {"id": claim_id, "account": row.account_id, "order": row.order_id}).scalar_one_or_none()
        if not known_child and ("autoslice" in tags or not payload.get("exchange_order_id")):
            return  # The request envelope is not a physical slice.
    qty, filled = _number(payload.get("quantity")), _number(payload.get("filled_quantity"))
    if not qty or filled is None or filled > qty:
        return
    if not _link_order(db, claim, row.order_id):
        return
    if claim["autoslice"] and payload.get("modified") is True:
        prior = db.execute(text("""
            SELECT quantity FROM public.kite_write_claim_orders
            WHERE account_id = :account AND broker_order_id = :order AND observed_at <= :at
        """), {"account": row.account_id, "order": row.order_id, "at": row.event_timestamp}).scalar_one_or_none()
        _adjust_modified_total(db, claim, prior, qty)
    db.execute(text("""
        UPDATE public.kite_write_claim_orders
        SET quantity = CASE WHEN observed_at IS NULL OR observed_at <= :at THEN :qty ELSE quantity END,
            observed_filled_quantity = GREATEST(COALESCE(observed_filled_quantity, 0), :filled),
            observed_at = GREATEST(observed_at, :at)
        WHERE account_id = :account AND broker_order_id = :order
    """), dict(qty=qty, filled=filled, at=row.event_timestamp, account=row.account_id, order=row.order_id))
    _refresh_totals(db, claim_id)


def _children(db, claim_id):
    return db.execute(text("""
        SELECT o.broker_order_id, o.quantity,
               CASE WHEN o.observed_filled_quantity IS NOT NULL
                    THEN GREATEST(o.observed_filled_quantity, p.last_seen_filled_quantity) END AS filled,
               p.latest_status AS broker_status,
               CASE WHEN p.terminal AND p.latest_status IN ('COMPLETE','CANCELLED','REJECTED','LAPSED')
                    THEN p.latest_status END AS terminal_status,
               COALESCE((SELECT SUM(quantity) FROM public.order_trade_fills f
                         WHERE f.account_id = o.account_id AND f.order_id = o.broker_order_id
                           AND f.applied_to_position), 0) AS accounted
        FROM public.kite_write_claim_orders o
        LEFT JOIN public.order_state_projection p ON p.account_id = o.account_id AND p.order_id = o.broker_order_id
        WHERE o.claim_id = :id
    """), {"id": claim_id}).mappings().all()


def _refresh_totals(db, claim_id):
    row = _locked_claim(db, claim_id)
    if not row or row["state"] in ("pending", "unknown", "rejected", "not_sent"):
        return
    orders = _children(db, claim_id)
    if not orders:
        return
    known = all(order["quantity"] is not None for order in orders)
    quantity = sum(order["quantity"] or 0 for order in orders)
    is_single = not row["autoslice"] and len(orders) == 1 and orders[0]["broker_order_id"] == row["broker_order_id"]
    expected = row["quantity"]
    if known and (is_single or row["receipt_kind"] in ("partial", "complete_modified", "owner_confirmed")):
        expected = quantity
    terminal = known and bool(expected) and quantity == expected and all(
        order["terminal_status"] and order["filled"] is not None for order in orders
    )
    short = row["receipt_kind"] in ("lost", "unverified") and known and quantity < expected and all(
        order["terminal_status"] and order["filled"] is not None and order["filled"] == order["accounted"]
        for order in orders
    )
    state = "terminal" if terminal or row["state"] == "terminal" else "working"
    if not known and row["state"] == "placed":
        state = "placed"
    mark_claim(
        db, claim_id, state=state,
        broker_status=orders[0]["broker_status"] if is_single else None,
        filled_quantity=sum(order["filled"] or 0 for order in orders),
        fills_accounted_quantity=sum(order["accounted"] for order in orders),
    )
    db.execute(text("""
        UPDATE public.kite_write_claims SET quantity = :quantity, reconcile_reason = :reason
        WHERE claim_id = :id
    """), {"id": claim_id, "quantity": expected, "reason": "AUTOSLICE_SHORT" if short else None})


def update_accounted_fills(db, account_id, order_id):
    claim_id = db.execute(text("""
        SELECT claim_id FROM public.kite_write_claim_orders
        WHERE account_id = :account AND broker_order_id = :order
    """), {"account": account_id, "order": order_id}).scalar_one_or_none()
    if claim_id:
        _refresh_totals(db, claim_id)


def _adjust_modified_total(db, claim, old, quantity):
    if old is None and claim["receipt_kind"] == "complete":
        # The broker named every accepted child. Recompute once their sizes are known.
        db.execute(text("""
            UPDATE public.kite_write_claims SET receipt_kind = 'complete_modified' WHERE claim_id = :id
        """), {"id": claim["claim_id"]})
    elif old is not None:
        db.execute(text("""
            UPDATE public.kite_write_claims SET quantity = quantity + :delta, updated_at = NOW()
            WHERE claim_id = :id AND quantity + :delta > 0
        """), {"id": claim["claim_id"], "delta": quantity - old})


def update_modified_quantity(db, account_id, order_id, quantity):
    rows = _order_claim(db, account_id, order_id, None, set())
    if len(rows) != 1 or rows[0]["state"] not in ("placed", "working"):
        return
    row = rows[0]
    for order in _children(db, row["claim_id"]):
        if order["broker_order_id"] != order_id:
            continue
        old = row["quantity"] if not row["autoslice"] and order_id == row["broker_order_id"] else order["quantity"]
        db.execute(text("""
            UPDATE public.kite_write_claim_orders SET quantity = :qty, observed_at = NOW()
            WHERE account_id = :account AND broker_order_id = :order
        """), dict(qty=quantity, account=account_id, order=order_id))
        _adjust_modified_total(db, row, old, quantity)
        if old is None:
            _refresh_totals(db, row["claim_id"])
        return


def list_open_claims(db):
    rows = db.execute(text(f"""
        SELECT *, GREATEST(0, EXTRACT(EPOCH FROM NOW() - created_at))::bigint AS age_seconds
        FROM public.kite_write_claims WHERE {OPEN_CLAIMS} ORDER BY created_at, claim_id
    """)).mappings()
    return [dict(row, state="unknown") if _stale_placement(row) else dict(row) for row in rows]


def has_open_claims(db, account_id):
    return db.execute(text(f"""
        SELECT EXISTS (SELECT 1 FROM public.kite_write_claims WHERE account_id = :account AND {OPEN_CLAIMS})
    """), {"account": account_id}).scalar_one()


def _stale_placement(row):
    return (row["state"] in ("placed", "working")
            and row["created_at"].astimezone(_IST).date() < datetime.now(_IST).date())


def _resolution_orders(db, row):
    orders = _children(db, row["claim_id"])
    if not orders and _stale_placement(row) and not row["autoslice"] and row["broker_order_id"]:
        order_id = row["broker_order_id"]
        accounted = db.scalar(text("""
            SELECT COALESCE(SUM(quantity), 0) FROM public.order_trade_fills
            WHERE account_id = :account AND order_id = :order AND applied_to_position
        """), {"account": row["account_id"], "order": order_id})
        return [{"broker_order_id": order_id, "quantity": row["quantity"], "accounted": accounted}]
    return orders


def resolve_claim(session_factory, kite, claim_id, *, actor, outcome, reason, evidence):
    if not reason.strip() or not evidence.strip() or outcome not in ("never_created", "accepted_children_only"):
        raise HTTPException(422, "Outcome, reason and evidence are required")
    with session_factory() as db:
        initial = db.execute(text("""
            SELECT * FROM public.kite_write_claims WHERE claim_id = :id
        """), {"id": claim_id}).mappings().one_or_none()
        if initial is None:
            raise HTTPException(404, "Write claim not found")
        if initial["account_id"] != system_account(db):
            raise HTTPException(409, "ACCOUNT_NOT_RECONCILED")
        known_orders = _resolution_orders(db, initial) if _stale_placement(initial) else []
    stale = _stale_placement(initial)
    if outcome == "never_created" and initial["state"] != "unknown" and not stale:
        raise HTTPException(409, "UNKNOWN_WRITE_CLAIM_REQUIRED")
    if outcome == "accepted_children_only" and initial["reconcile_reason"] != "AUTOSLICE_SHORT" and not stale:
        raise HTTPException(409, "AUTOSLICE_SHORT_REQUIRED")
    if initial["account_id"] != get_client_account_id(kite, session_factory=session_factory):
        raise HTTPException(409, "ACCOUNT_NOT_RECONCILED")
    try:
        orders = kite.orders()
        if not isinstance(orders, list) or any(
            not isinstance(order, dict) or not _order_id(order.get("order_id")) for order in orders
        ):
            raise ValueError("Invalid broker order book")
        if stale and outcome == "accepted_children_only":
            visible = {order["order_id"] for order in orders}
            for known in known_orders:
                oid = known["broker_order_id"]
                if oid not in visible:
                    history = kite.order_history(oid)
                    if history and history[-1].get("order_id") == oid:
                        orders = [*orders, history[-1]]
    except Exception as exc:
        raise HTTPException(503, "BROKER_ORDER_BOOK_UNAVAILABLE") from exc

    with session_factory.begin() as db:
        row = _locked_claim(db, claim_id)
        if row is None or row["account_id"] != initial["account_id"]:
            raise HTTPException(409, "WRITE_CLAIM_CHANGED")
        verify_account(db, initial["account_id"])
        children = {order["broker_order_id"]: order for order in _resolution_orders(db, row)}
        stale = _stale_placement(row)
        tag_matches = {order["order_id"]: order for order in orders if row["client_order_ref"] in _tags(order)}
        if outcome == "never_created":
            if ((row["state"] != "unknown" and not stale) or row["broker_order_id"]
                    or children or tag_matches or row["filled_quantity"]):
                raise HTTPException(409, "WRITE_CLAIM_HAS_BROKER_EVIDENCE")
            db.execute(text("UPDATE public.kite_write_claims SET state = 'not_sent', updated_at = NOW() WHERE claim_id = :id"),
                       {"id": claim_id})
        else:
            short = row["reconcile_reason"] == "AUTOSLICE_SHORT"
            if (not short and not stale) or not children:
                raise HTTPException(409, "AUTOSLICE_SHORT_REQUIRED")
            snapshot = {order["order_id"]: order for order in orders if (
                order["order_id"] in children or autoslice_parent_id(order) == row["broker_order_id"]
                or (order["order_id"] in tag_matches and order["order_id"] != row["broker_order_id"])
            )}
            if snapshot.keys() != children.keys() or any(
                str(order.get("status") or "").upper() not in TERMINAL_ORDER_STATUSES
                or _number(order.get("quantity")) != (children[oid]["quantity"] or (
                    row["quantity"] if stale and not row["autoslice"] else None))
                or _number(order.get("filled_quantity")) != children[oid]["accounted"]
                for oid, order in snapshot.items()
            ):
                raise HTTPException(409, "AUTOSLICE_CHILDREN_UNVERIFIED")
            if stale and not short:
                quantity = sum(order["quantity"] for order in snapshot.values())
                filled = sum(order["filled_quantity"] for order in snapshot.values())
                if quantity != row["quantity"] or filled < row["filled_quantity"]:
                    raise HTTPException(409, "AUTOSLICE_CHILDREN_UNVERIFIED")
                if not row["autoslice"] and not _link_order(db, row, row["broker_order_id"]):
                    raise HTTPException(409, "WRITE_CLAIM_CHANGED")
                mark_claim(db, claim_id, state="terminal", filled_quantity=filled, fills_accounted_quantity=filled)
            db.execute(text("""
                UPDATE public.kite_write_claims SET receipt_kind = 'owner_confirmed' WHERE claim_id = :id
            """), {"id": claim_id})
            _refresh_totals(db, claim_id)
        db.execute(text("""
            INSERT INTO public.strategy_proposal_journal (strategy_id, event, reason_code, detail)
            VALUES ('', 'owner_action', 'WRITE_CLAIM_RESOLVED', CAST(:detail AS jsonb))
        """), {"detail": json.dumps(dict(
            action="resolve_write_claim", actor_id=actor, claim_id=claim_id, outcome=outcome,
            account_id=row["account_id"], tag=row["client_order_ref"], prior_state=row["state"],
            reason=reason.strip(), evidence=evidence.strip(), broker_order_ids=sorted(children),
        ))})
        return dict(_locked_claim(db, claim_id))
