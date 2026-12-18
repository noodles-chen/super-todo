import asyncio
import json
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from .config import settings
from .connectors.alpha123 import (
    ALPHA123_FINAL_REMINDER_MINUTES,
    ALPHA123_REMINDER_MINUTES,
    ALPHA123_REMINDER_STATE_KEY,
    ALPHA123_REMINDER_STATE_VERSION,
    ALPHA123_SELL_STATE_KEY,
    schedule_alpha123_final_reminder,
    upgrade_alpha123_event_reminder,
)
from .connectors.weixin import WeixinLocalClient, format_alpha123_sell_message
from .database import SessionLocal
from .events import event_bus
from .models import IntegrationConfig, Task, TaskSource, utc_now

WEIXIN_RETRY_SECONDS = 60
TERMINAL_NOTIFIER_PATHS = (
    Path("/opt/homebrew/bin/terminal-notifier"),
    Path("/usr/local/bin/terminal-notifier"),
)


def _terminal_notifier_path() -> str | None:
    if path := shutil.which("terminal-notifier"):
        return path
    return next((str(path) for path in TERMINAL_NOTIFIER_PATHS if path.is_file()), None)


def _terminal_notifier_value(value: str) -> str:
    if value.startswith(("[", "(", "{", '"', "'")):
        return f"\\{value}"
    return value


def send_macos_notification(title: str, body: str) -> str | None:
    notifier_path = _terminal_notifier_path()
    if notifier_path is None:
        return "未找到 terminal-notifier，请执行 brew install terminal-notifier"
    try:
        subprocess.run(
            [
                notifier_path,
                "-title",
                _terminal_notifier_value(title),
                "-message",
                _terminal_notifier_value(body),
                "-open",
                settings.notification_url,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or str(exc)).strip()
        return detail[:500]
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)[:500]
    return None


