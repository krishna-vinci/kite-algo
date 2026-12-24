"""Allow an administratively cancelled flatten to close its resume slot."""

from alembic import op

revision = "20261207_000058"
down_revision = "20260928_000057"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE public.strategy_flatten_operations "
        "DROP CONSTRAINT IF EXISTS strategy_flatten_operations_status_check, "
        "DROP CONSTRAINT IF EXISTS ck_sfo_status, "
        "ADD CONSTRAINT ck_sfo_status "
        "CHECK (status IN ('complete','in_progress','blocked','cancelled'))"
    )
    op.execute("DROP INDEX public.uq_sfo_open_scope")
    op.execute(
        "CREATE UNIQUE INDEX uq_sfo_open_scope "
        "ON public.strategy_flatten_operations (account_id, strategy_id, execution_environment) "
        "WHERE status NOT IN ('complete', 'cancelled')"
    )


def downgrade() -> None:
    # An existing cancellation cannot be relabelled as completed or reopened.
    op.execute(
        "ALTER TABLE public.strategy_flatten_operations "
        "DROP CONSTRAINT ck_sfo_status, ADD CONSTRAINT strategy_flatten_operations_status_check "
        "CHECK (status IN ('complete','in_progress','blocked'))"
    )
    op.execute("DROP INDEX public.uq_sfo_open_scope")
    op.execute(
        "CREATE UNIQUE INDEX uq_sfo_open_scope "
        "ON public.strategy_flatten_operations (account_id, strategy_id, execution_environment) "
        "WHERE status <> 'complete'"
    )
