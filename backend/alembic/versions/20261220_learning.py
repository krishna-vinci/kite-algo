"""Owner-approved research memories independent of the financial journal."""

from alembic import op

revision = "20261220_learning"
down_revision = "20261220_threads"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE assistant_memory (
            owner TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL,
            scope TEXT NOT NULL, source_id TEXT, body TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            status TEXT NOT NULL CHECK (status IN ('saved','suggested','rejected')),
            citations TEXT[] NOT NULL DEFAULT '{}',
            share BOOLEAN NOT NULL DEFAULT FALSE, synced BOOLEAN NOT NULL DEFAULT FALSE,
            PRIMARY KEY(owner,id)
        );
        CREATE TABLE assistant_memory_cleanup (
            owner TEXT NOT NULL, id TEXT NOT NULL, journal BOOLEAN NOT NULL,
            PRIMARY KEY(owner,id)
        );
        ALTER TABLE assistant_preferences ADD COLUMN shared BOOLEAN NOT NULL DEFAULT TRUE;
    """)


def downgrade():
    op.execute("""
        LOCK TABLE assistant_memory, assistant_memory_cleanup, assistant_preferences IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM assistant_memory) OR EXISTS (SELECT 1 FROM assistant_memory_cleanup)
               OR EXISTS (SELECT 1 FROM assistant_preferences WHERE NOT shared)
            THEN RAISE EXCEPTION 'Cannot discard memory records or privacy settings'; END IF;
        END $$;
        ALTER TABLE assistant_preferences DROP COLUMN shared;
        DROP TABLE assistant_memory_cleanup, assistant_memory;
    """)
