import json
import secrets
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import asc, delete, desc, func, or_, select, text
from sqlalchemy.orm import Session

from .connectors.alpha123 import Alpha123Adapter, normalize_alpha123_config
from .connectors.clickup import ClickUpAdapter
from .connectors.slack import (
    SLACK_SCAN_OVERLAP_MINUTES,
    SlackAdapter,
    normalize_slack_config,
)
from .connectors.weixin import WeixinLocalClient, normalize_weixin_config
from .database import backup_directory, get_db
from .events import event_bus
from .models import (
    IntegrationConfig,
    SessionEvent,
    Task,
    TaskSession,
    TaskSource,
    utc_now,
)
from .schemas import (
    IngestResponse,
    IngestTask,
    IntegrationRead,
    IntegrationUpsert,
    RestorePayload,
    SnoozeRequest,
    TaskCreate,
    TaskList,
    TaskRead,
    TaskUpdate,
)
from .services import (
    create_backup_payload,
    create_task,
    get_setting,
    ingest_task,
    restore_backup_payload,
    set_setting,
)

router = APIRouter()


def get_task_or_404(db: Session, task_id: int) -> Task:
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


def fts_ids(db: Session, query: str) -> list[int]:
    normalized = " ".join(query.strip().split())
    if not normalized:
        return []
    if len(normalized) < 3:
        pattern = f"%{normalized}%"
        return list(
            db.scalars(
                select(Task.id).where(or_(Task.title.like(pattern), Task.body.like(pattern)))
            ).all()
        )
    expression = f'"{normalized.replace('"', '""')}"'
    return list(
        db.scalars(
            text("SELECT rowid FROM task_fts WHERE task_fts MATCH :query"),
            {"query": expression},
        ).all()
    )


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/tasks", response_model=TaskList)
def list_tasks(
    db: Session = Depends(get_db),
    q: str | None = None,
    status: str | None = None,
    scheduled_only: bool = False,
    sort_by: Literal["manual", "created", "due", "status"] = "manual",
    order: Literal["asc", "desc"] = "asc",
) -> TaskList:
    statement = select(Task)
    count_statement = select(func.count()).select_from(Task)
    filters = []
    if q:
        ids = fts_ids(db, q)
        filters.append(Task.id.in_(ids) if ids else Task.id == -1)
    if status:
        statuses = [item.strip() for item in status.split(",") if item.strip()]
        filters.append(Task.status.in_(statuses))
    if scheduled_only:
        filters.append(or_(Task.start_at.is_not(None), Task.due_at.is_not(None)))
    if filters:
        statement = statement.where(*filters)
        count_statement = count_statement.where(*filters)

    columns = {
        "manual": Task.position,
        "created": Task.created_at,
        "due": func.coalesce(Task.due_at, datetime.max),
        "status": Task.status,
    }
    sort_column = columns[sort_by]
    statement = statement.order_by(
        desc(sort_column) if order == "desc" else asc(sort_column),
        asc(Task.id),
    )
    return TaskList(
        items=list(db.scalars(statement).all()),
        total=int(db.scalar(count_statement) or 0),
    )


@router.post("/tasks", response_model=TaskRead, status_code=201)
def add_task(payload: TaskCreate, db: Session = Depends(get_db)) -> Task:
    return create_task(db, payload)


@router.get("/tasks/{task_id}", response_model=TaskRead)
def get_task(task_id: int, db: Session = Depends(get_db)) -> Task:
    return get_task_or_404(db, task_id)


def idle_session(db, task_id):
    from .agent_runtime import agent_manager

    session = db.get(TaskSession, task_id)
    if (agent_manager.active and agent_manager.active.task_id == task_id) or (
        session
        and session.runtime_status in ("queued", "starting", "running", "waiting", "stopping")
    ):
        raise HTTPException(409, "请先挂起任务")
    return session


