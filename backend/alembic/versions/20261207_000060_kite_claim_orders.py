"""Keep durable physical order membership for Kite write claims."""

from alembic import op

revision = "20261207_000060"
down_revision = "20261207_000059"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE public.kite_write_claims
            ADD COLUMN autoslice boolean NOT NULL DEFAULT false,
            ADD COLUMN receipt_kind text,
            ADD COLUMN reconcile_reason text;
        CREATE TABLE public.kite_write_claim_orders (
            claim_id text NOT NULL CONSTRAINT fk_kite_write_claim_orders_claim
                REFERENCES public.kite_write_claims (claim_id),
            account_id text NOT NULL,
            broker_order_id text NOT NULL,
            quantity integer,
            observed_filled_quantity integer,
            observed_at timestamptz,
            CONSTRAINT pk_kite_write_claim_orders PRIMARY KEY (account_id, broker_order_id)
        );
        CREATE INDEX kite_write_claim_orders_claim ON public.kite_write_claim_orders (claim_id);
    """)


def downgrade() -> None:
    op.execute("DROP TABLE public.kite_write_claim_orders")
    op.execute("""
        ALTER TABLE public.kite_write_claims
            DROP COLUMN reconcile_reason,
            DROP COLUMN receipt_kind,
            DROP COLUMN autoslice
    """)
