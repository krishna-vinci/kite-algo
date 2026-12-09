"""Allow fixed-interval hosted strategy schedules."""

from alembic import op
import sqlalchemy as sa

revision = "20261209_000065"
down_revision = "20261209_000064"
branch_labels = None
depends_on = None

TABLE = "hosted_strategy_schedules"
KINDS = "'daily', 'weekly', 'monthly', 'calendar', 'market_session'"


def _constraints(interval: bool) -> None:
    kinds = KINDS + ", 'interval'" if interval else KINDS
    exchange = "schedule_kind IN ('market_session', 'interval')" if interval else "schedule_kind = 'market_session'"
    for suffix, expression in (
        ("kind", f"schedule_kind IN ({kinds})"),
        ("non_session_exchange", f"{exchange} OR exchange IS NULL"),
    ):
        name = f"ck_{TABLE}_{suffix}"
        op.drop_constraint(name, TABLE, type_="check", schema="public")
        op.create_check_constraint(name, TABLE, expression, schema="public")


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("interval_minutes", sa.Integer()), schema="public")
    _constraints(interval=True)
    op.create_check_constraint(
        f"ck_{TABLE}_interval", TABLE,
        "(schedule_kind <> 'interval' AND interval_minutes IS NULL) OR "
        "(schedule_kind = 'interval' AND interval_minutes IS NOT NULL AND interval_minutes >= 1 "
        "AND job_kind = 'finite' AND window_end IS NOT NULL AND window_end >= at_time)",
        schema="public",
    )
    op.create_index(
        "idx_schedule_occurrences_schedule_due", "strategy_schedule_occurrences",
        ["schedule_id", "due_at"], schema="public",
    )


def downgrade() -> None:
    op.drop_index("idx_schedule_occurrences_schedule_due", table_name="strategy_schedule_occurrences", schema="public")
    op.drop_constraint(f"ck_{TABLE}_interval", TABLE, type_="check", schema="public")
    # The old scheduler must never run an interval schedule as a daily schedule.
    op.execute("UPDATE public.strategy_jobs SET status='stopped', desired_state='stopped' "
               "WHERE status='queued' AND identity_json ->> 'slot_expires_at' IS NOT NULL")
    op.execute("UPDATE public.hosted_strategy_schedules SET schedule_kind='daily', "
               "enabled=false, exchange=NULL WHERE schedule_kind='interval'")
    _constraints(interval=False)
    op.drop_column(TABLE, "interval_minutes", schema="public")
