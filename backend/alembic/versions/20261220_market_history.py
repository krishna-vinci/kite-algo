"""Append-only NIFTY membership and consolidated earnings observations."""

from alembic import op

revision = "20261220_market_history"
down_revision = "20261220_assistant"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE assistant_nifty_history (
            observed_at TIMESTAMPTZ PRIMARY KEY,
            members JSONB NOT NULL
        );
        CREATE TABLE assistant_earnings_history (
            symbol TEXT NOT NULL,
            confirmed_at TIMESTAMPTZ NOT NULL,
            observed_at TIMESTAMPTZ NOT NULL,
            period_end DATE,
            published_at TIMESTAMPTZ,
            profit NUMERIC,
            yoy NUMERIC,
            source_url TEXT NOT NULL,
            PRIMARY KEY(symbol, confirmed_at)
        );
    """)


def downgrade():
    op.execute("""
        LOCK TABLE assistant_nifty_history, assistant_earnings_history IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM assistant_nifty_history)
               OR EXISTS (SELECT 1 FROM assistant_earnings_history)
            THEN RAISE EXCEPTION 'Cannot discard dated market evidence'; END IF;
        END $$;
        DROP TABLE assistant_nifty_history, assistant_earnings_history;
    """)
