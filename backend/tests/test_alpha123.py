import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select

from app.connectors.alpha123 import (
    ALPHA123_REQUEST_HEADERS,
    Alpha123Adapter,
    alpha123_event_time,
    enrich_alpha123_item,
    normalize_alpha123_config,
    refresh_existing_alpha123_task,
    update_alpha123_sell_monitor,
)
from app.connectors.weixin import WeixinLocalClient
from app.models import IntegrationConfig, Task, TaskSource, utc_now
from app.reminders import process_due_reminders

BEIJING = ZoneInfo("Asia/Shanghai")


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["/api/data", "/api/price/"])
@pytest.mark.parametrize("redirect_to_homepage", [False, True])
async def test_alpha123_reports_non_json_api_responses(
    monkeypatch, endpoint, redirect_to_homepage
):
    def handler(request):
        assert request.url.host == "www.alpha123.net"
        assert request.headers["origin"] == "https://www.alpha123.net"
        assert request.headers["referer"] == "https://www.alpha123.net/zh/"
        if redirect_to_homepage and request.url.path == endpoint:
            return httpx.Response(302, headers={"Location": "/zh/"})
        return httpx.Response(200, text="<!DOCTYPE html><title>Alpha123</title>",
                              headers={"content-type": "text/html"})

    client_type = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kwargs: client_type(transport=httpx.MockTransport(handler), **kwargs),
    )
    adapter = Alpha123Adapter()
    expected_url = "https://www.alpha123.net" + (
        "/zh/" if redirect_to_homepage else endpoint
    )
    with pytest.raises(ValueError, match="接口未返回有效 JSON") as exc:
        if endpoint == "/api/data":
            await adapter._fetch(fresh=False)
        else:
            await adapter._fetch_prices()
    assert "text/html" in str(exc.value)
    assert expected_url in str(exc.value)


@pytest.mark.parametrize(
    ("price_entry", "expected_price", "expected_amount", "expected_source"),
    [
        (
            {
                "price": "1.5",
                "dex_price": "2.5",
                "premarket_price": "3.5",
                "source": "primary_feed",
            },
            "1.5",
            "75",
            "primary_feed",
        ),
        (
            {"price": 0, "dex_price": 0.45000000045, "premarket_price": 0},
            "0.45",
            "22.50000002",
            "dex_price",
        ),
        (
            {"price": 0, "dex_price": 0, "premarket_price": "0.125"},
            "0.125",
            "6.25",
            "premarket_price",
        ),
    ],
)
def test_alpha123_price_uses_first_positive_value_by_priority(
    price_entry, expected_price, expected_amount, expected_source
):
    enriched = enrich_alpha123_item(
        {"token": "DEBIT", "amount": "50"},
        {"DEBIT": price_entry},
    )

    assert enriched["_alpha123_price"] == expected_price
    assert enriched["_alpha123_estimated_amount"] == expected_amount
    assert enriched["_alpha123_price_source"] == expected_source


def test_alpha123_price_omits_estimate_when_all_prices_are_zero():
    enriched = enrich_alpha123_item(
        {"token": "ZERO", "amount": "50"},
        {"ZERO": {"price": 0, "dex_price": 0, "premarket_price": 0}},
    )

    assert "_alpha123_price" not in enriched
    assert "_alpha123_estimated_amount" not in enriched


def test_alpha123_price_is_available_for_monitoring_before_amount_is_known():
    enriched = enrich_alpha123_item(
        {"token": "DEBIT", "amount": "-"},
        {"DEBIT": {"price": 0, "dex_price": "0.45", "premarket_price": 0}},
    )

    assert enriched["_alpha123_price"] == "0.45"
    assert enriched["_alpha123_price_source"] == "dex_price"
    assert "_alpha123_estimated_amount" not in enriched


def test_alpha123_sell_monitor_captures_three_minute_baseline_without_selling():
    event_at = datetime(2026, 8, 27, 9, 0)
    item = {"token": "DEBIT", "amount": "50", "_alpha123_price": "0.45"}

    waiting = update_alpha123_sell_monitor(
        None,
        item,
        event_at=event_at,
        all_day=False,
        now=event_at + timedelta(minutes=2, seconds=59),
    )
    assert waiting is not None
    assert waiting["baseline_price"] is None
    assert waiting["active_alert"] is None

    monitoring = update_alpha123_sell_monitor(
        waiting,
        item,
        event_at=event_at,
        all_day=False,
        now=event_at + timedelta(minutes=3),
    )
    assert monitoring is not None
    assert monitoring["baseline_price"] == "0.45"
    assert monitoring["triggered_stages"] == []
    assert monitoring["active_alert"] is None