@router.patch("/tasks/{task_id}", response_model=TaskRead)
async def update_task(task_id: int, payload: TaskUpdate, db: Session = Depends(get_db)) -> Task:
    task = get_task_or_404(db, task_id)
    values = payload.model_dump(exclude_unset=True)
    new_start = values.get("start_at", task.start_at)
    new_due = values.get("due_at", task.due_at)
    if new_start and new_due and new_start >= new_due:
        raise HTTPException(status_code=422, detail="开始时间必须早于截止时间")
    session = idle_session(db, task_id) if "status" in values else None
    old_status = task.status
    for key, value in values.items():
        setattr(task, key, value)
    if "reminder_at" in values:
        task.reminder_fired_at = None
        task.notification_error = None
    if task.status == "completed" and old_status != "completed":
        task.completed_at = utc_now()
    elif task.status != "completed":
        task.completed_at = None
    if session and "status" in values:
        session.stage = "completed" if task.status == "completed" else "collecting"
        session.runtime_status = "idle"
    db.commit()
    db.refresh(task)
    return task


@router.delete("/tasks/{task_id}", status_code=204)
async def delete_task(task_id: int, db: Session = Depends(get_db)) -> Response:
    task = get_task_or_404(db, task_id)
    idle_session(db, task_id)
    db.execute(delete(SessionEvent).where(SessionEvent.task_id == task.id))
    db.execute(delete(TaskSession).where(TaskSession.task_id == task.id))
    db.execute(delete(TaskSource).where(TaskSource.task_id == task.id))
    db.delete(task)
    db.commit()
    return Response(status_code=204)


@router.post("/tasks/{task_id}/complete", response_model=TaskRead)
async def complete_task(task_id: int, db: Session = Depends(get_db)) -> Task:
    task = get_task_or_404(db, task_id)
    session = idle_session(db, task_id)
    if session:
        session.stage = "completed"
        session.runtime_status = "idle"
    task.status = "completed"
    task.completed_at = utc_now()
    db.commit()
    db.refresh(task)
    return task


@router.post("/tasks/{task_id}/restore", response_model=TaskRead)
async def restore_task(task_id: int, db: Session = Depends(get_db)) -> Task:
    task = get_task_or_404(db, task_id)
    session = idle_session(db, task_id)
    if session:
        session.stage = "collecting"
        session.runtime_status = "idle"
    task.status = "todo"
    task.completed_at = None
    db.commit()
    db.refresh(task)
    return task


@router.post("/tasks/{task_id}/snooze", response_model=TaskRead)
def snooze_task(task_id: int, payload: SnoozeRequest, db: Session = Depends(get_db)) -> Task:
    task = get_task_or_404(db, task_id)
    task.reminder_at = (
        utc_now() + timedelta(minutes=payload.minutes) if payload.minutes else payload.until
    )
    task.reminder_fired_at = None
    task.notification_error = None
    db.commit()
    db.refresh(task)
    return task


def require_ingest_token(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> None:
    expected = get_setting(db, "ingest_token")
    supplied = authorization.removeprefix("Bearer ").strip() if authorization else ""
    if not expected or not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="无效的接入 Token")


@router.post(
    "/ingest/tasks",
    response_model=IngestResponse,
    dependencies=[Depends(require_ingest_token)],
)
def ingest(payload: IngestTask, db: Session = Depends(get_db)) -> IngestResponse:
    task, created = ingest_task(db, payload)
    return IngestResponse(task=task, created=created)


@router.get("/settings/ingest-token")
def read_ingest_token(db: Session = Depends(get_db)) -> dict[str, str]:
    return {"token": get_setting(db, "ingest_token") or ""}


@router.post("/settings/ingest-token/regenerate")
def regenerate_ingest_token(db: Session = Depends(get_db)) -> dict[str, str]:
    token = secrets.token_urlsafe(32)
    set_setting(db, "ingest_token", token)
    db.commit()
    return {"token": token}


@router.get("/settings/notification-status")
def notification_status(db: Session = Depends(get_db)) -> dict[str, object]:
    failures = db.scalars(
        select(Task)
        .where(Task.notification_error.is_not(None))
        .order_by(Task.reminder_fired_at.desc())
    ).all()
    latest = failures[0] if failures else None
    return {
        "ok": not failures,
        "failed_count": len(failures),
        "latest_error": latest.notification_error if latest else None,
        "latest_task_id": latest.id if latest else None,
    }


def integration_to_schema(row: IntegrationConfig) -> IntegrationRead:
    config = json.loads(row.config_json)
    if row.kind == "clickup":
        config["has_token"] = bool(config.pop("token", None))
    return IntegrationRead(
        kind=row.kind,
        enabled=row.enabled,
        config=config,
        last_sync_at=row.last_sync_at,
        last_error=row.last_error,
        updated_at=row.updated_at,
    )


