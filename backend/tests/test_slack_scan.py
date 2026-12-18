import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.connectors.manager import ConnectorManager
from app.connectors.slack import SlackAdapter
from app.connectors.slack_scan import unix_seconds
from app.models import IntegrationConfig, Task

USER_ID = "U0000000001"

SCAN_TO = datetime(2026, 9, 8, 6, 50)
PREVIOUS = SCAN_TO - timedelta(minutes=8)
SCAN_FROM = PREVIOUS - timedelta(minutes=2)


def search_report(scope, count=0):
    return {
        "scope": scope,
        "query": {
            "direct": "",
            "direct_empty_check": "to:me",
            "mentions": f"<@{USER_ID}>",
            "mentions_empty_check": USER_ID,
        }[scope],
        "channel_types": "public_channel,private_channel"
        if scope.startswith("mentions")
        else "im,mpim",
        "after": unix_seconds(SCAN_FROM),
        "before": unix_seconds(SCAN_TO),
        "pages": 1,
        "exhausted": True,
        "message_count": count,
    }


def empty_scan():
    return {
        "scan_complete": True,
        "candidates": [],
        "searches": [
            search_report(s)
            for s in ("direct", "mentions", "direct_empty_check", "mentions_empty_check")
        ],
    }


class ResponseClient:
    def __init__(self, payload):
        self.payload = payload

    async def run(self, _prompt, *, cwd):
        return json.dumps(self.payload)


@pytest.fixture(autouse=True)
def slack_identity(monkeypatch):
    monkeypatch.setattr("app.connectors.slack.settings.slack_user_id", USER_ID)


@pytest.fixture
def scan_runtime(db, monkeypatch, tmp_path):
    monkeypatch.setattr("app.connectors.manager.utc_now", lambda: SCAN_TO)
    path = tmp_path / "slack-scans.jsonl"
    monkeypatch.setattr("app.connectors.slack_scan.AUDIT_PATH", path)
    row = IntegrationConfig(kind="slack", enabled=True, config_json="{}", last_sync_at=PREVIOUS)
    db.add(row)
    db.commit()

    async def run(payload):
        adapter = SlackAdapter(client=ResponseClient(payload), cwd=Path("/tmp"))
        monkeypatch.setattr("app.connectors.manager.SlackAdapter", lambda: adapter)
        await ConnectorManager()._sync_slack_if_due(row)
        db.refresh(row)
        return row, json.loads(path.read_text().splitlines()[-1])

    return run


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        "missing",
        "wildcard",
        "wrong_window",
        "unfinished",
        "no_mentions",
        "no_recheck",
        "duplicate",
        "wrong_scope",
        "false_complete",
        "legacy_mentions",
        "wrong_user",
        "no_mentions_recheck",
    ],
)
async def test_invalid_search_coverage_preserves_cursor_and_creates_nothing(
    db, scan_runtime, failure
):
    payload = empty_scan()
    if failure == "missing":
        del payload["searches"]
    elif failure == "wildcard":
        payload["searches"][0]["query"] = "*"
    elif failure == "wrong_window":
        payload["searches"][0]["after"] = "0"
    elif failure == "unfinished":
        payload["searches"][0]["exhausted"] = False
    elif failure == "no_mentions":
        payload["searches"].pop(1)
    elif failure == "no_recheck":
        payload["searches"].pop(2)
    elif failure == "duplicate":
        payload["searches"].append(search_report("direct"))
    elif failure == "wrong_scope":
        payload["searches"][0]["query"] = "to:me"
    elif failure == "legacy_mentions":
        payload["searches"][1]["query"] = "to:me"
    elif failure == "wrong_user":
        payload["searches"][1]["query"] = "<@U0000000002>"
    elif failure == "no_mentions_recheck":
        payload["searches"].pop(3)
    else:
        payload["scan_complete"] = False
    row, audit = await scan_runtime(payload)
    assert row.last_sync_at == PREVIOUS
    assert "Slack 扫描未完成" in row.last_error
    assert db.query(Task).count() == 0
    assert audit["accepted"] is False


@pytest.mark.asyncio
async def test_verified_empty_window_advances_cursor_and_records_searches(scan_runtime):
    row, audit = await scan_runtime(empty_scan())
    assert row.last_sync_at == SCAN_TO
    assert row.last_error is None
    assert audit["accepted"] is True
    assert audit["reported_searches"] == empty_scan()["searches"]


@pytest.mark.asyncio
async def test_empty_search_fallback_can_recover_task_and_deduplicate(db, scan_runtime):
    payload = empty_scan()
    payload["searches"][2]["message_count"] = 3
    payload["candidates"] = [
        {
            "channel_id": "D_TEST",
            "message_ts": "1788849800.000001",
            "reply_checked": True,
            "title": "修正示例缺字",
            "body": "示例页面缺少一个字。",
            "confidence": 0.92,
        }
    ]
    row, audit = await scan_runtime(payload)
    assert row.last_sync_at == SCAN_TO
    assert db.query(Task).count() == 1
    assert audit["candidate_count"] == 1
    assert "缺字" not in json.dumps(audit, ensure_ascii=False)
    # Replay the same original window through the adapter; ingestion must stay idempotent.
    result = await SlackAdapter(client=ResponseClient(payload)).scan(
        {},
        scan_from=SCAN_FROM,
        scan_to=SCAN_TO,
    )
    assert result.duplicates == 1
    assert db.query(Task).count() == 1


@pytest.mark.asyncio
async def test_candidates_cannot_be_returned_without_matching_message_count(db, scan_runtime):
    payload = empty_scan()
    payload["candidates"] = [
        {
            "channel_id": "D_TEST",
            "message_ts": "1788849800.000001",
            "reply_checked": True,
            "title": "无消息依据的候选",
            "confidence": 0.9,
        }
    ]
    row, _audit = await scan_runtime(payload)
    assert row.last_sync_at == PREVIOUS
    assert db.query(Task).count() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("user_id", ["", "DemoUser", "U0000000001 to:me"])
async def test_invalid_identity_preserves_cursor(scan_runtime, monkeypatch, user_id):
    monkeypatch.setattr("app.connectors.slack.settings.slack_user_id", user_id)
    row, audit = await scan_runtime(empty_scan())
    assert row.last_sync_at == PREVIOUS
    assert "SUPER_TODO_SLACK_USER_ID" in row.last_error
    assert audit["accepted"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("scope_index", [1, 3])
async def test_channel_mention_search_and_empty_recheck_recover_task(db, scan_runtime, scope_index):
    payload = empty_scan()
    payload["searches"][scope_index]["message_count"] = 1
    payload["candidates"] = [
        {
            "channel_id": "C_TEST",
            "message_ts": "1788923900.000002",
            "reply_checked": True,
            "title": "更新示例文档",
            "confidence": 0.92,
        }
    ]
    row, audit = await scan_runtime(payload)
    assert row.last_sync_at == SCAN_TO
    assert audit["accepted"] is True
    assert db.query(Task).one().title == "更新示例文档"
    await scan_runtime(payload)
    assert db.query(Task).count() == 1
