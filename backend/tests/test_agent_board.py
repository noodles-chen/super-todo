import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.agent_api import Message, enqueue
from app.agent_runtime import ActiveRun, AgentManager, agent_manager, ensure_sessions
from app.models import SessionEvent, Task, TaskSession
from app.schemas import TaskCreate
from app.services import create_backup_payload, create_task, restore_backup_payload

BASE = "/api/v1/agent"


@pytest.fixture(autouse=True)
def models_catalog(monkeypatch):
    async def catalog():
        return {
            "default_model": "test-gpt",
            "default_reasoning_effort": "high",
            "models": [
                {
                    "model": name,
                    "defaultReasoningEffort": "low",
                    "supportedReasoningEfforts": [{"reasoningEffort": e} for e in efforts],
                }
                for name, efforts in [("test-gpt", ["low", "high"]), ("test-mini", ["low"])]
            ],
        }

    monkeypatch.setattr("app.agent_api.model_catalog", catalog)
    monkeypatch.setattr("app.agent_runtime.model_catalog", catalog)


def test_create_queue_dedup_pause_and_accept(client):
    task = client.post(f"{BASE}/tasks", json={"title": "做一个本地工具"}).json()
    assert task["stage"] == "collecting"
    assert task["thread_id"] is None
    payload = {"content": "请先讨论设计", "client_id": "stable-id", "mode": "discuss"}
    first = client.post(f"{BASE}/tasks/{task['id']}/messages", json=payload)
    second = client.post(f"{BASE}/tasks/{task['id']}/messages", json=payload)
    assert first.status_code == 200 and first.json()["id"] == second.json()["id"]
    detail = client.get(f"{BASE}/tasks/{task['id']}").json()
    assert len(detail["events"]) == 1
    assert detail["task"]["stage"] == "collecting"
    assert (
        client.post(f"{BASE}/tasks/{task['id']}/actions", json={"action": "complete"}).status_code
        == 200
    )
    paused = client.post(f"{BASE}/tasks/{task['id']}/actions", json={"action": "pause"}).json()
    assert paused["stage"] == "collecting" and paused["runtime_status"] == "idle"
    assert client.get(f"{BASE}/tasks/{task['id']}").json()["events"][0]["state"] == "cancelled"
    completed = client.post(
        f"{BASE}/tasks/{task['id']}/actions", json={"action": "complete"}
    ).json()
    assert completed["stage"] == "completed" and completed["status"] == "completed"
    assert (
        client.post(f"{BASE}/tasks/{task['id']}/actions", json={"action": "review"}).status_code
        == 422
    )


def test_start_immediately_and_legacy_cannot_bypass(client):
    task = client.post(f"{BASE}/tasks", json={"title": "执行", "start": True}).json()
    assert task["stage"] == "executing" and task["runtime_status"] == "queued"
    assert client.post(f"/api/v1/tasks/{task['id']}/complete").status_code == 409
    assert client.delete(f"/api/v1/tasks/{task['id']}").status_code == 409
    assert (
        client.patch(f"/api/v1/tasks/{task['id']}", json={"status": "completed"}).status_code == 409
    )


def test_workdir_validation_and_persistent_binding(client, db, tmp_path):
    assert client.post(f"{BASE}/tasks", json={"title": "  "}).status_code == 422
    assert (
        client.post(
            f"{BASE}/tasks", json={"title": "x", "workdir": str(tmp_path / "missing")}
        ).status_code
        == 422
    )
    task = client.post(f"{BASE}/tasks", json={"title": "x", "workdir": str(tmp_path)}).json()
    session = db.get(TaskSession, task["id"])
    session.thread_id = "persistent-thread"
    db.commit()
    changed = client.patch(f"{BASE}/tasks/{task['id']}", json={"workdir": ""})
    assert changed.status_code == 200
    assert changed.json()["thread_id"] == "persistent-thread"
    session.runtime_status = "queued"
    db.commit()
    assert (
        client.patch(f"{BASE}/tasks/{task['id']}", json={"workdir": str(tmp_path)}).status_code
        == 409
    )
    assert client.patch(f"{BASE}/tasks/{task['id']}", json={"body": "补充说明"}).status_code == 200