def test_alpha123_sell_monitor_does_not_fake_a_late_three_minute_baseline():
    event_at = datetime(2026, 8, 27, 9, 0)
    item = {"token": "DEBIT", "amount": "50", "_alpha123_price": "0.60"}

    state = update_alpha123_sell_monitor(
        None,
        item,
        event_at=event_at,
        all_day=False,
        now=event_at + timedelta(minutes=10),
    )

    assert state is not None
    assert state["baseline_price"] is None
    assert state["baseline_missed"] is True
    assert state["status"] == "waiting_deadline"
    assert state["active_alert"] is None


def test_alpha123_sell_monitor_invalidates_version_one_late_baseline():
    event_at = datetime(2026, 8, 26, 10, 0)
    old_state = {
        "version": 1,
        "event_at": event_at.isoformat(),
        "baseline_due_at": (event_at + timedelta(minutes=3)).isoformat(),
        "deadline_at": (event_at + timedelta(days=2)).isoformat(),
        "baseline_price": "1.26799006",
        "baseline_captured_at": (event_at + timedelta(hours=6)).isoformat(),
        "highest_price": "1.26799006",
        "trailing_armed": False,
        "triggered_stages": ["initial_40"],
        "notified_stages": ["initial_40"],
        "active_alert": None,
        "queued_alerts": [],
        "status": "monitoring",
    }

    state = update_alpha123_sell_monitor(
        old_state,
        {"token": "DEBIT", "amount": "50", "_alpha123_price": "1.27"},
        event_at=event_at,
        all_day=False,
        now=event_at + timedelta(hours=7),
    )

    assert state is not None
    assert state["version"] == 4
    assert state["baseline_price"] is None
    assert state["baseline_missed"] is True
    assert state["triggered_stages"] == ["gain_30_40"]
    assert state["notified_stages"] == ["gain_30_40"]
    assert state["status"] == "waiting_deadline"
    assert state["invalidated_late_baseline"] == {
        "baseline_price": "1.26799006",
        "baseline_captured_at": (event_at + timedelta(hours=6)).isoformat(),
        "triggered_stages": ["initial_40"],
        "notified_stages": ["initial_40"],
    }


def test_alpha123_sell_monitor_merges_30_50_and_80_percent_gain_points():
    event_at = datetime(2026, 8, 27, 9, 0)
    item = {"token": "DEBIT", "amount": "50", "_alpha123_price": "0.45"}
    state = update_alpha123_sell_monitor(
        None,
        item,
        event_at=event_at,
        all_day=False,
        now=event_at + timedelta(minutes=3),
    )
    item["_alpha123_price"] = "0.91"

    state = update_alpha123_sell_monitor(
        state,
        item,
        event_at=event_at,
        all_day=False,
        now=event_at + timedelta(hours=1),
    )

    combined = state["active_alert"]
    assert [stage["id"] for stage in combined["stages"]] == [
        "gain_30_40",
        "gain_50_30",
        "gain_80_20",
    ]
    assert combined["sell_percent"] == 90
    assert combined["sell_amount"] == "45"
    assert combined["remaining_percent"] == 10
    assert state["trailing_armed"] is True
    assert "drawdown_20_10" not in state["triggered_stages"]


def test_alpha123_sell_monitor_tracks_drawdown_only_after_80_percent_gain():
    event_at = datetime(2026, 8, 27, 9, 0)
    item = {"token": "DEBIT", "amount": "50", "_alpha123_price": "0.45"}
    state = update_alpha123_sell_monitor(
        None,
        item,
        event_at=event_at,
        all_day=False,
        now=event_at + timedelta(minutes=3),
    )
    item["_alpha123_price"] = "0.70"
    state = update_alpha123_sell_monitor(
        state,
        item,
        event_at=event_at,
        all_day=False,
        now=event_at + timedelta(minutes=10),
    )
    item["_alpha123_price"] = "0.55"
    state = update_alpha123_sell_monitor(
        state,
        item,
        event_at=event_at,
        all_day=False,
        now=event_at + timedelta(minutes=20),
    )
    assert state["trailing_armed"] is False
    assert "drawdown_20_10" not in state["triggered_stages"]

    item["_alpha123_price"] = "0.90"
    state = update_alpha123_sell_monitor(
        state,
        item,
        event_at=event_at,
        all_day=False,
        now=event_at + timedelta(minutes=30),
    )
    item["_alpha123_price"] = "1.20"
    state = update_alpha123_sell_monitor(
        state,
        item,
        event_at=event_at,
        all_day=False,
        now=event_at + timedelta(minutes=40),
    )
    item["_alpha123_price"] = "0.96"
    state = update_alpha123_sell_monitor(
        state,
        item,
        event_at=event_at,
        all_day=False,
        now=event_at + timedelta(minutes=50),
    )

    assert state["highest_price"] == "1.2"
    assert state["triggered_stages"][-1] == "drawdown_20_10"
    assert state["queued_alerts"][-1]["sell_percent"] == 10
    assert state["status"] == "completed"


