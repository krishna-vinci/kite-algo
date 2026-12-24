"""Persist builder launch receipts and the one-off job identity."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision = "20261217_builder_launches"
down_revision = "20261217_strategy_ideas"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "strategy_idea_launches",
        sa.Column("owner_id", sa.Text(), primary_key=True),
        sa.Column("idempotency_key", sa.Text(), primary_key=True),
        sa.Column("request_digest", sa.Text(), nullable=False),
        sa.Column("setup_id", sa.Text(), nullable=False),
        sa.Column("job_id", sa.Text()),
        sa.Column("result", JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["setup_id", "owner_id"], ["hosted_strategies.id", "hosted_strategies.owner_id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("job_id", name="uq_strategy_idea_launches_job"),
    )
    op.create_index("idx_strategy_idea_launches_setup", "strategy_idea_launches", ["setup_id"])


def downgrade():
    op.drop_table("strategy_idea_launches")
