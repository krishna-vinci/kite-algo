"""Persist the approved account-close manifest and its progress."""

from alembic import op

revision = "20261207_000061"
down_revision = "20261207_000060"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE public.reduction_operations
            ADD COLUMN retained_own_qty integer NOT NULL DEFAULT 0
                CONSTRAINT ck_reduction_operations_retained_own_qty CHECK (retained_own_qty >= 0);
        CREATE TABLE public.account_close_operations (
            operation_id text NOT NULL,
            account_id text NOT NULL,
            actor text NOT NULL,
            reason text NOT NULL,
            trading_day date NOT NULL,
            previous_id text,
            state text NOT NULL,
            manifest jsonb NOT NULL,
            progress jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL,
            CONSTRAINT pk_account_close_operations PRIMARY KEY (operation_id),
            CONSTRAINT fk_account_close_previous FOREIGN KEY (previous_id)
                REFERENCES public.account_close_operations (operation_id),
            CONSTRAINT ck_account_close_state CHECK (state IN ('open', 'working', 'blocked', 'complete'))
        );
        CREATE UNIQUE INDEX account_close_open_account ON public.account_close_operations (account_id)
            WHERE state IN ('open', 'working');
    """)


def downgrade() -> None:
    op.execute("DROP TABLE public.account_close_operations")
    op.execute("ALTER TABLE public.reduction_operations DROP COLUMN retained_own_qty")