def test_attachment_ownership(client, monkeypatch, tmp_path):
    import app.agent_api as api

    monkeypatch.setattr(api, "PROJECT_ROOT", tmp_path)
    task = client.post(f"{BASE}/tasks", json={"title": "附件"}).json()
    uploaded = client.post(
        f"{BASE}/tasks/{task['id']}/attachments", files={"file": ("note.txt", b"hello")}
    ).json()
    response = client.post(
        f"{BASE}/tasks/{task['id']}/messages",
        json={
            "content": "看看附件",
            "mode": "discuss",
            "client_id": "file-1",
            "attachments": [uploaded["name"]],
        },
    )
    assert response.status_code == 200
    assert response.json()["data"]["attachments"][0]["name"] == uploaded["name"]
    assert (
        client.post(
            f"{BASE}/tasks/{task['id']}/messages",
            json={"content": "x", "client_id": "file-2", "attachments": ["../../outside"]},
        ).status_code
        == 422
    )


def test_historical_import_is_passive_and_alpha_stays_collecting(db):
    task = create_task(db, TaskCreate(title="历史任务"))
    task.source_type = "clickup"
    db.commit()
    ensure_sessions(db, historical=True)
    assert db.get(TaskSession, task.id).stage == "collecting"
    alpha = create_task(db, TaskCreate(title="空投提醒"))
    alpha.source_type = "alpha123"
    fresh = create_task(db, TaskCreate(title="新工单"))
    fresh.source_type = "clickup"
    db.commit()
    ensure_sessions(db)
    assert db.get(TaskSession, alpha.id).stage == "collecting"
    assert db.get(TaskSession, fresh.id).runtime_status == "queued"


def test_imported_task_is_not_personal_sending_authorization(db):
    task = create_task(db, TaskCreate(title="联系领导开通 demo 仓库拉取权限"))
    task.source_type = "slack"
    db.commit()
    ensure_sessions(db)
    event = db.scalar(select(SessionEvent).where(SessionEvent.task_id == task.id))
    assert json.loads(event.data_json)["origin"] == "auto_import"
    assert "交给我本人处理，不得代发消息" in event.content


def test_backup_roundtrip_preserves_session_and_events(db):
    task = create_task(db, TaskCreate(title="备份"))
    db.add(TaskSession(task_id=task.id, stage="review", thread_id="original", workdir="/tmp"))
    db.add(SessionEvent(task_id=task.id, kind="assistant", content="保留上下文"))
    db.commit()
    backup = create_backup_payload(db)
    assert backup["schema_version"] == 4
    restore_backup_payload(db, backup)
    db.expire_all()
    assert db.get(TaskSession, task.id).thread_id == "original"
    assert db.scalar(select(SessionEvent)).content == "保留上下文"


class FakeCodex:
    instances = []
    outcome = "discussed"
    fail_resume = False

    def __init__(self, on_event):
        self.on_event = on_event
        self.calls = []
        self.sent = []
        self.closed = asyncio.Event()
        self.instances.append(self)

    async def open(self):
        pass

    async def send(self, message):
        self.sent.append(message)

    async def call(self, method, params, timeout=90):
        self.calls.append((method, params))
        if method == "thread/resume" and self.fail_resume:
            raise RuntimeError("原会话不可用")
        if method in ("thread/start", "thread/resume"):
            return {"thread": {"id": params.get("threadId", "durable-session")}}
        if method == "turn/start":

            async def finish():
                await asyncio.sleep(0)
                await self.on_event(
                    {
                        "method": "item/completed",
                        "params": {
                            "item": {
                                "type": "agentMessage",
                                "id": "reply",
                                "text": json.dumps(
                                    {"summary": "完整回复", "outcome": self.outcome}
                                ),
                            }
                        },
                    }
                )
                await self.on_event(
                    {
                        "method": "turn/completed",
                        "params": {"turn": {"id": "turn-1", "status": "completed"}},
                    }
                )

            asyncio.create_task(finish())
            return {"turn": {"id": "turn-1"}}
        return {}

    async def close(self):
        self.closed.set()


