"""Recover hosted work using the existing Kite write fence."""

from sqlalchemy import text


SINGLE_KITE_PLAN = """
    p.plan_kind = 'single_instrument'
    AND jsonb_array_length(p.resolved_plan -> 'legs') = 1
    AND p.resolved_plan -> 'legs' -> 0 ->> 'product' IN ('CNC', 'MIS')
"""
KITE_PLAN = f"({SINGLE_KITE_PLAN} OR p.plan_kind = 'target_weights')"
REJECTED_WITHOUT_FILLS = """(c.filled_quantity = 0 AND
    (c.state = 'rejected' OR (c.state = 'terminal' AND c.broker_status IS NOT DISTINCT FROM 'REJECTED'))
    AND NOT EXISTS (SELECT 1 FROM public.order_trade_fills f
                    WHERE f.account_id = c.account_id AND f.order_id = c.broker_order_id AND f.quantity > 0))"""

# Current steps bind the claim in the claim transaction. The attributed intent
# also identifies the claim by tag for steps written before that link existed.
STEP_WRITE_CLAIMS = """
    c.account_id = s.account_id AND c.source = 'hosted_adapter' AND NOT c.autoslice
    AND (c.claim_id = s.detail ->> 'kite_write_claim_id' OR EXISTS (
        SELECT 1 FROM public.live_order_intents i
        WHERE i.account_id = s.account_id AND i.idempotency_key = s.step_ref
          AND i.client_order_ref = c.client_order_ref
    ))
"""


async def reclaim_hosted_leases(conn):
    """Called while taking the writer lock, before starting the new consumer."""
    await conn.execute(f"""
        UPDATE public.live_plan_submissions s
        SET consumer_token = NULL, consumer_until = NULL
        FROM public.strategy_plans p
        WHERE s.plan_id = p.plan_id AND s.execution_environment = 'live'
          AND s.consumer_token IS NOT NULL AND {KITE_PLAN}
    """)


def interrupted_requests(db, limit):
    return db.execute(text(f"""
        SELECT r.request_id, r.status, r.dispatch_claim_id, p.plan_id, r.plan_hash, p.plan_hash AS current_hash,
               s.state AS step_state, s.broker_order_ids, s.detail ->> 'kite_write_claim_id' AS linked_claim,
               c.claim_id, c.broker_order_id, c.broker_status, c.state AS write_state
        FROM public.hosted_execution_requests r
        JOIN public.strategy_plans p ON p.plan_id = r.plan_id
        LEFT JOIN public.live_plan_submissions s ON s.plan_id = p.plan_id
        LEFT JOIN public.kite_write_claims c ON {STEP_WRITE_CLAIMS}
        WHERE r.execution_environment = 'live' AND {SINGLE_KITE_PLAN}
          AND r.status IN ('dispatching', 'dispatch_unresolved')
          AND (r.refusal_code IS DISTINCT FROM 'KITE_WRITE_OUTCOME_UNKNOWN'
               OR c.broker_order_id IS NOT NULL OR c.state IN ('not_sent', 'rejected'))
        ORDER BY r.updated_at, r.request_id LIMIT :limit
    """), {"limit": limit}).mappings().all()


def settled_portfolio_requests(db, limit):
    no_unknown_send = f"""
        NOT EXISTS (
            SELECT 1 FROM public.live_plan_submissions s
            WHERE s.plan_id = r.plan_id AND (
                EXISTS (SELECT 1 FROM public.kite_write_claims c WHERE {STEP_WRITE_CLAIMS}
                        AND NOT (({REJECTED_WITHOUT_FILLS} AND
                                  (s.broker_order_ids = '[]'::jsonb OR s.broker_order_ids ? COALESCE(c.broker_order_id, '')))
                                 OR (c.state = 'not_sent' AND c.broker_order_id IS NULL AND s.broker_order_ids = '[]'::jsonb)
                                 OR (c.state IN ('placed', 'working', 'terminal') AND c.broker_order_id IS NOT NULL
                                     AND s.broker_order_ids ? c.broker_order_id)))
                OR (SELECT count(*) FROM public.kite_write_claims c WHERE {STEP_WRITE_CLAIMS}) > 1
                OR (NOT EXISTS (SELECT 1 FROM public.kite_write_claims c WHERE {STEP_WRITE_CLAIMS})
                    AND s.broker_order_ids = '[]'::jsonb
                    AND (s.detail ->> 'kite_write_claim_id' IS NOT NULL OR (
                         s.state NOT IN ('pending', 'releasing', 'withheld', 'no_op')
                         AND s.detail ->> 'not_sent' IS DISTINCT FROM 'true')))
            )
        )
    """
    rows = db.execute(text(f"""
        SELECT r.request_id FROM public.hosted_execution_requests r
        JOIN public.strategy_plans p ON p.plan_id = r.plan_id
        WHERE r.execution_environment = 'live' AND r.status = 'dispatch_unresolved'
          AND p.plan_kind = 'target_weights' AND {no_unknown_send}
        ORDER BY r.updated_at LIMIT :limit FOR UPDATE OF r SKIP LOCKED
    """), {"limit": limit}).scalars().all()
    # Placement and materialization also lock the request. Read again after
    # acquiring it so a claim that committed during the first read is visible.
    return db.execute(text(f"""
        SELECT r.request_id,
            ARRAY(SELECT DISTINCT jsonb_array_elements_text(s.broker_order_ids)
                  FROM public.live_plan_submissions s WHERE s.plan_id = r.plan_id
                    AND NOT EXISTS (SELECT 1 FROM public.kite_write_claims c
                                    WHERE {STEP_WRITE_CLAIMS} AND {REJECTED_WITHOUT_FILLS})) AS orders,
            EXISTS (SELECT 1 FROM public.live_plan_submissions s JOIN public.kite_write_claims c
                    ON {STEP_WRITE_CLAIMS} WHERE s.plan_id = r.plan_id AND {REJECTED_WITHOUT_FILLS}) AS rejected
        FROM public.hosted_execution_requests r
        WHERE r.request_id = ANY(:requests) AND {no_unknown_send}
    """), {"requests": rows}).mappings().all() if rows else []


