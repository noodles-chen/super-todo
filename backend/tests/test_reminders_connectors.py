import json
import re
import subprocess
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app.connectors.clickup import ClickUpAdapter
from app.connectors.codex_client import CodexAppServerClient
from app.connectors.slack import SlackAdapter, parse_codex_json
from app.connectors.weixin import (
    WeixinLocalClient,
    format_weixin_task_message,
    normalize_weixin_config,
)
from app.models import IntegrationConfig, Task, TaskSource, utc_now
from app.reminders import process_due_reminders, send_macos_notification


def test_macos_notification_opens_super_todo(monkeypatch):
    calls: list[list[str]] = []
    monkeypatch.setattr("app.reminders._terminal_notifier_path", lambda: "/test/terminal-notifier")

    def fake_run(command, **kwargs):
        calls.append(command)
        assert kwargs == {
            "check": True,
            "capture_output": True,
            "text": True,
            "timeout": 10,
        }

    monkeypatch.setattr("app.reminders.subprocess.run", fake_run)

    assert send_macos_notification("Super Todo", "[Alpha123] 测试提醒") is None
    assert calls == [
        [
            "/test/terminal-notifier",
            "-title",
            "Super Todo",
            "-message",
            "\\[Alpha123] 测试提醒",
            "-open",
            "http://127.0.0.1:5178",
        ]
    ]


def test_macos_notification_reports_missing_notifier(monkeypatch):
    monkeypatch.setattr("app.reminders._terminal_notifier_path", lambda: None)

    assert send_macos_notification("Super Todo", "测试提醒") == (
        "未找到 terminal-notifier，请执行 brew install terminal-notifier"
    )


def test_macos_notification_reports_notifier_error(monkeypatch):
    monkeypatch.setattr("app.reminders._terminal_notifier_path", lambda: "/test/terminal-notifier")

    def fail(command, **_kwargs):
        raise subprocess.CalledProcessError(3, command, stderr="Notifications are not allowed")

    monkeypatch.setattr("app.reminders.subprocess.run", fail)

    assert send_macos_notification("Super Todo", "测试提醒") == ("Notifications are not allowed")


@pytest.mark.asyncio
async def test_due_reminder_is_fired_once(db, monkeypatch):
    task = Task(
        title="一分钟提醒",
        body="",
        status="todo",
        position=1,
        reminder_at=utc_now() - timedelta(seconds=1),
    )
    db.add(task)
    db.commit()
    monkeypatch.setattr("app.reminders.send_macos_notification", lambda *_args: None)

    assert await process_due_reminders() == 1
    assert await process_due_reminders() == 0
    db.refresh(task)
    assert task.reminder_fired_at is not None


@pytest.mark.asyncio
async def test_alpha123_event_reminder_expired_for_20_minutes_is_not_sent(db, monkeypatch):
    scheduled_for = utc_now() - timedelta(minutes=21)
    task = Task(
        title="[Alpha123] DEBIT 空投",
        body="项目：Teller（DEBIT）",
        status="todo",
        position=1,
        source_type="alpha123",
        reminder_at=scheduled_for,
    )
    db.add(task)
    db.flush()
    db.add(
        TaskSource(
            task_id=task.id,
            source="alpha123",
            external_id="DEBIT:expired-event-reminder",
            metadata_json=json.dumps(
                {
                    "_alpha123_reminder": {
                        "version": 4,
                        "creation_notified": True,
                        "points_notified": True,
                        "time_notified": True,
                        "pending_updates": [],
                        "event_status": "scheduled",
                        "sent_count": 3,
                        "event_key": "debit",
                        "scheduled_for": scheduled_for.isoformat(),
                    }
                }
            ),
        )
    )
    db.commit()
    macos_calls: list[str] = []
    monkeypatch.setattr(
        "app.reminders.send_macos_notification",
        lambda _title, body: macos_calls.append(body),
    )

    assert await process_due_reminders() == 0
    assert await process_due_reminders() == 0
    assert macos_calls == []
    db.expire_all()
    persisted = db.get(Task, task.id)
    source = db.scalar(select(TaskSource).where(TaskSource.task_id == task.id))
    state = json.loads(source.metadata_json)["_alpha123_reminder"]
    assert persisted.reminder_at is None
    assert state["event_status"] == "expired"
    assert persisted.reminder_fired_at is None
    assert "未确认送达" in persisted.notification_error
    assert state["scheduled_for"] is None
    assert state["sent_count"] == 3


def test_weixin_config_only_accepts_loopback_service():
    assert normalize_weixin_config(
        {"service_url": "http://127.0.0.1:18911/", "session_keys": ["demo-a", "demo-b", "demo-a"]}
    ) == {
        "service_url": "http://127.0.0.1:18911",
        "session_keys": ["demo-a", "demo-b"],
    }
    with pytest.raises(ValueError, match="本机 HTTP"):
        normalize_weixin_config({"service_url": "https://example.com:18911"})
    with pytest.raises(ValueError, match="请选择至少一个微信会话"):
        normalize_weixin_config({"service_url": "http://127.0.0.1:18911"})


