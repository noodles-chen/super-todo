"""Persist per-task Codex model preferences."""

import sqlalchemy as sa

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    # 0007 also creates this table from metadata on fresh installations.
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("task_sessions")}
    for name, length in (("model", 120), ("reasoning_effort", 24)):
        if name not in columns:
            op.add_column(
                "task_sessions",
                sa.Column(name, sa.String(length), nullable=False, server_default=""),
            )


def downgrade():
    op.drop_column("task_sessions", "reasoning_effort")
    op.drop_column("task_sessions", "model")
