import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from ..config import settings
from ..database import SessionLocal
from ..schemas import IngestTask
from ..services import ingest_task
from .base import TaskSourceAdapter


@dataclass(frozen=True)
class ClickUpTaskRule:
    kind: str
    folder_name: str
    list_name: str
    statuses: tuple[str, ...]
    role_field_id: str
    role_field_name: str


CLICKUP_TASK_RULES = (
    ClickUpTaskRule(
        kind="requirement",
        folder_name="Product",
        list_name="实现中",
        statuses=("待确认", "待排期"),
        role_field_id=settings.clickup_requirement_field_id,
        role_field_name="后端",
    ),
    ClickUpTaskRule(
        kind="bug",
        folder_name="QA",
        list_name="缺陷列表",
        statuses=("新", "重新打开"),
        role_field_id=settings.clickup_bug_field_id,
        role_field_name="跟进人",
    ),
)


def from_clickup_millis(value: str | int | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromtimestamp(int(value) / 1000, UTC).replace(tzinfo=None)


class ClickUpAdapter(TaskSourceAdapter):
    kind = "clickup"
    api_base = "https://api.clickup.com/api/v2"

    def _client(self, token: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.api_base,
            headers={"Authorization": token},
            timeout=30,
        )

    async def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        token = str(config.get("token", "")).strip()
        if not token:
            raise ValueError("缺少 ClickUp Token")
        async with self._client(token) as client:
            response = await client.get("/user")
            response.raise_for_status()
            user = response.json().get("user", {})
        return {"user_id": str(user.get("id", "")), "username": user.get("username", "")}

    @staticmethod
    def _matches_rule(item: dict[str, Any], rule: ClickUpTaskRule) -> bool:
        return (
            item.get("list", {}).get("name") == rule.list_name
            and item.get("folder", {}).get("name") == rule.folder_name
            and item.get("status", {}).get("status") in rule.statuses
        )

    async def _fetch_rule_tasks(
        self,
        client: httpx.AsyncClient,
        *,
        workspace_id: str,
        user_id: str,
        rule: ClickUpTaskRule,
    ) -> dict[str, dict[str, Any]]:
        tasks: dict[str, dict[str, Any]] = {}
        assignment_filters: tuple[list[tuple[str, str]], ...] = (
            [("assignees[]", user_id)],
            [
                (
                    "custom_fields",
                    json.dumps(
                        [
                            {
                                "field_id": rule.role_field_id,
                                "operator": "ANY",
                                "value": [user_id],
                            }
                        ],
                        separators=(",", ":"),
                    ),
                )
            ],
        )
        for assignment_filter in (
            assignment_filters if rule.role_field_id else assignment_filters[:1]
        ):
            page = 0
            while True:
                params = [
                    *(("statuses[]", status) for status in rule.statuses),
                    ("include_closed", "false"),
                    ("subtasks", "true"),
                    ("include_markdown_description", "true"),
                    ("page", str(page)),
                    *assignment_filter,
                ]
                response = await client.get(f"/team/{workspace_id}/task", params=params)
                response.raise_for_status()
                page_tasks = response.json().get("tasks", [])
                for item in page_tasks:
                    if self._matches_rule(item, rule):
                        tasks[str(item["id"])] = item
                if len(page_tasks) < 100:
                    break
                page += 1
        return tasks

    async def sync(self, config: dict[str, Any]) -> int:
        token = str(config.get("token", "")).strip()
        workspace_id = str(config.get("workspace_id") or "").strip()
        if not workspace_id.isascii() or not workspace_id.isdigit():
            raise ValueError("请填写数字格式的 ClickUp Workspace ID")
        identity = await self.test_connection(config)
        user_id = identity["user_id"]
        created_count = 0
        async with self._client(token) as client:
            for rule in CLICKUP_TASK_RULES:
                items = await self._fetch_rule_tasks(
                    client,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    rule=rule,
                )
                for item in items.values():
                    payload = IngestTask(
                        source="clickup",
                        external_id=str(item["id"]),
                        title=item.get("name") or "未命名 ClickUp 任务",
                        body=(
                            item.get("markdown_description")
                            or item.get("description")
                            or item.get("text_content")
                            or ""
                        ),
                        start_at=from_clickup_millis(item.get("start_date")),
                        due_at=from_clickup_millis(item.get("due_date")),
                        all_day=not bool(item.get("due_date_time")),
                        external_url=item.get("url"),
                        clickup_task_id=str(item["id"]),
                        metadata={
                            "kind": rule.kind,
                            "workspace_id": workspace_id,
                            "folder_id": str(item.get("folder", {}).get("id", "")),
                            "folder_name": item.get("folder", {}).get("name"),
                            "list_id": str(item.get("list", {}).get("id", "")),
                            "list_name": item.get("list", {}).get("name"),
                            "status": item.get("status", {}).get("status"),
                            "status_type": item.get("status", {}).get("type"),
                            "role_field_id": rule.role_field_id,
                            "role_field_name": rule.role_field_name,
                            "date_updated": item.get("date_updated"),
                        },
                    )
                    with SessionLocal() as db:
                        _, created = ingest_task(db, payload)
                    created_count += int(created)
        return created_count
