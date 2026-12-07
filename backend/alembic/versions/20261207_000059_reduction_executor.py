"""Durable Kite write claims, reduction operations, and write budget."""

from alembic import op

revision = "20261207_000059"
down_revision = "20261207_000058"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.kite_write_claims (
            claim_id text CONSTRAINT pk_kite_write_claims PRIMARY KEY,
            account_id text NOT NULL,
            exchange text NOT NULL,
            tradingsymbol text NOT NULL,
            product text NOT NULL,
            side text NOT NULL CONSTRAINT ck_kite_write_claims_side CHECK (side IN ('BUY', 'SELL')),
            quantity integer NOT NULL CONSTRAINT ck_kite_write_claims_quantity CHECK (quantity > 0),
            purpose text NOT NULL CONSTRAINT ck_kite_write_claims_purpose CHECK (purpose IN ('entry', 'reduction', 'other')),
            client_order_ref text NOT NULL,
            broker_order_id text,
            state text NOT NULL CONSTRAINT ck_kite_write_claims_state CHECK (
                state IN ('pending', 'placed', 'working', 'terminal', 'unknown', 'not_sent', 'rejected')
            ),
            broker_status text,
            filled_quantity integer NOT NULL DEFAULT 0,
            fills_accounted_quantity integer NOT NULL DEFAULT 0,
            source text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX kite_write_claims_open ON public.kite_write_claims (account_id, exchange, tradingsymbol, product)
            WHERE state IN ('pending', 'placed', 'working', 'unknown')
               OR (state = 'terminal' AND fills_accounted_quantity < filled_quantity);
        CREATE UNIQUE INDEX kite_write_claims_ref ON public.kite_write_claims (account_id, client_order_ref);

        CREATE TABLE public.reduction_operations (
            op_id text CONSTRAINT pk_reduction_operations PRIMARY KEY,
            parent_id text,
            chain_key text NOT NULL CONSTRAINT uq_reduction_operations_chain_key UNIQUE,
            account_id text NOT NULL,
            exchange text NOT NULL,
            tradingsymbol text NOT NULL,
            instrument_token bigint NOT NULL,
            product text NOT NULL,
            strategy_id text,
            run_id text,
            authority_kind text NOT NULL,
            operation_id text NOT NULL,
            actor text NOT NULL,
            reason text NOT NULL,
            close_side text CONSTRAINT ck_reduction_operations_close_side CHECK (close_side IN ('BUY', 'SELL')),
            target_qty integer,
            fingerprint text NOT NULL,
            rounds_used smallint NOT NULL DEFAULT 0
                CONSTRAINT ck_reduction_operations_rounds_used CHECK (rounds_used BETWEEN 0 AND 3),
            filled_qty integer NOT NULL DEFAULT 0,
            state text NOT NULL CONSTRAINT ck_reduction_operations_state CHECK (
                state IN ('open', 'working', 'closed', 'partial', 'blocked', 'uncertain', 'exhausted',
                          'noop', 'mismatch', 'sign_changed', 'administratively_closed')
            ),
            accounting_complete boolean NOT NULL DEFAULT false,
            ledger_version bigint,
            last_error jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        );

        CREATE TABLE public.reduction_operation_orders (
            op_id text NOT NULL CONSTRAINT fk_reduction_operation_orders_op
                REFERENCES public.reduction_operations (op_id),
            round_no smallint NOT NULL,
            slice_no integer NOT NULL,
            intent_id text CONSTRAINT fk_reduction_operation_orders_intent
                REFERENCES public.live_order_intents (intent_id),
            claim_id text CONSTRAINT fk_reduction_operation_orders_claim
                REFERENCES public.kite_write_claims (claim_id),
            tag text NOT NULL,
            qty integer NOT NULL,
            broker_order_id text,
            status text,
            filled_qty integer NOT NULL DEFAULT 0,
            fills_ingested_qty integer NOT NULL DEFAULT 0,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT pk_reduction_operation_orders PRIMARY KEY (op_id, round_no, slice_no)
        );

        CREATE TABLE public.kite_write_budget (
            day date CONSTRAINT pk_kite_write_budget PRIMARY KEY,
            count integer NOT NULL CONSTRAINT ck_kite_write_budget_count CHECK (count BETWEEN 0 AND 3000),
            minute_window jsonb NOT NULL DEFAULT '[]'::jsonb
        );
    """)


def downgrade() -> None:
    op.execute("DROP TABLE public.kite_write_budget")
    op.execute("DROP TABLE public.reduction_operation_orders")
    op.execute("DROP TABLE public.reduction_operations")
    op.execute("DROP TABLE public.kite_write_claims")
