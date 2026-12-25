"""Single admin password set from the browser. One row; only digests are stored."""

from alembic import op

revision = "20261225_admin_credential"
down_revision = "20261224_assistant_notebook"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE app_admin_credential (
            id smallint PRIMARY KEY CHECK (id = 1),
            password_hash text,
            version integer NOT NULL DEFAULT 0,
            setup_digest text,
            setup_expires_at timestamptz,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)


def downgrade():
    # Dropping a set password would silently revive the old environment one.
    op.execute("""
        LOCK TABLE app_admin_credential IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM app_admin_credential WHERE password_hash IS NOT NULL)
            THEN RAISE EXCEPTION 'Cannot discard the admin password'; END IF;
        END $$;
        DROP TABLE app_admin_credential;
    """)
