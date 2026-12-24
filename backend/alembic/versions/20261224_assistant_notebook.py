"""Private research notes. Chat and workflow retention never cascade here."""

from alembic import op

revision = "20261224_assistant_notebook"
down_revision = "20261223_paper_minute_marks"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE assistant_notes (
            owner text NOT NULL, id text NOT NULL, day date NOT NULL,
            created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL,
            version integer NOT NULL DEFAULT 1, period text, payload jsonb NOT NULL,
            PRIMARY KEY(owner,id)
        );
        CREATE INDEX assistant_notes_days ON assistant_notes(owner,day DESC,created_at DESC,id);
        CREATE TABLE assistant_note_changes (
            owner text NOT NULL, request_id text NOT NULL, note_id text NOT NULL,
            changed_at timestamptz NOT NULL, previous jsonb,
            PRIMARY KEY(owner,request_id),
            FOREIGN KEY(owner,note_id) REFERENCES assistant_notes(owner,id)
        );
    """)


def downgrade():
    op.execute("""
        LOCK TABLE assistant_notes, assistant_workflows, assistant_workflow_previews
            IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM assistant_notes)
              OR EXISTS (SELECT 1 FROM assistant_workflows WHERE recipe->>'kind'='notebook')
              OR EXISTS (SELECT 1 FROM assistant_workflow_previews WHERE recipe->>'kind'='notebook')
            THEN RAISE EXCEPTION 'Cannot discard notebook data'; END IF;
        END $$;
        DROP TABLE assistant_note_changes, assistant_notes;
    """)