def test_alpha123_sell_monitor_expires_after_48_hours_with_all_untriggered_percent():
    event_at = datetime(2026, 8, 27, 9, 0)
    item = {"token": "DEBIT", "amount": "50", "_alpha123_price": "0.45"}
    state = update_alpha123_sell_monitor(
        None,
        item,
        event_at=event_at,
        all_day=False,
        now=event_at + timedelta(minutes=3),
    )

    state = update_alpha123_sell_monitor(
        state,
        item,
        event_at=event_at,
        all_day=False,
        now=event_at + timedelta(days=2),
    )

    expiry = state["active_alert"]
    assert expiry["stages"] == [
        {
            "id": "deadline_remaining",
            "sell_percent": 100,
            "reason": "监控已满 48 小时",
        }
    ]
    assert expiry["sell_amount"] == "50"
    assert expiry["remaining_percent"] == 0
    assert state["status"] == "expired"


def test_alpha123_config_and_beijing_time_mapping():
    config = normalize_alpha123_config(
        {
            "poll_interval_seconds": 10,
            "fresh_interval_seconds": 30,
            "reminder_minutes": 999,
            "include_warnings": True,
        }
    )
    assert config == {
        "poll_interval_seconds": 60,
        "fresh_interval_seconds": 60,
        "reminder_minutes": 20,
        "include_warnings": True,
    }

    event_at, all_day = alpha123_event_time({"date": "2026-08-11", "time": "17:00", "phase": 2})
    assert event_at == datetime(2026, 8, 11, 9, 0)
    assert all_day is False


def test_alpha123_v3_state_migration_does_not_backfill_creation_reminder(db):
    tomorrow = datetime.now(UTC).astimezone(BEIJING).date() + timedelta(days=1)
    item = {
        "token": "LEGACY",
        "date": tomorrow.isoformat(),
        "time": "17:00",
        "points": "100",
    }
    event_at, _ = alpha123_event_time(item)
    assert event_at is not None
    scheduled_for = event_at - timedelta(minutes=20)
    task = Task(
        title="[Alpha123] LEGACY 空投｜100 积分｜- 枚",
        body=f"项目：Legacy（LEGACY）\n时间：{tomorrow} 17:00（北京时间）\n积分：100\n数量：-",
        status="todo",
        position=1,
        source_type="alpha123",
        start_at=event_at,
        reminder_at=scheduled_for,
    )
    db.add(task)
    db.flush()
    db.add(
        TaskSource(
            task_id=task.id,
            source="alpha123",
            external_id="LEGACY:1",
            metadata_json=json.dumps(
                {
                    **item,
                    "_alpha123_reminder": {
                        "version": 3,
                        "points_notified": True,
                        "time_notified": True,
                        "pending_updates": [],
                        "event_status": "scheduled",
                        "sent_count": 2,
                        "event_key": json.dumps(
                            {"date": tomorrow.isoformat(), "time": "17:00"},
                            sort_keys=True,
                        ),
                        "scheduled_for": scheduled_for.isoformat(),
                    },
                }
            ),
        )
    )
    db.commit()

    refresh_existing_alpha123_task(task.id, item, now=utc_now())

    db.expire_all()
    source = db.scalar(select(TaskSource).where(TaskSource.task_id == task.id))
    migrated_task = db.get(Task, task.id)
    assert source is not None and migrated_task is not None
    state = json.loads(source.metadata_json)["_alpha123_reminder"]
    assert state["version"] == 4
    assert state["creation_notified"] is True
    assert state["points_notified"] is True
    assert state["time_notified"] is True
    assert state["pending_updates"] == []
    assert migrated_task.reminder_at == scheduled_for


