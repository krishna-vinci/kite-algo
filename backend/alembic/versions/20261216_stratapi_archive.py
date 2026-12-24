"""Record when a hosted strategy was archived."""

import sqlalchemy as sa
from alembic import op

revision = "20261216_stratapi_archive"
down_revision = "20261210_000071"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("hosted_strategies", sa.Column("archived_at", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "ck_hosted_strategies_archived_disabled", "hosted_strategies",
        "archived_at IS NULL OR status = 'disabled'",
    )


def downgrade() -> None:
    op.drop_constraint("ck_hosted_strategies_archived_disabled", "hosted_strategies", type_="check")
    op.drop_column("hosted_strategies", "archived_at")
