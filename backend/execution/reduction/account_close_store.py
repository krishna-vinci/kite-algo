"""Durable account-close manifests and independent coordinate checkpoints."""

import json
from uuid import uuid4

from sqlalchemy import text


class AccountCloseStore:
    def __init__(self, session_factory):
        self.session_factory = session_factory

    def get(self, operation_id):
        with self.session_factory() as db:
            row = db.execute(text("SELECT * FROM public.account_close_operations WHERE operation_id = :id"),
                             {"id": operation_id}).mappings().one_or_none()
            return dict(row) if row else None

    def active(self, account_id):
        with self.session_factory() as db:
            row = db.execute(text("""
                SELECT * FROM public.account_close_operations
                WHERE account_id = :account AND state IN ('open', 'working')
            """), {"account": account_id}).mappings().one_or_none()
            return dict(row) if row else None

    def create(self, account_id, actor, reason, day, manifest, now):
        operation_id = "ac_" + uuid4().hex
        with self.session_factory.begin() as db:
            db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                       {"key": f"account-close-entry:{account_id}"})
            row = db.execute(text("""
                INSERT INTO public.account_close_operations
                    (operation_id, account_id, actor, reason, trading_day, previous_id,
                     state, manifest, created_at, updated_at)
                VALUES (:id, :account, :actor, :reason, :day,
                    (SELECT CASE WHEN state = 'blocked' THEN operation_id END FROM public.account_close_operations
                     WHERE account_id = :account
                     ORDER BY created_at DESC, operation_id DESC LIMIT 1),
                    'open', CAST(:manifest AS jsonb), :now, :now)
                RETURNING *
            """), dict(id=operation_id, account=account_id, actor=actor, reason=reason, day=day,
                       manifest=json.dumps(manifest), now=now)).mappings().one()
            return dict(row)

    def save(self, operation_id, now, changes, *, state=None):
        with self.session_factory.begin() as db:
            db.execute(text("""
                UPDATE public.account_close_operations
                SET progress = progress || CAST(:changes AS jsonb), updated_at = :now,
                    state = COALESCE(:state, state)
                WHERE operation_id = :id
            """), dict(id=operation_id, changes=json.dumps(changes), now=now, state=state))

    @staticmethod
    def save_lanes_closed(db, operation_id, now):
        db.execute(text("""
            UPDATE public.account_close_operations
            SET progress = progress || '{"lanes_closed": true}'::jsonb, updated_at = :now
            WHERE operation_id = :id
        """), {"id": operation_id, "now": now})

    def active_ids(self, now, day):
        with self.session_factory() as db:
            return list(db.execute(text("""
                SELECT operation_id FROM public.account_close_operations
                WHERE state IN ('open', 'working')
                  AND (trading_day = :day OR updated_at <= :now - interval '10 minutes')
                ORDER BY updated_at, operation_id LIMIT 100
            """), dict(now=now, day=day)).scalars())

    def books(self, account_id):
        with self.session_factory() as db:
            rows = db.execute(text("""
                SELECT p.strategy_id, p.exchange, p.tradingsymbol, p.product, p.instrument_token,
                       p.net_quantity AS quantity, p.unresolved_reason, r.strategy_run_id AS run_id
                FROM public.strategy_position_projection p
                LEFT JOIN LATERAL (
                    SELECT strategy_run_id FROM public.strategy_run_bindings
                    WHERE account_id = p.account_id AND strategy_id = p.strategy_id
                      AND execution_environment = 'live'
                    ORDER BY bound_at DESC, strategy_run_id LIMIT 1
                ) r ON true
                WHERE p.account_id = :account AND p.execution_environment = 'live' AND p.net_quantity <> 0
                ORDER BY p.exchange, p.tradingsymbol, p.product, p.strategy_id, p.identity_key
            """), {"account": account_id}).mappings().all()
            return [dict(row) for row in rows]

    def child(self, authority_id):
        with self.session_factory() as db:
            row = db.execute(text("""
                SELECT op_id, state, accounting_complete, filled_qty FROM public.reduction_operations
                WHERE operation_id = :id AND authority_kind = 'account_close'
            """), {"id": authority_id}).mappings().one_or_none()
            return dict(row) if row else None

    def known_entry(self, account_id, order_id):
        with self.session_factory() as db:
            return db.execute(text("""
                SELECT 1 FROM public.kite_write_claims c
                WHERE c.account_id = :account AND c.purpose = 'entry'
                  AND (c.broker_order_id = :id OR EXISTS (
                      SELECT 1 FROM public.kite_write_claim_orders o
                      WHERE o.claim_id = c.claim_id AND o.broker_order_id = :id
                  ))
            """), {"account": account_id, "id": order_id}).first() is not None

    def unsettled(self, account_id, coordinate=None):
        with self.session_factory() as db:
            return db.execute(text("""
                SELECT 1 FROM public.kite_write_claims
                WHERE account_id = :account
                  AND (CAST(:exchange AS text) IS NULL OR
                       (exchange, tradingsymbol, product) = (:exchange, :symbol, :product))
                  AND (state IN ('pending', 'unknown') OR
                       (state = 'terminal' AND fills_accounted_quantity < filled_quantity) OR
                       (CAST(:exchange AS text) IS NULL AND state IN ('placed', 'working')))
                LIMIT 1
            """), dict(account=account_id, **dict(zip(("exchange", "symbol", "product"),
                                                     coordinate or (None, None, None))))).first() is not None
