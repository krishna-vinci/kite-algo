"""Keep one row per instrument mapping period and two raw payloads per exchange.

Every refresh used to copy all mappings and keep every raw payload. Neighbouring
copies with the same identity are merged, so a lookup for any past time still
finds the same instrument.
"""

from alembic import op

revision = "20261209_000062"
down_revision = "20261207_000061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL work_mem = '512MB'")
    # The catalog publisher's own lock: a refresh cannot commit between the copy and the swap.
    op.execute("SELECT pg_advisory_xact_lock(700100200)")
    op.execute("""
        CREATE TEMP TABLE kept_mappings ON COMMIT DROP AS
        WITH ordered AS (
            SELECT m.*, g.published_at,
                   (m.valid_from_generation IS DISTINCT FROM lag(m.valid_to_generation) OVER same)::int AS starts
            FROM public.instrument_broker_mappings m
            JOIN public.instrument_catalog_generations g ON g.id = m.valid_from_generation
            WINDOW same AS (
                PARTITION BY m.instrument_id, m.broker, m.broker_exchange, m.broker_symbol,
                             m.broker_token, m.broker_exchange_token
                ORDER BY g.published_at, g.created_at
            )
        ), periods AS (
            SELECT *, sum(starts) OVER (
                PARTITION BY instrument_id, broker, broker_exchange, broker_symbol,
                             broker_token, broker_exchange_token
                ORDER BY published_at, valid_from_generation
            ) AS period
            FROM ordered
        )
        SELECT (array_agg(mapping_id ORDER BY published_at DESC))[1] AS mapping_id,
               instrument_id, broker, broker_exchange, broker_symbol, broker_token, broker_exchange_token,
               (array_agg(valid_from_generation ORDER BY published_at))[1] AS valid_from_generation,
               (array_agg(valid_to_generation ORDER BY published_at DESC))[1] AS valid_to_generation,
               bool_or(is_current) AS is_current,
               min(first_seen_at) AS first_seen_at, max(last_seen_at) AS last_seen_at
        FROM periods
        GROUP BY instrument_id, broker, broker_exchange, broker_symbol, broker_token,
                 broker_exchange_token, period;

        TRUNCATE public.instrument_broker_mappings;
        INSERT INTO public.instrument_broker_mappings
            (mapping_id, instrument_id, broker, broker_exchange, broker_symbol, broker_token,
             broker_exchange_token, valid_from_generation, valid_to_generation, is_current,
             first_seen_at, last_seen_at)
        SELECT mapping_id, instrument_id, broker, broker_exchange, broker_symbol, broker_token,
               broker_exchange_token, valid_from_generation, valid_to_generation, is_current,
               first_seen_at, last_seen_at
        FROM kept_mappings;
        DROP INDEX IF EXISTS public.idx_instrument_mapping_current_token;

        CREATE TEMP TABLE kept_payloads ON COMMIT DROP AS
        SELECT s.*
        FROM public.instrument_catalog_staging s
        JOIN (
            SELECT g.id, accepted.exchange,
                   row_number() OVER (
                       PARTITION BY accepted.exchange ORDER BY g.published_at DESC, g.created_at DESC
                   ) AS age
            FROM public.instrument_catalog_generations g
            CROSS JOIN LATERAL unnest(g.accepted_exchanges) AS accepted(exchange)
            WHERE g.status IN ('published', 'degraded')
        ) recent ON recent.id = s.generation_id AND recent.exchange = s.source_exchange AND recent.age <= 2;
        TRUNCATE public.instrument_catalog_staging;
        INSERT INTO public.instrument_catalog_staging SELECT * FROM kept_payloads;
    """)


def downgrade() -> None:
    """The removed copies held nothing the kept rows do not; only the index returns."""
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_instrument_mapping_current_token
            ON public.instrument_broker_mappings (broker, broker_token) WHERE is_current;
    """)
