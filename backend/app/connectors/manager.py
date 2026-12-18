import asyncio
import json
from datetime import datetime, timedelta

from sqlalchemy import select

from ..database import SessionLocal
from ..events import event_bus
from ..models import IntegrationConfig, utc_now
from .alpha123 import Alpha123Adapter, normalize_alpha123_config
from .clickup import ClickUpAdapter
from .slack import SLACK_SCAN_OVERLAP_MINUTES, SlackAdapter


class ConnectorManager:
    def __init__(self) -> None:
        self._last_slack_attempt: datetime | None = None
        self._last_clickup_attempt: datetime | None = None
        self._last_alpha123_attempt: datetime | None = None
        self._last_alpha123_fresh_attempt: datetime | None = None

    async def _sync_slack_if_due(self, row: IntegrationConfig | None) -> None:
        if not row or not row.enabled:
            return
        config = json.loads(row.config_json)
        interval = max(300, int(config.get("scan_interval_minutes", 15)) * 60)
        retry_interval = min(interval, 60)
        now = utc_now()
        wait_seconds = retry_interval if row.last_error else interval
        if self._last_slack_attempt and (
            now - self._last_slack_attempt < timedelta(seconds=wait_seconds)
        ):
            return
        self._last_slack_attempt = now

        lookback = max(1, min(168, int(config.get("initial_lookback_hours", 24))))
        scan_from = (
            row.last_sync_at - timedelta(minutes=SLACK_SCAN_OVERLAP_MINUTES)
            if row.last_sync_at
            else now - timedelta(hours=lookback)
        )
        try:
            result = await SlackAdapter().scan(config, scan_from=scan_from, scan_to=now)
            with SessionLocal() as db:
                current = db.scalar(
                    select(IntegrationConfig).where(IntegrationConfig.kind == "slack")
                )
                if current:
                    current.last_sync_at = result.scan_to
                    current.last_error = None
                    db.commit()
            await event_bus.publish(
                "connector_sync",
                {
                    "kind": "slack",
                    "created": result.created,
                    "review_required": result.review_required,
                    "duplicates": result.duplicates,
                    "ignored": result.ignored,
                    "ok": True,
                },
            )
        except Exception as exc:
            with SessionLocal() as db:
                current = db.scalar(
                    select(IntegrationConfig).where(IntegrationConfig.kind == "slack")
                )
                if current:
                    current.last_error = str(exc)[:500]
                    db.commit()
            await event_bus.publish(
                "connector_sync",
                {"kind": "slack", "created": 0, "ok": False, "message": str(exc)},
            )

    async def _sync_clickup_if_due(self, row: IntegrationConfig | None) -> None:
        if not row or not row.enabled:
            return
        config = json.loads(row.config_json)
        interval = max(60, int(config.get("poll_interval_seconds", 300)))
        now = utc_now()
        if self._last_clickup_attempt and (
            now - self._last_clickup_attempt < timedelta(seconds=interval)
        ):
            return
        self._last_clickup_attempt = now
        try:
            created = await ClickUpAdapter().sync(config)
            with SessionLocal() as db:
                current = db.scalar(
                    select(IntegrationConfig).where(IntegrationConfig.kind == "clickup")
                )
                if current:
                    current.last_sync_at = utc_now()
                    current.last_error = None
                    db.commit()
            await event_bus.publish(
                "connector_sync", {"kind": "clickup", "created": created, "ok": True}
            )
        except Exception as exc:
            with SessionLocal() as db:
                current = db.scalar(
                    select(IntegrationConfig).where(IntegrationConfig.kind == "clickup")
                )
                if current:
                    current.last_error = str(exc)[:500]
                    db.commit()
            await event_bus.publish(
                "connector_sync",
                {"kind": "clickup", "created": 0, "ok": False, "message": str(exc)},
            )

    async def _sync_alpha123_if_due(self, row: IntegrationConfig | None) -> None:
        if not row or not row.enabled:
            return
        config = normalize_alpha123_config(json.loads(row.config_json))
        interval = config["poll_interval_seconds"]
        now = utc_now()
        if self._last_alpha123_attempt and (
            now - self._last_alpha123_attempt < timedelta(seconds=interval)
        ):
            return
        self._last_alpha123_attempt = now
        force_fresh = (
            self._last_alpha123_fresh_attempt is None
            or now - self._last_alpha123_fresh_attempt
            >= timedelta(seconds=config["fresh_interval_seconds"])
        )
        try:
            created = await Alpha123Adapter().sync(config, force_fresh=force_fresh)
            if force_fresh:
                self._last_alpha123_fresh_attempt = now
            with SessionLocal() as db:
                current = db.scalar(
                    select(IntegrationConfig).where(IntegrationConfig.kind == "alpha123")
                )
                if current:
                    current.last_sync_at = utc_now()
                    current.last_error = None
                    db.commit()
            await event_bus.publish(
                "connector_sync",
                {"kind": "alpha123", "created": created, "ok": True},
            )
        except Exception as exc:
            with SessionLocal() as db:
                current = db.scalar(
                    select(IntegrationConfig).where(IntegrationConfig.kind == "alpha123")
                )
                if current:
                    current.last_error = str(exc)[:500]
                    db.commit()
            await event_bus.publish(
                "connector_sync",
                {"kind": "alpha123", "created": 0, "ok": False, "message": str(exc)},
            )

    async def tick(self) -> None:
        with SessionLocal() as db:
            rows = {row.kind: row for row in db.scalars(select(IntegrationConfig)).all()}
        await self._sync_slack_if_due(rows.get("slack"))
        await self._sync_clickup_if_due(rows.get("clickup"))
        await self._sync_alpha123_if_due(rows.get("alpha123"))

    async def run(self, poll_seconds: float) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(poll_seconds)

    async def shutdown(self) -> None:
        return None


connector_manager = ConnectorManager()
