"""Confirmed, owner-scoped research schedules. No trading outbox dependencies."""

from alembic import op

revision = "20261220_research_rules"
down_revision = "20261220_market_history"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE assistant_workflow_previews (
            owner TEXT NOT NULL, id TEXT NOT NULL, recipe JSONB NOT NULL,
            workflow_id TEXT, version INT, next_run TIMESTAMPTZ, expires_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (owner,id)
        );
        CREATE TABLE assistant_workflows (
            owner TEXT NOT NULL, id TEXT NOT NULL, recipe JSONB NOT NULL,
            version INT NOT NULL DEFAULT 1, paused BOOLEAN NOT NULL DEFAULT false,
            archived BOOLEAN NOT NULL DEFAULT false,
            next_run TIMESTAMPTZ, lease_until TIMESTAMPTZ, last_run TIMESTAMPTZ,
            last_status TEXT NOT NULL DEFAULT 'Ready',
            streak INT NOT NULL DEFAULT 0, notified BOOLEAN NOT NULL DEFAULT false,
            PRIMARY KEY (owner,id)
        );
        CREATE INDEX assistant_workflows_due ON assistant_workflows(next_run)
            WHERE NOT paused AND NOT archived;
        CREATE TABLE assistant_workflow_runs (
            owner TEXT NOT NULL, id TEXT NOT NULL, workflow_id TEXT NOT NULL,
            version INT NOT NULL, recipe JSONB NOT NULL, logical_at TIMESTAMPTZ NOT NULL,
            summary TEXT NOT NULL, result JSONB NOT NULL, notice BOOLEAN NOT NULL,
            PRIMARY KEY (owner,id),
            UNIQUE (owner,workflow_id,version,logical_at),
            FOREIGN KEY (owner,workflow_id) REFERENCES assistant_workflows(owner,id)
        );
        CREATE INDEX assistant_workflow_notices ON assistant_workflow_runs(owner,logical_at DESC)
            WHERE notice;
    """)


def downgrade():
    op.execute("""
        LOCK TABLE assistant_workflows, assistant_workflow_previews IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM assistant_workflows)
                OR EXISTS (SELECT 1 FROM assistant_workflow_previews)
            THEN RAISE EXCEPTION 'Cannot discard research workflows'; END IF;
        END $$;
        DROP TABLE assistant_workflow_runs, assistant_workflows, assistant_workflow_previews;
    """)
