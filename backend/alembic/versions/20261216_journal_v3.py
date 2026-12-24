"""Durable fill ownership corrections and journal v3 evidence."""

from alembic import op

revision = "20261216_journal_v3"
down_revision = "20261210_000071"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.journal_fill_reassignments (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            account_id TEXT NOT NULL,
            trade_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            original_worker_run_id TEXT NOT NULL,
            from_option_run_id TEXT NOT NULL REFERENCES public.option_run_states(strategy_run_id),
            to_option_run_id TEXT NOT NULL REFERENCES public.option_run_states(strategy_run_id),
            to_worker_run_id TEXT NOT NULL REFERENCES public.strategy_run_bindings(strategy_run_id),
            to_leg_id TEXT NOT NULL,
            actor TEXT NOT NULL CHECK (btrim(actor) <> ''),
            reason TEXT NOT NULL CHECK (btrim(reason) <> ''),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            evidence JSONB NOT NULL,
            UNIQUE (account_id, trade_id),
            FOREIGN KEY (account_id, trade_id) REFERENCES public.order_trade_fills(account_id, trade_id),
            CHECK (from_option_run_id <> to_option_run_id)
        );

        CREATE FUNCTION public.journal_reassignment_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'journal fill reassignments are append-only';
        END
        $$;

        CREATE TRIGGER journal_reassignment_immutable
        BEFORE UPDATE OR DELETE ON public.journal_fill_reassignments
        FOR EACH ROW EXECUTE FUNCTION public.journal_reassignment_immutable();

        CREATE INDEX journal_reassignments_target_run
        ON public.journal_fill_reassignments (to_option_run_id);

        CREATE INDEX journal_reassignments_source_run
        ON public.journal_fill_reassignments (from_option_run_id);

        CREATE FUNCTION public.journal_apply_option_fill_ownership() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            correction public.journal_fill_reassignments%ROWTYPE;
            source_step jsonb;
            remaining jsonb;
        BEGIN
            FOR correction IN SELECT *
                FROM public.journal_fill_reassignments
                WHERE from_option_run_id = NEW.strategy_run_id OR to_option_run_id = NEW.strategy_run_id
                ORDER BY created_at, id
            LOOP
                SELECT coalesce(jsonb_agg(item ORDER BY ordinal), '[]'::jsonb) INTO NEW.trades
                FROM jsonb_array_elements(NEW.trades) WITH ORDINALITY AS entries(item, ordinal)
                WHERE (item ->> 'order_id', item ->> 'trade_id') IS DISTINCT FROM
                      (correction.order_id, correction.trade_id);
                IF correction.to_option_run_id = NEW.strategy_run_id THEN
                    NEW.trades := NEW.trades || jsonb_build_array(correction.evidence -> 'target_trade');
                    CONTINUE;
                END IF;
                source_step := correction.evidence -> 'source_step';
                IF source_step IS NULL OR source_step = 'null'::jsonb THEN
                    CONTINUE;
                END IF;
                SELECT coalesce(jsonb_agg(item ORDER BY ordinal), '[]'::jsonb) INTO NEW.trades
                FROM jsonb_array_elements(NEW.trades) WITH ORDINALITY AS entries(item, ordinal)
                WHERE (item ->> 'plan_id', item ->> 'step_no') IS DISTINCT FROM
                      (source_step ->> 'plan_id', source_step ->> 'step_no');
                SELECT coalesce(jsonb_agg(jsonb_build_object(
                    'plan_id', source_step ->> 'plan_id', 'step_no', source_step -> 'step_no',
                    'leg_id', source_step ->> 'leg_id', 'order_id', fill.order_id, 'trade_id', fill.trade_id,
                    'tradingsymbol', fill.tradingsymbol, 'transaction_type', fill.transaction_type,
                    'quantity', fill.quantity, 'price', fill.price, 'recorded_at', fill.fill_timestamp,
                    'source', 'journal_fill_reassignment'
                ) ORDER BY fill.fill_timestamp, fill.trade_id), '[]'::jsonb) INTO remaining
                FROM public.order_trade_fills fill
                WHERE fill.account_id = correction.account_id
                  AND (source_step -> 'order_ids') ? fill.order_id
                  AND NOT EXISTS (
                      SELECT 1 FROM public.journal_fill_reassignments moved
                      WHERE moved.account_id = fill.account_id AND moved.trade_id = fill.trade_id
                        AND moved.from_option_run_id = NEW.strategy_run_id
                  );
                NEW.trades := NEW.trades || remaining;
            END LOOP;
            RETURN NEW;
        END
        $$;

        CREATE TRIGGER journal_apply_option_fill_ownership
        BEFORE UPDATE OF trades ON public.option_run_states
        FOR EACH ROW EXECUTE FUNCTION public.journal_apply_option_fill_ownership();

        CREATE TABLE public.journal_v3_trade_ids (
            environment TEXT NOT NULL CHECK (environment IN ('live', 'paper')),
            account_id TEXT NOT NULL,
            trade_key TEXT NOT NULL,
            trade_id UUID NOT NULL UNIQUE,
            PRIMARY KEY (environment, account_id, trade_key)
        );

        CREATE TABLE public.journal_v3_episode_links (
            trade_id UUID NOT NULL REFERENCES public.journal_v3_trade_ids(trade_id),
            episode_id UUID NOT NULL REFERENCES public.journal_episodes(id),
            PRIMARY KEY (trade_id, episode_id)
        );

        CREATE TABLE public.journal_v3_reviews (
            owner_id TEXT NOT NULL,
            environment TEXT NOT NULL CHECK (environment IN ('live', 'paper')),
            trading_date DATE NOT NULL,
            as_of TIMESTAMPTZ NOT NULL,
            narrative TEXT NOT NULL,
            PRIMARY KEY (owner_id, environment, trading_date)
        );

        CREATE TABLE public.journal_v3_fill_activity (
            environment TEXT NOT NULL,
            account_id TEXT NOT NULL,
            trading_date DATE NOT NULL,
            changed_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (environment, account_id, trading_date)
        );
        CREATE INDEX journal_v3_fill_activity_changed ON public.journal_v3_fill_activity (changed_at);

        CREATE FUNCTION public.journal_capture_fill_activity() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            mode text;
            account text;
            filled_at timestamptz;
            previous_at timestamptz;
        BEGIN
            IF TG_TABLE_NAME = 'order_trade_fills' THEN
                mode := 'live';
                account := NEW.account_id;
                filled_at := NEW.fill_timestamp;
                IF TG_OP = 'UPDATE' THEN previous_at := OLD.fill_timestamp; END IF;
            ELSE
                mode := 'paper';
                account := NEW.account_scope;
                filled_at := NEW.trade_timestamp;
                IF TG_OP = 'UPDATE' THEN previous_at := OLD.trade_timestamp; END IF;
            END IF;
            INSERT INTO public.journal_v3_fill_activity
            SELECT mode, account, trade_day, clock_timestamp()
            FROM (
                SELECT DISTINCT (at AT TIME ZONE 'Asia/Kolkata')::date AS trade_day
                FROM unnest(ARRAY[filled_at, previous_at]) AS times(at) WHERE at IS NOT NULL
            ) days ORDER BY trade_day
            ON CONFLICT (environment, account_id, trading_date) DO UPDATE
                SET changed_at = greatest(journal_v3_fill_activity.changed_at, EXCLUDED.changed_at);
            RETURN NEW;
        END
        $$;
        CREATE TRIGGER journal_capture_live_fill
        AFTER INSERT OR UPDATE OF fill_timestamp, quantity, price ON public.order_trade_fills
        FOR EACH ROW EXECUTE FUNCTION public.journal_capture_fill_activity();
        CREATE TRIGGER journal_capture_paper_fill
        AFTER INSERT OR UPDATE OF trade_timestamp, quantity, price ON public.paper_trades
        FOR EACH ROW EXECUTE FUNCTION public.journal_capture_fill_activity();

        CREATE TABLE public.journal_v3_archives (
            trade_id UUID PRIMARY KEY REFERENCES public.journal_v3_trade_ids(trade_id),
            actor TEXT NOT NULL,
            reason TEXT NOT NULL,
            archived_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE TABLE public.journal_v3_position_observations (
            environment TEXT NOT NULL,
            account_id TEXT NOT NULL,
            instrument_token BIGINT NOT NULL,
            product TEXT NOT NULL,
            observed_at TIMESTAMPTZ NOT NULL,
            quantity INTEGER NOT NULL,
            mark NUMERIC,
            PRIMARY KEY (environment, account_id, instrument_token, product, observed_at)
        );

        CREATE FUNCTION public.journal_capture_position() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                IF OLD.last_updated_source = 'reconcile' THEN
                    INSERT INTO public.journal_v3_position_observations VALUES (
                        'live', OLD.account_id, OLD.instrument_token, OLD.product,
                        transaction_timestamp(), 0, NULL
                    ) ON CONFLICT DO NOTHING;
                END IF;
                RETURN OLD;
            END IF;
            IF TG_TABLE_NAME = 'account_positions' AND NEW.last_reconciled_at IS NOT NULL THEN
                INSERT INTO public.journal_v3_position_observations VALUES (
                    'live', NEW.account_id, NEW.instrument_token, NEW.product,
                    NEW.last_reconciled_at, NEW.net_quantity, NEW.last_price
                ) ON CONFLICT DO NOTHING;
            END IF;
            RETURN NEW;
        END
        $$;
        CREATE TRIGGER journal_capture_position
        AFTER INSERT OR DELETE OR UPDATE OF last_reconciled_at ON public.account_positions
        FOR EACH ROW EXECUTE FUNCTION public.journal_capture_position();

        CREATE FUNCTION public.journal_capture_paper_position() RETURNS trigger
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
        CREATE TRIGGER journal_capture_paper_position
        AFTER INSERT OR UPDATE ON public.paper_positions
        FOR EACH ROW EXECUTE FUNCTION public.journal_capture_paper_position();

        CREATE TABLE public.journal_v3_protection_observations (
            option_run_id TEXT NOT NULL REFERENCES public.option_run_states(strategy_run_id) ON DELETE CASCADE,
            observed_at TIMESTAMPTZ NOT NULL,
            mtm NUMERIC,
            index_ltp NUMERIC,
            PRIMARY KEY (option_run_id, observed_at)
        );

        CREATE FUNCTION public.journal_capture_option_observation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            metrics jsonb := NEW.metadata -> 'protection_metrics';
            observations jsonb := NEW.metadata -> 'protection_metric_observations';
            mtm_at timestamptz := (observations #>> '{strategy_mtm,observed_at}')::timestamptz;
            index_at timestamptz := (observations #>> '{index_ltp,observed_at}')::timestamptz;
        BEGIN
            IF mtm_at IS NOT NULL AND jsonb_typeof(metrics -> 'strategy_mtm') = 'number' THEN
                INSERT INTO public.journal_v3_protection_observations (option_run_id, observed_at, mtm)
                VALUES (NEW.strategy_run_id, mtm_at, (metrics ->> 'strategy_mtm')::numeric)
                ON CONFLICT (option_run_id, observed_at) DO NOTHING;
            END IF;
            IF index_at IS NOT NULL AND jsonb_typeof(metrics -> 'index_ltp') = 'number' THEN
                INSERT INTO public.journal_v3_protection_observations (option_run_id, observed_at, index_ltp)
                VALUES (NEW.strategy_run_id, index_at, (metrics ->> 'index_ltp')::numeric)
                ON CONFLICT (option_run_id, observed_at) DO UPDATE
                    SET index_ltp = EXCLUDED.index_ltp
                    WHERE journal_v3_protection_observations.index_ltp IS NULL;
            END IF;
            RETURN NEW;
        END
        $$;

        CREATE TRIGGER journal_capture_option_observation
        AFTER UPDATE OF metadata ON public.option_run_states
        FOR EACH ROW WHEN (
            OLD.metadata -> 'protection_metric_observations' IS DISTINCT FROM
            NEW.metadata -> 'protection_metric_observations'
        ) EXECUTE FUNCTION public.journal_capture_option_observation();

        CREATE TABLE public.journal_v3_protection_triggers (
            worker_run_id TEXT NOT NULL,
            option_run_id TEXT,
            claim_key TEXT NOT NULL,
            triggered_at TIMESTAMPTZ NOT NULL,
            state JSONB NOT NULL,
            configuration JSONB,
            trailing_stops JSONB,
            PRIMARY KEY (worker_run_id, claim_key)
        );
        CREATE INDEX journal_v3_protection_triggers_option
        ON public.journal_v3_protection_triggers (option_run_id, triggered_at);

        CREATE FUNCTION public.journal_capture_protection_trigger() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            state jsonb := NEW.runtime_state_json -> 'backend_protection_state';
            run_id text := nullif(state #>> '{details,option_run_id}', '');
        BEGIN
            IF state ->> 'status' = 'triggered' AND state ->> 'triggered_rule' <> '' THEN
                INSERT INTO public.journal_v3_protection_triggers
                    (worker_run_id, option_run_id, claim_key, triggered_at, state, configuration, trailing_stops)
                VALUES (
                    NEW.strategy_run_id, run_id,
                    coalesce(state ->> 'exit_claim_id', state ->> 'generation', 'legacy'),
                    coalesce((state ->> 'exit_claimed_at')::timestamptz, statement_timestamp()),
                    state,
                    NEW.runtime_state_json -> 'backend_protection',
                    (SELECT metadata -> 'trailing_stops' FROM public.option_run_states
                     WHERE strategy_run_id = run_id)
                ) ON CONFLICT DO NOTHING;
            END IF;
            RETURN NEW;
        END
        $$;

        CREATE TRIGGER journal_capture_protection_trigger
        AFTER UPDATE OF runtime_state_json ON public.algo_worker_runs
        FOR EACH ROW WHEN (
            OLD.runtime_state_json -> 'backend_protection_state' IS DISTINCT FROM
            NEW.runtime_state_json -> 'backend_protection_state'
        ) EXECUTE FUNCTION public.journal_capture_protection_trigger();
    """)


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM public.journal_fill_reassignments) THEN
                RAISE EXCEPTION 'journal v3 has audited fill reassignments; downgrade would discard ownership evidence';
            END IF;
        END
        $$;
        DROP TRIGGER journal_capture_protection_trigger ON public.algo_worker_runs;
        DROP FUNCTION public.journal_capture_protection_trigger();
        DROP TRIGGER journal_capture_option_observation ON public.option_run_states;
        DROP FUNCTION public.journal_capture_option_observation();
        DROP TABLE public.journal_v3_protection_triggers;
        DROP TABLE public.journal_v3_protection_observations;
        DROP TRIGGER journal_capture_position ON public.account_positions;
        DROP FUNCTION public.journal_capture_position();
        DROP TRIGGER journal_capture_paper_position ON public.paper_positions;
        DROP FUNCTION public.journal_capture_paper_position();
        DROP TABLE public.journal_v3_position_observations;
        DROP TABLE public.journal_v3_archives;
        DROP TABLE public.journal_v3_reviews;
        DROP TRIGGER journal_capture_live_fill ON public.order_trade_fills;
        DROP TRIGGER journal_capture_paper_fill ON public.paper_trades;
        DROP FUNCTION public.journal_capture_fill_activity();
        DROP TABLE public.journal_v3_fill_activity;
        DROP TABLE public.journal_v3_episode_links;
        DROP TABLE public.journal_v3_trade_ids;
        DROP TRIGGER journal_apply_option_fill_ownership ON public.option_run_states;
        DROP FUNCTION public.journal_apply_option_fill_ownership();
        DROP TABLE public.journal_fill_reassignments;
        DROP FUNCTION public.journal_reassignment_immutable();
    """)
