"""Optional in-app assistant. No dependencies on trading tables."""

from alembic import op

revision = "20261220_assistant"
down_revision = "20261218_setup_loss"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE assistant_turns (
            owner TEXT NOT NULL, id TEXT NOT NULL, thread_id TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL, payload JSONB,
            PRIMARY KEY (owner, id)
        );
        CREATE INDEX assistant_history ON assistant_turns(owner, created_at DESC);
        CREATE TABLE assistant_watches (
            owner TEXT NOT NULL, id TEXT NOT NULL, rule JSONB NOT NULL,
            paused BOOLEAN NOT NULL DEFAULT FALSE, status TEXT NOT NULL,
            last_check TIMESTAMPTZ, next_check TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (owner, id)
        );
        CREATE INDEX assistant_due ON assistant_watches(next_check) WHERE NOT paused;
        CREATE TABLE assistant_notices (
            owner TEXT NOT NULL, watch_id TEXT NOT NULL, id TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL, payload JSONB NOT NULL,
            PRIMARY KEY (owner, watch_id, id),
            FOREIGN KEY (owner, watch_id) REFERENCES assistant_watches(owner, id) ON DELETE CASCADE
        );
        CREATE TABLE assistant_preferences (
            owner TEXT NOT NULL, scope TEXT NOT NULL, id TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (owner, scope)
        );
    """)


def downgrade():
    op.execute("""
        LOCK TABLE assistant_turns, assistant_watches, assistant_preferences IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM assistant_turns) OR EXISTS (SELECT 1 FROM assistant_watches)
                OR EXISTS (SELECT 1 FROM assistant_preferences)
            THEN RAISE EXCEPTION 'Cannot discard assistant data'; END IF;
        END $$;
        DROP TABLE assistant_notices, assistant_watches, assistant_turns, assistant_preferences;
    """)
