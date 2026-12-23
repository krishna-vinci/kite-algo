"""Keep minute-end Practice marks and immediate position changes."""

from alembic import op

revision = "20261223_paper_minute_marks"
down_revision = "20261222_assistant_workspace"
branch_labels = depends_on = None


def upgrade():
    op.execute("""
CREATE OR REPLACE FUNCTION public.journal_capture_paper_position() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    position_changed boolean := TG_OP <> 'UPDATE';
BEGIN
    IF TG_OP = 'UPDATE' THEN
        position_changed := (NEW.net_quantity, NEW.average_price, NEW.buy_quantity, NEW.sell_quantity,
                             NEW.buy_value, NEW.sell_value, NEW.realized_pnl)
            IS DISTINCT FROM (OLD.net_quantity, OLD.average_price, OLD.buy_quantity, OLD.sell_quantity,
                              OLD.buy_value, OLD.sell_value, OLD.realized_pnl);
        IF NOT position_changed AND date_trunc('minute', NEW.updated_at) = date_trunc('minute', OLD.updated_at) THEN
            RETURN NEW;
        END IF;
    END IF;

    -- paper_positions holds the current tick. Save the last actual mark before
    -- crossing a minute, changing exposure or removing the position.
    IF TG_OP <> 'INSERT' THEN
        INSERT INTO public.journal_v3_position_observations VALUES (
            'paper', OLD.account_scope, OLD.instrument_token, OLD.product,
            OLD.updated_at, OLD.net_quantity, CASE WHEN OLD.net_quantity <> 0
                THEN OLD.average_price + OLD.unrealized_pnl / OLD.net_quantity END
        ) ON CONFLICT DO NOTHING;
        IF TG_OP = 'DELETE' OR NOT position_changed THEN
            RETURN NULL;
        END IF;
    END IF;

    INSERT INTO public.journal_v3_position_observations VALUES (
        'paper', NEW.account_scope, NEW.instrument_token, NEW.product,
        NEW.updated_at, NEW.net_quantity, CASE WHEN NEW.net_quantity <> 0
            THEN NEW.average_price + NEW.unrealized_pnl / NEW.net_quantity END
    ) ON CONFLICT (environment, account_id, instrument_token, product, observed_at)
        DO UPDATE SET quantity = EXCLUDED.quantity, mark = EXCLUDED.mark;
    RETURN NEW;
END
$$;
CREATE OR REPLACE TRIGGER journal_capture_paper_position
AFTER INSERT OR UPDATE OR DELETE ON public.paper_positions
FOR EACH ROW EXECUTE FUNCTION public.journal_capture_paper_position();
""")


def downgrade():
    op.execute("""
CREATE OR REPLACE FUNCTION public.journal_capture_paper_position() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO public.journal_v3_position_observations VALUES (
        'paper', NEW.account_scope, NEW.instrument_token, NEW.product,
        NEW.updated_at, NEW.net_quantity, CASE WHEN NEW.net_quantity <> 0
            THEN NEW.average_price + NEW.unrealized_pnl / NEW.net_quantity END
    ) ON CONFLICT (environment, account_id, instrument_token, product, observed_at)
        DO UPDATE SET quantity = EXCLUDED.quantity, mark = EXCLUDED.mark;
    RETURN NEW;
END
$$;
CREATE OR REPLACE TRIGGER journal_capture_paper_position
AFTER INSERT OR UPDATE ON public.paper_positions
FOR EACH ROW EXECUTE FUNCTION public.journal_capture_paper_position();
""")