def portfolio_send_fenced(db, plan_id):
    rows = db.execute(text("""
        SELECT status, execution_detail FROM public.hosted_execution_requests
        WHERE plan_id = :plan AND execution_environment = 'live'
        ORDER BY request_id FOR UPDATE
    """), {"plan": plan_id}).mappings()
    return any(
        row["status"] == "dispatch_unresolved"
        or (row["status"] == "refused" and (
            row["execution_detail"].get("recovered_not_sent") or row["execution_detail"].get("recovered")
        ))
        for row in rows
    )


def restore_hosted_steps(db):
    """Make broker-backed steps visible to the ordinary outcome consumer."""
    db.execute(text(f"""
        UPDATE public.live_plan_submissions s
        SET state = 'pending', broker_order_ids = jsonb_build_array(c.broker_order_id),
            updated_at = NOW()
        FROM public.strategy_plans p, public.kite_write_claims c
        WHERE p.plan_id = s.plan_id AND {KITE_PLAN} AND {STEP_WRITE_CLAIMS}
          AND s.execution_environment = 'live'
          AND s.state IN ('pending', 'releasing', 'uncertain')
          AND s.broker_order_ids = '[]'::jsonb
          AND c.broker_order_id IS NOT NULL AND c.state IN ('placed', 'working', 'terminal')
          AND NOT (p.plan_kind = 'target_weights' AND {REJECTED_WITHOUT_FILLS})
          AND (s.consumer_until IS NULL OR s.consumer_until <= NOW())
          AND (SELECT count(*) FROM public.kite_write_claims c WHERE {STEP_WRITE_CLAIMS}) = 1
    """))

    # The existing rejection finalizer releases capacity, closes the work event
    # and settles the parent. A durable no-send refusal needs those effects too.
    db.execute(text(f"""
        WITH evidence AS (
            SELECT s.submission_id, c.state, COALESCE(r.refusal_code, c.broker_status) AS code
            FROM public.live_plan_submissions s
            JOIN public.strategy_plans p ON p.plan_id = s.plan_id
            LEFT JOIN public.kite_write_claims c ON {STEP_WRITE_CLAIMS}
            LEFT JOIN public.hosted_execution_requests r ON r.plan_id = p.plan_id
                AND r.status = 'refused' AND (r.execution_detail ->> 'recovered_not_sent' = 'true'
                    OR (p.plan_kind = 'target_weights' AND r.execution_detail ->> 'recovered' = 'true'))
            WHERE (p.plan_kind = 'target_weights' AND (r.request_id IS NOT NULL OR (
                {REJECTED_WITHOUT_FILLS} AND
                (SELECT count(*) FROM public.kite_write_claims c WHERE {STEP_WRITE_CLAIMS}) = 1
            )))
              OR ({SINGLE_KITE_PLAN} AND (
                  (c.state IN ('not_sent', 'rejected') AND c.broker_order_id IS NULL
                   AND (SELECT count(*) FROM public.kite_write_claims c WHERE {STEP_WRITE_CLAIMS}) = 1)
                  OR (c.claim_id IS NULL AND s.detail ->> 'kite_write_claim_id' IS NULL
                      AND r.request_id IS NOT NULL)
              ))
        )
        UPDATE public.live_plan_submissions s
        SET state = 'rejecting', detail = s.detail || jsonb_build_object(
            'not_sent', COALESCE(e.state = 'not_sent', TRUE),
            'refusal_code', COALESCE(e.code, 'ORDER_REJECTED'),
            'ordered_quantity', s.delta_snapshot -> 'quantity'
        ), updated_at = NOW()
        FROM evidence e
        WHERE e.submission_id = s.submission_id
          AND s.execution_environment = 'live'
          AND s.state IN ('pending', 'releasing', 'uncertain', 'withheld')
          AND s.broker_order_ids = '[]'::jsonb
          AND (s.consumer_until IS NULL OR s.consumer_until <= NOW())
    """))


def unsent_reservation_plans(db, limit):
    return db.execute(text(f"""
        SELECT DISTINCT r.plan_id
        FROM public.hosted_execution_requests r
        JOIN public.hosted_execution_requests capacity
            ON capacity.plan_id = r.plan_id AND capacity.hold_status <> 'none'
        WHERE r.status = 'refused' AND (r.execution_detail ->> 'recovered_not_sent' = 'true'
            OR (r.refusal_code = 'ORDER_REJECTED' AND r.execution_detail ->> 'recovered' = 'true'))
          AND capacity.hold_status IN ('active', 'renewed')
          AND NOT EXISTS (
              SELECT 1 FROM public.live_plan_submissions s
              WHERE s.plan_id = r.plan_id AND (s.state NOT IN ('rejected', 'no_op')
                  OR (s.broker_order_ids <> '[]'::jsonb AND NOT EXISTS (
                      SELECT 1 FROM public.kite_write_claims c WHERE {STEP_WRITE_CLAIMS} AND {REJECTED_WITHOUT_FILLS}
                  )))
          )
        LIMIT :limit
    """), {"limit": limit}).scalars().all()
