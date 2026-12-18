"""Persist resumable ClickUp bug workflow context and checkpoints."""

import sqlalchemy as sa

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("task_sessions")}
    if "workflow_json" not in columns:
        op.add_column(
            "task_sessions",
            sa.Column("workflow_json", sa.Text(), nullable=False, server_default="{}"),
        )


def downgrade():
    op.drop_column("task_sessions", "workflow_json")
