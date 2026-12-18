import copy
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app import bug_workflow as workflow
from app.agent_runtime import AgentManager, agent_manager
from app.models import IntegrationConfig, SessionEvent, Task, TaskSession, TaskSource
from app.schemas import TaskCreate
from app.services import create_backup_payload, create_task, restore_backup_payload, set_setting


def run_git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


@pytest.fixture
def project(tmp_path, db):
    root = tmp_path / "dedicated"
    root.mkdir()
    (root / ".super-todo-managed").touch()
    (root / "worktrees").mkdir()
    for name in workflow.REPOS:
        repo = root / name
        repo.mkdir()
        run_git(repo, "init", "-q")
        run_git(repo, "config", "user.name", "Workflow Test")
        run_git(repo, "config", "user.email", "test@example.invalid")
        (repo / "file.txt").write_text("base\n")
        (repo / ".gitignore").write_text(".env\n")
        run_git(repo, "add", ".")
        run_git(repo, "commit", "-qm", "baseline")
        name_suffix = "-admin" if name == "admin_ui" else ""
        branch = "feature/demo-101-sample" + name_suffix
        run_git(repo, "update-ref", "refs/remotes/origin/" + branch, "HEAD")
    backend = root / "backend"
    (backend / ".env").write_text("DEMO=1\n")
    set_setting(
        db, workflow.KEY, json.dumps(workflow.DEFAULTS | {"root": str(root), "enabled": True})
    )
    db.add(IntegrationConfig(kind="clickup", config_json='{"token":"test-only"}'))
    task = create_task(db, TaskCreate(title="缺陷"))
    task.source_type = "clickup"
    task.clickup_task_id = "bug123"
    db.add(TaskSession(task_id=task.id))
    db.add(
        TaskSource(
            task_id=task.id, source="clickup", external_id="bug123", metadata_json='{"kind":"bug"}'
        )
    )
    db.commit()
    return root, task.id


