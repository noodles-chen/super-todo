import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.connectors.alpha123 import build_alpha123_payload, refresh_existing_alpha123_task
from app.connectors.weixin import WeixinLocalClient, format_weixin_task_message
from app.models import IntegrationConfig, Task, TaskSource
from app.reminders import process_due_reminders
from app.services import ingest_task

EVENT_AT = datetime(2030, 1, 2, 9, 0)


@pytest.fixture
def delivery(monkeypatch, db):
    clock = {"now": EVENT_AT - timedelta(minutes=30)}
    sent = []
    monkeypatch.setattr("app.reminders.utc_now", lambda: clock["now"])
    monkeypatch.setattr("app.reminders.send_macos_notification", lambda *_: None)

    async def send(_client, config, task, *, reminder_kind=None):
        sent.append((reminder_kind, list(config["session_keys"])))
        return {"deliveries": [{"session_key": key} for key in config["session_keys"]]}

    monkeypatch.setattr(WeixinLocalClient, "send_task", send)
    db.add(
        IntegrationConfig(
            kind="weixin",
            enabled=True,
            config_json=json.dumps({"session_keys": ["first", "second"]}),
        )
    )
    db.commit()
    return clock, sent


def create_activity(db, now, *, time="17:00"):
    item = {"token": "FIVE", "date": "2030-01-02", "time": time, "points": "100"}
    task, _ = ingest_task(db, build_alpha123_payload(item, now=now))
    return task.id, item


def activity_state(db, task_id):
    db.expire_all()
    task = db.get(Task, task_id)
    source = db.scalar(select(TaskSource).where(TaskSource.task_id == task_id))
    return task, source, json.loads(source.metadata_json)["_alpha123_reminder"]


@pytest.mark.asyncio
async def test_activity_sends_20_and_5_minute_reminders_once_each(db, delivery):
    clock, sent = delivery
    task_id, item = create_activity(db, clock["now"])
    assert await process_due_reminders() == 1
    assert await process_due_reminders() == 0
    clock["now"] = EVENT_AT - timedelta(minutes=20)
    assert await process_due_reminders() == 1
    task, _, _ = activity_state(db, task_id)
    assert task.reminder_at == EVENT_AT - timedelta(minutes=5)
    assert task.reminder_fired_at is None

    # Upstream refresh must preserve the second node and not resend the first.
    refresh_existing_alpha123_task(task_id, item, now=clock["now"])
    assert await process_due_reminders() == 0
    clock["now"] = EVENT_AT - timedelta(minutes=5, seconds=1)
    assert await process_due_reminders() == 0
    clock["now"] = EVENT_AT - timedelta(minutes=5)
    assert await process_due_reminders() == 1
    refresh_existing_alpha123_task(task_id, item, now=clock["now"])
    assert await process_due_reminders() == 0
    task, _, state = activity_state(db, task_id)
    assert task.reminder_at is None
    assert state["event_status"] == "complete"
    assert [kind for kind, _ in sent] == ["created", "event_soon", "event_5m"]


@pytest.mark.asyncio
async def test_existing_20_minute_reminder_gets_5_minute_node_without_upstream_sync(db, delivery):
    clock, sent = delivery
    task_id, _ = create_activity(db, clock["now"])
    task, source, state = activity_state(db, task_id)
    state.update(
        creation_notified=True,
        points_notified=True,
        time_notified=True,
        pending_updates=[],
        event_status="complete",
        sent_count=2,
    )
    state.pop("event_reminder_minutes", None)
    source.metadata_json = json.dumps({"_alpha123_reminder": state})
    task.reminder_at = None
    task.reminder_fired_at = EVENT_AT - timedelta(minutes=20)
    db.commit()

    clock["now"] = EVENT_AT - timedelta(minutes=10)
    assert await process_due_reminders() == 0
    task, _, _ = activity_state(db, task_id)
    assert task.reminder_at == EVENT_AT - timedelta(minutes=5)
    clock["now"] = EVENT_AT - timedelta(minutes=5)
    assert await process_due_reminders() == 1
    assert await process_due_reminders() == 0
    assert [kind for kind, _ in sent] == ["event_5m"]


@pytest.mark.asyncio
@pytest.mark.parametrize("completed", [False, True])
async def test_existing_finished_activities_do_not_get_retroactive_5_minute_reminders(
    db,
    delivery,
    completed,
):
    clock, sent = delivery
    task_id, _ = create_activity(db, clock["now"])
    task, source, state = activity_state(db, task_id)
    state.update(creation_notified=True, pending_updates=[], event_status="complete")
    state.pop("event_reminder_minutes", None)
    source.metadata_json = json.dumps({"_alpha123_reminder": state})
    task.reminder_at = None
    task.reminder_fired_at = clock["now"]
    if completed:
        task.status = "completed"
        clock["now"] = EVENT_AT - timedelta(minutes=5)
    else:
        clock["now"] = EVENT_AT + timedelta(seconds=1)
    db.commit()
    assert await process_due_reminders() == 0
    assert sent == []
    task, _, _ = activity_state(db, task_id)
    assert task.reminder_at is None


