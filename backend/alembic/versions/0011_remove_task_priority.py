"""Remove task priority while preserving task IDs and full-text search triggers."""

import sqlalchemy as sa

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("tasks")}
    if "priority" in columns:
        # Native DROP COLUMN keeps SQLite triggers and AUTOINCREMENT history intact.
        op.drop_column("tasks", "priority")


def downgrade():
    raise NotImplementedError("Task priority has been removed; downgrade is not supported")