@pytest.mark.asyncio
async def test_alpha123_sync_filters_maps_and_deduplicates(db, monkeypatch):
    tomorrow = datetime.now(UTC).astimezone(BEIJING).date() + timedelta(days=1)
    request_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request_urls.append(str(request.url))
        assert request.url.host == "www.alpha123.net"
        assert request.headers["origin"] == "https://www.alpha123.net"
        assert request.headers["referer"] == "https://www.alpha123.net/zh/"
        assert request.headers["user-agent"].startswith("Mozilla/5.0")
        if request.url.path == "/api/price/":
            assert request.url.params["batch"] == "today"
            return httpx.Response(
                200,
                json={"success": True, "prices": {"AIR": {"price": 2, "source": "test"}}},
            )
        return httpx.Response(
            200,
            json={
                "airdrops": [
                    {
                        "token": "AIR",
                        "name": "Alpha Integration",
                        "date": tomorrow.isoformat(),
                        "time": "17:00",
                        "points": 200,
                        "amount": "50",
                        "phase": 1,
                        "type": "grab",
                        "status": "announced",
                        "completed": False,
                        "created_timestamp": 1786437000,
                        "contract_address": "0x123",
                        "chain_id": "56",
                    },
                    {
                        "token": "GUESS",
                        "date": tomorrow.isoformat(),
                        "time": "18:00",
                        "type": "warning",
                        "status": "announced",
                        "completed": False,
                        "created_timestamp": 1786437001,
                    },
                    {
                        "token": "DONE",
                        "date": tomorrow.isoformat(),
                        "time": "19:00",
                        "type": "grab",
                        "status": "completed",
                        "completed": True,
                        "created_timestamp": 1786437002,
                    },
                ]
            },
        )

    client_type = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kwargs: client_type(transport=httpx.MockTransport(handler), **kwargs),
    )

    adapter = Alpha123Adapter()
    assert await adapter.sync({}, force_fresh=False) == 1
    assert await adapter.sync({}, force_fresh=False) == 0
    assert sum("/api/data?fresh=0" in url for url in request_urls) == 2
    assert sum("/api/price/?batch=today" in url for url in request_urls) == 2

    task = db.scalar(select(Task).where(Task.source_type == "alpha123"))
    assert task is not None
    assert task.title == "[Alpha123] AIR 空投｜200 积分｜50 枚"
    assert task.start_at is not None
    assert task.reminder_at is not None
    assert abs((task.reminder_at - datetime.now(UTC).replace(tzinfo=None)).total_seconds()) < 5
    assert task.external_url == "https://www.alpha123.net/zh/"
    assert "数量：50" in task.body
    assert "价格：2" in task.body
    assert "估算金额：100（price × amount）" in task.body

    source = db.scalar(select(TaskSource).where(TaskSource.task_id == task.id))
    assert source is not None
    assert source.source == "alpha123"
    assert source.external_id == "AIR:1786437000"
    state = json.loads(source.metadata_json)["_alpha123_reminder"]
    assert state["creation_notified"] is False
    assert state["pending_updates"] == ["points", "time"]


