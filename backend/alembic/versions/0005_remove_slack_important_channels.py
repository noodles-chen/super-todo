"""Remove obsolete configurable Slack scan-scope settings."""

import json

import sqlalchemy as sa

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    rows = connection.execute(
        sa.text("SELECT id, config_json FROM integration_configs WHERE kind = 'slack'")
    ).mappings()
    for row in rows:
        try:
            config = json.loads(row["config_json"])
        except (TypeError, json.JSONDecodeError):
            config = {}
        config.pop("important_channels", None)
        config.pop("overlap_minutes", None)
        connection.execute(
            sa.text("UPDATE integration_configs SET config_json = :config_json WHERE id = :id"),
            {"id": row["id"], "config_json": json.dumps(config, ensure_ascii=False)},
        )


def downgrade() -> None:
    pass