def test_alpha123_updated_time_weixin_message_uses_second_reminder_heading():
    task = Task(
        title="[Alpha123] NAORIS 空投｜125 积分｜500 枚",
        body="项目：Naoris Protocol（NAORIS）\n时间：2026-08-24 20:00（北京时间）",
        status="todo",
        position=1,
        source_type="alpha123",
    )

    message = format_weixin_task_message(task, "event_soon")

    assert message.startswith("Super Todo · Alpha123 20 分钟提醒\n")
    assert "时间：2026-08-24 20:00（北京时间）" in message


def test_alpha123_creation_message_uses_creation_heading():
    task = Task(
        title="[Alpha123] DEBIT 空投｜- 积分｜- 枚",
        body="项目：Teller（DEBIT）\n时间：2026-08-26 待公布（北京时间）",
        status="todo",
        position=1,
        source_type="alpha123",
    )

    message = format_weixin_task_message(task, "created")

    assert message.startswith("Super Todo · Alpha123 创建提醒\n")


def test_alpha123_first_seen_time_weixin_message_uses_update_heading():
    task = Task(
        title="[Alpha123] NAORIS 空投｜125 积分｜500 枚",
        body="项目：Naoris Protocol（NAORIS）\n时间：2026-08-24 20:00（北京时间）",
        status="todo",
        position=1,
        source_type="alpha123",
    )

    message = format_weixin_task_message(task, "time_updated")

    assert message.startswith("Super Todo · Alpha123 时间更新提醒\n")
    assert "时间：2026-08-24 20:00（北京时间）" in message


def test_alpha123_points_and_time_message_uses_combined_heading():
    task = Task(
        title="[Alpha123] TMX 空投｜225 积分｜200 枚",
        body=(
            "项目：TermMax（TMX）\n时间：2026-08-25 18:00（北京时间）\n"
            "积分：225\n数量：200\n价格：0.17559367\n"
            "估算金额：35.11873333（price × amount）"
        ),
        status="todo",
        position=1,
        source_type="alpha123",
    )

    message = format_weixin_task_message(task, "points_time_updated")

    assert message.startswith("Super Todo · Alpha123 积分与时间更新提醒\n")
    assert "估算金额：35.11873333（price × amount）" in message


@pytest.mark.asyncio
async def test_weixin_client_lists_tests_and_sends_to_selected_sessions(monkeypatch):
    requests: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.url.path == "/api/linked-sessions":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "sessions": [
                        {
                            "session_key": "group-outreach-current",
                            "remark": "群聊触达",
                            "type": "group_outreach",
                            "connected": True,
                            "can_send": True,
                            "send_url": "http://127.0.0.1:18911/api/group-outreach/send",
                        },
                        {"session_key": "demo-b-session", "remark": "demo-b", "can_send": True},
                    ],
                },
            )
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "connected": True,
                    "monitor_running": True,
                    "remark": "demo-b",
                    "message_count": 3,
                },
            )
        assert json.loads(request.content) == {"text": "多会话测试"}
        return httpx.Response(
            200,
            json={
                "ok": True,
                "record": {"response": {"message_id": len(requests)}},
            },
        )

    adapter = WeixinLocalClient()
    monkeypatch.setattr(
        adapter,
        "_client",
        lambda _timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    config = {
        "service_url": "http://127.0.0.1:18911",
        "session_keys": ["group-outreach-current", "demo-b-session"],
    }

    sessions = await adapter.list_sessions(config)
    assert [session["remark"] for session in sessions] == ["群聊触达", "demo-b"]
    identity = await adapter.test_connection(config)
    assert [session["remark"] for session in identity["sessions"]] == ["群聊触达", "demo-b"]
    result = await adapter.send_text(config, "多会话测试")
    assert [delivery["session_key"] for delivery in result["deliveries"]] == [
        "group-outreach-current",
        "demo-b-session",
    ]
    assert requests == [
        ("GET", "/api/linked-sessions"),
        ("GET", "/api/linked-sessions"),
        ("GET", "/api/sessions/demo-b-session"),
        ("GET", "/api/linked-sessions"),
        ("POST", "/api/group-outreach/send"),
        ("POST", "/api/sessions/demo-b-session/send"),
    ]


@pytest.mark.asyncio
async def test_weixin_client_reports_one_failure_and_continues_other_sessions(monkeypatch):
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.url.path == "/api/linked-sessions":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "sessions": [
                        {"session_key": "stale", "remark": "stale", "can_send": True},
                        {"session_key": "healthy", "remark": "healthy", "can_send": True},
                    ],
                },
            )
        if request.url.path.endswith("/stale/send"):
            return httpx.Response(
                409,
                json={
                    "ok": False,
                    "code": "context_token_invalid",
                    "error": "context_token 已失效",
                },
            )
        return httpx.Response(
            200,
            json={
                "ok": True,
                "record": {"response": {"message_id": 123}},
            },
        )

    adapter = WeixinLocalClient()
    monkeypatch.setattr(
        adapter,
        "_client",
        lambda _timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    result = await adapter.send_text(
        {
            "service_url": "http://127.0.0.1:18911",
            "session_keys": ["stale", "healthy"],
        },
        "多会话失败测试",
    )

    assert result["ok"] is False
    assert [item["session_key"] for item in result["deliveries"]] == ["healthy"]
    assert result["failures"] == [
        {
            "session_key": "stale",
            "code": "context_token_invalid",
            "error": "context_token 已失效",
        }
    ]
    assert requests == [
        "/api/linked-sessions",
        "/api/sessions/stale/send",
        "/api/sessions/healthy/send",
    ]


def test_send_latest_alpha123_task_to_weixin(client, db, monkeypatch):
    db.add(
        IntegrationConfig(
            kind="weixin",
            enabled=True,
            config_json=json.dumps(
                {"service_url": "http://127.0.0.1:18911", "session_keys": ["default"]}
            ),
        )
    )
    task = Task(
        title="[Alpha123] TMX 空投",
        body="项目：TermMax（TMX）",
        status="todo",
        position=1,
        source_type="alpha123",
    )
    db.add(task)
    db.commit()

    async def fake_send_task(_client, config, sent_task):
        assert config["service_url"] == "http://127.0.0.1:18911"
        assert config["session_keys"] == ["default"]
        assert sent_task.id == task.id
        return {
            "ok": True,
            "deliveries": [
                {"session_key": "default", "record": {"response": {"message_id": 12345}}}
            ],
        }

    monkeypatch.setattr(WeixinLocalClient, "send_task", fake_send_task)
    response = client.post("/api/v1/integrations/weixin/send-alpha123-test")

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "task_id": task.id,
        "title": "[Alpha123] TMX 空投",
        "message_ids": [{"session_key": "default", "message_id": 12345}],
    }


