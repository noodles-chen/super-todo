import json
from datetime import datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app.connectors.alpha123 import build_alpha123_payload
from app.connectors.weixin import WeixinLocalClient
from app.models import IntegrationConfig, Task, TaskSource
from app.reminders import process_due_reminders
from app.services import ingest_task

GROUP = "group-outreach-current"
ROOT = "/api/group-outreach/alpha-notifications"
CONFIG = {"session_keys": [GROUP]}


def activity():
    return Task(
        id="voice-activity", title="Alpha 测试活动", body="活动详情", source_type="alpha123",
        start_at=datetime(2030, 1, 2, 9),
    )


def confirmed(request_id):
    return {
        "request_id": request_id, "status": "waiting",
        "sent_at": "2030-01-02T08:55:00Z", "confirmed_at": "2030-01-02T08:55:01Z",
    }


def adapter_with_transport(monkeypatch, handler):
    adapter = WeixinLocalClient()
    monkeypatch.setattr(
        adapter, "_client",
        lambda _timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return adapter


@pytest.mark.asyncio
async def test_final_reminder_waits_for_visible_submission_and_retries_reuse_event_id(monkeypatch):
    posts = []
    records = {}
    polls = []

    def handler(request):
        if request.url.path == ROOT and request.method == "POST":
            body = json.loads(request.content)
            posts.append(body)
            records[body["request_id"]] = {"request_id": body["request_id"], "status": "queued"}
            return httpx.Response(202, json={"ok": True, "record": records[body["request_id"]]})
        if request.method == "GET" and request.url.path.startswith(ROOT + "/"):
            request_id = request.url.path.rsplit("/", 1)[-1]
            if request_id not in records:
                return httpx.Response(404, json={"ok": False})
            polls.append(request_id)
            records[request_id] = confirmed(request_id)
            return httpx.Response(200, json={"ok": True, "record": records[request_id]})
        # Current ordinary-send behavior must fail the routing assertion below.
        if request.url.path == "/api/linked-sessions":
            return httpx.Response(200, json={"ok": True, "sessions": []})
        return httpx.Response(200, json={"ok": True, "record": {}})

    adapter = adapter_with_transport(monkeypatch, handler)
    task = activity()
    result = await adapter.send_task(CONFIG, task, reminder_kind="event_5m")
    assert len(posts) == 1, "最后五分钟提醒必须进入回复检测流程"
    assert result["deliveries"][0]["record"]["confirmed_at"]
    assert polls
    assert "5 分钟提醒" in posts[0]["text"]
    assert posts[0]["expires_at"] == "2030-01-02T09:00:00+00:00"
    assert result["ok"]

    task.title = "刷新后的活动标题"
    assert (await adapter.send_task(CONFIG, task, reminder_kind="event_5m"))["ok"]
    assert len(posts) == 1
    task.start_at += timedelta(hours=1)
    assert (await adapter.send_task(CONFIG, task, reminder_kind="event_5m"))["ok"]
    assert len(posts) == 2
    assert posts[0]["request_id"] != posts[1]["request_id"]


@pytest.mark.asyncio
async def test_failed_notification_is_not_delivered_or_replaced_with_ordinary_send(monkeypatch):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path.startswith(ROOT + "/"):
            return httpx.Response(404, json={"ok": False})
        if request.url.path == ROOT:
            body = json.loads(request.content)
            return httpx.Response(202, json={"ok": True, "record": {
                "request_id": body["request_id"], "status": "failed", "error": "不是目标群",
            }})
        if request.url.path == "/api/linked-sessions":
            return httpx.Response(200, json={"ok": True, "sessions": []})
        return httpx.Response(200, json={"ok": True})

    adapter = adapter_with_transport(monkeypatch, handler)
    result = await adapter.send_task(CONFIG, activity(), reminder_kind="event_5m")
    assert not result["ok"]
    assert not result["deliveries"]
    assert "不是目标群" in result["failures"][0]["error"]
    assert all(path.startswith(ROOT) for path in paths)


@pytest.mark.asyncio
@pytest.mark.parametrize("recovers", [False, True])
async def test_preflight_retry_once_with_original_text(monkeypatch, recovers):
    posts = []

    def handler(request):
        request_id = request.url.path.rsplit("/", 1)[-1]
        if request.method == "POST":
            body = json.loads(request.content)
            posts.append(body)
            request_id = body["request_id"]
            if recovers:
                return httpx.Response(202, json={"ok": True, "record": confirmed(request_id)})
        return httpx.Response(200, json={"ok": True, "record": {
            "request_id": request_id, "status": "failed", "retryable": True,
            "phase": "preflight", "error": "消息列表不可读",
            "request": {"text": "原来的提醒正文"},
        }})

    adapter = adapter_with_transport(monkeypatch, handler)
    result = await adapter.send_task(CONFIG, activity(), reminder_kind="event_5m")
    assert result["ok"] == recovers
    assert len(posts) == 1
    assert posts[0]["text"] == "原来的提醒正文"
    assert posts[0]["expires_at"] == "2030-01-02T09:00:00+00:00"
    if not recovers:
        assert "消息列表不可读" in result["failures"][0]["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["failed", "unknown", "needs_attention"])
async def test_existing_uncertain_or_legacy_failure_never_posts_again(monkeypatch, status):
    methods = []

    def handler(request):
        methods.append(request.method)
        return httpx.Response(200, json={"ok": True, "record": {
            "request_id": request.url.path.rsplit("/", 1)[-1],
            "status": status, "error": "发送结果不确定",
        }})

    adapter = adapter_with_transport(monkeypatch, handler)
    assert not (await adapter.send_task(CONFIG, activity(), reminder_kind="event_5m"))["ok"]
    assert methods == ["GET"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["created", "event_soon", "points_updated", "time_updated"])
async def test_other_reminders_keep_ordinary_text_delivery(monkeypatch, kind):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/api/linked-sessions":
            return httpx.Response(200, json={"ok": True, "sessions": [{
                "session_key": GROUP, "type": "group_outreach",
                "send_url": "http://127.0.0.1:18911/api/group-outreach/send",
            }]})
        return httpx.Response(202, json={"ok": True, "record": {"status": "submitted"}})

    adapter = adapter_with_transport(monkeypatch, handler)
    assert (await adapter.send_task(CONFIG, activity(), reminder_kind=kind))["ok"]
    assert paths[-1] == "/api/group-outreach/send"
    assert ROOT not in paths


@pytest.mark.asyncio
async def test_scheduler_final_reminder_starts_followup_once_and_finishes_only_after_confirmation(
    db, monkeypatch,
):
    now = datetime(2030, 1, 2, 8, 55)
    task, _ = ingest_task(db, build_alpha123_payload(
        {"token": "VOICE", "date": "2030-01-02", "time": "17:00", "points": "100"},
        now=now - timedelta(minutes=30),
    ))
    source = db.scalar(select(TaskSource).where(TaskSource.task_id == task.id))
    metadata = json.loads(source.metadata_json)
    metadata["_alpha123_reminder"].update(
        creation_notified=True, pending_updates=[], event_status="scheduled",
        event_reminder_minutes=5, scheduled_for=now.isoformat(),
    )
    source.metadata_json = json.dumps(metadata)
    task.reminder_at = now
    db.add(IntegrationConfig(kind="weixin", enabled=True, config_json=json.dumps(CONFIG)))
    db.commit()
    posts = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(404, json={"ok": False})
        assert request.url.path == ROOT
        body = json.loads(request.content)
        posts.append(body)
        return httpx.Response(202, json={"ok": True, "record": confirmed(body["request_id"])})

    monkeypatch.setattr("app.reminders.utc_now", lambda: now)
    monkeypatch.setattr("app.reminders.send_macos_notification", lambda *_: None)
    monkeypatch.setattr(
        WeixinLocalClient, "_client",
        lambda _self, _timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    assert await process_due_reminders() == 1
    assert await process_due_reminders() == 0
    db.refresh(task)
    assert task.reminder_fired_at == now
    assert task.reminder_at is None
    assert task.notification_error is None
    assert len(posts) == 1


@pytest.mark.asyncio
async def test_only_group_target_gets_followup_other_sessions_still_receive_the_text(monkeypatch):
    posted = []

    def handler(request):
        if request.url.path == "/api/linked-sessions":
            return httpx.Response(200, json={"ok": True, "sessions": []})
        if request.method == "GET":
            return httpx.Response(404, json={"ok": False})
        posted.append(request.url.path)
        body = json.loads(request.content)
        record = confirmed(body["request_id"]) if request.url.path == ROOT else {}
        return httpx.Response(202, json={"ok": True, "record": record})

    adapter = adapter_with_transport(monkeypatch, handler)
    result = await adapter.send_task(
        {"session_keys": [GROUP, "another-session"]}, activity(), reminder_kind="event_5m",
    )
    assert result["ok"]
    assert {delivery["session_key"] for delivery in result["deliveries"]} == {
        GROUP, "another-session",
    }
    assert posted == ["/api/sessions/another-session/send", ROOT]