@router.get("/integrations", response_model=list[IntegrationRead])
def list_integrations(db: Session = Depends(get_db)) -> list[IntegrationRead]:
    return [
        integration_to_schema(row)
        for row in db.scalars(select(IntegrationConfig).order_by(IntegrationConfig.kind)).all()
    ]


@router.put("/integrations/{kind}", response_model=IntegrationRead)
def save_integration(
    kind: Literal["alpha123", "clickup", "slack", "weixin"],
    payload: IntegrationUpsert,
    db: Session = Depends(get_db),
) -> IntegrationRead:
    row = db.scalar(select(IntegrationConfig).where(IntegrationConfig.kind == kind))
    original = json.loads(row.config_json) if row else {}
    config = {**original, **payload.config}
    if kind == "clickup":
        config.pop("has_token", None)
    elif kind == "slack":
        try:
            config = normalize_slack_config(config)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=f"Slack Bridge 配置无效：{exc}") from exc
    elif kind == "alpha123":
        try:
            config = normalize_alpha123_config(config)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=f"Alpha123 配置无效：{exc}") from exc
    elif kind == "weixin":
        try:
            config = normalize_weixin_config(config)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=f"微信通知配置无效：{exc}") from exc
    row = db.scalar(select(IntegrationConfig).where(IntegrationConfig.kind == kind))
    if row is None:
        row = IntegrationConfig(kind=kind)
        db.add(row)
    row.enabled = payload.enabled
    row.config_json = json.dumps({**original, **config}, ensure_ascii=False)
    row.last_error = None
    db.commit()
    db.refresh(row)
    return integration_to_schema(row)


@router.post("/integrations/{kind}/test")
async def test_integration(
    kind: Literal["alpha123", "clickup", "slack", "weixin"],
    payload: IntegrationUpsert,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    adapters = {
        "alpha123": Alpha123Adapter,
        "clickup": ClickUpAdapter,
        "slack": SlackAdapter,
        "weixin": WeixinLocalClient,
    }
    adapter = adapters[kind]()
    row = db.scalar(select(IntegrationConfig).where(IntegrationConfig.kind == kind))
    try:
        config = payload.config.copy()
        if kind == "clickup" and row and not config.get("token"):
            config["token"] = json.loads(row.config_json).get("token", "")
        identity = await adapter.test_connection(config)
    except Exception as exc:
        if row is not None:
            row.last_error = str(exc)[:500]
            db.commit()
        raise HTTPException(status_code=422, detail=f"连接失败：{exc}") from exc
    if row is not None and row.last_error is not None:
        row.last_error = None
        db.commit()
    return {"ok": True, "identity": identity}


@router.get("/integrations/weixin/sessions")
async def list_weixin_sessions(db: Session = Depends(get_db)) -> dict[str, object]:
    row = db.scalar(select(IntegrationConfig).where(IntegrationConfig.kind == "weixin"))
    config = json.loads(row.config_json) if row else {}
    try:
        sessions = await WeixinLocalClient().list_sessions(config)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"读取微信会话失败：{exc}") from exc
    return {"ok": True, "sessions": sessions}


@router.post("/integrations/weixin/send-alpha123-test")
async def send_alpha123_to_weixin(db: Session = Depends(get_db)) -> dict[str, object]:
    row = db.scalar(select(IntegrationConfig).where(IntegrationConfig.kind == "weixin"))
    if row is None:
        raise HTTPException(status_code=404, detail="尚未配置微信本地通知")
    task = db.scalar(
        select(Task)
        .where(Task.source_type == "alpha123")
        .order_by(Task.created_at.desc(), Task.id.desc())
    )
    if task is None:
        raise HTTPException(status_code=404, detail="没有可发送的 Alpha123 任务")
    try:
        payload = await WeixinLocalClient().send_task(json.loads(row.config_json), task)
        if not payload.get("ok"):
            failures = ", ".join(
                f"{item.get('session_key')}: {item.get('error')}"
                for item in payload.get("failures") or []
            )
            raise ValueError(failures or "部分微信会话发送失败")
        row.last_sync_at = utc_now()
        row.last_error = None
        db.commit()
    except Exception as exc:
        row.last_error = str(exc)[:500]
        db.commit()
        raise HTTPException(status_code=422, detail=f"微信发送失败：{exc}") from exc
    message_ids = []
    for delivery in payload.get("deliveries") or []:
        record = delivery.get("record") or {}
        response = record.get("response") or {}
        message_ids.append(
            {
                "session_key": delivery.get("session_key"),
                "message_id": response.get("message_id"),
            }
        )
    return {
        "ok": True,
        "task_id": task.id,
        "title": task.title,
        "message_ids": message_ids,
    }


