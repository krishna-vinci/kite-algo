"""Durable reduction operations and their canonical Kite claim membership."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import bindparam, text

from backend.broker_api.orders import admission
from .account_close_store import linked_owner_override
from .models import ACCOUNT_CLOSE_AUTHORITIES, ReductionResult, is_account_close


class ReductionStore:
    def __init__(self, session_factory):
        self.session_factory = session_factory

    def open_or_resume(self, target, authority, now):
        coordinate = [target.account_id, target.exchange, target.tradingsymbol, target.product, target.strategy_id]
        chain_key = json.dumps([authority.operation_id, *coordinate], separators=(",", ":"))
        target_fields = asdict(target)
        for field in ("close_side", "retained_own_qty"):
            if not target_fields[field]:
                target_fields.pop(field)
        fingerprint = hashlib.sha256(json.dumps(
            [target_fields, authority.kind], sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        with self.session_factory.begin() as db:
            db.execute(text("""
                INSERT INTO public.reduction_operations (
                    op_id, chain_key, parent_id, account_id, exchange, tradingsymbol, instrument_token,
                    product, strategy_id, run_id, authority_kind, operation_id, actor, reason, target_qty,
                    fingerprint, close_side, retained_own_qty, state, created_at, updated_at
                ) VALUES (
                    :op_id, :chain_key, :parent_id, :account_id, :exchange, :tradingsymbol, :instrument_token,
                    :product, :strategy_id, :run_id, :kind, :operation_id, :actor, :reason, :target_qty,
                    :fingerprint, :close_side, :retained_own_qty, 'open', :now, :now
                )
                ON CONFLICT (chain_key) DO NOTHING
            """), dict(asdict(target), **asdict(authority), op_id="rd_" + uuid4().hex,
                       fingerprint=fingerprint, chain_key=chain_key, now=now))
            row = db.execute(text("SELECT * FROM public.reduction_operations WHERE chain_key = :key"),
                             {"key": chain_key}).mappings().one()
            if row["fingerprint"] != fingerprint:
                raise HTTPException(409, "REDUCTION_FINGERPRINT_MISMATCH")
            return dict(row)

    def account_close_phase_start(self, op, day):
        with self.session_factory() as db:
            started = db.execute(text("""
                SELECT a.progress->>('phase_started:' || (r.row->>'phase'))
                FROM public.account_close_operations a
                CROSS JOIN LATERAL jsonb_array_elements(a.manifest->'rows') AS r(row)
                WHERE a.operation_id = :parent_id AND a.state IN ('open', 'working')
                  AND a.account_id = :account_id AND a.trading_day = :day
                  AND (r.row->>'exchange', r.row->>'tradingsymbol', r.row->>'product')
                      = (:exchange, :tradingsymbol, :product)
            """), {**op, "day": day}).scalar_one_or_none()
            if started and not linked_owner_override(db, op["parent_id"]):
                return started
            return None

    def owner_attempts(self, parent_id, kind):
        with self.session_factory() as db:
            return [dict(row) for row in db.execute(text("""
                SELECT * FROM public.reduction_operations
                WHERE parent_id = :parent AND authority_kind = :kind
                ORDER BY created_at, op_id
            """), {"parent": parent_id, "kind": kind}).mappings()]

    def account_close_retired(self, parent_id):
        with self.session_factory() as db:
            return db.execute(text("""
                SELECT progress->>'settlement_only' = 'true' FROM public.account_close_operations
                WHERE operation_id = :id
            """), {"id": parent_id}).scalar_one_or_none() is True

    def operation(self, op_id):
        with self.session_factory() as db:
            return dict(db.execute(text(
                "SELECT * FROM public.reduction_operations WHERE op_id = :op"
            ), {"op": op_id}).mappings().one())

    def recoverable(self, now, limit=100):
        with self.session_factory() as db:
            return list(db.execute(text("""
                SELECT op_id FROM public.reduction_operations
                WHERE (state IN ('open', 'working', 'partial') OR NOT accounting_complete)
                  AND NOT (authority_kind IN :close_kinds AND starts_with(COALESCE(parent_id, ''), 'ac_'))
                  AND (
                      (created_at AT TIME ZONE 'Asia/Kolkata')::date = (:now AT TIME ZONE 'Asia/Kolkata')::date
                      OR COALESCE((last_error ->> 'recovery_checked_at')::timestamptz, '-infinity') <=
                         :now - interval '10 minutes'
                  )
                ORDER BY updated_at, op_id LIMIT :limit
            """).bindparams(bindparam("close_kinds", expanding=True)),
                {"limit": limit, "now": now, "close_kinds": ACCOUNT_CLOSE_AUTHORITIES}).scalars())

    def claim_old_recovery_check(self, op_id, now):
        with self.session_factory.begin() as db:
            return db.execute(text("""
                UPDATE public.reduction_operations
                SET last_error = last_error || jsonb_build_object('recovery_checked_at', CAST(:checked AS text))
                WHERE op_id = :op
                  AND COALESCE((last_error ->> 'recovery_checked_at')::timestamptz, '-infinity') <=
                     :now - interval '10 minutes'
                RETURNING op_id
            """), {"op": op_id, "checked": now.isoformat(), "now": now}).scalar_one_or_none() is not None

    def record_order(self, db, *, op_id, round_no, claim_id, tag, qty, side, ceiling):
        """Join the placement claim's transaction before it is enqueued."""
        updated = db.execute(text("""
            UPDATE public.reduction_operations SET rounds_used = :round,
                close_side = COALESCE(close_side, :side),
                target_qty = COALESCE(target_qty, :ceiling), state = 'working',
                accounting_complete = false, updated_at = NOW()
            WHERE op_id = :op AND state IN ('open','working') AND rounds_used = :round - 1
              AND rounds_used < 3 AND (close_side IS NULL OR close_side = :side)
            RETURNING op_id
        """), {"op": op_id, "round": round_no, "side": side, "ceiling": ceiling}).scalar_one_or_none()
        if updated is None:
            raise admission.OrderNotSent(409, "REDUCTION_ROUND_CHANGED")
        db.execute(text("""
            INSERT INTO public.reduction_operation_orders (op_id, round_no, slice_no, intent_id, claim_id, tag, qty)
            SELECT :op, :round, 0, (SELECT intent_id FROM public.live_order_intents
                                         WHERE client_order_ref = :tag AND account_id = c.account_id),
                   :claim, :tag, :qty
            FROM public.kite_write_claims c WHERE c.claim_id = :claim
        """), {"op": op_id, "round": round_no, "claim": claim_id, "tag": tag, "qty": qty})

    def round(self, op_id, round_no):
        with self.session_factory() as db:
            return db.execute(text("""
                SELECT c.*, r.op_id, r.round_no, r.tag, r.status AS recorded_status
                FROM public.reduction_operation_orders r
                JOIN public.kite_write_claims c ON c.claim_id = r.claim_id
                WHERE r.op_id = :op AND r.round_no = :round AND r.slice_no = 0
            """), {"op": op_id, "round": round_no}).mappings().one_or_none()

    def release_unsent(self, op_id, round_no):
        """Refund a round only after a canonical pre-send or broker rate refusal."""
        with self.session_factory.begin() as db:
            removed = db.execute(text("""
                DELETE FROM public.reduction_operation_orders r USING public.kite_write_claims c
                WHERE r.op_id = :op AND r.round_no = :round AND r.slice_no = 0
                  AND c.claim_id = r.claim_id AND c.broker_order_id IS NULL
                  AND (c.state = 'not_sent' OR (c.state = 'rejected' AND c.broker_status = 'RATE_LIMIT'))
                RETURNING r.op_id
            """), {"op": op_id, "round": round_no}).scalar_one_or_none()
            if removed is None:
                return False
            db.execute(text("""
                UPDATE public.reduction_operations SET rounds_used = rounds_used - 1,
                    accounting_complete = true, updated_at = NOW()
                WHERE op_id = :op AND rounds_used = :round
            """), {"op": op_id, "round": round_no})
            return True

    def update_order(self, claim):
        """Copy canonical membership and applied quantities into the operation view."""
        claim_id = claim["claim_id"]
        op, round_no = claim["op_id"], claim["round_no"]
        with self.session_factory.begin() as db:
            current = admission._locked_claim(db, claim_id)
            if current is None:
                raise RuntimeError("Kite claim disappeared")
            children = sorted(admission._children(db, claim_id), key=lambda child: child["broker_order_id"])
            parent = current["broker_order_id"]
            if parent is None:
                db.execute(text("""
                    UPDATE public.reduction_operation_orders SET status = :state, updated_at = NOW()
                    WHERE op_id = :op AND round_no = :round AND slice_no = 0
                """), {"op": op, "round": round_no, "state": current["state"]})
                return dict(current), children
            anchor = next((child for child in children if child["broker_order_id"] == parent), None)
            db.execute(text("""
                UPDATE public.reduction_operation_orders
                SET broker_order_id = :broker_id, status = :status, qty = :qty,
                    filled_qty = :filled, fills_ingested_qty = :accounted, updated_at = NOW()
                WHERE op_id = :op AND round_no = :round AND slice_no = 0
            """), dict(op=op, round=round_no, broker_id=parent,
                       status=anchor["broker_status"] if anchor else current["state"],
                       qty=anchor["quantity"] if anchor and anchor["quantity"] else current["quantity"],
                       filled=(anchor["filled"] or 0) if anchor else 0, accounted=anchor["accounted"] if anchor else 0))
            for child in children:
                if child["broker_order_id"] == parent:
                    continue
                params = dict(op=op, round=round_no, claim=claim_id, tag=claim["tag"],
                              broker_id=child["broker_order_id"], status=child["broker_status"],
                              qty=child["quantity"] or 0, filled=child["filled"] or 0, accounted=child["accounted"])
                updated = db.execute(text("""
                    UPDATE public.reduction_operation_orders
                    SET status = :status, qty = :qty, filled_qty = :filled, fills_ingested_qty = :accounted,
                        updated_at = NOW()
                    WHERE op_id = :op AND round_no = :round AND broker_order_id = :broker_id
                """), params)
                if not updated.rowcount:
                    db.execute(text("""
                        INSERT INTO public.reduction_operation_orders (
                            op_id, round_no, slice_no, intent_id, claim_id, tag, qty, broker_order_id,
                            status, filled_qty, fills_ingested_qty
                        )
                        SELECT :op, :round, (
                            SELECT MAX(slice_no) + 1 FROM public.reduction_operation_orders
                            WHERE op_id = :op AND round_no = :round
                        ), intent_id, :claim, :tag, :qty, :broker_id, :status, :filled, :accounted
                        FROM public.reduction_operation_orders WHERE op_id = :op AND round_no = :round AND slice_no = 0
                    """), params)
            return dict(current), children

    def round_rejected(self, claim):
        if claim["state"] == "rejected":
            return True
        with self.session_factory() as db:
            return any(row["terminal_status"] == "REJECTED" for row in admission._children(db, claim["claim_id"]))

    def account_round(self, op_id, round_no, ledger_version):
        with self.session_factory.begin() as db:
            db.execute(text("""
                UPDATE public.reduction_operations SET accounting_complete = true,
                    filled_qty = (SELECT COALESCE(SUM(filled_qty), 0) FROM public.reduction_operation_orders
                                  WHERE op_id = :op AND round_no <= :round),
                    ledger_version = COALESCE(:ledger_version, ledger_version),
                    updated_at = NOW()
                WHERE op_id = :op AND rounds_used = :round
            """), {"op": op_id, "round": round_no, "ledger_version": ledger_version})

    def note_protection(self, op_id, state):
        with self.session_factory.begin() as db:
            db.execute(text("""
                UPDATE public.reduction_operations
                SET last_error = last_error || jsonb_build_object('protection', CAST(:state AS text))
                WHERE op_id = :op AND COALESCE(last_error->>'protection', '') <> 'cancelled'
            """), {"op": op_id, "state": state})

    def finish(self, op_id, state, detail, *, remaining=None, accounted=None, alert=False, blocking_short=None):
        with self.session_factory.begin() as db:
            old = db.execute(text(
                "SELECT last_error FROM public.reduction_operations WHERE op_id = :op FOR UPDATE"
            ), {"op": op_id}).scalar_one()
            notified = set(old.get("alerts", []))
            protection = old.get("protection") if state != "closed" and detail not in {
                "POSITION_FLAT", "BROKER_POSITION_ABSENT"
            } else None
            alert_key = f"{state}:protection:{protection}" if protection else state
            first_alert = (alert or bool(protection)) and alert_key not in notified
            if first_alert:
                notified.add(alert_key)
            error = {key: old[key] for key in ("recovery_checked_at", "protection") if key in old}
            error.update(code=detail, alerts=sorted(notified))
            if remaining is not None:
                error["remaining"] = remaining
            if blocking_short:
                error["blocking_short"] = blocking_short
            db.execute(text("""
                UPDATE public.reduction_operations SET state = :state, updated_at = NOW(),
                    accounting_complete = COALESCE(:accounted, accounting_complete),
                    last_error = CAST(:error AS jsonb)
                WHERE op_id = :op
            """), {"op": op_id, "state": state, "accounted": accounted, "error": json.dumps(error)})
        return first_alert, protection

    def result(self, op_id):
        with self.session_factory() as db:
            op = db.execute(text("SELECT * FROM public.reduction_operations WHERE op_id = :op"),
                            {"op": op_id}).mappings().one()
            orders = db.execute(text("""
                SELECT broker_order_id AS id, tag, NULLIF(qty, 0) AS qty, status, filled_qty AS filled,
                    fills_ingested_qty AS accounted, claim_id
                FROM public.reduction_operation_orders WHERE op_id = :op ORDER BY round_no, slice_no
            """), {"op": op_id}).mappings().all()
        error = op["last_error"]
        known_remaining = max(0, op["target_qty"] - op["filled_qty"]) if op["target_qty"] is not None else -1
        return ReductionResult(op["state"], error.get("remaining", known_remaining),
                               [dict(row) for row in orders], error.get("code", ""))

    def accounted_today(self, op, side, since, until):
        with self.session_factory() as db:
            return db.execute(text("""
                SELECT (
                    SELECT COALESCE(SUM(fills_accounted_quantity), 0) FROM public.kite_write_claims
                    WHERE account_id = :account_id AND exchange = :exchange AND tradingsymbol = :tradingsymbol
                      AND product = :product AND side = :side AND created_at >= :since AND created_at < :until
                ) + (
                    SELECT COALESCE(SUM(f.quantity), 0) FROM public.order_trade_fills f
                    WHERE f.account_id = :account_id AND f.exchange = :exchange AND f.tradingsymbol = :tradingsymbol
                      AND f.product = :product AND f.transaction_type = :side AND f.applied_to_position
                      AND f.fill_timestamp >= :since AND f.fill_timestamp < :until
                      AND NOT EXISTS (SELECT 1 FROM public.kite_write_claim_orders o
                                      WHERE o.account_id = f.account_id AND o.broker_order_id = f.order_id)
                      AND NOT EXISTS (SELECT 1 FROM public.kite_write_claims c
                                      WHERE c.account_id = f.account_id AND c.broker_order_id = f.order_id)
                )
            """), {**op, "side": side, "since": since, "until": until}).scalar_one()

    def unseen_derivative_sell_claims(self, account_id):
        with self.session_factory() as db:
            return db.execute(text("""
                SELECT exchange, tradingsymbol, product, client_order_ref
                FROM public.kite_write_claims
                WHERE account_id = :account AND exchange IN ('NFO', 'BFO') AND side = 'SELL'
                  AND state IN ('pending', 'unknown')
            """), {"account": account_id}).mappings().all()

    def order_cancel_scope(self, op, payload, *, preparing_cancel):
        with self.session_factory.begin() as db:
            rows = db.execute(text("""
                SELECT c.purpose, i.bracket_intent_id, b.strategy_id,
                       EXISTS (SELECT 1 FROM public.reduction_operation_orders r
                               WHERE r.op_id = :op_id AND r.claim_id = c.claim_id) AS this_reduction
                FROM public.kite_write_claims c
                LEFT JOIN public.live_order_intents i ON i.account_id = c.account_id
                    AND i.client_order_ref = c.client_order_ref
                LEFT JOIN public.strategy_run_bindings b ON b.strategy_run_id = i.strategy_run_id
                    AND b.account_id = c.account_id AND b.execution_environment = 'live'
                WHERE c.account_id = :account_id AND c.exchange = :exchange
                  AND c.tradingsymbol = :tradingsymbol AND c.product = :product
                  AND (c.broker_order_id = :id OR EXISTS (
                      SELECT 1 FROM public.kite_write_claim_orders o
                      WHERE o.claim_id = c.claim_id AND o.broker_order_id = :id
                  ))
            """), {**op, "id": payload["order_id"]}).mappings().all()
            if any(row["purpose"] == "reduction" and not row["this_reduction"] for row in rows):
                return "other_reduction"
            allowed = is_account_close(op["authority_kind"]) or (
                op["strategy_id"] and len(rows) == 1 and rows[0]["strategy_id"] == op["strategy_id"]
            )
            if not allowed:
                return "foreign"
            if preparing_cancel:
                bracket_ids = sorted({row["bracket_intent_id"] for row in rows if row["bracket_intent_id"]})
                if bracket_ids:
                    db.execute(text("""
                        SELECT bracket_intent_id FROM public.bracket_intents
                        WHERE account_id = :account AND bracket_intent_id = ANY(:ids)
                        ORDER BY bracket_intent_id FOR UPDATE
                    """), {"ids": bracket_ids, "account": op["account_id"]}).all()
                    if db.execute(text("""
                        SELECT 1 FROM public.live_order_intents i
                        JOIN public.kite_write_claims c ON c.account_id = i.account_id
                            AND c.client_order_ref = i.client_order_ref
                        WHERE i.account_id = :account AND i.bracket_intent_id = ANY(:ids)
                          AND c.state IN ('pending', 'unknown')
                        LIMIT 1
                    """), {"ids": bracket_ids, "account": op["account_id"]}).first():
                        return "working"
                    db.execute(text("""
                        UPDATE public.bracket_intents
                        SET status = 'cancelling', action_reason = 'cancelled_for_reduction', updated_at = NOW()
                        WHERE bracket_intent_id = ANY(:ids) AND account_id = :account
                          AND status IN ('entry_submitting', 'entry_working', 'arming_exits', 'armed')
                    """), {"ids": bracket_ids, "account": op["account_id"]})
            return "allowed"

    def coordinate_claimed(self, op):
        """True when a platform order claim is open on the coordinate (it fences a close)."""
        with self.session_factory() as db:
            return bool(admission.open_claims(db, account_id=op["account_id"], exchange=op["exchange"],
                                              tradingsymbol=op["tradingsymbol"], product=op["product"]))

    def order_accounted(self, op, order_id, expected=None):
        with self.session_factory() as db:
            return bool(db.execute(text("""
                SELECT p.terminal AND p.last_seen_filled_quantity = (
                    SELECT COALESCE(SUM(f.quantity), 0) FROM public.order_trade_fills f
                    WHERE f.account_id = p.account_id AND f.order_id = p.order_id AND f.applied_to_position
                )
                FROM public.order_state_projection p
                WHERE p.account_id = :account AND p.order_id = :order
                  AND (CAST(:expected AS integer) IS NULL OR p.last_seen_filled_quantity = :expected)
            """), {"account": op["account_id"], "order": order_id, "expected": expected}).scalar_one_or_none())
