"""Correct proven Kite fill timestamps without changing attribution identity."""

from alembic import op


revision = "20261209_000063"
down_revision = "20261209_000062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        WITH candidates AS (
            SELECT f.account_id, f.trade_id, f.instrument_token,
                   f.fill_timestamp AS old_at,
                   (f.fill_timestamp AT TIME ZONE 'UTC') AT TIME ZONE 'Asia/Kolkata' AS new_at,
                   BTRIM(COALESCE(NULLIF(f.payload_json ->> 'fill_timestamp', ''),
                                  NULLIF(f.payload_json ->> 'exchange_timestamp', ''),
                                  NULLIF(f.payload_json ->> 'order_timestamp', ''))) AS raw_at
            FROM public.order_trade_fills f
            WHERE NOT (f.payload_json ? '_20261209_000063_fill_timestamp')
        )
        UPDATE public.order_trade_fills f
        SET fill_timestamp = c.new_at,
            payload_json = f.payload_json ||
                jsonb_build_object('_20261209_000063_fill_timestamp', c.old_at)
        FROM candidates c
        WHERE (f.account_id, f.trade_id) = (c.account_id, c.trade_id)
          AND (c.old_at AT TIME ZONE 'UTC') =
              CASE WHEN c.raw_at ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}([.][0-9]{1,6})?$'
                   AND pg_input_is_valid(c.raw_at, 'timestamp without time zone')
                   THEN CAST(c.raw_at AS timestamp) END
          -- An unchanged mapping set means an unchanged canonical or unresolved identity.
          AND NOT EXISTS (
              SELECT 1
              FROM public.instrument_broker_mappings m
              JOIN public.instrument_catalog_generations g_from ON g_from.id = m.valid_from_generation
              LEFT JOIN public.instrument_catalog_generations g_to ON g_to.id = m.valid_to_generation
              WHERE m.broker = 'kite' AND m.broker_token = c.instrument_token
                AND (g_from.published_at <= c.old_at AND
                     (g_to.published_at IS NULL OR g_to.published_at > c.old_at))
                    IS DISTINCT FROM
                    (g_from.published_at <= c.new_at AND
                     (g_to.published_at IS NULL OR g_to.published_at > c.new_at))
          )
          -- Without a matching mapping, the fallback identity includes the active generation.
          AND (
              NOT EXISTS (
                  SELECT 1 FROM public.instrument_catalog_generations g
                  WHERE g.published_at > c.new_at AND g.published_at <= c.old_at
              )
              OR EXISTS (
                  SELECT 1
                  FROM public.instrument_broker_mappings m
                  JOIN public.instrument_catalog_generations g_from ON g_from.id = m.valid_from_generation
                  LEFT JOIN public.instrument_catalog_generations g_to ON g_to.id = m.valid_to_generation
                  WHERE m.broker = 'kite' AND m.broker_token = c.instrument_token
                    AND g_from.published_at <= c.new_at
                    AND (g_to.published_at IS NULL OR g_to.published_at > c.old_at)
              )
          )
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE public.order_trade_fills
        SET fill_timestamp = CAST(payload_json ->> '_20261209_000063_fill_timestamp' AS timestamptz),
            payload_json = payload_json - '_20261209_000063_fill_timestamp'
        WHERE payload_json ? '_20261209_000063_fill_timestamp'
    """)