async def process_due_reminders() -> int:
    now = utc_now()
    fired: list[dict[str, object]] = []
    with SessionLocal() as db:
        weixin_row = db.scalar(
            select(IntegrationConfig).where(
                IntegrationConfig.kind == "weixin",
                IntegrationConfig.enabled.is_(True),
            )
        )
        weixin_config = json.loads(weixin_row.config_json) if weixin_row else None
        # Upgrade future activities even if the upstream feed is empty or unavailable.
        for task, source in db.execute(
            select(Task, TaskSource).join(TaskSource, TaskSource.task_id == Task.id).where(
                Task.source_type == "alpha123",
                TaskSource.source == "alpha123",
                Task.status != "completed",
                Task.start_at > now,
            )
        ):
            metadata = json.loads(source.metadata_json or "{}")
            state = metadata.get(ALPHA123_REMINDER_STATE_KEY)
            if (
                isinstance(state, dict)
                and state.get("version") == ALPHA123_REMINDER_STATE_VERSION
                and upgrade_alpha123_event_reminder(state, task.start_at, task.all_day, now)
            ):
                if (
                    state.get("event_reminder_minutes") == ALPHA123_FINAL_REMINDER_MINUTES
                    and state.get("creation_notified", True)
                    and not state.get("pending_updates")
                ):
                    task.reminder_at = datetime.fromisoformat(state["scheduled_for"])
                    task.reminder_fired_at = None
                source.metadata_json = json.dumps(metadata, ensure_ascii=False)
        tasks = db.scalars(
            select(Task).where(
                Task.reminder_at.is_not(None),
                Task.reminder_at <= now,
                Task.reminder_fired_at.is_(None),
                Task.status != "completed",
            )
        ).all()
        for task in tasks:
            alpha_source = None
            alpha_state = None
            sell_state = None
            reminder_kind = None
            if task.source_type == "alpha123":
                alpha_source = db.scalar(
                    select(TaskSource).where(
                        TaskSource.task_id == task.id,
                        TaskSource.source == "alpha123",
                    )
                )
                if alpha_source:
                    metadata = json.loads(alpha_source.metadata_json or "{}")
                    alpha_state = metadata.get(ALPHA123_REMINDER_STATE_KEY)
                    sell_state = metadata.get(ALPHA123_SELL_STATE_KEY)
                    if isinstance(alpha_state, dict):
                        pending_updates = set(alpha_state.get("pending_updates") or [])
                        if not alpha_state.get("creation_notified", True):
                            reminder_kind = "created"
                        elif pending_updates == {"points", "time"}:
                            reminder_kind = "points_time_updated"
                        elif "points" in pending_updates:
                            reminder_kind = "points_updated"
                        elif "time" in pending_updates:
                            reminder_kind = "time_updated"
                        elif alpha_state.get("event_status") == "scheduled":
                            reminder_kind = (
                                "event_5m"
                                if alpha_state.get("event_reminder_minutes")
                                == ALPHA123_FINAL_REMINDER_MINUTES
                                else "event_soon"
                            )
                        elif isinstance(sell_state, dict) and sell_state.get("active_alert"):
                            reminder_kind = "sell_alert"
            if reminder_kind in {"event_soon", "event_5m"} and isinstance(alpha_state, dict):
                scheduled_for_text = alpha_state.get("scheduled_for")
                scheduled_for = (
                    datetime.fromisoformat(scheduled_for_text) if scheduled_for_text else None
                )
                minutes = alpha_state.get("event_reminder_minutes", ALPHA123_REMINDER_MINUTES)
                if scheduled_for and now >= scheduled_for + timedelta(minutes=minutes):
                    alpha_state["event_status"] = "expired"
                    alpha_state["expired_at"] = now.isoformat()
                    alpha_state["last_delivery_error"] = task.notification_error
                    alpha_state["scheduled_for"] = None
                    task.reminder_at = None
                    task.reminder_fired_at = None
                    task.notification_error = (
                        f"活动已开始，{minutes}"
                        " 分钟提醒未确认送达，已停止重试"
                        + (f"；{task.notification_error}" if task.notification_error else "")
                    )
                    metadata[ALPHA123_REMINDER_STATE_KEY] = alpha_state
                    alpha_source.metadata_json = json.dumps(metadata, ensure_ascii=False)
                    continue
            active_sell_alert = (
                sell_state.get("active_alert") if isinstance(sell_state, dict) else None
            )
            delivery_key = (
                f"sell_alert:{active_sell_alert.get('id')}"
                if reminder_kind == "sell_alert" and isinstance(active_sell_alert, dict)
                else reminder_kind
            )
            delivery_progress = (
                alpha_state.get("delivery_progress") if isinstance(alpha_state, dict) else None
            )
            is_weixin_retry = (
                isinstance(delivery_progress, dict)
                and delivery_progress.get("kind") == delivery_key
            )
            errors = []
            if not is_weixin_retry and (
                macos_error := send_macos_notification("Super Todo", task.title)
            ):
                errors.append(f"macOS: {macos_error}")
            if weixin_config and task.source_type == "alpha123":
                if (
                    not isinstance(delivery_progress, dict)
                    or delivery_progress.get("kind") != delivery_key
                ):
                    delivery_progress = {
                        "kind": delivery_key,
                        "delivered_session_keys": [],
                    }
                delivered_session_keys = set(delivery_progress.get("delivered_session_keys") or [])
                configured_session_keys = list(
                    dict.fromkeys(weixin_config.get("session_keys") or [])
                )
                pending_session_keys = [
                    key for key in configured_session_keys if key not in delivered_session_keys
                ]
                try:
                    result = {"ok": True, "deliveries": [], "failures": []}
                    if pending_session_keys:
                        client = WeixinLocalClient()
                        selected_config = {
                            **weixin_config,
                            "session_keys": pending_session_keys,
                        }
                        if reminder_kind == "sell_alert" and isinstance(active_sell_alert, dict):
                            result = await client.send_text(
                                selected_config,
                                format_alpha123_sell_message(task, active_sell_alert),
                            )
                        else:
                            result = await client.send_task(
                                selected_config,
                                task,
                                reminder_kind=reminder_kind,
                            )
                    delivered_session_keys.update(
                        delivery.get("session_key")
                        for delivery in result.get("deliveries") or []
                        if delivery.get("session_key")
                    )
                    delivery_progress["delivered_session_keys"] = [
                        key for key in configured_session_keys if key in delivered_session_keys
                    ]
                    failures = result.get("failures") or []
                    if failures:
                        errors.extend(
                            f"微信[{failure.get('session_key')}]: {failure.get('error')}"
                            for failure in failures
                        )
                except Exception as exc:
                    errors.append(f"微信: {exc}")
                if isinstance(alpha_state, dict):
                    alpha_state["delivery_progress"] = delivery_progress

                missing_session_keys = [
                    key for key in configured_session_keys if key not in delivered_session_keys
                ]
                if missing_session_keys:
                    task.reminder_at = now + timedelta(seconds=WEIXIN_RETRY_SECONDS)
                    task.reminder_fired_at = None
                    task.notification_error = "; ".join(errors) or (
                        "微信待发送: " + ", ".join(missing_session_keys)
                    )
                    if alpha_source and isinstance(alpha_state, dict):
                        metadata = json.loads(alpha_source.metadata_json or "{}")
                        metadata[ALPHA123_REMINDER_STATE_KEY] = alpha_state
                        if isinstance(sell_state, dict):
                            metadata[ALPHA123_SELL_STATE_KEY] = sell_state
                        alpha_source.metadata_json = json.dumps(metadata, ensure_ascii=False)
                    continue
            task.reminder_fired_at = now
            if alpha_source and isinstance(alpha_state, dict):
                metadata = json.loads(alpha_source.metadata_json or "{}")
                alpha_state.pop("delivery_progress", None)
                alpha_state["sent_count"] = int(alpha_state.get("sent_count") or 0) + 1
                pending_updates = set(alpha_state.get("pending_updates") or [])
                creation_pending = not alpha_state.get("creation_notified", True)
                if reminder_kind == "sell_alert" and isinstance(active_sell_alert, dict):
                    notified = list(sell_state.get("notified_stages") or [])
                    for stage in active_sell_alert.get("stages") or []:
                        if stage.get("id") and stage["id"] not in notified:
                            notified.append(stage["id"])
                    sell_state["notified_stages"] = notified
                    queued_alerts = list(sell_state.get("queued_alerts") or [])
                    sell_state["active_alert"] = queued_alerts.pop(0) if queued_alerts else None
                    sell_state["queued_alerts"] = queued_alerts
                    if sell_state["active_alert"] is not None:
                        task.reminder_at = now
                        task.reminder_fired_at = None
                    else:
                        task.reminder_at = None
                elif creation_pending or pending_updates:
                    # The creation message already includes all currently known updates.
                    if creation_pending:
                        alpha_state["creation_notified"] = True
                    if "points" in pending_updates:
                        alpha_state["points_notified"] = True
                    if "time" in pending_updates:
                        alpha_state["time_notified"] = True
                    alpha_state["pending_updates"] = []
                    if alpha_state.get("event_status") == "scheduled" and alpha_state.get(
                        "scheduled_for"
                    ):
                        task.reminder_at = datetime.fromisoformat(alpha_state["scheduled_for"])
                        task.reminder_fired_at = None
                    else:
                        task.reminder_at = None
                elif reminder_kind == "event_soon":
                    event_at = task.start_at
                    if event_at is None and alpha_state.get("scheduled_for"):
                        event_at = datetime.fromisoformat(alpha_state["scheduled_for"]) + timedelta(
                            minutes=ALPHA123_REMINDER_MINUTES
                        )
                    schedule_alpha123_final_reminder(alpha_state, event_at, task.all_day, now)
                    task.reminder_at = (
                        datetime.fromisoformat(alpha_state["scheduled_for"])
                        if alpha_state.get("scheduled_for") else None
                    )
                    task.reminder_fired_at = None if task.reminder_at else now
                else:
                    alpha_state["event_status"] = "complete"
                    alpha_state["scheduled_for"] = None
                    task.reminder_at = None
                metadata[ALPHA123_REMINDER_STATE_KEY] = alpha_state
                if isinstance(sell_state, dict):
                    metadata[ALPHA123_SELL_STATE_KEY] = sell_state
                alpha_source.metadata_json = json.dumps(metadata, ensure_ascii=False)
            task.notification_error = "; ".join(errors) or None
            fired.append({"id": task.id, "title": task.title})
        db.commit()
    for task_payload in fired:
        await event_bus.publish("reminder", task_payload)
    return len(fired)


async def reminder_loop(poll_seconds: float) -> None:
    while True:
        try:
            await process_due_reminders()
        except Exception as exc:  # pragma: no cover - defensive background boundary
            await event_bus.publish("system_error", {"scope": "reminders", "message": str(exc)})
        await asyncio.sleep(poll_seconds)