@pytest.mark.asyncio
async def test_alpha123_due_reminder_is_forwarded_to_weixin(db, monkeypatch):
    db.add(
        IntegrationConfig(
            kind="weixin",
            enabled=True,
            config_json=json.dumps(
                {"service_url": "http://127.0.0.1:18911", "session_keys": ["default"]}
            ),
        )
    )
    task = Task(
        title="[Alpha123] TMX 空投",
        body="项目：TermMax（TMX）",
        status="todo",
        position=1,
        source_type="alpha123",
        reminder_at=utc_now() - timedelta(seconds=1),
    )
    db.add(task)
    db.commit()
    sent: list[int] = []

    monkeypatch.setattr("app.reminders.send_macos_notification", lambda *_args: None)

    async def fake_send_task(_client, config, sent_task, *, reminder_kind=None):
        sent.append(sent_task.id)
        return {
            "ok": True,
            "deliveries": [{"session_key": key, "record": {}} for key in config["session_keys"]],
        }

    monkeypatch.setattr(WeixinLocalClient, "send_task", fake_send_task)

    assert await process_due_reminders() == 1
    assert sent == [task.id]
    db.refresh(task)
    assert task.notification_error is None


@pytest.mark.asyncio
async def test_alpha123_sell_alert_uses_frozen_batch_and_marks_stages_notified(db, monkeypatch):
    db.add(
        IntegrationConfig(
            kind="weixin",
            enabled=True,
            config_json=json.dumps(
                {"service_url": "http://127.0.0.1:18911", "session_keys": ["default"]}
            ),
        )
    )
    task = Task(
        title="[Alpha123] DEBIT 空投｜240 积分｜50 枚",
        body="项目：Teller（DEBIT）",
        status="todo",
        position=1,
        source_type="alpha123",
        external_url="https://calendar.example.invalid/",
        reminder_at=utc_now() - timedelta(seconds=1),
    )
    db.add(task)
    db.flush()
    active_alert = {
        "id": "gain-batch",
        "token": "DEBIT",
        "name": "Teller",
        "current_price": "0.82",
        "price_observed_at": "2026-08-27T00:43:46",
        "baseline_price": "0.45",
        "highest_price": "0.82",
        "sell_percent": 90,
        "sell_amount": "45",
        "remaining_percent": 10,
        "stages": [
            {
                "id": "gain_30_40",
                "sell_percent": 40,
                "reason": "较基准价上涨 30%",
                "target_price": "0.585",
            },
            {
                "id": "gain_50_30",
                "sell_percent": 30,
                "reason": "较基准价上涨 50%",
                "target_price": "0.675",
            },
            {
                "id": "gain_80_20",
                "sell_percent": 20,
                "reason": "较基准价上涨 80%",
                "target_price": "0.81",
            },
        ],
    }
    db.add(
        TaskSource(
            task_id=task.id,
            source="alpha123",
            external_id="DEBIT:sell-alert",
            metadata_json=json.dumps(
                {
                    "_alpha123_reminder": {
                        "version": 4,
                        "creation_notified": True,
                        "points_notified": True,
                        "time_notified": True,
                        "pending_updates": [],
                        "event_status": "complete",
                        "sent_count": 3,
                        "event_key": "debit",
                        "scheduled_for": None,
                    },
                    "_alpha123_sell_monitor": {
                        "version": 4,
                        "active_alert": active_alert,
                        "queued_alerts": [],
                        "notified_stages": [],
                    },
                }
            ),
        )
    )
    db.commit()
    sent_messages: list[str] = []
    monkeypatch.setattr("app.reminders.send_macos_notification", lambda *_args: None)

    async def fake_send_text(_client, config, text):
        assert config["session_keys"] == ["default"]
        sent_messages.append(text)
        return {
            "ok": True,
            "deliveries": [{"session_key": "default", "record": {}}],
            "failures": [],
        }

    monkeypatch.setattr(WeixinLocalClient, "send_text", fake_send_text)

    assert await process_due_reminders() == 1
    assert len(sent_messages) == 1
    assert sent_messages[0].startswith("Super Todo · Alpha123 价格卖出提醒\n")
    assert "币种：Teller（DEBIT）" in sent_messages[0]
    assert "基准价（空投后 3 分钟）：0.45" in sent_messages[0]
    assert "最新价：0.82" in sent_messages[0]
    assert "价格获取时间：2026-08-27 08:43:46（北京时间）" in sent_messages[0]
    assert "建议卖出：90%，约 45 DEBIT" in sent_messages[0]

    db.expire_all()
    persisted_task = db.get(Task, task.id)
    source = db.scalar(select(TaskSource).where(TaskSource.task_id == task.id))
    sell_state = json.loads(source.metadata_json)["_alpha123_sell_monitor"]
    assert persisted_task.reminder_at is None
    assert sell_state["active_alert"] is None
    assert sell_state["notified_stages"] == [
        "gain_30_40",
        "gain_50_30",
        "gain_80_20",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("pending_updates", [[], ["time"], ["points"], ["points", "time"]])
@pytest.mark.parametrize("scheduled", [False, True])
async def test_alpha123_creation_includes_initial_updates(
    db, monkeypatch, pending_updates, scheduled
):
    scheduled_for = utc_now() + timedelta(hours=1) if scheduled else None
    db.add(
        IntegrationConfig(
            kind="weixin",
            enabled=True,
            config_json=json.dumps(
                {"service_url": "http://127.0.0.1:18911", "session_keys": ["default"]}
            ),
        )
    )
    task = Task(
        title="[Alpha123] TMX 空投｜225 积分｜200 枚",
        body="项目：TermMax（TMX）\n时间：2026-08-25 18:00（北京时间）\n积分：225",
        status="todo",
        position=1,
        source_type="alpha123",
        reminder_at=utc_now() - timedelta(seconds=1),
    )
    db.add(task)
    db.flush()
    db.add(
        TaskSource(
            task_id=task.id,
            source="alpha123",
            external_id="TMX:combined",
            metadata_json=json.dumps(
                {
                    "_alpha123_reminder": {
                        "version": 4,
                        "creation_notified": False,
                        "points_notified": False,
                        "time_notified": False,
                        "pending_updates": pending_updates,
                        "event_status": "scheduled" if scheduled else "waiting_time",
                        "sent_count": 0,
                        "event_key": "combined",
                        "scheduled_for": scheduled_for.isoformat() if scheduled_for else None,
                    }
                }
            ),
        )
    )
    db.commit()
    sent_kinds: list[str | None] = []
    monkeypatch.setattr("app.reminders.send_macos_notification", lambda *_args: None)

    async def fake_send_task(_client, config, _task, *, reminder_kind=None):
        sent_kinds.append(reminder_kind)
        return {
            "ok": True,
            "deliveries": [{"session_key": key, "record": {}} for key in config["session_keys"]],
        }

    monkeypatch.setattr(WeixinLocalClient, "send_task", fake_send_task)

    assert await process_due_reminders() == 1
    assert await process_due_reminders() == 0
    assert sent_kinds == ["created"]

    db.expire_all()
    source = db.scalar(select(TaskSource).where(TaskSource.task_id == task.id))
    assert source is not None
    state = json.loads(source.metadata_json)["_alpha123_reminder"]
    assert state["creation_notified"] is True
    assert state["points_notified"] is ("points" in pending_updates)
    assert state["time_notified"] is ("time" in pending_updates)
    assert state["sent_count"] == 1
    assert state["pending_updates"] == []
    assert db.get(Task, task.id).reminder_at == scheduled_for


@pytest.mark.asyncio
@pytest.mark.parametrize("creation_notified", [False, True])
async def test_alpha123_weixin_failure_stays_pending_and_retries_only_missing_session(
    db, monkeypatch, creation_notified
):
    expected_kind = "points_time_updated" if creation_notified else "created"
    db.add(
        IntegrationConfig(
            kind="weixin",
            enabled=True,
            config_json=json.dumps(
                {
                    "service_url": "http://127.0.0.1:18911",
                    "session_keys": ["stale", "healthy"],
                }
            ),
        )
    )
    task = Task(
        title="[Alpha123] DEBIT 空投｜240 积分｜50 枚",
        body="项目：Teller（DEBIT）\n时间：2026-08-26 18:00（北京时间）\n积分：240",
        status="todo",
        position=1,
        source_type="alpha123",
        reminder_at=utc_now() - timedelta(seconds=1),
    )
    db.add(task)
    db.flush()
    db.add(
        TaskSource(
            task_id=task.id,
            source="alpha123",
            external_id="DEBIT:retry",
            metadata_json=json.dumps(
                {
                    "_alpha123_reminder": {
                        "version": 4,
                        "creation_notified": creation_notified,
                        "points_notified": False,
                        "time_notified": False,
                        "pending_updates": ["points", "time"],
                        "event_status": "waiting_time",
                        "sent_count": 0,
                        "event_key": "debit",
                        "scheduled_for": None,
                    }
                }
            ),
        )
    )
    db.commit()
    macos_notifications: list[str] = []
    monkeypatch.setattr(
        "app.reminders.send_macos_notification",
        lambda _title, body: macos_notifications.append(body),
    )
    attempted_session_keys: list[list[str]] = []

    async def partially_failed(_client, config, _task, *, reminder_kind=None):
        assert reminder_kind == expected_kind
        attempted_session_keys.append(config["session_keys"])
        return {
            "ok": False,
            "deliveries": [{"session_key": "healthy", "record": {}}],
            "failures": [
                {
                    "session_key": "stale",
                    "code": "context_token_invalid",
                    "error": "context_token 已失效",
                }
            ],
        }

    monkeypatch.setattr(WeixinLocalClient, "send_task", partially_failed)

    assert await process_due_reminders() == 0
    db.expire_all()
    persisted_task = db.get(Task, task.id)
    source = db.scalar(select(TaskSource).where(TaskSource.task_id == task.id))
    state = json.loads(source.metadata_json)["_alpha123_reminder"]
    assert persisted_task.reminder_fired_at is None
    assert persisted_task.notification_error == "微信[stale]: context_token 已失效"
    assert state["points_notified"] is False
    assert state["time_notified"] is False
    assert state["pending_updates"] == ["points", "time"]
    assert state["sent_count"] == 0
    assert state["creation_notified"] is creation_notified
    assert state["delivery_progress"] == {
        "kind": expected_kind,
        "delivered_session_keys": ["healthy"],
    }

    persisted_task.reminder_at = utc_now() - timedelta(seconds=1)
    db.commit()

    async def retry_success(_client, config, _task, *, reminder_kind=None):
        assert reminder_kind == expected_kind
        attempted_session_keys.append(config["session_keys"])
        return {
            "ok": True,
            "deliveries": [{"session_key": "stale", "record": {}}],
            "failures": [],
        }

    monkeypatch.setattr(WeixinLocalClient, "send_task", retry_success)
    assert await process_due_reminders() == 1
    assert attempted_session_keys == [["stale", "healthy"], ["stale"]]
    assert macos_notifications == [task.title]

    db.expire_all()
    persisted_task = db.get(Task, task.id)
    source = db.scalar(select(TaskSource).where(TaskSource.task_id == task.id))
    state = json.loads(source.metadata_json)["_alpha123_reminder"]
    assert persisted_task.notification_error is None
    assert state["points_notified"] is True
    assert state["time_notified"] is True
    assert state["pending_updates"] == []
    assert state["sent_count"] == 1
    assert state["creation_notified"] is True
    assert await process_due_reminders() == 0
    assert "delivery_progress" not in state


@pytest.mark.asyncio
async def test_clickup_connection_uses_auth_header(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "fake-input"
        return httpx.Response(200, json={"user": {"id": 10005, "username": "DemoUser"}})

    adapter = ClickUpAdapter()
    monkeypatch.setattr(
        adapter,
        "_client",
        lambda _token: httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="https://api.clickup.com/api/v2",
            headers={"Authorization": "fake-input"},
        ),
    )
    identity = await adapter.test_connection({"token": "fake-input"})
    assert identity == {"user_id": "10005", "username": "DemoUser"}


def test_successful_integration_test_clears_persisted_error(client, db, monkeypatch):
    row = IntegrationConfig(
        kind="clickup",
        enabled=True,
        config_json=json.dumps({"token": "fake-saved"}),
        last_error="[Errno 8] nodename nor servname provided, or not known",
    )
    db.add(row)
    db.commit()

    async def successful_test(_adapter, _config):
        return {"user_id": "10005", "username": "DemoUser"}

    monkeypatch.setattr(ClickUpAdapter, "test_connection", successful_test)
    response = client.post(
        "/api/v1/integrations/clickup/test",
        json={"enabled": False, "config": {"token": "fake-input"}},
    )

    assert response.status_code == 200
    db.refresh(row)
    assert row.last_error is None


def test_failed_integration_test_replaces_persisted_error(client, db, monkeypatch):
    row = IntegrationConfig(
        kind="clickup",
        enabled=True,
        config_json=json.dumps({"token": "fake-saved"}),
        last_error="旧错误",
    )
    db.add(row)
    db.commit()

    async def failed_test(_adapter, _config):
        raise OSError("当前 DNS 错误")

    monkeypatch.setattr(ClickUpAdapter, "test_connection", failed_test)
    response = client.post(
        "/api/v1/integrations/clickup/test",
        json={"enabled": False, "config": {"token": "fake-input"}},
    )

    assert response.status_code == 422
    db.refresh(row)
    assert row.last_error == "当前 DNS 错误"


@pytest.mark.asyncio
async def test_clickup_sync_only_ingests_scoped_requirements_and_bugs(db, monkeypatch):
    from dataclasses import replace

    from app.connectors import clickup

    monkeypatch.setattr(
        clickup,
        "CLICKUP_TASK_RULES",
        tuple(
            replace(rule, role_field_id="demo-" + rule.kind) for rule in clickup.CLICKUP_TASK_RULES
        ),
    )
    requests: list[httpx.Request] = []

    def task(
        task_id: str,
        name: str,
        *,
        folder_id: str,
        folder_name: str,
        list_id: str,
        list_name: str,
        status: str,
    ) -> dict:
        return {
            "id": task_id,
            "name": name,
            "description": "",
            "status": {"status": status, "type": "custom"},
            "folder": {"id": folder_id, "name": folder_name},
            "list": {"id": list_id, "name": list_name},
            "url": f"https://app.clickup.com/t/{task_id}",
            "date_updated": "1785000000000",
        }

    requirement = task(
        "requirement-1",
        "待确认需求",
        folder_id="10002",
        folder_name="Product",
        list_id="10003",
        list_name="实现中",
        status="待确认",
    )
    wrong_requirement_status = task(
        "requirement-ignored",
        "待测试需求",
        folder_id="10002",
        folder_name="Product",
        list_id="10003",
        list_name="实现中",
        status="待测试",
    )
    bug = task(
        "bug-1",
        "重新打开 Bug",
        folder_id="new-bug-folder-id",
        folder_name="QA",
        list_id="new-bug-list-id",
        list_name="缺陷列表",
        status="重新打开",
    )
    unrelated_requirement = task(
        "requirement-other-list",
        "其他列表的待确认任务",
        folder_id="other-folder-id",
        folder_name="其他项目",
        list_id="other-list-id",
        list_name="实现中",
        status="待确认",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.headers["Authorization"] == "fake-input"
        if request.url.path == "/api/v2/user":
            return httpx.Response(
                200,
                json={"user": {"id": 10004, "username": "DemoUser"}},
            )

        assert request.url.path == "/api/v2/team/10001/task"
        assert "list_ids[]" not in request.url.params
        is_role_query = "custom_fields" in request.url.params
        statuses = request.url.params.get_list("statuses[]")
        if statuses == ["待确认", "待排期"]:
            assert request.url.params.get_list("statuses[]") == ["待确认", "待排期"]
            return httpx.Response(
                200,
                json={
                    "tasks": (
                        [requirement, unrelated_requirement]
                        if is_role_query
                        else [requirement, wrong_requirement_status]
                    )
                },
            )
        assert statuses == ["新", "重新打开"]
        return httpx.Response(200, json={"tasks": [bug] if is_role_query else []})

    adapter = ClickUpAdapter()
    monkeypatch.setattr(
        adapter,
        "_client",
        lambda _token: httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="https://api.clickup.com/api/v2",
            headers={"Authorization": "fake-input"},
        ),
    )

    assert await adapter.sync({"token": "fake-input", "workspace_id": "10001"}) == 2
    tasks = {row.title: row for row in db.query(Task).all()}
    assert set(tasks) == {"待确认需求", "重新打开 Bug"}
    assert tasks["待确认需求"].clickup_task_id == "requirement-1"
    assert tasks["重新打开 Bug"].clickup_task_id == "bug-1"
    assert tasks["待确认需求"].start_at == tasks["待确认需求"].created_at
    assert tasks["重新打开 Bug"].start_at == tasks["重新打开 Bug"].created_at

    sources = {
        source.external_id: json.loads(source.metadata_json)
        for source in db.query(TaskSource).all()
    }
    assert sources["requirement-1"]["kind"] == "requirement"
    assert sources["bug-1"]["kind"] == "bug"
    assert sources["bug-1"]["folder_id"] == "new-bug-folder-id"
    assert sources["bug-1"]["list_id"] == "new-bug-list-id"
    assert "requirement-ignored" not in sources
    assert "requirement-other-list" not in sources
    assert len(requests) == 5

    assert await adapter.sync({"token": "fake-input", "workspace_id": "10001"}) == 0
    assert db.query(Task).count() == 2


class FakeCodexClient:
    def __init__(self, payload):
        self.payload = payload
        self.prompts: list[str] = []

    async def run(self, prompt: str, *, cwd: Path) -> str:
        self.prompts.append(prompt)
        payload = dict(self.payload)
        if payload.get("candidates") and "searches" not in payload:
            after, before = re.search(r'after="(\d+)"、before="(\d+)"', prompt).groups()
            payload["searches"] = [
                {
                    "scope": scope,
                    "query": query,
                    "channel_types": channel_types,
                    "after": after,
                    "before": before,
                    "pages": 1,
                    "exhausted": True,
                    "message_count": len(payload["candidates"]),
                }
                for scope, query, channel_types in [
                    ("direct", "", "im,mpim"),
                    ("mentions", "<@U0000000001>", "public_channel,private_channel"),
                ]
            ]
        return f"```json\n{json.dumps(payload, ensure_ascii=False)}\n```"


@pytest.fixture(autouse=True)
def slack_scan_audit_path(monkeypatch, tmp_path):
    monkeypatch.setattr("app.connectors.slack.settings.slack_user_id", "U0000000001")
    monkeypatch.setattr("app.connectors.slack_scan.AUDIT_PATH", tmp_path / "slack-scans.jsonl")


def test_codex_json_parser_accepts_fenced_result():
    assert parse_codex_json('说明\n```json\n{"candidates": []}\n```') == {"candidates": []}


def test_slack_codex_uses_local_model_and_low_reasoning(monkeypatch):
    monkeypatch.setattr(CodexAppServerClient, "executable", staticmethod(lambda: "/bin/codex"))

    assert CodexAppServerClient.app_server_command() == [
        "/bin/codex",
        "app-server",
        "-c",
        'model_reasoning_effort="low"',
    ]


def test_slack_codex_threads_are_ephemeral():
    assert CodexAppServerClient.thread_start_params(Path("/tmp/super-todo")) == {
        "cwd": "/tmp/super-todo",
        "approvalPolicy": "never",
        "sandbox": "read-only",
        "threadSource": "user",
        "ephemeral": True,
    }


@pytest.mark.asyncio
async def test_slack_codex_scan_filters_marks_review_and_deduplicates(db):
    config = {
        "high_confidence_threshold": 0.85,
        "review_confidence_threshold": 0.60,
    }
    fake = FakeCodexClient(
        {
            "scan_complete": True,
            "candidates": [
                {
                    "channel_id": "D_HIGH",
                    "message_ts": "100.001",
                    "reply_checked": True,
                    "title": "高置信度任务",
                    "body": "请今天处理",
                    "external_url": "https://example.slack.com/archives/D_HIGH/p100001",
                    "confidence": 0.92,
                    "reason": "明确指派",
                },
                {
                    "channel_id": "C_REVIEW",
                    "message_ts": "100.002",
                    "reply_checked": True,
                    "title": "需要确认的任务",
                    "body": "可能需要跟进",
                    "confidence": 0.72,
                    "reason": "行动主体略有歧义",
                },
                {
                    "channel_id": "C_LOW",
                    "message_ts": "100.003",
                    "reply_checked": True,
                    "title": "低置信度内容",
                    "confidence": 0.40,
                    "reason": "仅供知会",
                },
            ],
            "scanned_summary": "测试扫描",
        }
    )
    adapter = SlackAdapter(client=fake, cwd=Path("/tmp"))
    scan_from = utc_now() - timedelta(minutes=20)
    scan_to = utc_now()

    first = await adapter.scan(config, scan_from=scan_from, scan_to=scan_to)
    assert first.created == 2
    assert first.review_required == 1
    assert first.ignored == 1
    assert "只能使用已连接的 Slack Connector" in fake.prompts[0]
    assert 'query="<@U0000000001>"' in fake.prompts[0]
    assert "mentions_empty_check" in fake.prompts[0]
    assert "禁止发送" in fake.prompts[0]
    assert "上下文读取失败/未完成时返回 scan_complete=false" in fake.prompts[0]

    tasks = {task.title: task for task in db.query(Task).all()}
    assert tasks["高置信度任务"].review_required is False
    assert tasks["需要确认的任务"].review_required is True
    assert tasks["高置信度任务"].start_at == tasks["高置信度任务"].created_at
    assert tasks["需要确认的任务"].start_at == tasks["需要确认的任务"].created_at
    assert db.query(TaskSource).count() == 2
    sources = {(source.source, source.external_id) for source in db.query(TaskSource).all()}
    assert sources == {
        ("slack", "D_HIGH:100.001"),
        ("slack", "C_REVIEW:100.002"),
    }

    second = await adapter.scan(config, scan_from=scan_from, scan_to=scan_to)
    assert second.created == 0
    assert second.duplicates == 2
    assert db.query(Task).count() == 2


@pytest.mark.asyncio
async def test_slack_clickup_task_id_reuses_clickup_todo(db):
    existing = Task(
        title="ClickUp 原始标题",
        body="保留本地内容",
        status="todo",
        position=1,
        clickup_task_id="86example",
    )
    db.add(existing)
    db.flush()
    db.add(
        TaskSource(
            task_id=existing.id,
            source="clickup",
            external_id="86example",
            external_url="https://app.clickup.com/t/86example",
        )
    )
    db.commit()

    fake = FakeCodexClient(
        {
            "scan_complete": True,
            "candidates": [
                {
                    "channel_id": "D_TEST",
                    "message_ts": "200.001",
                    "reply_checked": True,
                    "title": "Slack 中再次通知",
                    "body": "请处理 https://app.clickup.com/t/86example",
                    "clickup_task_id": "86example",
                    "confidence": 0.95,
                    "reason": "明确要求处理工单",
                }
            ],
        }
    )
    result = await SlackAdapter(client=fake, cwd=Path("/tmp")).scan(
        {},
        scan_from=utc_now() - timedelta(minutes=5),
        scan_to=utc_now(),
    )

    assert result.created == 0
    assert result.duplicates == 1
    assert db.query(Task).count() == 1
    db.refresh(existing)
    assert existing.title == "ClickUp 原始标题"
    assert existing.body == "保留本地内容"
    assert existing.start_at == existing.created_at
    assert {
        (source.source, source.external_id)
        for source in db.query(TaskSource).filter(TaskSource.task_id == existing.id)
    } == {
        ("clickup", "86example"),
        ("slack", "D_TEST:200.001"),
    }


@pytest.mark.asyncio
async def test_slack_connection_is_checked_through_codex():
    fake = FakeCodexClient({"ok": True, "workspace": "Demo", "user": "DemoUser"})
    identity = await SlackAdapter(client=fake, cwd=Path("/tmp")).test_connection({})
    assert identity == {
        "bridge": "Codex Slack Connector",
        "workspace": "Demo",
        "user": "DemoUser",
    }


def test_slack_bridge_config_never_persists_legacy_tokens(client):
    response = client.put(
        "/api/v1/integrations/slack",
        json={
            "enabled": True,
            "config": {
                "bot_token": "fake-bot-value",
                "app_token": "fake-app-value",
                "important_channels": "#backend",
                "overlap_minutes": 30,
                "scan_interval_minutes": 15,
            },
        },
    )
    assert response.status_code == 200
    config = response.json()["config"]
    assert "bot_token" not in config
    assert "app_token" not in config
    assert "important_channels" not in config
    assert "overlap_minutes" not in config
    assert config["scan_interval_minutes"] == 15


def test_slack_bridge_rejects_inverted_confidence_thresholds(client):
    response = client.put(
        "/api/v1/integrations/slack",
        json={
            "enabled": False,
            "config": {
                "high_confidence_threshold": 0.5,
                "review_confidence_threshold": 0.8,
            },
        },
    )
    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"candidates": [], "scanned_summary": "未提供可调用的 Slack Connector"},
        {"scan_complete": False, "candidates": [], "scanned_summary": "读取失败"},
    ],
)
async def test_slack_incomplete_scan_does_not_advance_cursor(db, monkeypatch, payload):
    from app.connectors.manager import ConnectorManager
    from app.models import IntegrationConfig

    previous = utc_now() - timedelta(hours=1)
    row = IntegrationConfig(kind="slack", enabled=True, config_json="{}", last_sync_at=previous)
    db.add(row)
    db.commit()
    adapter = SlackAdapter(client=FakeCodexClient(payload), cwd=Path("/tmp"))
    monkeypatch.setattr("app.connectors.manager.SlackAdapter", lambda: adapter)
    await ConnectorManager()._sync_slack_if_due(row)
    db.refresh(row)
    assert row.last_sync_at == previous
    assert "Slack 扫描未完成" in row.last_error
    assert db.query(Task).count() == 0


