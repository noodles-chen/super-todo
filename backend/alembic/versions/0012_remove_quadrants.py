"""Remove obsolete task grouping and its persisted settings."""

import sqlalchemy as sa

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    indexes = {index["name"] for index in inspector.get_indexes("tasks")}
    for name in ("ix_tasks_status_quadrant_position", "ix_tasks_quadrant_id"):
        if name in indexes:
            op.drop_index(name, table_name="tasks")
    if "quadrant_id" in {column["name"] for column in inspector.get_columns("tasks")}:
        op.drop_column("tasks", "quadrant_id")
    if "ix_tasks_status_position" not in indexes:
        op.create_index("ix_tasks_status_position", "tasks", ["status", "position"])
    if "quadrants" in inspector.get_table_names():
        op.drop_table("quadrants")
    op.execute("DELETE FROM app_settings WHERE key = 'inbox_quadrant_id'")
    op.execute(
        "UPDATE integration_configs "
        "SET config_json = json_remove(config_json, '$.default_quadrant_id') "
        "WHERE json_valid(config_json) "
        "AND json_type(config_json, '$.default_quadrant_id') IS NOT NULL"
    )


def downgrade() -> None:
    raise NotImplementedError("Task grouping has been removed; downgrade is not supported")
