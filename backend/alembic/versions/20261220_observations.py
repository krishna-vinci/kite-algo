"""Five-minute NIFTY market context. Never write to the journal or execution tables."""

from alembic import op

revision = "20261220_observations"
down_revision = "20261220_research_rules"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE assistant_option_samples (
            slot TIMESTAMPTZ PRIMARY KEY,
            observed_at TIMESTAMPTZ NOT NULL UNIQUE,
            payload JSONB NOT NULL,
            CHECK (observed_at >= slot AND observed_at < slot + interval '5 minutes')
        );

        -- Market context only. Use the existing journal's authorized source keys
        -- before joining. A trade need not involve NIFTY or any sampled contract.
        CREATE VIEW assistant_journal_observations AS
        WITH events(source, scope, event_key, occurred_at) AS (
            SELECT 'live_fill', account_id, trade_id, fill_timestamp FROM order_trade_fills
            UNION ALL
            SELECT 'paper_fill', account_scope, trade_id, trade_timestamp FROM paper_trades
            UNION ALL
            SELECT 'decision', run_id::text, id::text, occurred_at FROM journal_decision_events
            UNION ALL
            SELECT 'timeline', environment_id::text, id::text, occurred_at FROM journal_timeline_events
            UNION ALL
            SELECT 'intervention', strategy_run_id,
                   metadata #>> '{manual_intervention,incident,incident_id}',
                   (metadata #>> '{manual_intervention,incident,detected_at}')::timestamptz
            FROM option_run_states
            WHERE metadata #>> '{manual_intervention,incident,detected_at}' IS NOT NULL
        )
        SELECT e.*, s.observed_at AS nifty_context_at
        FROM events e LEFT JOIN LATERAL (
            SELECT observed_at FROM assistant_option_samples
            WHERE observed_at <= e.occurred_at
              AND observed_at > e.occurred_at - interval '5 minutes'
              AND payload->>'status' IN ('ok', 'partial')
            ORDER BY observed_at DESC LIMIT 1
        ) s ON true;
    """)


def downgrade():
    op.execute("""
        LOCK TABLE assistant_option_samples IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM assistant_option_samples)
            THEN RAISE EXCEPTION 'Cannot discard option observations'; END IF;
        END $$;
        DROP VIEW assistant_journal_observations;
        DROP TABLE assistant_option_samples;
    """)
