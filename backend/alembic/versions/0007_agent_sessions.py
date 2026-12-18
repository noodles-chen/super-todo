"""Persistent Codex sessions, without changing existing reminder/task data."""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    from app.models import SessionEvent, TaskSession

    TaskSession.__table__.create(op.get_bind(), checkfirst=True)
    SessionEvent.__table__.create(op.get_bind(), checkfirst=True)
    op.execute("""
        INSERT INTO task_sessions
          (task_id, stage, workdir, runtime_status, summary, mode, created_at, updated_at)
        SELECT id, CASE WHEN status = 'completed' THEN 'completed' ELSE 'collecting' END,
          '', 'idle', '', 'discuss', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
        FROM tasks WHERE id NOT IN (SELECT task_id FROM task_sessions)
    """)


def downgrade():
    op.drop_table("session_events")
    op.drop_table("task_sessions")
