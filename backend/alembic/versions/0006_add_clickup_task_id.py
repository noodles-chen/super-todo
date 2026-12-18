"""Store ClickUp task identity on todo tasks for cross-source deduplication."""

import sqlalchemy as sa

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("tasks")}
    if "clickup_task_id" not in columns:
        op.add_column("tasks", sa.Column("clickup_task_id", sa.String(120), nullable=True))
    op.execute(
        """
        UPDATE tasks
        SET clickup_task_id = (
            SELECT external_id
            FROM task_sources
            WHERE task_sources.task_id = tasks.id
              AND task_sources.source = 'clickup'
            LIMIT 1
        )
        WHERE EXISTS (
            SELECT 1
            FROM task_sources
            WHERE task_sources.task_id = tasks.id
              AND task_sources.source = 'clickup'
        )
        """
    )
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes("tasks")}
    if "ix_tasks_clickup_task_id" not in indexes:
        op.create_index(
            "ix_tasks_clickup_task_id",
            "tasks",
            ["clickup_task_id"],
            unique=True,
        )


def downgrade() -> None:
    op.drop_index("ix_tasks_clickup_task_id", table_name="tasks")
    op.drop_column("tasks", "clickup_task_id")
