"""Names and visit timestamps for the signed-in assistant."""

from alembic import op

revision = "20261220_threads"
down_revision = "20261220_daily_briefs"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE INDEX assistant_thread_turns ON assistant_turns(owner, thread_id, created_at DESC, id DESC);
        CREATE TABLE assistant_threads (
            owner TEXT NOT NULL, id TEXT NOT NULL,
            title TEXT NOT NULL, scope TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (owner,id)
        );
        INSERT INTO assistant_threads(owner,id,title,scope,updated_at)
        SELECT DISTINCT ON (owner,thread_id) owner, thread_id,
            left(coalesce(first_value(payload->>'text') OVER (
                PARTITION BY owner,thread_id ORDER BY created_at,id), 'New chat'), 80),
            coalesce(payload->>'scope','NIFTY'), created_at
        FROM assistant_turns WHERE payload IS NOT NULL
        ORDER BY owner,thread_id,created_at DESC,id DESC;

        CREATE TABLE assistant_visits (
            owner TEXT PRIMARY KEY, seen_at TIMESTAMPTZ NOT NULL
        );
    """)


def downgrade():
    op.execute("""
        LOCK TABLE assistant_threads, assistant_visits IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM assistant_threads) OR EXISTS (SELECT 1 FROM assistant_visits)
            THEN RAISE EXCEPTION 'Cannot discard assistant threads or visits'; END IF;
        END $$;
        DROP TABLE assistant_visits, assistant_threads;
        DROP INDEX assistant_thread_turns;
    """)