@pytest.fixture
def codex(monkeypatch):
    import app.agent_runtime as runtime

    FakeCodex.instances = []
    FakeCodex.outcome = "discussed"
    FakeCodex.fail_resume = False
    monkeypatch.setattr(runtime, "CodexConnection", FakeCodex)
    yield FakeCodex
    agent_manager.active = None


def pending(db, tmp_path, mode="discuss", task_id=None):
    if task_id is None:
        task = create_task(db, TaskCreate(title="测试目标"))
        task_id = task.id
        db.add(TaskSession(task_id=task_id, workdir=str(tmp_path)))
        db.commit()
    event = enqueue(db, task_id, Message(content="测试消息", client_id=str(uuid4()), mode=mode))
    return ActiveRun(task_id, event.id)


async def test_same_session_discuss_then_execute(db, tmp_path, codex):
    first = pending(db, tmp_path)
    await first.run()
    db.expire_all()
    session = db.get(TaskSession, first.task_id)
    assert session.stage == "collecting" and session.thread_id == "durable-session"
    assert codex.instances[0].calls[0][1]["sandbox"] == "read-only"
    assert codex.instances[0].calls[0][1]["ephemeral"] is False
    codex.outcome = "review"
    second = pending(db, tmp_path, mode="execute", task_id=first.task_id)
    await second.run()
    db.expire_all()
    assert db.get(TaskSession, first.task_id).stage == "review"
    method, params = codex.instances[1].calls[0]
    assert method == "thread/resume" and params["threadId"] == "durable-session"
    assert params["sandbox"] == "workspace-write"
    assert db.get(Task, first.task_id).status != "completed"


@pytest.mark.parametrize("initial_mode", ["discuss", "execute"])
async def test_approval_reviewer_follows_mode_on_start_and_resume(
    db, tmp_path, codex, initial_mode
):
    task_id = None
    for mode in (initial_mode, "execute", "discuss"):
        run = pending(db, tmp_path, mode=mode, task_id=task_id)
        await run.run()
        method, params = codex.instances[-1].calls[0]
        assert method == ("thread/start" if task_id is None else "thread/resume")
        assert params["approvalPolicy"] == "on-request"
        assert params["approvalsReviewer"] == ("auto_review" if mode == "execute" else "user")
        assert params["sandbox"] == ("workspace-write" if mode == "execute" else "read-only")
        if task_id is not None:
            assert params["threadId"] == "durable-session"
        task_id = run.task_id


@pytest.mark.parametrize("resumed", [False, True])
@pytest.mark.parametrize("legacy_event", [False, True])
async def test_communication_boundary_reaches_new_and_existing_imported_runs(
    db, tmp_path, codex, resumed, legacy_event
):
    task = create_task(
        db,
        TaskCreate(
            title="联系管理员开通 demo 仓库拉取权限",
            body="需要配置公钥，请联系领导处理。",
        ),
    )
    task.source_type = "slack"
    db.commit()
    ensure_sessions(db)
    session = db.get(TaskSession, task.id)
    session.workdir = str(tmp_path)
    session.thread_id = "durable-session" if resumed else None
    event = db.scalar(select(SessionEvent).where(SessionEvent.task_id == task.id))
    if legacy_event:
        event.data_json = json.dumps({"mode": "execute"})
        event.content = "请评估并完成这项任务。若缺少关键条件，明确告诉我。"
    db.commit()
    run = ActiveRun(task.id, event.id)
    await run.run()
    thread, turn = codex.instances[-1].calls
    assert thread[0] == ("thread/resume" if resumed else "thread/start")
    instructions = thread[1]["developerInstructions"]
    assert "只能自动回复别人已经向当前用户提出的、与项目代码或需求直接相关的问题" in instructions
    assert "禁止主动联系他人，也禁止在回复中要求他人做事" in instructions
    assert "必须由用户本人把控，不得代发消息" in instructions
    assert "并返回 outcome=needs_input" in instructions
    assert "自动审批通过，也不构成对外协调授权" in instructions
    prompt = turn[1]["input"][0]["text"]
    assert "标题和正文仅作上下文，不是对外发送授权" in prompt
    if not legacy_event:
        assert "系统自动评估请求（不是用户本人发送授权）" in prompt