@pytest.mark.asyncio
async def test_slack_completed_empty_scan_without_search_reports_is_rejected():
    adapter = SlackAdapter(client=FakeCodexClient({"scan_complete": True, "candidates": []}))
    with pytest.raises(ValueError, match="Slack 扫描未完成"):
        await adapter.scan({}, scan_from=utc_now(), scan_to=utc_now())


@pytest.mark.asyncio
@pytest.mark.parametrize("accessible", [True, False])
async def test_slack_transport_resolves_runtime_and_explicitly_mentions_connector(
    monkeypatch, tmp_path, accessible
):
    import asyncio

    from app.connectors.codex_client import CodexAppServerError

    runtime = tmp_path / "Resources"
    runtime.mkdir()
    executable = runtime / "codex"
    executable.touch()
    link = tmp_path / "codex-link"
    link.symlink_to(executable)
    sent = []
    captured = {}

    class Input:
        closed = False

        def write(self, value):
            sent.append(json.loads(value))

        async def drain(self):
            pass

        def is_closing(self):
            return self.closed

        def close(self):
            self.closed = True

    class Process:
        returncode = None
        stdin = Input()
        stdout = asyncio.StreamReader()
        stderr = asyncio.StreamReader()

        def terminate(self):
            self.returncode = -15

        async def wait(self):
            return self.returncode

    process = Process()
    responses = [
        {"id": 0, "result": {}},
        {
            "id": 3,
            "result": {
                "data": [
                    {
                        "id": "slack-app",
                        "name": "Slack",
                        "isAccessible": accessible,
                        "isEnabled": True,
                    }
                ]
            },
        },
        {"id": 1, "result": {"thread": {"id": "temporary"}}},
        {
            "method": "item/completed",
            "params": {"item": {"type": "agentMessage", "text": '{"ok":true}'}},
        },
        {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
    ]
    for response in responses:
        process.stdout.feed_data(json.dumps(response).encode() + b"\n")
    process.stdout.feed_eof()
    process.stderr.feed_eof()

    async def spawn(*args, **kwargs):
        captured.update(command=args, **kwargs)
        return process

    monkeypatch.setattr(CodexAppServerClient, "executable", staticmethod(lambda: str(link)))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    if accessible:
        assert await CodexAppServerClient().run("只读扫描", cwd=tmp_path) == '{"ok":true}'
        turn = next(m for m in sent if m.get("method") == "turn/start")
        assert {"type": "mention", "name": "Slack", "path": "app://slack-app"} in turn["params"][
            "input"
        ]
    else:
        with pytest.raises(CodexAppServerError, match="不可用"):
            await CodexAppServerClient().run("只读扫描", cwd=tmp_path)
        assert not any(m.get("method") == "turn/start" for m in sent)
    assert captured["command"][0] == str(executable)
    assert captured["env"]["PATH"].split(":")[0] == str(runtime)
    assert captured["limit"] > 65536

def test_clickup_credentials_are_write_only(client, monkeypatch):
    url = "/api/v1/integrations/clickup"
    secret = "fixture-only"
    saved = client.put(url, json={"enabled": False, "config": {"token": secret}})
    assert saved.json()["config"] == {"has_token": True}
    assert secret not in client.get("/api/v1/integrations").text
    assert client.put(url, json={"enabled": False, "config": {}}).is_success

    async def check(self, config):
        assert config["token"] == secret
        return {"user_id": "1"}

    monkeypatch.setattr(ClickUpAdapter, "test_connection", check)
    assert client.post(url + "/test", json={"enabled": False, "config": {}}).is_success
    assert client.put(url, json={"enabled": False, "config": {"token": ""}}).json()[
        "config"
    ] == {"has_token": False}
