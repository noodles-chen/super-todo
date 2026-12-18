import json
import secrets
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import AppSetting, SessionEvent, Task, TaskSession, TaskSource, utc_now
from .schemas import IngestTask, TaskCreate


def seed_initial_state(db: Session) -> None:
    if db.get(AppSetting, "ingest_token") is None:
        db.add(AppSetting(key="ingest_token", value=secrets.token_urlsafe(32)))
    db.commit()


def get_setting(db: Session, key: str, default: str | None = None) -> str | None:
    setting = db.get(AppSetting, key)
    return setting.value if setting else default


def set_setting(db: Session, key: str, value: str) -> None:
    setting = db.get(AppSetting, key)
    if setting:
        setting.value = value
    else:
        db.add(AppSetting(key=key, value=value))


def next_task_position(db: Session) -> float:
    return float(db.scalar(select(func.max(Task.position))) or 0) + 1


def create_task(
    db: Session, payload: TaskCreate, *, source_type: str | None = None, commit: bool = True
) -> Task:
    values = payload.model_dump()
    values["position"] = next_task_position(db)
    values["source_type"] = source_type
    task = Task(**values)
    if task.status == "completed":
        task.completed_at = utc_now()
    db.add(task)
    db.commit() if commit else db.flush()
    db.refresh(task)
    return task