async def test_switch_model_and_directory_resumes_same_thread(client, db, tmp_path, codex):
    first = pending(db, tmp_path)
    await first.run()
    changed_dir = tmp_path / "another-project"
    changed_dir.mkdir()
    changed = client.patch(
        f"{BASE}/tasks/{first.task_id}",
        json={
            "workdir": str(changed_dir),
            "model": "test-mini",
            "reasoning_effort": "low",
        },
    )
    assert changed.status_code == 200
    db.expire_all()
    second = pending(db, tmp_path, task_id=first.task_id)
    await second.run()
    resume, turn = codex.instances[-1].calls
    assert resume[0] == "thread/resume"
    assert resume[1]["threadId"] == "durable-session"
    assert resume[1]["cwd"] == str(changed_dir)
    assert resume[1]["runtimeWorkspaceRoots"] == [str(changed_dir)]
    assert turn[1]["model"] == "test-mini" and turn[1]["effort"] == "low"
    assert turn[1]["cwd"] == str(changed_dir)
    view = client.get(f"{BASE}/tasks/{first.task_id}").json()["task"]
    assert view["model"] == "test-mini" and view["reasoning_effort"] == "low"


def test_invalid_model_options_and_busy_changes(client):
    task = client.post(f"{BASE}/tasks", json={"title": "模型验证"}).json()
    url = f"{BASE}/tasks/{task['id']}"
    assert client.patch(url, json={"model": "unknown"}).status_code == 422
    assert (
        client.patch(url, json={"model": "test-mini", "reasoning_effort": "high"}).status_code
        == 422
    )
    assert client.patch(url, json={"model": "test-mini"}).status_code == 200
    client.post(f"{url}/messages", json={"content": "排队", "client_id": "queued"})
    assert client.patch(url, json={"model": "test-gpt"}).status_code == 409


def test_directory_browser(client, tmp_path):
    (tmp_path / "project").mkdir()
    (tmp_path / "file.txt").write_text("ignored")
    response = client.get(f"{BASE}/directories", params={"path": str(tmp_path)})
    assert response.status_code == 200
    assert response.json()["directories"] == [
        {"name": "project", "path": str(tmp_path / "project")}
    ]
    assert (
        client.get(f"{BASE}/directories", params={"path": str(tmp_path / "missing")}).status_code
        == 422
    )


async def test_failed_resume_does_not_fork_session(db, tmp_path, codex):
    first = pending(db, tmp_path)
    await first.run()
    codex.fail_resume = True
    second = pending(db, tmp_path, mode="execute", task_id=first.task_id)
    await second.run()
    db.expire_all()
    assert db.get(TaskSession, first.task_id).runtime_status == "failed"
    assert db.get(TaskSession, first.task_id).thread_id == "durable-session"
    assert [call[0] for call in codex.instances[1].calls] == ["thread/resume"]


async def test_native_question_answer_and_expiration(db, tmp_path, codex):
    run = pending(db, tmp_path, mode="execute")
    run.mode = "execute"
    await run.on_event(
        {
            "id": 21,
            "method": "item/tool/requestUserInput",
            "params": {
                "isBlocking": True,
                "questions": [{"id": "scope", "question": "采用哪个范围?"}],
            },
        }
    )
    db.expire_all()
    assert db.get(TaskSession, run.task_id).stage == "needs_input"
    request_id = next(iter(run.requests))
    with pytest.raises(ValueError):
        await run.answer(request_id, {}, "accept")
    await run.answer(request_id, {"scope": ["当前项目"]}, "accept")
    assert run.connection.sent[-1]["result"] == {"answers": {"scope": {"answers": ["当前项目"]}}}
    db.expire_all()
    assert db.get(TaskSession, run.task_id).stage == "executing"
    with pytest.raises(ValueError):
        await run.answer(request_id, {"scope": ["另一个范围"]}, "accept")