@router.post("/integrations/alpha123/sync")
async def sync_alpha123(db: Session = Depends(get_db)) -> dict[str, object]:
    row = db.scalar(select(IntegrationConfig).where(IntegrationConfig.kind == "alpha123"))
    if row is None:
        raise HTTPException(status_code=404, detail="尚未配置 Alpha123")
    try:
        created = await Alpha123Adapter().sync(
            json.loads(row.config_json),
            force_fresh=True,
        )
        row.last_sync_at = utc_now()
        row.last_error = None
        db.commit()
    except Exception as exc:
        row.last_error = str(exc)[:500]
        db.commit()
        raise HTTPException(status_code=422, detail=f"同步失败：{exc}") from exc
    await event_bus.publish(
        "connector_sync",
        {"kind": "alpha123", "created": created, "ok": True},
    )
    return {"ok": True, "created": created}


@router.post("/integrations/clickup/sync")
async def sync_clickup(db: Session = Depends(get_db)) -> dict[str, object]:
    row = db.scalar(select(IntegrationConfig).where(IntegrationConfig.kind == "clickup"))
    if row is None:
        raise HTTPException(status_code=404, detail="尚未配置 ClickUp")
    try:
        created = await ClickUpAdapter().sync(json.loads(row.config_json))
        row.last_sync_at = utc_now()
        row.last_error = None
        db.commit()
    except Exception as exc:
        row.last_error = str(exc)[:500]
        db.commit()
        raise HTTPException(status_code=422, detail=f"同步失败：{exc}") from exc
    await event_bus.publish(
        "connector_sync",
        {"kind": "clickup", "created": created, "ok": True},
    )
    return {"ok": True, "created": created}


@router.post("/integrations/slack/sync")
async def sync_slack(db: Session = Depends(get_db)) -> dict[str, object]:
    row = db.scalar(select(IntegrationConfig).where(IntegrationConfig.kind == "slack"))
    if row is None:
        raise HTTPException(status_code=404, detail="尚未配置 Codex Slack Bridge")
    config = json.loads(row.config_json)
    now = utc_now()
    lookback = max(1, min(168, int(config.get("initial_lookback_hours", 24))))
    scan_from = (
        row.last_sync_at - timedelta(minutes=SLACK_SCAN_OVERLAP_MINUTES)
        if row.last_sync_at
        else now - timedelta(hours=lookback)
    )
    try:
        result = await SlackAdapter().scan(config, scan_from=scan_from, scan_to=now)
        row.last_sync_at = result.scan_to
        row.last_error = None
        db.commit()
    except Exception as exc:
        row.last_error = str(exc)[:500]
        db.commit()
        raise HTTPException(status_code=422, detail=f"扫描失败：{exc}") from exc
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
    return {
        "ok": True,
        "created": result.created,
        "review_required": result.review_required,
        "duplicates": result.duplicates,
        "ignored": result.ignored,
        "scanned": result.scanned,
    }


@router.get("/backup/export")
def export_backup(db: Session = Depends(get_db)) -> Response:
    payload = create_backup_payload(db)
    filename = f"super-todo-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    return Response(
        json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/backup/restore")
async def restore_backup(
    payload: RestorePayload, db: Session = Depends(get_db)
) -> dict[str, object]:
    from .agent_runtime import agent_manager

    async with agent_manager.lock:
        current = create_backup_payload(db)
        snapshot = (
            backup_directory() / f"pre-restore-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        )
        snapshot.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
        restore_backup_payload(db, payload.model_dump())
        return {
            "ok": True,
            "tasks": len(payload.tasks),
            "snapshot": snapshot.name,
        }


@router.get("/events")
async def events() -> StreamingResponse:
    return StreamingResponse(
        event_bus.subscribe(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