@pytest.mark.asyncio
async def test_alpha123_sends_creation_time_points_and_event_reminders_once_each(db, monkeypatch):
    tomorrow = datetime.now(UTC).astimezone(BEIJING).date() + timedelta(days=1)
    current_values = {"time": "", "points": ""}

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "airdrops": [
                    {
                        "token": "TWICE",
                        "name": "Two reminders",
                        "date": tomorrow.isoformat(),
                        "time": current_values["time"],
                        "points": current_values["points"],
                        "type": "grab",
                        "status": "announced",
                        "completed": False,
                        "created_timestamp": 1786437999,
                    }
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        Alpha123Adapter,
        "_client",
        lambda _self: httpx.AsyncClient(
            base_url="https://calendar.example.invalid",
            headers=ALPHA123_REQUEST_HEADERS,
            transport=transport,
        ),
    )
    monkeypatch.setattr("app.reminders.send_macos_notification", lambda *_args: None)
    sent_kinds: list[str | None] = []

    async def fake_send_task(_client, config, _task, *, reminder_kind=None):
        sent_kinds.append(reminder_kind)
        return {
            "ok": True,
            "deliveries": [{"session_key": key, "record": {}} for key in config["session_keys"]],
        }

    monkeypatch.setattr(WeixinLocalClient, "send_task", fake_send_task)
    db.add(
        IntegrationConfig(
            kind="weixin",
            enabled=True,
            config_json='{"service_url":"http://127.0.0.1:18911","session_keys":["default"]}',
        )
    )
    db.commit()

    adapter = Alpha123Adapter()
    assert await adapter.sync({}) == 1
    assert await process_due_reminders() == 1
    db.expire_all()
    task = db.scalar(select(Task).where(Task.source_type == "alpha123"))
    assert task is not None
    assert task.reminder_at is None
    assert sent_kinds == ["created"]

    current_values["time"] = "17:00"
    assert await adapter.sync({}) == 0
    assert await process_due_reminders() == 1
    db.expire_all()
    task = db.get(Task, task.id)
    assert task is not None
    assert sent_kinds == ["created", "time_updated"]
    assert "时间：" + tomorrow.isoformat() + " 17:00（北京时间）" in task.body
    assert task.reminder_at == task.start_at - timedelta(minutes=20)
    assert task.reminder_fired_at is None

    current_values["points"] = "225"
    assert await adapter.sync({}) == 0
    assert await process_due_reminders() == 1
    assert sent_kinds == ["created", "time_updated", "points_updated"]

    current_values["time"] = "18:30"
    assert await adapter.sync({}) == 0
    db.expire_all()
    task = db.get(Task, task.id)
    assert task is not None
    expected_start, _ = alpha123_event_time({"date": tomorrow.isoformat(), "time": "18:30"})
    assert task.start_at == expected_start
    assert task.reminder_at == expected_start - timedelta(minutes=20)

    task.reminder_at = utc_now() - timedelta(seconds=1)
    db.commit()
    assert await process_due_reminders() == 1
    assert await process_due_reminders() == 0
    assert sent_kinds == ["created", "time_updated", "points_updated", "event_soon"]

    current_values["time"] = "19:00"
    assert await adapter.sync({}) == 0
    assert await process_due_reminders() == 0
    db.expire_all()
    source = db.scalar(select(TaskSource).where(TaskSource.task_id == task.id))
    assert source is not None
    state = json.loads(source.metadata_json)["_alpha123_reminder"]
    assert state["event_status"] == "scheduled"
    assert state["event_reminder_minutes"] == 5
    assert state["sent_count"] == 4
    task = db.get(Task, task.id)
    assert task.reminder_at == task.start_at - timedelta(minutes=5)

    monkeypatch.setattr("app.reminders.utc_now", lambda: task.start_at - timedelta(minutes=5))
    assert await process_due_reminders() == 1
    assert await process_due_reminders() == 0
    assert sent_kinds == [
        "created", "time_updated", "points_updated", "event_soon", "event_5m",
    ]
    db.expire_all()
    state = json.loads(source.metadata_json)["_alpha123_reminder"]
    assert state["event_status"] == "complete"
    assert state["sent_count"] == 5


@pytest.mark.asyncio
async def test_alpha123_first_seen_points_adds_amount_and_estimated_value(db, monkeypatch):
    tomorrow = datetime.now(UTC).astimezone(BEIJING).date() + timedelta(days=1)
    values = {"points": "", "amount": ""}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/price/":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "prices": {
                        "TMX": {
                            "price": 0.17559366666666668,
                            "source": "aspecta_premarket",
                        }
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "airdrops": [
                    {
                        "token": "TMX",
                        "name": "TermMax",
                        "date": tomorrow.isoformat(),
                        "time": "",
                        "points": values["points"],
                        "amount": values["amount"],
                        "type": "grab",
                        "status": "announced",
                        "completed": False,
                        "created_timestamp": 1787540486,
                    }
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        Alpha123Adapter,
        "_client",
        lambda _self: httpx.AsyncClient(
            base_url="https://calendar.example.invalid",
            headers=ALPHA123_REQUEST_HEADERS,
            transport=transport,
        ),
    )
    monkeypatch.setattr("app.reminders.send_macos_notification", lambda *_args: None)
    sent: list[tuple[str | None, str]] = []

    async def fake_send_task(_client, config, task, *, reminder_kind=None):
        sent.append((reminder_kind, task.body))
        return {
            "ok": True,
            "deliveries": [{"session_key": key, "record": {}} for key in config["session_keys"]],
        }

    monkeypatch.setattr(WeixinLocalClient, "send_task", fake_send_task)
    db.add(
        IntegrationConfig(
            kind="weixin",
            enabled=True,
            config_json='{"service_url":"http://127.0.0.1:18911","session_keys":["default"]}',
        )
    )
    db.commit()

    adapter = Alpha123Adapter()
    assert await adapter.sync({}) == 1
    assert await process_due_reminders() == 1
    assert sent[0][0] == "created"

    values.update(points="225", amount="200")
    assert await adapter.sync({}) == 0
    assert await process_due_reminders() == 1
    assert sent[1][0] == "points_updated"
    assert "积分：225" in sent[1][1]
    assert "数量：200" in sent[1][1]
    assert "价格：0.17559367" in sent[1][1]
    assert "估算金额：35.11873333（price × amount）" in sent[1][1]

    assert await adapter.sync({}) == 0
    assert await process_due_reminders() == 0
    db.expire_all()
    task = db.scalar(select(Task).where(Task.source_type == "alpha123"))
    assert task is not None and task.reminder_at is None
    source = db.scalar(select(TaskSource).where(TaskSource.task_id == task.id))
    assert source is not None
    state = json.loads(source.metadata_json)["_alpha123_reminder"]
    assert state["points_notified"] is True
    assert state["time_notified"] is False
    assert state["pending_updates"] == []


