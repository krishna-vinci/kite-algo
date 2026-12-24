"""Keep existing account caps automatic, including a zero threshold."""

from alembic import op

revision = "20261218_account_loss_modes"
down_revision = "20261218_session_decisions"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE public.platform_live_settings
            ADD COLUMN IF NOT EXISTS account_daily_loss_mode TEXT,
            ADD COLUMN IF NOT EXISTS loss_alert_state TEXT,
            ADD COLUMN IF NOT EXISTS loss_alert_claimed_at TIMESTAMPTZ;
        UPDATE public.platform_live_settings
            SET account_daily_loss_mode = CASE WHEN account_daily_loss_cap_inr IS NULL
                THEN 'disabled' ELSE 'automatic' END
            WHERE account_daily_loss_mode IS NULL;
        ALTER TABLE public.platform_live_settings
            ALTER COLUMN account_daily_loss_mode SET NOT NULL,
            ALTER COLUMN account_daily_loss_mode SET DEFAULT 'disabled',
            DROP CONSTRAINT IF EXISTS ck_platform_account_loss_mode;
        ALTER TABLE public.platform_live_settings ADD CONSTRAINT ck_platform_account_loss_mode CHECK (
            (account_daily_loss_mode = 'disabled' AND account_daily_loss_cap_inr IS NULL)
            OR (account_daily_loss_mode IN ('alert_only', 'automatic')
                AND account_daily_loss_cap_inr IS NOT NULL AND account_daily_loss_cap_inr >= 0
                AND account_daily_loss_cap_inr < 1e16)
        );
        ALTER TABLE public.platform_live_settings_audit
            ADD COLUMN IF NOT EXISTS previous_account_daily_loss_mode TEXT,
            ADD COLUMN IF NOT EXISTS account_daily_loss_mode TEXT;
    """)


def downgrade():
    # Old binaries would enforce every alert-only threshold. Require an owner decision.
    op.execute("""
        LOCK TABLE public.platform_live_settings IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.platform_live_settings WHERE account_daily_loss_mode = 'alert_only')
            THEN RAISE EXCEPTION 'Choose automatic or disabled before downgrade'; END IF;
        END $$;
        ALTER TABLE public.platform_live_settings_audit
            DROP COLUMN previous_account_daily_loss_mode, DROP COLUMN account_daily_loss_mode;
        ALTER TABLE public.platform_live_settings
            DROP COLUMN account_daily_loss_mode, DROP COLUMN loss_alert_state,
            DROP COLUMN loss_alert_claimed_at;
    """)