@pytest.fixture
def clickup(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        path = request.url.path
        if path == "/api/v2/task/bug123":
            return httpx.Response(
                200,
                json={
                    "id": "bug123",
                    "status": {"status": "新", "type": "open"},
                    "custom_fields": [
                        {"name": "需求缺陷", "type": "tasks", "value": [{"id": "requirement123"}]}
                    ],
                    "linked_tasks": [],
                },
            )
        if path == "/api/v2/task/requirement123":
            return httpx.Response(
                200,
                json={
                    "id": "requirement123",
                    "name": "示例功能",
                    "markdown_description": "产品文档 https://app.clickup.com/10001/docs/demo-doc/demo-101",
                },
            )
        if path.endswith("/comment"):
            return httpx.Response(
                200,
                json={
                    "comments": [
                        {"id": "old", "date": "100", "comment_text": "test4"},
                        {"id": "new", "date": "200", "comment_text": "部署在test2\n"},
                    ]
                },
            )
        if path.endswith("/pages/demo-101"):
            return httpx.Response(200, json={"name": "产品文档", "content": "预期文案与触发条件"})
        return httpx.Response(404)

    factory = httpx.AsyncClient
    monkeypatch.setattr(
        workflow.httpx,
        "AsyncClient",
        lambda **kwargs: factory(transport=httpx.MockTransport(handler), **kwargs),
    )
    return calls


async def context(project, clickup):
    return await workflow.resolve(project[1], refresh_git=False)


def test_clickup_bug_merged_with_slack_still_uses_workflow(project, db):
    task = db.get(Task, project[1])
    task.source_type = "slack"
    db.commit()
    assert workflow.eligible(db, task)


async def test_resolve_custom_relationship_doc_alias_and_latest_chinese_comment(project, clickup):
    ctx = await context(project, clickup)
    assert ctx["requirement_id"] == "requirement123"
    assert ctx["environment"] == "test2" and ctx["env_num"] == 1
    assert len(ctx["repositories"]) == 2
    assert ctx["environment_evidence"][0]["comment_id"] == "new"
    assert ctx["documents"][0]["content"] == "预期文案与触发条件"
    assert "/api/v2/task/requirement123/comment" in clickup


def test_environment_ambiguity_and_non_deployment_are_not_guessed():
    with pytest.raises(workflow.WorkflowBlocked):
        workflow.latest_environment(
            [{"id": "1", "date": "1", "comment_text": "部署 test2 和 test4"}]
        )
    for text in ["是否部署test2？", "尚未部署test2", "计划部署test2", "test20"]:
        with pytest.raises(workflow.WorkflowBlocked):
            workflow.latest_environment([{"id": "1", "date": "1", "comment_text": text}])


async def test_comments_paginate_and_read_replies():
    cursors = []

    def handler(request):
        cursors.append(dict(request.url.params))
        if request.url.path.endswith("/reply"):
            return httpx.Response(
                200,
                json={"comments": [{"id": "reply", "date": "201", "comment_text": "部署test2"}]},
            )
        if "start_id" in request.url.params:
            return httpx.Response(200, json={"comments": []})
        return httpx.Response(
            200,
            json={
                "comments": [
                    {
                        "id": str(i),
                        "date": str(100 - i),
                        "comment_text": "comment",
                        "reply_count": int(i == 0),
                    }
                    for i in range(25)
                ]
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.clickup.com"
    ) as client:
        comments = await workflow.comments_for(client, "bug")
    assert len(comments) == 26
    assert cursors[-1] == {"start": "76", "start_id": "24"}


async def test_worktree_isolation_env_selection_and_reuse(project, clickup):
    root, task_id = project
    ctx = await context(project, clickup)
    ctx["env_num"] = 2
    source = root / "backend"
    (source / "file.txt").write_text("unrelated user change\n")
    workdir = workflow.prepare_workspace(task_id, ctx)
    tree = Path(ctx["repositories"][0]["worktree"])
    assert tree.parent == Path(workdir)
    assert (tree / "file.txt").read_text() == "base\n"
    assert (source / "file.txt").read_text() == "unrelated user change\n"
    assert (tree.parent / ".super-todo-env").read_text() == "ENV_NUM = 2\n"
    assert not (tree / ".env").exists()
    assert (source / ".env").read_text() == "DEMO=1\n"


async def test_branch_ambiguity_requires_override(project, clickup):
    root, task_id = project
    run_git(
        root / "backend",
        "update-ref",
        "refs/remotes/origin/fix/demo-101-other",
        "HEAD",
    )
    with pytest.raises(workflow.WorkflowBlocked, match="多个候选"):
        await context(project, clickup)
    ctx = await workflow.resolve(
        task_id,
        {"branches": {"backend": "feature/demo-101-sample"}},
        refresh_git=False,
    )
    assert len(ctx["repositories"]) == 2


async def test_cross_environment_and_premature_completion_blocked(project, clickup, db):
    ctx = await context(project, clickup)
    binding = ctx["repositories"][0]
    target = {
        "name": "test2",
        "repo": binding["repo"],
        "env_num": 2,
        "sha": binding["base_sha"],
        "branch": binding["branch"],
        "service": "web",
        "evidence": "remote readback",
    }
    result = {"completed": True, "evidence": "observed", "targets": [target], "checks": ["check"]}
    with pytest.raises(workflow.WorkflowBlocked, match="数据库环境"):
        workflow.validate_result(ctx, result)
    target["env_num"] = 1
    workflow.save_state(db, project[1], ctx)
    assert workflow.finish_step(project[1], result, "inspected") == ("executing", "queued")
    db.expire_all()
    saved = workflow.state(db, project[1])
    assert saved["phase"] == "repair" and saved["steps"][0]["completed"]
    workflow.prepare_workspace(project[1], saved)
    with pytest.raises(workflow.WorkflowBlocked, match="没有修复提交"):
        workflow.validate_result(
            saved, {"completed": True, "evidence": "fixed", "checks": ["pytest"]}
        )


async def test_commit_and_review_then_deploy_sha_guard(project, clickup):
    ctx = await context(project, clickup)
    workflow.prepare_workspace(project[1], ctx)
    tree = Path(ctx["repositories"][0]["worktree"])
    (tree / "file.txt").write_text("fixed\n")
    run_git(tree, "add", "file.txt")
    run_git(tree, "commit", "-qm", "fix")
    ctx["phase"] = "repair"
    assert workflow.validate_result(
        ctx, {"completed": True, "evidence": "fixed", "checks": ["tests pass"]}
    )
    ctx["phase"] = "review"
    assert workflow.validate_result(
        ctx, {"completed": True, "evidence": "reviewed", "checks": ["diff reviewed"]}
    )
    binding = ctx["repositories"][0]
    target = {
        "name": "test2",
        "repo": binding["repo"],
        "env_num": 1,
        "sha": binding["base_sha"],
        "branch": binding["branch"],
        "service": "web",
        "evidence": "observed",
    }
    ctx["targets"] = [copy.deepcopy(target)]
    ctx["phase"] = "deliver"
    with pytest.raises(workflow.WorkflowBlocked, match="已审查修复"):
        workflow.validate_result(
            ctx, {"completed": True, "evidence": "deployed", "targets": [target]}
        )
    target["sha"] = binding["fix_sha"]
    assert workflow.validate_result(
        ctx, {"completed": True, "evidence": "deployed", "targets": [target]}
    )


async def test_checkpoint_backup_and_restart_do_not_replay(project, clickup, db):
    ctx = await context(project, clickup)
    ctx.update(phase="deliver", status="running")
    workflow.save_state(db, project[1], ctx)
    session = db.get(TaskSession, project[1])
    session.runtime_status = "running"
    session.mode = "execute"
    db.add(SessionEvent(task_id=project[1], kind="user", content="continue", state="sending"))
    db.commit()
    await AgentManager().recover()
    db.expire_all()
    assert workflow.state(db, project[1])["phase"] == "deliver"
    assert db.get(TaskSession, project[1]).runtime_status == "interrupted"
    assert not db.scalar(select(SessionEvent).where(SessionEvent.state == "queued"))
    backup = create_backup_payload(db)
    restore_backup_payload(db, backup)
    db.expire_all()
    assert workflow.state(db, project[1])["phase"] == "deliver"


async def test_closed_bug_never_starts_and_keeps_existing_thread(project, clickup, db, monkeypatch):
    ctx = await context(project, clickup)
    ctx["bug_closed"] = True

    async def fresh(*args):
        return ctx

    monkeypatch.setattr(workflow, "resolve", fresh)
    workflow.save_state(db, project[1], ctx)
    db.get(TaskSession, project[1]).thread_id = "keep-original"
    db.commit()
    with pytest.raises(workflow.WorkflowBlocked, match="已解决"):
        await workflow.prepare_run(project[1])
    db.expire_all()
    assert db.get(TaskSession, project[1]).thread_id == "keep-original"
    assert not list((project[0] / "worktrees").iterdir())


def test_settings_reject_user_checkout_and_production(client, project):
    url = "/api/v1/agent/workflow/settings"
    assert (
        client.put(
            url,
            json={"enabled": True, "root": str(project[0]), "allowed_environments": ["production"]},
        ).status_code
        == 422
    )
    assert (
        client.put(
            url, json={"enabled": True, "root": str(project[0] / "backend")}
        ).status_code
        == 422
    )
    assert client.put(url, json={"enabled": True, "root": str(project[0])}).status_code == 200


async def test_integration_push_is_idempotent_and_detects_unreviewed_changes(
    project, clickup, tmp_path
):
    ctx = await context(project, clickup)
    ctx["repositories"] = ctx["repositories"][:1]
    binding = ctx["repositories"][0]
    repo = Path(binding["repository"])
    remote = tmp_path / "remote.git"
    subprocess.run(
        ["git", "clone", "--bare", str(repo), str(remote)], check=True, capture_output=True
    )
    run_git(remote, "update-ref", "refs/heads/" + binding["branch"], binding["base_sha"])
    run_git(repo, "remote", "add", "origin", str(remote))
    workflow.prepare_workspace(project[1], ctx)
    tree = Path(binding["worktree"])
    (tree / "file.txt").write_text("fix\n")
    run_git(tree, "commit", "-qam", "fix")
    binding["fix_sha"] = run_git(tree, "rev-parse", "HEAD")
    ctx["steps"] = [{"phase": "review", "completed": True}]
    workflow.check_reviewed_commits(ctx)
    workflow.integrate_commits(ctx)
    assert run_git(remote, "rev-parse", binding["branch"]) == binding["fix_sha"]
    workflow.integrate_commits(ctx)
    (tree / "file.txt").write_text("unreviewed\n")
    with pytest.raises(workflow.WorkflowBlocked, match="审查后发生变化"):
        workflow.check_reviewed_commits(ctx)


async def test_runtime_binds_workflow_and_queues_next_step(project, clickup, db, monkeypatch):
    from test_agent_board import FakeCodex

    from app.agent_runtime import ActiveRun

    ctx = await context(project, clickup)
    resolver = workflow.resolve

    async def fresh(task_id, overrides=None):
        return await resolver(task_id, overrides, refresh_git=False)

    monkeypatch.setattr(workflow, "resolve", fresh)
    workflow.save_state(db, project[1], ctx)
    message = SessionEvent(
        task_id=project[1],
        kind="user",
        content="实施",
        state="queued",
        data_json='{"mode":"execute"}',
    )
    db.add(message)
    db.commit()
    binding = ctx["repositories"][0]
    result = {
        "completed": True,
        "evidence": "remote verified",
        "checks": [],
        "targets": [
            {
                "name": "test2",
                "repo": binding["repo"],
                "branch": binding["branch"],
                "sha": binding["base_sha"],
                "service": "web",
                "env_num": 1,
                "evidence": "MCP readback",
            }
        ],
    }

    class Connection(FakeCodex):
        async def call(self, method, params, timeout=90):
            if method != "turn/start":
                return await super().call(method, params, timeout)
            self.calls.append((method, params))
            await self.on_event(
                {
                    "method": "item/completed",
                    "params": {
                        "item": {
                            "type": "agentMessage",
                            "id": "reply",
                            "text": json.dumps(
                                {"summary": "核验完成", "outcome": "review", "workflow": result}
                            ),
                        }
                    },
                }
            )
            await self.on_event(
                {
                    "method": "turn/completed",
                    "params": {"turn": {"id": "turn", "status": "completed"}},
                }
            )
            return {"turn": {"id": "turn"}}

    async def catalog():
        return {
            "default_model": "test",
            "default_reasoning_effort": "low",
            "models": [
                {
                    "model": "test",
                    "defaultReasoningEffort": "low",
                    "supportedReasoningEfforts": [{"reasoningEffort": "low"}],
                }
            ],
        }

    monkeypatch.setattr("app.agent_runtime.CodexConnection", Connection)
    monkeypatch.setattr("app.agent_runtime.model_catalog", catalog)
    run = ActiveRun(project[1], message.id)
    await run.run()
    db.expire_all()
    assert workflow.state(db, project[1])["phase"] == "repair"
    assert db.get(TaskSession, project[1]).runtime_status == "queued"
    params = run.connection.calls[0][1]
    assert params["cwd"] == str(project[0])
    assert params["approvalsReviewer"] == "auto_review"
    turn = run.connection.calls[1][1]
    assert "workflow" in turn["outputSchema"]["required"]
    assert "本轮仅执行一个步骤：核对部署现场" in turn["input"][0]["text"]


async def test_retries_do_not_overwrite_changed_environment(project, clickup):
    ctx = await context(project, clickup)
    workflow.prepare_workspace(project[1], ctx)
    env = Path(ctx["repositories"][0]["worktree"]).parent / ".super-todo-env"
    env.write_text("ENV_NUM = 2\n")
    with pytest.raises(workflow.WorkflowBlocked, match="环境配置已变化"):
        workflow.prepare_workspace(project[1], ctx)
    assert env.read_text() == "ENV_NUM = 2\n"


async def test_cleanup_keeps_wip_and_removes_only_delivered_worktrees(
    project, clickup, db, tmp_path
):
    ctx = await context(project, clickup)
    ctx["repositories"] = ctx["repositories"][:1]
    binding = ctx["repositories"][0]
    repo = Path(binding["repository"])
    remote = tmp_path / "remote.git"
    subprocess.run(
        ["git", "clone", "--bare", str(repo), str(remote)], check=True, capture_output=True
    )
    run_git(remote, "update-ref", "refs/heads/" + binding["branch"], binding["base_sha"])
    run_git(repo, "remote", "add", "origin", str(remote))
    workflow.prepare_workspace(project[1], ctx)
    tree = Path(binding["worktree"])
    binding["fix_sha"] = binding["base_sha"]
    ctx["phase"] = "done"
    workflow.save_state(db, project[1], ctx)
    (tree / "file.txt").write_text("new unrelated WIP\n")
    with pytest.raises(workflow.WorkflowBlocked, match="有变更"):
        workflow.cleanup(project[1])
    assert tree.exists()
    (tree / "file.txt").write_text("base\n")
    assert workflow.cleanup(project[1])["cleaned_at"]
    assert not tree.exists()
    assert run_git(repo, "rev-parse", binding["fix_branch"]) == binding["fix_sha"]
    assert (repo / ".env").exists()


async def test_preview_is_refreshed_and_failed_binding_never_executes_old_context(
    project, clickup, db, monkeypatch
):
    ctx = await context(project, clickup)
    workflow.save_state(db, project[1], ctx)

    async def failed(*args):
        raise workflow.WorkflowBlocked("关联需求已变化")

    monkeypatch.setattr(workflow, "resolve", failed)
    with pytest.raises(workflow.WorkflowBlocked, match="关联需求已变化"):
        await workflow.prepare_run(project[1])
    assert not list((project[0] / "worktrees").iterdir())


async def test_return_to_repair_preserves_evidence_and_does_not_autostart(
    project, clickup, db, client
):
    ctx = await context(project, clickup)
    ctx.update(
        phase="verify",
        steps=[{"phase": "review", "completed": True, "evidence": "original review"}],
    )
    workflow.save_state(db, project[1], ctx)
    response = client.post(f"/api/v1/agent/tasks/{project[1]}/workflow/repair")
    assert response.status_code == 200
    assert response.json()["phase"] == "repair"
    assert response.json()["steps"] == ctx["steps"]
    db.expire_all()
    assert db.get(TaskSession, project[1]).runtime_status == "idle"
    assert not db.scalar(select(SessionEvent).where(SessionEvent.state == "queued"))


@pytest.mark.parametrize("phase", ["inspect", "repair", "review", "deliver", "verify", "report"])
def test_manual_completion_overrides_workflow_without_claiming_verification(
    project, db, client, phase
):
    task_id = project[1]
    ctx = {"kind": "clickup_bug", "phase": phase, "status": "blocked", "steps": []}
    workflow.save_state(db, task_id, ctx)
    session = db.get(TaskSession, task_id)
    session.runtime_status = "queued"
    db.add(
        SessionEvent(
            task_id=task_id,
            kind="user",
            state="queued",
            content="继续自动步骤",
            data_json='{"mode":"execute","workflow_continuation":true}',
        )
    )
    db.commit()
    response = client.post(f"/api/v1/agent/tasks/{task_id}/actions", json={"action": "complete"})
    assert response.status_code == 200
    value = response.json()
    assert value["stage"] == "completed" and value["runtime_status"] == "idle"
    assert value["workflow"]["status"] == "completed_manually"
    assert value["workflow"]["phase"] == phase and value["workflow"]["steps"] == []
    assert value["mode"] == "discuss"
    db.expire_all()
    assert not db.scalar(select(SessionEvent).where(SessionEvent.state == "queued"))
    reopened = client.post(
        f"/api/v1/agent/tasks/{task_id}/actions", json={"action": "reopen"}
    ).json()
    assert reopened["workflow"]["status"] == "ready"
    assert reopened["stage"] == "collecting"


def test_manual_completion_stops_running_task_before_finishing(project, db, client, monkeypatch):
    task_id = project[1]
    db.get(TaskSession, task_id).runtime_status = "running"
    db.commit()
    stop = AsyncMock()
    monkeypatch.setattr(agent_manager, "active", SimpleNamespace(task_id=task_id, stop=stop))
    response = client.post(f"/api/v1/agent/tasks/{task_id}/actions", json={"action": "complete"})
    assert response.status_code == 200 and response.json()["stage"] == "completed"
    stop.assert_awaited_once()
    agent_manager.active = None


def test_manual_completion_does_not_claim_stopped_when_interrupt_failed(
    project, db, client, monkeypatch
):
    task_id = project[1]
    db.get(TaskSession, task_id).runtime_status = "running"
    db.commit()
    monkeypatch.setattr(
        agent_manager,
        "active",
        SimpleNamespace(task_id=task_id, stop=AsyncMock(side_effect=RuntimeError("连接中断"))),
    )
    response = client.post(f"/api/v1/agent/tasks/{task_id}/actions", json={"action": "complete"})
    assert response.status_code == 409 and "尚未确认停止" in response.json()["detail"]
    db.expire_all()
    assert db.get(TaskSession, task_id).stage != "completed"
    agent_manager.active = None


def inspection_result(ctx, decision="continue", name="test2"):
    binding = ctx["repositories"][0]
    return {
        "completed": True,
        "decision": decision,
        "evidence": "已按需求核对实际任务详情返回结果",
        "checks": ["实际接口返回的 reward_desc 与需求逐项一致"],
        "targets": [
            {
                "name": name,
                "repo": binding["repo"],
                "env_num": ctx["env_num"],
                "branch": binding["branch"],
                "sha": binding["base_sha"],
                "service": "backend_2",
                "evidence": "实际接口与运行服务已核对",
            }
        ],
    }


async def test_environment_label_accepts_legacy_service_suffix_but_not_other_environments(
    project, clickup
):
    ctx = await context(project, clickup)
    result = inspection_result(ctx, name="test2 后端 Web")
    assert workflow.validate_result(ctx, result)
    assert result["targets"][0]["name"] == "test2"
    for name in ["test20", "test2 和 test4", "test4 后端 Web"]:
        with pytest.raises(workflow.WorkflowBlocked, match="环境标识"):
            workflow.validate_result(ctx, inspection_result(ctx, name=name))
    schema = workflow.workflow_schema({"properties": {}, "required": []})
    assert "decision" in schema["properties"]["workflow"]["required"]
    assert (
        "test2 后端 Web"
        not in schema["properties"]["workflow"]["properties"]["targets"]["items"]["properties"][
            "name"
        ]["enum"]
    )


@pytest.mark.parametrize("phase", ["inspect", "repair"])
async def test_confirmed_no_issue_completes_without_fix_deployment_or_writeback(
    project, clickup, db, phase
):
    ctx = await context(project, clickup)
    if phase == "repair":
        workflow.prepare_workspace(project[1], ctx)
    ctx["phase"] = phase
    workflow.save_state(db, project[1], ctx)
    db.add(
        SessionEvent(
            task_id=project[1],
            kind="user",
            state="queued",
            content="自动继续",
            data_json='{"workflow_continuation":true}',
        )
    )
    db.commit()
    assert workflow.finish_step(
        project[1], inspection_result(ctx, "no_issue"), "已确认没有问题"
    ) == ("completed", "idle")
    db.expire_all()
    task = db.get(Task, project[1])
    assert task.status == "completed" and task.completed_at
    assert db.get(TaskSession, task.id).stage == "completed"
    assert workflow.state(db, task.id)["resolution"] == "no_issue"
    assert not db.scalar(select(SessionEvent).where(SessionEvent.state == "queued"))
    if phase == "inspect":
        assert not list((project[0] / "worktrees").iterdir())
        assert workflow.cleanup(task.id)["cleaned_at"]


async def test_inconclusive_diagnosis_never_autocompletes_and_no_issue_needs_checks(
    project, clickup, db
):
    ctx = await context(project, clickup)
    workflow.save_state(db, project[1], ctx)
    result = inspection_result(ctx, "needs_input")
    assert workflow.finish_step(project[1], result, "已有代码但尚未验证实际行为") == (
        "needs_input",
        "idle",
    )
    db.expire_all()
    assert db.get(Task, project[1]).status != "completed"
    result = inspection_result(ctx, "no_issue")
    result["checks"] = []
    with pytest.raises(workflow.WorkflowBlocked, match="实际检查结果"):
        workflow.validate_result(ctx, result)


async def delivery_context(project, clickup, admin_changed=False):
    ctx = await context(project, clickup)
    workflow.prepare_workspace(project[1], ctx)
    targets = []
    for binding in ctx["repositories"]:
        tree = Path(binding["worktree"])
        target = {
            "name": "test2",
            "repo": binding["repo"],
            "env_num": 1,
            "branch": "deployment",
            "sha": binding["base_sha"],
            "service": "nginx" if binding["repo"] == "admin_ui" else "web",
            "evidence": "remote readback",
        }
        targets.append(target)
        if binding["repo"] == "backend" or admin_changed:
            (tree / "file.txt").write_text("fixed\n")
            run_git(tree, "commit", "-qam", "fix")
        binding["fix_sha"] = run_git(tree, "rev-parse", "HEAD")
    ctx.update(phase="deliver", targets=targets)
    deployed = copy.deepcopy(targets)
    for t, binding in zip(deployed, ctx["repositories"], strict=True):
        t["sha"] = binding["fix_sha"]
    return ctx, {
        "completed": True,
        "evidence": "deployed",
        "targets": deployed,
        "checks": ["RUNNING"],
    }


async def test_backend_delivery_can_omit_unchanged_admin_but_cannot_expand_services(
    project, clickup
):
    ctx, result = await delivery_context(project, clickup)
    assert workflow.validate_result(ctx, result)
    result["targets"] = result["targets"][:1]
    assert workflow.validate_result(ctx, result)
    assert ctx["frontend_verification_required"] is False
    result["targets"][0]["service"] = "new-worker"
    with pytest.raises(workflow.WorkflowBlocked, match="部署服务范围不一致"):
        workflow.validate_result(ctx, result)


async def test_changed_admin_and_all_changed_repo_services_are_required(project, clickup):
    ctx, result = await delivery_context(project, clickup, admin_changed=True)
    assert workflow.validate_result(ctx, result)
    assert ctx["frontend_verification_required"] is True
    result["targets"] = result["targets"][:1]
    with pytest.raises(workflow.WorkflowBlocked, match="nginx"):
        workflow.validate_result(ctx, result)
    ctx["targets"].append({**ctx["targets"][0], "service": "worker"})
    with pytest.raises(workflow.WorkflowBlocked, match="worker"):
        workflow.validate_result(ctx, result)


async def test_unchanged_admin_drift_and_duplicate_targets_rejected(project, clickup):
    ctx, result = await delivery_context(project, clickup)
    result["targets"][1]["sha"] = "f" * 40
    with pytest.raises(workflow.WorkflowBlocked, match="无改动仓库"):
        workflow.validate_result(ctx, result)
    result["targets"] = [result["targets"][0]] * 2
    with pytest.raises(workflow.WorkflowBlocked, match="重复目标"):
        workflow.validate_result(ctx, result)


async def test_real_merge_preserves_deployment_branch_and_freezes_verification(project, clickup):
    ctx, result = await delivery_context(project, clickup, admin_changed=True)
    binding = ctx["repositories"][0]
    repo = Path(binding["repository"])
    run_git(repo, "checkout", "-b", "deployment", binding["base_sha"])
    (repo / "unrelated.txt").write_text("existing deployment\n")
    run_git(repo, "add", "unrelated.txt")
    run_git(repo, "commit", "-qm", "existing deployment")
    ctx["targets"][0]["sha"] = run_git(repo, "rev-parse", "HEAD")
    run_git(repo, "merge", binding["fix_sha"], "--no-edit")
    target = result["targets"][0]
    target["sha"] = run_git(repo, "rev-parse", "HEAD")
    target["commit_parents"] = run_git(repo, "show", "-s", "--format=%P", "HEAD").split()
    assert workflow.validate_result(ctx, result)
    assert (repo / "unrelated.txt").read_text() == "existing deployment\n"
    ctx["steps"].append(
        {"phase": "deliver", "completed": True, "targets": copy.deepcopy(result["targets"])}
    )
    ctx["phase"] = "verify"
    assert workflow.validate_result(ctx, result)
    target["sha"] = binding["fix_sha"]
    with pytest.raises(workflow.WorkflowBlocked, match="成功部署记录"):
        workflow.validate_result(ctx, result)


@pytest.mark.parametrize("proof", [None, [], ["f" * 40, "e" * 40], ["short"], "invalid"])
async def test_merge_without_matching_parent_evidence_is_blocked(project, clickup, proof):
    ctx, result = await delivery_context(project, clickup)
    target = result["targets"][0]
    target["sha"] = "d" * 40
    if proof is not None:
        target["commit_parents"] = proof
    with pytest.raises(workflow.WorkflowBlocked, match="commit_parents"):
        workflow.validate_result(ctx, result)


async def test_empty_admin_commit_does_not_require_frontend_verification(project, clickup):
    ctx, result = await delivery_context(project, clickup)
    admin = ctx["repositories"][1]
    run_git(admin["worktree"], "commit", "--allow-empty", "-qm", "empty")
    admin["fix_sha"] = run_git(admin["worktree"], "rev-parse", "HEAD")
    assert workflow.changed_repositories(ctx) == {"backend"}
    assert workflow.validate_result(ctx, result)
    assert ctx["frontend_verification_required"] is False


@pytest.mark.parametrize("admin_changed,next_phase", [(False, "report"), (True, "verify")])
async def test_deployment_routes_by_actual_changes(project, clickup, db, admin_changed, next_phase):
    ctx, result = await delivery_context(project, clickup, admin_changed)
    workflow.save_state(db, project[1], ctx)
    assert workflow.finish_step(project[1], result, "deployed") == ("executing", "queued")
    db.expire_all()
    assert workflow.state(db, project[1])["phase"] == next_phase
    queued = db.scalars(select(SessionEvent).where(SessionEvent.state == "queued")).all()
    assert len(queued) == 1
    assert workflow.LABELS[next_phase] in queued[0].content


async def test_failed_admin_verification_cannot_report(project, clickup, db):
    ctx, result = await delivery_context(project, clickup, True)
    ctx["steps"] = [{"phase": "deliver", "completed": True, "targets": result["targets"]}]
    ctx["phase"] = "verify"
    workflow.save_state(db, project[1], ctx)
    result["completed"] = False
    assert workflow.finish_step(project[1], result, "page failed") == ("needs_input", "idle")
    db.expire_all()
    assert workflow.state(db, project[1])["phase"] == "verify"
    assert not db.scalar(select(SessionEvent).where(SessionEvent.state == "queued"))


async def test_report_completion_updates_board_and_task_status(project, clickup, db):
    ctx, _ = await delivery_context(project, clickup)
    ctx["phase"] = "report"
    workflow.save_state(db, project[1], ctx)
    assert workflow.finish_step(
        project[1],
        {"completed": True, "evidence": "ClickUp readback", "checks": ["resolved"]},
        "done",
    ) == ("completed", "idle")
    db.expire_all()
    assert workflow.state(db, project[1])["phase"] == "done"
    assert db.get(TaskSession, project[1]).stage == "completed"
    assert db.get(Task, project[1]).status == "completed"
    assert db.get(Task, project[1]).completed_at is not None


async def test_recovery_can_advance_without_replaying_or_queuing(project, clickup, db):
    ctx, result = await delivery_context(project, clickup)
    workflow.save_state(db, project[1], ctx)
    assert workflow.finish_step(project[1], result, "recovered", enqueue_next=False) == (
        "needs_input",
        "idle",
    )
    db.expire_all()
    assert workflow.state(db, project[1])["phase"] == "report"
    assert not db.scalar(select(SessionEvent).where(SessionEvent.state == "queued"))


async def test_admin_only_changes_still_require_frontend_verification(project, clickup, db):
    ctx, result = await delivery_context(project, clickup, True)
    backend = ctx["repositories"][0]
    backend["fix_sha"] = backend["base_sha"]
    result["targets"] = result["targets"][1:]
    workflow.save_state(db, project[1], ctx)
    workflow.finish_step(project[1], result, "Admin deployed")
    db.expire_all()
    assert workflow.state(db, project[1])["phase"] == "verify"
    assert workflow.state(db, project[1])["frontend_verification_required"] is True