@pytest.mark.asyncio
async def test_alpha123_price_failure_does_not_block_task_sync(db, monkeypatch):
    tomorrow = datetime.now(UTC).astimezone(BEIJING).date() + timedelta(days=1)
    item = {
        "token": "NOPRICE",
        "name": "No price yet",
        "date": tomorrow.isoformat(),
        "time": "",
        "points": "100",
        "amount": "50",
        "type": "grab",
        "status": "announced",
        "completed": False,
        "created_timestamp": 1787540999,
    }

    async def fake_fetch(_adapter, *, fresh):
        assert fresh is False
        return [item]

    async def failed_prices(_adapter):
        raise httpx.ConnectError("price service unavailable")

    monkeypatch.setattr(Alpha123Adapter, "_fetch", fake_fetch)
    monkeypatch.setattr(Alpha123Adapter, "_fetch_prices", failed_prices)

    assert await Alpha123Adapter().sync({}) == 1
    db.expire_all()
    task = db.scalar(select(Task).where(Task.source_type == "alpha123"))
    assert task is not None
    assert "数量：50" in task.body
    assert "价格：" not in task.body
    assert "估算金额：" not in task.body


@pytest.mark.asyncio
async def test_alpha123_sync_fetches_monitoring_price_before_amount_is_known(db, monkeypatch):
    tomorrow = datetime.now(UTC).astimezone(BEIJING).date() + timedelta(days=1)
    item = {
        "token": "DEBIT",
        "name": "Teller",
        "date": tomorrow.isoformat(),
        "time": "18:00",
        "points": "240",
        "amount": "-",
        "type": "grab",
        "status": "announced",
        "completed": False,
        "created_timestamp": 1787541000,
    }

    async def fake_fetch(_adapter, *, fresh):
        assert fresh is False
        return [item]

    async def fake_prices(_adapter):
        return {"DEBIT": {"price": 0, "dex_price": "0.45", "premarket_price": 0}}

    monkeypatch.setattr(Alpha123Adapter, "_fetch", fake_fetch)
    monkeypatch.setattr(Alpha123Adapter, "_fetch_prices", fake_prices)

    assert await Alpha123Adapter().sync({}) == 1
    db.expire_all()
    task = db.scalar(select(Task).where(Task.source_type == "alpha123"))
    assert task is not None
    assert "价格：0.45" in task.body
    assert "估算金额：" not in task.body


def test_alpha123_integration_config_and_manual_sync(client, monkeypatch):
    response = client.put(
        "/api/v1/integrations/alpha123",
        json={
            "enabled": True,
            "config": {
                "poll_interval_seconds": 30,
                "fresh_interval_seconds": 300,
                "reminder_minutes": 15,
            },
        },
    )
    assert response.status_code == 200
    assert response.json()["config"] == {
        "poll_interval_seconds": 60,
        "fresh_interval_seconds": 300,
        "reminder_minutes": 20,
        "include_warnings": False,
    }

    observed: dict[str, object] = {}

    async def fake_sync(_adapter, config, *, force_fresh=False):
        observed["config"] = config
        observed["force_fresh"] = force_fresh
        return 2

    monkeypatch.setattr(Alpha123Adapter, "sync", fake_sync)
    sync_response = client.post("/api/v1/integrations/alpha123/sync")
    assert sync_response.status_code == 200
    assert sync_response.json() == {"ok": True, "created": 2}
    assert observed["force_fresh"] is True
