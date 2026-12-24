"""Add the owner-scoped parent of strategy setups."""

from alembic import op
import sqlalchemy as sa


revision = "20261217_strategy_ideas"
down_revision = "20261216_merge_stratapi_journal"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "strategy_ideas",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("owner_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("structure", sa.Text()),
        sa.Column("notes", sa.Text()),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("kind IN ('code', 'options')", name="ck_strategy_ideas_kind"),
        sa.CheckConstraint("status IN ('active', 'archived')", name="ck_strategy_ideas_status"),
        sa.UniqueConstraint("owner_id", "name", name="uq_strategy_ideas_owner_name"),
        sa.UniqueConstraint("id", "owner_id", name="uq_strategy_ideas_id_owner"),
    )
    op.add_column("strategies", sa.Column("idea_id", sa.Text()))
    op.create_foreign_key(
        "fk_strategies_idea_owner", "strategies", "strategy_ideas",
        ["idea_id", "owner_id"], ["id", "owner_id"], ondelete="RESTRICT",
    )
    op.create_index("idx_strategies_idea_id", "strategies", ["idea_id"])


def downgrade():
    op.drop_index("idx_strategies_idea_id", table_name="strategies")
    op.drop_constraint("fk_strategies_idea_owner", "strategies", type_="foreignkey")
    op.drop_column("strategies", "idea_id")
    op.drop_table("strategy_ideas")
