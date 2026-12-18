import hashlib
import json
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from ..database import SessionLocal
from ..models import Task, TaskSource
from ..schemas import IngestTask
from ..services import ingest_task
from .base import TaskSourceAdapter

ALPHA123_BASE_URL = "https://www.alpha123.net"
ALPHA123_HOMEPAGE = f"{ALPHA123_BASE_URL}/zh/"
ALPHA123_REMINDER_MINUTES = 20
ALPHA123_FINAL_REMINDER_MINUTES = 5
ALPHA123_REMINDER_STATE_KEY = "_alpha123_reminder"
ALPHA123_REMINDER_STATE_VERSION = 4
ALPHA123_SELL_STATE_KEY = "_alpha123_sell_monitor"
ALPHA123_SELL_STATE_VERSION = 4
ALPHA123_BASELINE_DELAY = timedelta(minutes=3)
ALPHA123_BASELINE_CAPTURE_GRACE = timedelta(minutes=3)
ALPHA123_MONITOR_DURATION = timedelta(days=2)
ALPHA123_SELL_STAGE_PERCENTS = {
    "gain_30_40": 40,
    "gain_50_30": 30,
    "gain_80_20": 20,
    "drawdown_20_10": 10,
}
BEIJING = ZoneInfo("Asia/Shanghai")
ALPHA123_REQUEST_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Origin": ALPHA123_BASE_URL,
    "Referer": ALPHA123_HOMEPAGE,
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/140.0.0.0 Safari/537.36"
    ),
}


def normalize_alpha123_config(config: dict[str, Any]) -> dict[str, Any]:
    poll_interval = max(60, min(3600, int(config.get("poll_interval_seconds", 120))))
    fresh_interval = max(
        poll_interval,
        min(3600, int(config.get("fresh_interval_seconds", 600))),
    )
    return {
        "poll_interval_seconds": poll_interval,
        "fresh_interval_seconds": fresh_interval,
        "reminder_minutes": ALPHA123_REMINDER_MINUTES,
        "include_warnings": bool(config.get("include_warnings", False)),
    }


def alpha123_event_time(item: dict[str, Any]) -> tuple[datetime | None, bool]:
    date_value = str(item.get("date") or "").strip()
    if not date_value:
        return None, False

    time_value = str(item.get("time") or "").strip()
    try:
        event_date = datetime.strptime(date_value, "%Y-%m-%d").date()
        if time_value:
            event_time = datetime.strptime(time_value, "%H:%M").time()
            event = datetime.combine(event_date, event_time, tzinfo=BEIJING)
            return event.astimezone(UTC).replace(tzinfo=None), False
        event = datetime.combine(event_date, time.min, tzinfo=BEIJING)
        return event.astimezone(UTC).replace(tzinfo=None), True
    except ValueError:
        return None, False


