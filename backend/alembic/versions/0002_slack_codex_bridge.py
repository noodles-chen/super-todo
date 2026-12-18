"""Add review state for Codex-discovered Slack tasks."""

import sqlalchemy as sa

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("tasks")}
    if "review_required" not in columns:
        op.add_column(
            "tasks",
            sa.Column("review_required", sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("tasks")}
    if "review_required" in columns:
        op.drop_column("tasks", "review_required")
