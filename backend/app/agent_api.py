import asyncio
import json
import mimetypes
import shutil
from pathlib import Path
from typing import Literal
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import bug_workflow
from .agent_catalog import model_catalog
from .agent_runtime import agent_manager, agent_settings, ensure_sessions, publish
from .api import get_task_or_404
from .config import PROJECT_ROOT
from .connectors.codex_client import CodexAppServerClient, CodexAppServerError
from .database import get_db
from .models import SessionEvent, Task, TaskSession, utc_now
from .schemas import TaskCreate, TaskRead, TaskUpdate
from .services import create_task, set_setting

router = APIRouter(prefix="/agent")


class NewTask(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    body: str = ""
    workdir: str = ""
    start: bool = False


class Message(BaseModel):
    content: str = Field(min_length=1, max_length=100000)
    client_id: str = Field(min_length=1, max_length=100)
    mode: Literal["discuss", "execute"] = "discuss"
    attachments: list[str] = Field(default_factory=list, max_length=10)


class Action(BaseModel):
    action: Literal["start", "pause", "complete", "reopen", "retry"]


class Answer(BaseModel):
    answers: dict[str, list[str]] = Field(default_factory=dict)
    decision: Literal["accept", "decline"] = "decline"


class AgentConfig(BaseModel):
    default_workdir: str = ""
    directories: list[str] = Field(default_factory=list, max_length=30)


class TaskEdit(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    body: str | None = None
    workdir: str | None = None
    model: str | None = Field(default=None, max_length=120)
    reasoning_effort: str | None = Field(default=None, max_length=24)
    reminder_at: str | None = None


class BugWorkflowConfig(BaseModel):
    enabled: bool = False
    root: str = ""
    allowed_environments: list[str] = Field(
        default_factory=lambda: [f"test{i}" for i in range(1, 9)]
    )


class BugWorkflowOverrides(BaseModel):
    requirement_id: str | None = None
    environment: str | None = None
    branches: dict[str, str] = Field(default_factory=dict)


def path_value(value):
    if not value.strip():
        return ""
    path = Path(value).expanduser().resolve()
    if not path.is_dir():
        raise HTTPException(422, "工作目录不存在")
    return str(path)


def session_for(db, task_id):
    get_task_or_404(db, task_id)
    session = db.get(TaskSession, task_id)
    if not session:
        ensure_sessions(db)
        session = db.get(TaskSession, task_id)
    return session


def task_view(task, session):
    result = TaskRead.model_validate(task).model_dump(mode="json")
    result.update(
        {
            "stage": session.stage,
            "thread_id": session.thread_id,
            "workdir": session.workdir,
            "model": session.model,
            "reasoning_effort": session.reasoning_effort,
            "runtime_status": session.runtime_status,
            "summary": session.summary,
            "mode": session.mode,
            "workflow": json.loads(session.workflow_json or "{}"),
        }
    )
    return result


def event_view(event):
    return {
        "id": event.id,
        "kind": event.kind,
        "content": event.content,
        "state": event.state,
        "turn_id": event.turn_id,
        "data": json.loads(event.data_json),
        "created_at": event.created_at.isoformat() + "Z",
    }


def is_active(task_id):
    return agent_manager.active and agent_manager.active.task_id == task_id


def enqueue(db, task_id, message):
    session = session_for(db, task_id)
    existing = db.scalar(
        select(SessionEvent).where(
            SessionEvent.task_id == task_id, SessionEvent.client_id == message.client_id
        )
    )
    if existing:
        return existing
    attachments = []
    directory = PROJECT_ROOT / "data" / "attachments" / str(task_id)
    initial_files = []
    for event in db.scalars(
        select(SessionEvent).where(SessionEvent.task_id == task_id, SessionEvent.kind == "user")
    ):
        data = json.loads(event.data_json)
        if data.get("task_attachments"):
            initial_files.extend(a["name"] for a in data.get("attachments", []))
    for name in dict.fromkeys(initial_files + message.attachments):
        path = (directory / name).resolve()
        if path.parent != directory.resolve() or not path.is_file():
            raise HTTPException(422, "附件不存在或不属于该任务")
        mime = mimetypes.guess_type(str(path))[0] or ""
        attachments.append({"path": str(path), "name": name, "image": mime.startswith("image/")})
    row = SessionEvent(
        task_id=task_id,
        kind="user",
        content=message.content,
        state="queued",
        client_id=message.client_id,
        data_json=json.dumps(
            {
                "mode": message.mode,
                "attachments": attachments,
                "client_id": message.client_id,
            },
            ensure_ascii=False,
        ),
    )
    db.add(row)
    session.mode = message.mode
    if message.mode == "execute":
        session.stage = "executing"
        task = db.get(Task, task_id)
        task.status = "in_progress"
        task.completed_at = None
    if not is_active(task_id):
        session.runtime_status = "queued"
    db.commit()
    return row


@router.get("/tasks")
async def tasks(db: Session = Depends(get_db)):
    ensure_sessions(db)
    rows = db.execute(
        select(Task, TaskSession)
        .join(TaskSession, Task.id == TaskSession.task_id)
        .order_by(Task.updated_at.desc(), Task.id.desc())
    ).all()
    return [task_view(task, session) for task, session in rows]


@router.post("/tasks", status_code=201)
async def new_task(payload: NewTask, db: Session = Depends(get_db)):
    return await create_agent_task(payload, db)


@router.post("/tasks/with-attachments", status_code=201)
async def new_task_with_attachments(
    payload: str = Form(...), files: list[UploadFile] = File(...), db: Session = Depends(get_db)
):
    try:
        parsed = NewTask.model_validate_json(payload)
    except ValidationError as exc:
        raise HTTPException(422, "任务参数无效") from exc
    if len(files) > 10:
        raise HTTPException(422, "最多添加 10 个附件")
    return await create_agent_task(parsed, db, files)


async def create_agent_task(payload: NewTask, db: Session, files: list[UploadFile] = ()):
    if not payload.title.strip():
        raise HTTPException(422, "请填写任务标题")
    workdir = path_value(payload.workdir)
    task = create_task(
        db,
        TaskCreate(title=payload.title.strip(), body=payload.body),
        commit=False,
    )
    session = TaskSession(
        task_id=task.id, workdir=workdir or agent_settings(db).get("default_workdir", "")
    )
    db.add(session)
    directory = PROJECT_ROOT / "data" / "attachments" / str(task.id)
    try:
        attachments = []
        for file in files:
            uploaded = await save_attachment(directory, file)
            attachments.append(
                {
                    **uploaded,
                    "path": str(directory / uploaded["name"]),
                    "image": (mimetypes.guess_type(uploaded["name"])[0] or "").startswith("image/"),
                }
            )
        if attachments:
            db.add(
                SessionEvent(
                    task_id=task.id,
                    kind="user",
                    content="任务附件",
                    state="completed",
                    data_json=json.dumps({"task_attachments": True, "attachments": attachments}),
                )
            )
        db.commit()
    except BaseException:
        db.rollback()
        if files:
            shutil.rmtree(directory, ignore_errors=True)
        raise
    if payload.start:
        enqueue(
            db,
            task.id,
            Message(content="请评估并完成这项任务。", mode="execute", client_id=str(uuid4())),
        )
    await publish(task.id)
    return task_view(task, session)


@router.get("/tasks/{task_id}")
async def detail(task_id: int, db: Session = Depends(get_db)):
    session = session_for(db, task_id)
    events = db.scalars(
        select(SessionEvent).where(SessionEvent.task_id == task_id).order_by(SessionEvent.id)
    ).all()
    task = db.get(Task, task_id)
    return {
        "task": task_view(task, session)
        | {"bug_workflow_available": bug_workflow.eligible(db, task)},
        "events": [event_view(e) for e in events],
    }


@router.patch("/tasks/{task_id}")
async def edit(task_id: int, payload: TaskEdit, db: Session = Depends(get_db)):
    session = session_for(db, task_id)
    task = db.get(Task, task_id)
    values = payload.model_dump(exclude_unset=True)
    if "workdir" in values and json.loads(session.workflow_json or "{}").get("repositories"):
        raise HTTPException(409, "缺陷工作流的目录由专用仓库管理，请在执行信息中修改分支绑定")
    preferences = {}
    if "model" in values or "reasoning_effort" in values:
        catalog = await get_models()
        model = values.pop("model", session.model) or ""
        effort = (
            values.pop(
                "reasoning_effort", "" if model != session.model else session.reasoning_effort
            )
            or ""
        )
        selected = next(
            (m for m in catalog["models"] if m["model"] == (model or catalog["default_model"])),
            None,
        )
        if not selected or (
            effort
            and effort
            not in {option["reasoningEffort"] for option in selected["supportedReasoningEfforts"]}
        ):
            raise HTTPException(422, "该模型或思考强度不可用，请重新选择")
        preferences.update(model=model, reasoning_effort=effort)
    # Re-read after the catalog request, which may yield to the scheduler.
    db.refresh(session)
    if preferences or "workdir" in values:
        if is_active(task_id) or session.runtime_status in {
            "queued",
            "starting",
            "running",
            "waiting",
            "stopping",
        }:
            raise HTTPException(409, "请先挂起当前执行，再修改模型或工作目录")
    if "workdir" in values:
        session.workdir = path_value(values.pop("workdir") or "")
    for key, value in preferences.items():
        setattr(session, key, value)
    if "title" in values and (values["title"] is None or not values["title"].strip()):
        raise HTTPException(422, "请填写任务标题")
    if "reminder_at" in values:
        parsed = TaskUpdate(reminder_at=values["reminder_at"])
        values["reminder_at"] = parsed.reminder_at
        task.reminder_fired_at = None
    for key, value in values.items():
        if value is None and key != "reminder_at":
            raise HTTPException(422, "标题和正文不能为空")
        setattr(task, key, value)
    db.commit()
    await publish(task_id)
    return task_view(task, session)


@router.post("/tasks/{task_id}/messages")
async def send_message(task_id: int, payload: Message, db: Session = Depends(get_db)):
    async with agent_manager.lock:
        session_for(db, task_id)
        existing = db.scalar(
            select(SessionEvent).where(
                SessionEvent.task_id == task_id, SessionEvent.client_id == payload.client_id
            )
        )
        if existing:
            return event_view(existing)
        run = agent_manager.active if is_active(task_id) else None
        if run and run.requests:
            raise HTTPException(409, "请先回答对话中的待处理问题")
        if run and run.stop_requested:
            raise HTTPException(409, "正在挂起，请稍后发送")
        event = enqueue(db, task_id, payload)
        # Same-mode messages can steer the active turn. Failed acknowledgements are
        # uncertain: never blindly resend them as a new turn.
        if (
            run
            and run.turn_id
            and not run.done.is_set()
            and payload.mode == run.mode
            and not payload.attachments
        ):
            event.state = "sending"
            db.commit()
            try:
                await run.connection.call(
                    "turn/steer",
                    {
                        "threadId": run.thread_id,
                        "expectedTurnId": run.turn_id,
                        "clientUserMessageId": payload.client_id,
                        "input": [{"type": "text", "text": payload.content}],
                    },
                )
                event.state = "delivered"
                event.turn_id = run.turn_id
            except Exception as exc:
                # A rejected stale turn is safe to queue; transport timeouts are not.
                if "active turn" in str(exc).lower() or "expectedturnid" in str(exc).lower():
                    event.state = "queued"
                else:
                    event.state = "uncertain"
            db.commit()
        await publish(task_id)
        return event_view(event)


@router.post("/tasks/{task_id}/actions")
async def action(task_id: int, payload: Action, db: Session = Depends(get_db)):
    async with agent_manager.lock:
        session = session_for(db, task_id)
        task = db.get(Task, task_id)
        if payload.action == "pause":
            for event in db.scalars(
                select(SessionEvent).where(
                    SessionEvent.task_id == task_id, SessionEvent.state == "queued"
                )
            ):
                event.state = "cancelled"
            db.commit()
            if is_active(task_id):
                try:
                    await agent_manager.active.stop()
                except Exception as exc:
                    raise HTTPException(409, f"尚未确认停止：{exc}") from exc
                db.refresh(session)
            else:
                session.stage = "collecting"
                session.runtime_status = "idle"
                session.summary = "已挂起，可随时继续"
            task.status = "todo"
            task.completed_at = None
            db.commit()
        elif payload.action in ("start", "retry"):
            if is_active(task_id) or session.runtime_status == "queued":
                raise HTTPException(409, "任务正在处理，请直接补充消息")
            enqueue(
                db,
                task_id,
                Message(
                    content="请接续上一轮讨论。"
                    if payload.action == "retry" and session.mode == "discuss"
                    else "请接续任务，评估并完成；保留已有进展。",
                    mode=session.mode if payload.action == "retry" else "execute",
                    client_id=str(uuid4()),
                ),
            )
        elif payload.action in ("complete", "reopen"):
            if payload.action == "reopen" and (
                is_active(task_id) or session.runtime_status == "queued"
            ):
                raise HTTPException(409, "请先挂起当前执行")
            if payload.action == "complete":
                # A manual completion cancels automatic continuation, including workflow gates.
                for event in db.scalars(
                    select(SessionEvent).where(
                        SessionEvent.task_id == task_id, SessionEvent.state == "queued"
                    )
                ):
                    event.state = "cancelled"
                db.commit()
                if is_active(task_id):
                    try:
                        await agent_manager.active.stop()
                    except Exception as exc:
                        raise HTTPException(409, f"尚未确认停止：{exc}") from exc
                    db.refresh(session)
                ctx = json.loads(session.workflow_json or "{}")
                if ctx and ctx.get("phase") != "done":
                    ctx.pop("error", None)
                    ctx.update(
                        status="completed_manually",
                        completed_manually_at=utc_now().isoformat() + "Z",
                    )
                    session.workflow_json = json.dumps(ctx, ensure_ascii=False)
                session.mode = "discuss"
            else:
                ctx = json.loads(session.workflow_json or "{}")
                if ctx.get("status") == "completed_manually":
                    ctx["status"] = "ready"
                    session.workflow_json = json.dumps(ctx, ensure_ascii=False)
            session.stage = "completed" if payload.action == "complete" else "collecting"
            session.runtime_status = "idle"
            task.status = "completed" if payload.action == "complete" else "todo"
            task.completed_at = utc_now() if payload.action == "complete" else None
            db.add(
                SessionEvent(
                    task_id=task_id,
                    kind="system",
                    content="已手动标记完成，停止后续自动步骤；不强制验收或回写工单。"
                    if payload.action == "complete"
                    else "已重新打开任务",
                )
            )
            db.commit()
        await publish(task_id)
        return task_view(task, session)


@router.post("/tasks/{task_id}/requests/{event_id}")
async def answer(task_id: int, event_id: int, payload: Answer):
    if not is_active(task_id):
        raise HTTPException(409, "该次执行已结束，请继续原会话重新提问")
    try:
        await agent_manager.active.answer(event_id, payload.answers, payload.decision)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"ok": True}


@router.post("/tasks/{task_id}/attachments")
async def upload(task_id: int, file: UploadFile = File(...), db: Session = Depends(get_db)):
    session_for(db, task_id)
    directory = PROJECT_ROOT / "data" / "attachments" / str(task_id)
    return await save_attachment(directory, file)


async def save_attachment(directory: Path, file: UploadFile):
    directory.mkdir(parents=True, exist_ok=True)
    name = f"{uuid4().hex[:12]}-{Path(file.filename or 'file').name}"
    path = directory / name
    size = 0
    try:
        with path.open("wb") as output:
            while chunk := await file.read(65536):
                size += len(chunk)
                if size > 20 * 1024 * 1024:
                    raise HTTPException(413, "附件不能超过 20 MB")
                output.write(chunk)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return {"name": name, "label": file.filename, "size": size}


@router.get("/settings")
def settings(db: Session = Depends(get_db)):
    config = agent_settings(db)
    try:
        CodexAppServerClient.executable()
        available = True
    except CodexAppServerError:
        available = False
    return {
        "default_workdir": config.get("default_workdir", ""),
        "directories": config.get("directories", []),
        "available": available,
        "busy": agent_manager.active is not None,
    }


@router.get("/workflow/settings")
def workflow_settings(db: Session = Depends(get_db)):
    return bug_workflow.config(db)


@router.put("/workflow/settings")
async def save_workflow_settings(payload: BugWorkflowConfig, db: Session = Depends(get_db)):
    async with agent_manager.lock:
        if agent_manager.active or db.scalar(
            select(TaskSession.task_id).where(TaskSession.runtime_status == "queued")
        ):
            raise HTTPException(409, "请先挂起任务再修改工作流配置")
        if not payload.allowed_environments or any(
            e not in bug_workflow.DEFAULTS["allowed_environments"]
            for e in payload.allowed_environments
        ):
            raise HTTPException(422, "仅支持 test1–test8 测试环境")
        try:
            root = str(bug_workflow.managed_root(payload.root)) if payload.root else ""
            if payload.enabled and not root:
                raise bug_workflow.WorkflowBlocked("启用前请选择专用仓库")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        cfg = payload.model_dump() | {
            "root": root,
            "allowed_environments": list(dict.fromkeys(payload.allowed_environments)),
        }
        set_setting(db, bug_workflow.KEY, json.dumps(cfg, ensure_ascii=False))
        db.commit()
        return cfg


@router.post("/tasks/{task_id}/workflow/resolve")
async def resolve_workflow(
    task_id: int, payload: BugWorkflowOverrides, db: Session = Depends(get_db)
):
    async with agent_manager.lock:
        session = session_for(db, task_id)
        if agent_manager.active or session.runtime_status == "queued":
            raise HTTPException(409, "请先挂起任务再解析执行信息")
        old = json.loads(session.workflow_json or "{}")
        if old.get("phase", "inspect") not in ("inspect", "done"):
            raise HTTPException(409, "修复已经开始，不能重置分支和部署目标；请先处理当前执行记录")
        if old.get("phase") == "done" and not old.get("cleaned_at"):
            raise HTTPException(409, "请先清理已交付的工作目录，再解析新一轮修复")
        if set(payload.branches) - set(bug_workflow.REPOS):
            raise HTTPException(422, "未知仓库")
        overrides = payload.model_dump(exclude_none=True)
        try:
            ctx = await bug_workflow.resolve(task_id, overrides)
            bug_workflow.save_state(db, task_id, ctx)
        except (ValueError, httpx.HTTPError) as exc:
            blocked = old | {
                "kind": "clickup_bug",
                "status": "blocked",
                "error": str(exc)
                if isinstance(exc, ValueError)
                else "ClickUp 网络请求失败，请重试",
                "overrides": overrides,
            }
            bug_workflow.save_state(db, task_id, blocked)
            await publish(task_id)
            raise HTTPException(422, blocked["error"]) from exc
        await publish(task_id)
        return ctx


@router.post("/tasks/{task_id}/workflow/cleanup")
async def cleanup_workflow(task_id: int, db: Session = Depends(get_db)):
    async with agent_manager.lock:
        session = session_for(db, task_id)
        if agent_manager.active or session.runtime_status == "queued":
            raise HTTPException(409, "请先挂起任务")
        try:
            result = await asyncio.to_thread(bug_workflow.cleanup, task_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        await publish(task_id)
        return result


@router.post("/tasks/{task_id}/workflow/repair")
async def return_to_repair(task_id: int, db: Session = Depends(get_db)):
    async with agent_manager.lock:
        session = session_for(db, task_id)
        if agent_manager.active or session.runtime_status == "queued":
            raise HTTPException(409, "请先挂起任务")
        ctx = json.loads(session.workflow_json or "{}")
        if ctx.get("phase") not in ("repair", "review", "deliver", "verify"):
            raise HTTPException(409, "当前步骤不能返回修复")
        ctx.update(phase="repair", status="ready")
        ctx.pop("error", None)
        bug_workflow.save_state(db, task_id, ctx)
        db.add(
            SessionEvent(
                task_id=task_id,
                kind="system",
                content="已返回修复步骤，保留执行记录；再次执行后重新测试和审查。",
            )
        )
        session.stage = "needs_input"
        db.commit()
        await publish(task_id)
        return ctx


@router.get("/models")
async def get_models():
    try:
        return await model_catalog()
    except Exception as exc:
        raise HTTPException(503, "暂时无法读取 Codex 模型，请确认本机已安装并登录后重试") from exc


@router.get("/directories")
def directories(path: str = ""):
    root = Path(path_value(path) or Path.home())
    try:
        children = sorted(
            (p for p in root.iterdir() if not p.name.startswith(".") and p.is_dir()),
            key=lambda p: p.name.casefold(),
        )
    except OSError as exc:
        raise HTTPException(422, "无法读取此目录，请检查访问权限") from exc
    return {
        "path": str(root),
        "parent": str(root.parent) if root.parent != root else None,
        "directories": [{"name": p.name, "path": str(p)} for p in children],
    }


@router.put("/settings")
def save_settings(payload: AgentConfig, db: Session = Depends(get_db)):
    config = {
        "default_workdir": path_value(payload.default_workdir),
        "directories": list(dict.fromkeys(path_value(p) for p in payload.directories if p.strip())),
    }
    set_setting(db, "agent_settings", json.dumps(config, ensure_ascii=False))
    db.commit()
    return settings(db)


@router.delete("/tasks/{task_id}", status_code=204)
async def remove(task_id: int, db: Session = Depends(get_db)):
    from .models import TaskSource

    session_for(db, task_id)
    if is_active(task_id):
        raise HTTPException(409, "请先挂起任务")
    for model in (SessionEvent, TaskSession, TaskSource):
        db.execute(delete(model).where(model.task_id == task_id))
    db.delete(db.get(Task, task_id))
    db.commit()
    await publish(task_id)


@router.get("/tasks/{task_id}/files")
async def task_file(task_id: int, path: str = Query(...), db: Session = Depends(get_db)):
    session = session_for(db, task_id)
    roots = [PROJECT_ROOT / "data" / "attachments" / str(task_id)]
    if session.workdir:
        roots.append(Path(session.workdir))
    target = Path(path).expanduser().resolve()
    if not any(target.is_relative_to(root.resolve()) for root in roots) or not target.is_file():
        raise HTTPException(404, "文件不存在或不属于当前任务目录")
    if target.stat().st_size > 20 * 1024 * 1024:
        raise HTTPException(413, "请在本地目录查看超过 20 MB 的文件")
    mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    inline_image = mime in {"image/png", "image/jpeg", "image/gif", "image/webp"}
    return FileResponse(
        target,
        filename=target.name,
        media_type=mime if inline_image else "application/octet-stream",
        content_disposition_type="inline" if inline_image else "attachment",
    )