def alpha123_external_id(item: dict[str, Any]) -> str:
    token = str(item.get("token") or "unknown").strip().upper()
    created_timestamp = item.get("created_timestamp")
    if created_timestamp not in (None, ""):
        return f"{token}:{created_timestamp}"

    identity = {
        "token": token,
        "contract_address": str(item.get("contract_address") or "").lower(),
        "date": item.get("date"),
        "phase": str(item.get("phase") or ""),
        "type": str(item.get("type") or ""),
    }
    digest = hashlib.sha256(
        json.dumps(identity, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:20]
    return f"{token}:{digest}"


def should_ingest_airdrop(
    item: dict[str, Any],
    *,
    now: datetime,
    include_warnings: bool,
) -> bool:
    if item.get("completed") is True:
        return False
    status = str(item.get("status") or "").strip().lower()
    if status == "completed":
        return False
    if str(item.get("type") or "").strip().lower() == "warning" and not include_warnings:
        return False

    event_at, _ = alpha123_event_time(item)
    if event_at is not None:
        today = now.replace(tzinfo=UTC).astimezone(BEIJING).date()
        event_day = event_at.replace(tzinfo=UTC).astimezone(BEIJING).date()
        return event_day >= today
    return status in {"ongoing", "active", "live"}


def build_alpha123_payload(
    item: dict[str, Any],
    *,
    now: datetime,
) -> IngestTask:
    token = str(item.get("token") or "UNKNOWN").strip().upper()
    name = str(item.get("name") or "未知项目").strip()
    points = str(item.get("points") or "-").strip()
    amount = str(item.get("amount") or "-").strip()
    event_at, all_day = alpha123_event_time(item)
    kind = str(item.get("type") or "airdrop").strip().lower()
    kind_name = "TGE" if kind == "tge" else "空投"
    title = f"[Alpha123] {token} {kind_name}｜{points} 积分｜{amount} 枚"

    event_text = alpha123_event_text(item)

    body_lines = [
        f"项目：{name}（{token}）",
        f"时间：{event_text}",
        f"积分：{points}",
        f"数量：{amount}",
    ]
    if item.get("_alpha123_price") is not None:
        body_lines.append(f"价格：{item['_alpha123_price']}")
    if item.get("_alpha123_estimated_amount") is not None:
        body_lines.append(f"估算金额：{item['_alpha123_estimated_amount']}（price × amount）")
    if item.get("contract_address"):
        body_lines.append(
            f"合约：{item['contract_address']}（Chain ID: {item.get('chain_id') or '-'}）"
        )
    body_lines.append("来源：Alpha123 日历")

    has_time = event_at is not None and not all_day
    pending_updates = []
    if alpha123_value_available(item.get("points")):
        pending_updates.append("points")
    if has_time:
        pending_updates.append("time")
    event_status, scheduled_for = _event_reminder_schedule(event_at, all_day, now)
    reminder_state = {
        "version": ALPHA123_REMINDER_STATE_VERSION,
        "creation_notified": False,
        "points_notified": False,
        "time_notified": False,
        "pending_updates": pending_updates,
        "event_status": event_status,
        "event_reminder_minutes": ALPHA123_REMINDER_MINUTES,
        "sent_count": 0,
        "event_key": alpha123_event_key(item),
        "scheduled_for": scheduled_for.isoformat() if scheduled_for else None,
    }
    sell_state = update_alpha123_sell_monitor(
        None,
        item,
        event_at=event_at,
        all_day=all_day,
        now=now,
    )

    return IngestTask(
        source="alpha123",
        external_id=alpha123_external_id(item),
        title=title[:300],
        body="\n".join(body_lines),
        start_at=event_at,
        all_day=all_day,
        reminder_at=now,
        review_required=kind == "warning",
        external_url=ALPHA123_HOMEPAGE,
        metadata={
            **item,
            "source_url": ALPHA123_HOMEPAGE,
            "mapped_event_at": event_at.isoformat() if event_at else None,
            "mapped_all_day": all_day,
            ALPHA123_REMINDER_STATE_KEY: reminder_state,
            ALPHA123_SELL_STATE_KEY: sell_state,
        },
    )


def alpha123_event_key(item: dict[str, Any]) -> str:
    return json.dumps(
        {
            "date": str(item.get("date") or "").strip(),
            "time": str(item.get("time") or "").strip(),
        },
        sort_keys=True,
    )


def alpha123_value_available(value: Any) -> bool:
    return str(value or "").strip().lower() not in {"", "-", "none", "null", "待公布"}


def _decimal_value(value: Any) -> Decimal | None:
    try:
        parsed = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    return parsed if parsed.is_finite() and parsed >= 0 else None


def _format_decimal(value: Decimal, places: int = 8) -> str:
    rendered = f"{value:.{places}f}".rstrip("0").rstrip(".")
    return rendered or "0"


def _preferred_price(price_entry: dict[str, Any]) -> tuple[Decimal, str] | None:
    for field in ("price", "dex_price", "premarket_price"):
        price = _decimal_value(price_entry.get(field))
        if price is not None and price > 0:
            source = str(price_entry.get("source") or "").strip() if field == "price" else ""
            return price, source or field
    return None


def enrich_alpha123_item(
    item: dict[str, Any],
    prices: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    enriched = dict(item)
    token = str(item.get("token") or "").strip().upper()
    amount = _decimal_value(item.get("amount"))
    price_entry = prices.get(token)
    selected = _preferred_price(price_entry) if isinstance(price_entry, dict) else None
    if selected is None:
        return enriched
    price, source = selected
    enriched["_alpha123_price"] = _format_decimal(price)
    enriched["_alpha123_price_source"] = source
    enriched["_alpha123_price_observed_at"] = price_entry.get("_alpha123_price_observed_at")
    if amount is not None:
        enriched["_alpha123_estimated_amount"] = _format_decimal(price * amount)
    return enriched


def _new_sell_state(event_at: datetime) -> dict[str, Any]:
    return {
        "version": ALPHA123_SELL_STATE_VERSION,
        "event_at": event_at.isoformat(),
        "baseline_due_at": (event_at + ALPHA123_BASELINE_DELAY).isoformat(),
        "deadline_at": (event_at + ALPHA123_MONITOR_DURATION).isoformat(),
        "baseline_price": None,
        "baseline_captured_at": None,
        "baseline_missed": False,
        "highest_price": None,
        "trailing_armed": False,
        "triggered_stages": [],
        "notified_stages": [],
        "active_alert": None,
        "queued_alerts": [],
        "status": "waiting_baseline",
    }


def _sell_stage(
    stage_id: str,
    percent: int,
    reason: str,
    *,
    target_price: Decimal | None = None,
) -> dict[str, Any]:
    stage: dict[str, Any] = {
        "id": stage_id,
        "sell_percent": percent,
        "reason": reason,
    }
    if target_price is not None:
        stage["target_price"] = _format_decimal(target_price)
    return stage


def _planned_sell_percent(triggered: set[str]) -> int:
    return sum(
        percent
        for stage_id, percent in ALPHA123_SELL_STAGE_PERCENTS.items()
        if stage_id in triggered
    )


def _map_legacy_sell_stages(stage_ids: list[str]) -> list[str]:
    mapping = {
        "initial_40": "gain_30_40",
        "gain_50_30": "gain_50_30",
        "gain_100_20": "gain_80_20",
        "drawdown_20_10": "drawdown_20_10",
        "deadline_remaining": "deadline_remaining",
    }
    return list(dict.fromkeys(mapping[stage_id] for stage_id in stage_ids if stage_id in mapping))


def _queue_sell_alert(
    state: dict[str, Any],
    stages: list[dict[str, Any]],
    *,
    item: dict[str, Any],
    price: Decimal | None,
    now: datetime,
) -> None:
    if not stages:
        return
    amount = _decimal_value(item.get("amount"))
    total_percent = sum(int(stage["sell_percent"]) for stage in stages)
    triggered = list(state.get("triggered_stages") or [])
    for stage in stages:
        if stage["id"] not in triggered:
            triggered.append(stage["id"])
    state["triggered_stages"] = triggered
    alert = {
        "id": f"{now.isoformat()}:{'+'.join(stage['id'] for stage in stages)}",
        "triggered_at": now.isoformat(),
        "token": str(item.get("token") or "UNKNOWN").strip().upper(),
        "stages": stages,
        "sell_percent": total_percent,
        "current_price": _format_decimal(price) if price is not None else None,
        "price_observed_at": item.get("_alpha123_price_observed_at") or now.isoformat(),
        "name": str(item.get("name") or "未知项目").strip(),
        "baseline_price": state.get("baseline_price"),
        "highest_price": state.get("highest_price"),
        "deadline_at": state.get("deadline_at"),
        "sell_amount": (
            _format_decimal(amount * Decimal(total_percent) / Decimal(100))
            if amount is not None
            else None
        ),
        "remaining_percent": max(
            0,
            100
            - _planned_sell_percent(set(triggered))
            - (total_percent if any(s["id"] == "deadline_remaining" for s in stages) else 0),
        ),
    }
    if state.get("active_alert") is None:
        state["active_alert"] = alert
    else:
        state.setdefault("queued_alerts", []).append(alert)


def update_alpha123_sell_monitor(
    previous_state: Any,
    item: dict[str, Any],
    *,
    event_at: datetime | None,
    all_day: bool,
    now: datetime,
) -> dict[str, Any] | None:
    """Advance the two-day, Alpha123-only sell reminder state machine."""
    if event_at is None or all_day:
        return previous_state if isinstance(previous_state, dict) else None

    state = previous_state if isinstance(previous_state, dict) else None
    if isinstance(state, dict) and state.get("version") in {1, 2}:
        invalidated = state.get("invalidated_late_baseline")
        if state.get("version") == 1:
            captured_at_text = state.get("baseline_captured_at")
            baseline_due_text = state.get("baseline_due_at")
            captured_at = datetime.fromisoformat(captured_at_text) if captured_at_text else None
            baseline_due = datetime.fromisoformat(baseline_due_text) if baseline_due_text else None
            if (
                captured_at is not None
                and baseline_due is not None
                and captured_at > baseline_due + ALPHA123_BASELINE_CAPTURE_GRACE
            ):
                invalidated = {
                    "baseline_price": state.get("baseline_price"),
                    "baseline_captured_at": captured_at_text,
                    "triggered_stages": list(state.get("triggered_stages") or []),
                    "notified_stages": list(state.get("notified_stages") or []),
                }
        if isinstance(invalidated, dict):
            notified = [
                stage_id
                for stage_id in invalidated.get("notified_stages") or []
                if stage_id in {"initial_40", "gain_50_30", "gain_100_20", "drawdown_20_10"}
            ]
            state = _new_sell_state(event_at)
            state["baseline_missed"] = True
            state["triggered_stages"] = _map_legacy_sell_stages(notified)
            state["notified_stages"] = _map_legacy_sell_stages(notified)
            state["status"] = "waiting_deadline"
            state["invalidated_late_baseline"] = invalidated
        else:
            state["version"] = 3
            state.setdefault("baseline_missed", False)
    if isinstance(state, dict) and state.get("version") == 3:
        notified = _map_legacy_sell_stages(list(state.get("notified_stages") or []))
        state["version"] = ALPHA123_SELL_STATE_VERSION
        state["triggered_stages"] = notified
        state["notified_stages"] = notified
        state["active_alert"] = None
        state["queued_alerts"] = []
        state["trailing_armed"] = "gain_80_20" in notified and "drawdown_20_10" not in notified
        if state.get("baseline_missed"):
            state["status"] = "waiting_deadline"
        elif "deadline_remaining" in notified:
            state["status"] = "expired"
        elif set(ALPHA123_SELL_STAGE_PERCENTS).issubset(notified):
            state["status"] = "completed"
        elif state.get("baseline_price"):
            state["status"] = "monitoring"
        else:
            state["status"] = "waiting_baseline"
    if state is None or state.get("version") != ALPHA123_SELL_STATE_VERSION:
        state = _new_sell_state(event_at)
    elif state.get("baseline_price") is None and not state.get("triggered_stages"):
        # A time correction before monitoring starts moves the three-minute baseline window.
        if state.get("event_at") != event_at.isoformat():
            state = _new_sell_state(event_at)

    if state.get("status") in {"completed", "expired"}:
        return state

    price = _decimal_value(item.get("_alpha123_price"))
    baseline_due_at = datetime.fromisoformat(state["baseline_due_at"])
    deadline_at = datetime.fromisoformat(state["deadline_at"])

    if now >= deadline_at:
        triggered = set(state.get("triggered_stages") or [])
        remaining_percent = max(0, 100 - _planned_sell_percent(triggered))
        if remaining_percent and "deadline_remaining" not in triggered:
            _queue_sell_alert(
                state,
                [_sell_stage("deadline_remaining", remaining_percent, "监控已满 48 小时")],
                item=item,
                price=price,
                now=now,
            )
        state["status"] = "expired"
        return state

    if state.get("baseline_price") is None:
        if state.get("baseline_missed"):
            state["status"] = "waiting_deadline"
            return state
        if now < baseline_due_at or price is None or price <= 0:
            state["status"] = "waiting_baseline"
            return state
        if now > baseline_due_at + ALPHA123_BASELINE_CAPTURE_GRACE:
            # /price exposes only the current value; never mislabel a late value as T+3.
            state["baseline_missed"] = True
            state["status"] = "waiting_deadline"
            return state
        state["baseline_price"] = _format_decimal(price)
        state["baseline_captured_at"] = now.isoformat()
        state["highest_price"] = _format_decimal(price)
        state["status"] = "monitoring"
        return state

    if price is None or price <= 0:
        return state

    baseline = Decimal(state["baseline_price"])
    triggered = set(state.get("triggered_stages") or [])
    was_trailing_armed = bool(state.get("trailing_armed"))
    stages = []
    target_30 = baseline * Decimal("1.3")
    target_50 = baseline * Decimal("1.5")
    target_80 = baseline * Decimal("1.8")
    if price >= target_30 and "gain_30_40" not in triggered:
        stages.append(_sell_stage("gain_30_40", 40, "较基准价上涨 30%", target_price=target_30))
    if price >= target_50 and "gain_50_30" not in triggered:
        stages.append(_sell_stage("gain_50_30", 30, "较基准价上涨 50%", target_price=target_50))
    if price >= target_80 and "gain_80_20" not in triggered:
        stages.append(_sell_stage("gain_80_20", 20, "较基准价上涨 80%", target_price=target_80))
        state["trailing_armed"] = True
        state["highest_price"] = _format_decimal(price)

    if state.get("trailing_armed"):
        highest = _decimal_value(state.get("highest_price")) or price
        if price > highest:
            highest = price
            state["highest_price"] = _format_decimal(highest)
        if (
            was_trailing_armed
            and "drawdown_20_10" not in triggered
            and price <= highest * Decimal("0.8")
        ):
            stages.append(
                _sell_stage(
                    "drawdown_20_10",
                    10,
                    "达到上涨 80% 后较最高价回撤 20%",
                    target_price=highest * Decimal("0.8"),
                )
            )

    _queue_sell_alert(state, stages, item=item, price=price, now=now)
    if set(ALPHA123_SELL_STAGE_PERCENTS).issubset(set(state.get("triggered_stages") or [])):
        state["status"] = "completed"
    return state


def alpha123_event_text(item: dict[str, Any]) -> str:
    if not item.get("date"):
        return "待公布"
    time_text = str(item.get("time") or "待公布").strip() or "待公布"
    return f"{item['date']} {time_text}（北京时间）"


def _refresh_task_source_lines(task: Task, item: dict[str, Any]) -> None:
    replacements = {
        "时间：": f"时间：{alpha123_event_text(item)}",
        "积分：": f"积分：{str(item.get('points') or '-').strip()}",
        "数量：": f"数量：{str(item.get('amount') or '-').strip()}",
    }
    lines = task.body.splitlines()
    found = set()
    refreshed = []
    for line in lines:
        prefix = next((key for key in replacements if line.startswith(key)), None)
        if prefix:
            refreshed.append(replacements[prefix])
            found.add(prefix)
        elif not line.startswith(("价格：", "估算金额：")):
            refreshed.append(line)
    for prefix, replacement in replacements.items():
        if prefix not in found:
            refreshed.append(replacement)
    quantity_index = next(
        (index + 1 for index, line in enumerate(refreshed) if line.startswith("数量：")),
        len(refreshed),
    )
    price_lines = []
    if item.get("_alpha123_price") is not None:
        price_lines.append(f"价格：{item['_alpha123_price']}")
    if item.get("_alpha123_estimated_amount") is not None:
        price_lines.append(f"估算金额：{item['_alpha123_estimated_amount']}（price × amount）")
    refreshed[quantity_index:quantity_index] = price_lines
    task.body = "\n".join(refreshed)


def _event_reminder_schedule(
    event_at: datetime | None,
    all_day: bool,
    now: datetime,
    *,
    minutes: int = ALPHA123_REMINDER_MINUTES,
) -> tuple[str, datetime | None]:
    if event_at is None or all_day:
        return "waiting_time", None
    scheduled_for = event_at - timedelta(minutes=minutes)
    if now > event_at:
        return "complete", None
    return "scheduled", scheduled_for


def schedule_alpha123_final_reminder(
    state: dict[str, Any],
    event_at: datetime | None,
    all_day: bool,
    now: datetime,
) -> None:
    status, scheduled_for = _event_reminder_schedule(
        event_at, all_day, now, minutes=ALPHA123_FINAL_REMINDER_MINUTES,
    )
    state["event_reminder_minutes"] = ALPHA123_FINAL_REMINDER_MINUTES
    state["event_status"] = status
    state["scheduled_for"] = scheduled_for.isoformat() if scheduled_for else None


def upgrade_alpha123_event_reminder(
    state: dict[str, Any],
    event_at: datetime | None,
    all_day: bool,
    now: datetime,
) -> bool:
    """Extend existing reminder state without replaying a delivered 20-minute node."""
    if "event_reminder_minutes" in state:
        return False
    state["event_reminder_minutes"] = ALPHA123_REMINDER_MINUTES
    if state.get("event_status") == "complete" and event_at and event_at > now and not all_day:
        schedule_alpha123_final_reminder(state, event_at, all_day, now)
    return True


def refresh_existing_alpha123_task(
    task_id: int,
    item: dict[str, Any],
    *,
    now: datetime,
) -> None:
    """Refresh only Alpha123-owned schedule/reminder fields when upstream changes."""
    with SessionLocal() as db:
        source = (
            db.query(TaskSource)
            .filter(
                TaskSource.task_id == task_id,
                TaskSource.source == "alpha123",
            )
            .one_or_none()
        )
        task = db.get(Task, task_id)
        if source is None or task is None:
            return

        previous = json.loads(source.metadata_json or "{}")
        state = previous.get(ALPHA123_REMINDER_STATE_KEY)
        sell_state = previous.get(ALPHA123_SELL_STATE_KEY)
        previous_event_key = state.get("event_key") if isinstance(state, dict) else None
        event_at, all_day = alpha123_event_time(item)
        event_key = alpha123_event_key(item)

        has_time = event_at is not None and not all_day
        if not isinstance(state, dict) or state.get("version") != ALPHA123_REMINDER_STATE_VERSION:
            previous_version = state.get("version") if isinstance(state, dict) else None
            if previous_version == 3:
                pending_updates = [
                    update
                    for update in state.get("pending_updates") or []
                    if update in {"points", "time"}
                ]
                state = {
                    **state,
                    "version": ALPHA123_REMINDER_STATE_VERSION,
                    # Existing tasks must not emit a retroactive creation reminder.
                    "creation_notified": True,
                    "points_notified": bool(state.get("points_notified")),
                    "time_notified": bool(state.get("time_notified")),
                    "pending_updates": list(dict.fromkeys(pending_updates)),
                }
            else:
                previous_stage = state.get("stage") if isinstance(state, dict) else None
                time_notified = previous_stage in {
                    "scheduled",
                    "waiting_time_second",
                    "complete",
                }
                event_complete = previous_stage == "complete"
                event_status, scheduled_for = (
                    ("complete", None)
                    if event_complete
                    else _event_reminder_schedule(event_at, all_day, now)
                )
                state = {
                    "version": ALPHA123_REMINDER_STATE_VERSION,
                    # Legacy tasks predate creation reminders and are not backfilled.
                    "creation_notified": True,
                    "points_notified": False,
                    "time_notified": time_notified,
                    "pending_updates": [],
                    "event_status": event_status,
                    "sent_count": int(state.get("sent_count") or 0)
                    if isinstance(state, dict)
                    else 0,
                    "event_key": event_key,
                    "scheduled_for": scheduled_for.isoformat() if scheduled_for else None,
                }
        upgrade_alpha123_event_reminder(state, event_at, all_day, now)
        if not state.get("points_notified") and alpha123_value_available(item.get("points")):
            if "points" not in state["pending_updates"]:
                state["pending_updates"].append("points")
        if not state.get("time_notified") and has_time:
            if "time" not in state["pending_updates"]:
                state["pending_updates"].append("time")

        if state.get("event_key") != event_key:
            state["event_key"] = event_key
            if state.get("event_status") != "complete":
                event_status, scheduled_for = _event_reminder_schedule(
                    event_at, all_day, now, minutes=state["event_reminder_minutes"],
                )
                state["event_status"] = event_status
                state["scheduled_for"] = scheduled_for.isoformat() if scheduled_for else None

        if previous_event_key != event_key:
            task.start_at = event_at
            task.all_day = all_day
        _refresh_task_source_lines(task, item)
        sell_state = update_alpha123_sell_monitor(
            sell_state,
            item,
            event_at=event_at,
            all_day=all_day,
            now=now,
        )

        if state["pending_updates"]:
            task.reminder_at = now
            task.reminder_fired_at = None
        elif state.get("event_status") == "scheduled" and state.get("scheduled_for"):
            scheduled_for = datetime.fromisoformat(state["scheduled_for"])
            delivery_progress = state.get("delivery_progress")
            event_kind = (
                "event_5m" if state["event_reminder_minutes"] == ALPHA123_FINAL_REMINDER_MINUTES
                else "event_soon"
            )
            if (
                previous_event_key == event_key
                and isinstance(delivery_progress, dict)
                and delivery_progress.get("kind") == event_kind
                and task.reminder_at is not None
            ):
                # Feed polling must not reset a failed delivery's retry backoff.
                task.reminder_at = max(task.reminder_at, scheduled_for)
            else:
                task.reminder_at = scheduled_for
            task.reminder_fired_at = None
        elif state.get("event_status") != "complete":
            task.reminder_at = None
        if (
            not state["pending_updates"]
            and state.get("event_status") != "scheduled"
            and isinstance(sell_state, dict)
            and sell_state.get("active_alert")
        ):
            task.reminder_at = now
            task.reminder_fired_at = None

        source.metadata_json = json.dumps(
            {
                **item,
                "source_url": ALPHA123_HOMEPAGE,
                "mapped_event_at": event_at.isoformat() if event_at else None,
                "mapped_all_day": all_day,
                ALPHA123_REMINDER_STATE_KEY: state,
                ALPHA123_SELL_STATE_KEY: sell_state,
            },
            ensure_ascii=False,
        )
        db.commit()


class Alpha123Adapter(TaskSourceAdapter):
    kind = "alpha123"

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=ALPHA123_BASE_URL,
            headers=ALPHA123_REQUEST_HEADERS,
            timeout=20,
            follow_redirects=True,
        )

    @staticmethod
    def _validate_response(data: Any) -> list[dict[str, Any]]:
        if not isinstance(data, dict) or not isinstance(data.get("airdrops"), list):
            raise ValueError("Alpha123 返回格式不正确")
        return [item for item in data["airdrops"] if isinstance(item, dict)]

    @staticmethod
    def _response_json(response: httpx.Response) -> Any:
        response.raise_for_status()
        try:
            return response.json()
        except ValueError as exc:
            content_type = response.headers.get("content-type", "未知类型")
            raise ValueError(
                f"Alpha123 接口未返回有效 JSON（{content_type}，最终地址：{response.url}）；"
                "请检查接口地址、重定向或站点访问限制"
            ) from exc

    async def _fetch(self, *, fresh: bool) -> list[dict[str, Any]]:
        async with self._client() as client:
            response = await client.get("/api/data", params={"fresh": int(fresh)})
            return self._validate_response(self._response_json(response))

    async def _fetch_prices(self) -> dict[str, dict[str, Any]]:
        async with self._client() as client:
            response = await client.get("/api/price/", params={"batch": "today"})
            payload = self._response_json(response)
        prices = payload.get("prices") if isinstance(payload, dict) else None
        if not isinstance(prices, dict):
            raise ValueError("Alpha123 价格返回格式不正确")
        observed_at = datetime.now(UTC).replace(tzinfo=None).isoformat()
        return {
            str(token).strip().upper(): {
                **entry,
                "_alpha123_price_observed_at": observed_at,
            }
            for token, entry in prices.items()
            if isinstance(entry, dict)
        }

    async def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        normalize_alpha123_config(config)
        items = await self._fetch(fresh=False)
        return {"service": "Alpha123", "airdrops": len(items)}

    async def sync(self, config: dict[str, Any], *, force_fresh: bool = False) -> int:
        normalized = normalize_alpha123_config(config)
        items = await self._fetch(fresh=force_fresh)
        prices: dict[str, dict[str, Any]] = {}
        if items:
            try:
                prices = await self._fetch_prices()
            except (httpx.HTTPError, ValueError, TypeError):
                prices = {}
        items = [enrich_alpha123_item(item, prices) for item in items]
        now = datetime.now(UTC).replace(tzinfo=None)

        created_count = 0
        for item in items:
            external_id = alpha123_external_id(item)
            with SessionLocal() as db:
                existing_source = (
                    db.query(TaskSource)
                    .filter(
                        TaskSource.source == "alpha123",
                        TaskSource.external_id == external_id,
                    )
                    .one_or_none()
                )
            if existing_source is not None:
                refresh_existing_alpha123_task(existing_source.task_id, item, now=now)
                continue
            if not should_ingest_airdrop(
                item,
                now=now,
                include_warnings=normalized["include_warnings"],
            ):
                continue
            payload = build_alpha123_payload(
                item,
                now=now,
            )
            with SessionLocal() as db:
                _, created = ingest_task(db, payload)
            created_count += int(created)
        return created_count
