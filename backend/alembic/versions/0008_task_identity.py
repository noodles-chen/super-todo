"""Never reuse task IDs: drafts, attachments and Codex workspaces use them."""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        return
    sql = bind.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='tasks'"
    ).scalar()
    if "AUTOINCREMENT" not in sql.upper():
        # Recreate only the task table; all values, IDs and indexes are copied.
        # initialize_database recreates the FTS triggers after migrations finish.
        with op.batch_alter_table(
            "tasks", recreate="always", table_kwargs={"sqlite_autoincrement": True}
        ):
            pass


def downgrade():
    # Retaining monotonic IDs is safe for older versions too.
    pass
