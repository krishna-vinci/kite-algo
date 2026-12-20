"""Public market observations, independent of chat retention."""

from alembic import op

revision = "20261220_daily_briefs"
down_revision = "20261220_observations"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE assistant_daily_briefs (
            session_date DATE PRIMARY KEY,
            observed_at TIMESTAMPTZ NOT NULL,
            calculation_version INTEGER NOT NULL,
            summary TEXT NOT NULL,
            report JSONB NOT NULL
        );
    """)


def downgrade():
    op.execute("""
        LOCK TABLE assistant_daily_briefs IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM assistant_daily_briefs)
            THEN RAISE EXCEPTION 'Cannot discard market reports'; END IF;
        END $$;
        DROP TABLE assistant_daily_briefs;
    """)