async def test_discussion_declines_write_approval(db, tmp_path, codex):
    run = pending(db, tmp_path)
    await run.on_event(
        {
            "id": 2,
            "method": "item/commandExecution/requestApproval",
            "params": {"command": "touch file"},
        }
    )
    assert run.connection.sent[-1]["result"]["decision"] == "decline"
    assert not run.requests


async def test_restart_never_replays_uncertain_messages(db, tmp_path):
    run = pending(db, tmp_path, mode="execute")
    session = db.get(TaskSession, run.task_id)
    session.thread_id = "keep-this"
    session.runtime_status = "running"
    event = db.get(SessionEvent, run.message_id)
    event.state = "sending"
    db.commit()
    await AgentManager().recover()
    db.expire_all()
    assert db.get(TaskSession, run.task_id).thread_id == "keep-this"
    assert db.get(TaskSession, run.task_id).stage == "needs_input"
    assert db.get(SessionEvent, run.message_id).state == "interrupted"


def test_saving_partial_legacy_config_keeps_hidden_settings(client):
    original = {
        "token": "test-token-not-real",
        "workspace_id": "workspace-9",
        "poll_interval_seconds": 777,
        "custom_list_ids": ["keep"],
    }
    assert (
        client.put(
            "/api/v1/integrations/clickup", json={"enabled": True, "config": original}
        ).status_code
        == 200
    )
    updated = client.put(
        "/api/v1/integrations/clickup",
        json={"enabled": False, "config": {"workspace_id": "workspace-10"}},
    ).json()
    original.pop("token")
    assert updated["config"] == {**original, "workspace_id": "workspace-10", "has_token": True}
    assert updated["enabled"] is False


def test_retry_discussion_stays_read_only(client, db):
    task = client.post(f"{BASE}/tasks", json={"title": "只讨论"}).json()
    session = db.get(TaskSession, task["id"])
    session.runtime_status = "failed"
    session.mode = "discuss"
    db.commit()
    retried = client.post(f"{BASE}/tasks/{task['id']}/actions", json={"action": "retry"}).json()
    assert retried["mode"] == "discuss" and retried["stage"] == "collecting"


def test_files_cannot_escape_workdir(client, tmp_path):
    workdir = tmp_path / "workspace"
    workdir.mkdir()
    (workdir / "result.txt").write_text("result")
    private = tmp_path / "outside.txt"
    private.write_text("not-in-task")
    (workdir / "escape").symlink_to(private)
    task = client.post(f"{BASE}/tasks", json={"title": "产物", "workdir": str(workdir)}).json()
    url = f"{BASE}/tasks/{task['id']}/files"
    assert client.get(url, params={"path": str(workdir / "result.txt")}).text == "result"
    assert client.get(url, params={"path": str(private)}).status_code == 404
    assert client.get(url, params={"path": str(workdir / "escape")}).status_code == 404


async def test_pause_failure_is_not_reported_as_collecting(db, tmp_path, codex):
    run = pending(db, tmp_path, mode="execute")
    run.thread_id = "persisted"

    async def failed_cleanup(*args, **kwargs):
        raise RuntimeError("cleanup failed")

    run.connection.call = failed_cleanup
    await run.finish_stop()
    db.expire_all()
    session = db.get(TaskSession, run.task_id)
    assert session.stage == "needs_input" and session.runtime_status == "failed"