def ingest_task(db: Session, payload: IngestTask) -> tuple[Task, bool]:
    def fill_missing_schedule(task: Task) -> bool:
        uses_created_at_fallback = task.start_at == task.created_at and task.due_at is None
        if payload.start_at is not None or payload.due_at is not None:
            if task.start_at is None and task.due_at is None or uses_created_at_fallback:
                task.start_at = payload.start_at
                task.due_at = payload.due_at
                task.all_day = payload.all_day
                return True
            return False
        if task.start_at is None and task.due_at is None:
            task.start_at = task.created_at
            return True
        return False

    existing_source = db.scalar(
        select(TaskSource).where(
            TaskSource.source == payload.source,
            TaskSource.external_id == payload.external_id,
        )
    )
    if existing_source:
        existing_task = db.get(Task, existing_source.task_id)
        if existing_task:
            if fill_missing_schedule(existing_task):
                db.commit()
            return existing_task, False

    if payload.clickup_task_id:
        existing_task = db.scalar(
            select(Task).where(Task.clickup_task_id == payload.clickup_task_id)
        )
        if existing_task:
            fill_missing_schedule(existing_task)
            db.add(
                TaskSource(
                    task_id=existing_task.id,
                    source=payload.source,
                    external_id=payload.external_id,
                    external_url=payload.external_url,
                    metadata_json=json.dumps(payload.metadata, ensure_ascii=False),
                )
            )
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
            return existing_task, False
    created_at = utc_now()
    start_at = payload.start_at
    if start_at is None and payload.due_at is None:
        start_at = created_at
    task = Task(
        title=payload.title,
        body=payload.body,
        status="todo",
        position=next_task_position(db),
        start_at=start_at,
        due_at=payload.due_at,
        all_day=payload.all_day,
        reminder_at=payload.reminder_at,
        review_required=payload.review_required,
        source_type=payload.source,
        external_url=payload.external_url,
        clickup_task_id=payload.clickup_task_id,
        created_at=created_at,
    )
    db.add(task)
    db.flush()
    db.add(
        TaskSource(
            task_id=task.id,
            source=payload.source,
            external_id=payload.external_id,
            external_url=payload.external_url,
            metadata_json=json.dumps(payload.metadata, ensure_ascii=False),
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        source = db.scalar(
            select(TaskSource).where(
                TaskSource.source == payload.source,
                TaskSource.external_id == payload.external_id,
            )
        )
        if source and (existing_task := db.get(Task, source.task_id)):
            return existing_task, False
        raise
    db.refresh(task)
    return task, True


def model_to_dict(model: Any, fields: list[str]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for field in fields:
        value = getattr(model, field)
        if isinstance(value, datetime):
            value = value.isoformat() + "Z"
        result[field] = value
    return result


TASK_BACKUP_FIELDS = [
    "id",
    "title",
    "body",
    "status",
    "position",
    "start_at",
    "due_at",
    "all_day",
    "reminder_at",
    "reminder_fired_at",
    "notification_error",
    "completed_at",
    "review_required",
    "source_type",
    "external_url",
    "clickup_task_id",
    "created_at",
    "updated_at",
]
SOURCE_BACKUP_FIELDS = [
    "id",
    "task_id",
    "source",
    "external_id",
    "external_url",
    "metadata_json",
    "created_at",
    "updated_at",
]


SESSION_BACKUP_FIELDS = [column.name for column in TaskSession.__table__.columns]
EVENT_BACKUP_FIELDS = [column.name for column in SessionEvent.__table__.columns]


def create_backup_payload(db: Session) -> dict[str, Any]:
    safe_settings = {
        row.key: row.value
        for row in db.scalars(select(AppSetting)).all()
        if row.key not in {"ingest_token"}
    }
    return {
        "schema_version": 4,
        "exported_at": utc_now().isoformat() + "Z",
        "tasks": [
            model_to_dict(item, TASK_BACKUP_FIELDS)
            for item in db.scalars(select(Task).order_by(Task.id)).all()
        ],
        "task_sources": [
            model_to_dict(item, SOURCE_BACKUP_FIELDS)
            for item in db.scalars(select(TaskSource).order_by(TaskSource.id)).all()
        ],
        "task_sessions": [
            model_to_dict(item, SESSION_BACKUP_FIELDS) for item in db.scalars(select(TaskSession))
        ],
        "session_events": [
            model_to_dict(item, EVENT_BACKUP_FIELDS)
            for item in db.scalars(select(SessionEvent).order_by(SessionEvent.id))
        ],
        "settings": safe_settings,
    }


def parse_backup_datetime(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    if "T" not in value:
        return value
    try:
        return datetime.fromisoformat(value.removesuffix("Z"))
    except ValueError:
        return value


def restore_backup_payload(db: Session, payload: dict[str, Any]) -> None:
    if payload.get("schema_version") != 4:
        raise HTTPException(status_code=422, detail="不支持的备份版本")

    from .agent_runtime import STAGES, agent_manager

    if agent_manager.active or db.scalar(
        select(TaskSession.task_id).where(
            TaskSession.runtime_status.in_(["queued", "starting", "running", "waiting", "stopping"])
        )
    ):
        raise HTTPException(409, "请先挂起任务，再恢复备份")
    current_token = get_setting(db, "ingest_token")
    try:
        db.execute(delete(SessionEvent))
        db.execute(delete(TaskSession))
        db.execute(delete(TaskSource))
        db.execute(delete(Task))
        for raw in payload.get("tasks", []):
            values = {key: parse_backup_datetime(raw.get(key)) for key in TASK_BACKUP_FIELDS}
            db.add(Task(**values))
        for raw in payload.get("task_sources", []):
            values = {key: parse_backup_datetime(raw.get(key)) for key in SOURCE_BACKUP_FIELDS}
            db.add(TaskSource(**values))
        task_ids = {raw["id"] for raw in payload.get("tasks", [])}
        for raw in payload.get("task_sessions", []):
            values = {
                key: parse_backup_datetime(raw[key]) if key.endswith("_at") else raw[key]
                for key in SESSION_BACKUP_FIELDS
                if key in raw
            }
            if values.get("stage") not in STAGES or values.get("task_id") not in task_ids:
                raise HTTPException(422, "备份中的任务会话无效")
            if values.get("runtime_status") != "idle":
                values["runtime_status"] = "interrupted"
                values["stage"] = (
                    "needs_input" if values.get("mode") == "execute" else values["stage"]
                )
            db.add(TaskSession(**values))
        for raw in payload.get("session_events", []):
            values = {
                key: parse_backup_datetime(raw[key]) if key.endswith("_at") else raw[key]
                for key in EVENT_BACKUP_FIELDS
                if key in raw
            }
            if values.get("task_id") not in task_ids:
                raise HTTPException(422, "备份中的对话记录无效")
            json.loads(values.get("data_json", "{}"))
            if values.get("state") in ("queued", "sending", "running", "pending"):
                values["state"] = "interrupted"
            db.add(SessionEvent(**values))
        # Tasks created through the general API may not have a session yet.
        existing_sessions = {raw["task_id"] for raw in payload.get("task_sessions", [])}
        for raw in payload.get("tasks", []):
            if raw["id"] not in existing_sessions:
                db.add(
                    TaskSession(
                        task_id=raw["id"],
                        stage="completed" if raw.get("status") == "completed" else "collecting",
                    )
                )
        for key, value in payload.get("settings", {}).items():
            if key != "ingest_token":
                set_setting(db, key, str(value))
        if current_token:
            set_setting(db, "ingest_token", current_token)
        db.commit()
    except Exception:
        db.rollback()
        raise