@pytest.mark.asyncio
async def test_time_correction_moves_only_unsent_5_minute_node(db, delivery):
    clock, sent = delivery
    task_id, item = create_activity(db, clock["now"])
    await process_due_reminders()
    clock["now"] = EVENT_AT - timedelta(minutes=20)
    await process_due_reminders()
    item["time"] = "18:00"
    refresh_existing_alpha123_task(task_id, item, now=clock["now"])
    task, _, _ = activity_state(db, task_id)
    assert task.reminder_at == EVENT_AT + timedelta(minutes=55)
    clock["now"] = EVENT_AT - timedelta(minutes=5)
    assert await process_due_reminders() == 0
    clock["now"] = EVENT_AT + timedelta(minutes=55)
    assert await process_due_reminders() == 1
    assert [kind for kind, _ in sent] == ["created", "event_soon", "event_5m"]


@pytest.mark.asyncio
async def test_5_minute_node_expires_when_activity_has_started(db, delivery):
    clock, sent = delivery
    task_id, _ = create_activity(db, clock["now"])
    await process_due_reminders()
    clock["now"] = EVENT_AT - timedelta(minutes=20)
    await process_due_reminders()
    clock["now"] = EVENT_AT + timedelta(seconds=1)
    assert await process_due_reminders() == 0
    task, _, state = activity_state(db, task_id)
    assert task.reminder_at is None
    assert state["event_status"] == "expired"
    assert task.reminder_fired_at is None
    assert "未确认送达" in task.notification_error
    assert [kind for kind, _ in sent] == ["created", "event_soon"]


@pytest.mark.asyncio
async def test_expired_retry_preserves_error_and_partial_delivery_across_source_refresh(
    db, delivery, monkeypatch,
):
    clock, sent = delivery
    task_id, item = create_activity(db, clock["now"])
    await process_due_reminders()
    clock["now"] = EVENT_AT - timedelta(minutes=20)
    await process_due_reminders()

    async def partial_send(_client, config, task, *, reminder_kind=None):
        sent.append((reminder_kind, list(config["session_keys"])))
        return {"deliveries": [{"session_key": "first"}],
                "failures": [{"session_key": "second", "error": "消息列表不可读"}]}

    monkeypatch.setattr(WeixinLocalClient, "send_task", partial_send)
    clock["now"] = EVENT_AT - timedelta(minutes=1)
    assert await process_due_reminders() == 0
    task, _, before = activity_state(db, task_id)
    assert task.reminder_at == EVENT_AT
    clock["now"] = EVENT_AT
    assert await process_due_reminders() == 0
    task, _, state = activity_state(db, task_id)
    assert state["event_status"] == "expired"
    assert state["sent_count"] == before["sent_count"]
    assert state["delivery_progress"] == before["delivery_progress"]
    assert state["expired_at"] == EVENT_AT.isoformat()
    assert "消息列表不可读" in state["last_delivery_error"]
    assert "未确认送达" in task.notification_error
    assert "消息列表不可读" in task.notification_error
    assert task.reminder_fired_at is None
    refresh_existing_alpha123_task(task_id, item, now=clock["now"])
    assert await process_due_reminders() == 0
    task, _, state = activity_state(db, task_id)
    assert task.reminder_at is None
    assert state["event_status"] == "expired"
    assert "消息列表不可读" in task.notification_error
    assert [kind for kind, _ in sent] == ["created", "event_soon", "event_5m"]


@pytest.mark.asyncio
async def test_5_minute_retry_tracks_delivery_separately_from_20_minute_node(
    db,
    delivery,
    monkeypatch,
):
    clock, sent = delivery
    task_id, item = create_activity(db, clock["now"])
    await process_due_reminders()
    clock["now"] = EVENT_AT - timedelta(minutes=20)
    await process_due_reminders()

    async def partial_send(_client, config, task, *, reminder_kind=None):
        sent.append((reminder_kind, list(config["session_keys"])))
        return {
            "deliveries": [{"session_key": "first"}],
            "failures": [{"session_key": "second", "error": "offline"}],
        }

    monkeypatch.setattr(WeixinLocalClient, "send_task", partial_send)
    clock["now"] = EVENT_AT - timedelta(minutes=5)
    assert await process_due_reminders() == 0
    task, _, _ = activity_state(db, task_id)
    assert task.reminder_at == clock["now"] + timedelta(seconds=60)
    refresh_existing_alpha123_task(task_id, item, now=clock["now"])
    task, _, _ = activity_state(db, task_id)
    assert task.reminder_at == clock["now"] + timedelta(seconds=60)
    clock["now"] += timedelta(seconds=10)
    assert await process_due_reminders() == 0

    async def recovered_send(_client, config, task, *, reminder_kind=None):
        sent.append((reminder_kind, list(config["session_keys"])))
        return {"deliveries": [{"session_key": key} for key in config["session_keys"]]}

    monkeypatch.setattr(WeixinLocalClient, "send_task", recovered_send)
    clock["now"] += timedelta(seconds=50)
    assert await process_due_reminders() == 1
    assert sent[-2:] == [("event_5m", ["first", "second"]), ("event_5m", ["second"])]
    assert await process_due_reminders() == 0


@pytest.mark.asyncio
async def test_unknown_activity_time_has_no_countdown_reminders(db, delivery):
    clock, sent = delivery
    task_id, _ = create_activity(db, clock["now"], time="")
    assert await process_due_reminders() == 1
    clock["now"] = EVENT_AT - timedelta(minutes=5)
    assert await process_due_reminders() == 0
    task, _, _ = activity_state(db, task_id)
    assert task.reminder_at is None
    assert [kind for kind, _ in sent] == ["created"]


def test_5_minute_message_heading():
    task = Task(title="[Alpha123] FIVE 空投", body="活动时间：17:00", position=1)
    assert format_weixin_task_message(task, "event_5m").startswith(
        "Super Todo · Alpha123 5 分钟提醒\n"
    )