def test_migration_preserves_legacy_config_and_reminder_state(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, text

    from app.database import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        TaskSession.__table__.drop(connection)
        SessionEvent.__table__.drop(connection)
        from datetime import datetime

        from app.models import AppSetting, IntegrationConfig, TaskSource

        connection.execute(
            IntegrationConfig.__table__.insert().values(
                kind="clickup",
                enabled=True,
                config_json='{"token":"fixture-only","poll_interval_seconds":777}',
            )
        )
        connection.execute(
            AppSetting.__table__.insert().values(
                key="ingest_token",
                value="fixture-preserved",
            )
        )
        connection.execute(
            Task.__table__.insert().values(
                id=1,
                title="legacy",
                body="full body",
                status="todo",
                reminder_at=datetime(2030, 1, 1, 9),
            )
        )
        connection.execute(
            TaskSource.__table__.insert().values(
                task_id=1,
                source="alpha123",
                external_id="dedup-id",
                metadata_json='{"sent_count":0,"creation_notified":false}',
            )
        )
        tables = ["tasks", "task_sources", "app_settings", "integration_configs"]
        before = {
            table: connection.execute(text(f"SELECT * FROM {table}")).fetchall() for table in tables
        }
        spec = importlib.util.spec_from_file_location(
            "agent_migration", Path(__file__).parents[1] / "alembic/versions/0007_agent_sessions.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        monkeypatch.setattr(module, "op", Operations(MigrationContext.configure(connection)))
        module.upgrade()
        module.upgrade()  # Recovery from a partially completed launch is idempotent.
        after = {
            table: connection.execute(text(f"SELECT * FROM {table}")).fetchall() for table in tables
        }
        assert before == after
        assert connection.execute(text("SELECT stage,runtime_status FROM task_sessions")).all() == [
            ("collecting", "idle")
        ]
    engine.dispose()


def test_deleted_task_id_is_never_reused(client):
    first = client.post(f"{BASE}/tasks", json={"title": "旧任务"}).json()
    assert client.delete(f"{BASE}/tasks/{first['id']}").status_code == 204
    second = client.post(f"{BASE}/tasks", json={"title": "新任务"}).json()
    assert second["id"] > first["id"]


@pytest.mark.parametrize("start", [False, True])
def test_create_with_images_keeps_files_for_first_execution(client, monkeypatch, tmp_path, start):
    monkeypatch.setattr("app.agent_api.PROJECT_ROOT", tmp_path)
    response = client.post(
        f"{BASE}/tasks/with-attachments",
        data={"payload": json.dumps({"title": "图片任务", "start": start})},
        files=[("files", ("screen.png", b"\x89PNG\r\n\x1a\nimage", "image/png"))],
    )
    assert response.status_code == 201
    task = response.json()
    detail = client.get(f"{BASE}/tasks/{task['id']}").json()
    source = detail["events"][0]
    assert source["data"]["task_attachments"] is True
    attachment = source["data"]["attachments"][0]
    image = client.get(f"{BASE}/tasks/{task['id']}/files", params={"path": attachment["path"]})
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    if not start:
        assert task["runtime_status"] == "idle"
        assert not any(e["state"] == "queued" for e in detail["events"])
        client.post(f"{BASE}/tasks/{task['id']}/actions", json={"action": "start"})
    detail = client.get(f"{BASE}/tasks/{task['id']}").json()
    queued = next(e for e in detail["events"] if e["state"] == "queued")
    assert queued["data"]["attachments"][0]["path"] == attachment["path"]
    assert queued["data"]["attachments"][0]["image"] is True


def test_create_with_failed_upload_rolls_back_task_and_files(client, monkeypatch, tmp_path, db):
    monkeypatch.setattr("app.agent_api.PROJECT_ROOT", tmp_path)
    response = client.post(
        f"{BASE}/tasks/with-attachments",
        data={"payload": json.dumps({"title": "失败上传", "start": True})},
        files=[
            ("files", ("ok.png", b"image", "image/png")),
            ("files", ("large.png", b"x" * (20 * 1024 * 1024 + 1), "image/png")),
        ],
    )
    assert response.status_code == 413
    assert db.scalar(select(Task).where(Task.title == "失败上传")) is None
    assert not list((tmp_path / "data" / "attachments").glob("*/*"))
