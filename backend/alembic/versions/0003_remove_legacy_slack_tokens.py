"""Remove obsolete Slack App credentials from local integration settings."""

import json

import sqlalchemy as sa

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    row = (
        connection.execute(
            sa.text("SELECT id, config_json FROM integration_configs WHERE kind = 'slack' LIMIT 1")
        )
        .mappings()
        .first()
    )
    if row is None:
        return
    try:
        config = json.loads(row["config_json"])
    except (TypeError, json.JSONDecodeError):
        config = {}
    for key in ("bot_token", "app_token", "owner_user_id", "emoji"):
        config.pop(key, None)
    config.setdefault("scan_interval_minutes", 15)
    config.setdefault("initial_lookback_hours", 24)
    config.setdefault("overlap_minutes", 5)
    config.setdefault("high_confidence_threshold", 0.85)
    config.setdefault("review_confidence_threshold", 0.60)
    config.setdefault("important_channels", "")
    connection.execute(
        sa.text("UPDATE integration_configs SET config_json = :config_json WHERE id = :id"),
        {"id": row["id"], "config_json": json.dumps(config, ensure_ascii=False)},
    )


def downgrade() -> None:
    # Removed credentials cannot and should not be reconstructed.
    pass
