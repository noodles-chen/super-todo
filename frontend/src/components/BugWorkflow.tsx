import { FormEvent, useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { agentApi, AgentTask, busy } from "../agent";
import { workflowPhases } from "./WorkflowBadge";

export function BugWorkflowSettings() {
  const query = useQuery({ queryKey: ["bug-workflow-settings"], queryFn: agentApi.workflowSettings });
  const client = useQueryClient();
  const [root, setRoot] = useState("");
  const [enabled, setEnabled] = useState(false);
  const [environments, setEnvironments] = useState<string[]>([]);
  const [notice, setNotice] = useState("");
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    if (query.data) {
      setRoot(query.data.root); setEnabled(query.data.enabled);
      setEnvironments(query.data.allowed_environments);
    }
  }, [query.data]);
  async function save(e: FormEvent) {
    e.preventDefault(); setSaving(true); setNotice("");
    try {
      await agentApi.saveWorkflowSettings({ root, enabled, allowed_environments: environments });
      await client.invalidateQueries({ queryKey: ["bug-workflow-settings"] });
      setNotice("工作流设置已保存");
    } catch (e) { setNotice((e as Error).message); }
    finally { setSaving(false); }
  }
  return <form className="runtime-settings bug-workflow-settings" onSubmit={save}>
    <h2>ClickUp 缺陷修复</h2>
    <p>关联需求、匹配分支，在专用工作目录修复并交付到测试环境。</p>
    <label className="workflow-toggle"><input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} />启用自动工作流</label>
    <label className="a-field">专用仓库目录<input value={root} onChange={e => setRoot(e.target.value)} placeholder="/path/to/workspace" /></label>
    <label className="a-field">允许部署的测试环境</label>
    <div className="workflow-environments">{Array.from({ length: 8 }, (_, i) => `test${i + 1}`).map(name => <label key={name}>
      <input type="checkbox" checked={environments.includes(name)} onChange={e => setEnvironments(e.target.checked ? [...environments, name] : environments.filter(x => x !== name))} />{name}
    </label>)}</div>
    <p className="workflow-hint">启用后授权缺陷修复、测试、代码审查、提交与普通推送、绑定测试环境部署及 ClickUp 回写。仅后端修改以部署核验通过为准；包含 Admin 修改时增加前端验证。已有暂停任务不会自动启动。</p>
    {query.isError && <p role="alert">{query.error.message}</p>}
    <footer><span role="status">{notice}</span><button className="a-button primary" disabled={saving || !query.data}>{saving ? "保存中…" : "保存工作流"}</button></footer>
  </form>;
}

export function BugWorkflowPanel({ task }: { task: AgentTask }) {
  const client = useQueryClient();
  const ctx = task.workflow || {};
  const [editing, setEditing] = useState(false);
  const [requirement, setRequirement] = useState("");
  const [environment, setEnvironment] = useState("");
  const [backend, setBackend] = useState("");
  const [admin, setAdmin] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  if (!task.bug_workflow_available && !ctx.kind) return null;
  const locked = busy(task) || (!!ctx.phase && !["inspect", "done"].includes(ctx.phase));
  async function resolve() {
    setLoading(true); setError("");
    try {
      const branches: Record<string, string> = {};
      if (backend.trim()) branches.backend = backend.trim() === "-" ? "" : backend.trim();
      if (admin.trim()) branches.admin_ui = admin.trim() === "-" ? "" : admin.trim();
      await agentApi.resolveWorkflow(task.id, {
        ...(requirement.trim() ? { requirement_id: requirement.trim() } : {}),
        ...(environment ? { environment } : {}), branches,
      });
      setEditing(false);
    } catch (e) { setError((e as Error).message); }
    finally {
      await client.invalidateQueries({ queryKey: ["agent-detail", task.id] });
      setLoading(false);
    }
  }
  return <section className="bug-workflow-panel" aria-label="缺陷执行信息">
    <div className="workflow-heading"><h3>缺陷执行信息</h3><button className="a-button quiet small" disabled={locked || loading} onClick={() => {
      setRequirement(ctx.requirement_id || ""); setEnvironment(ctx.environment || "");
      setBackend(ctx.repositories?.find(r => r.repo === "backend")?.branch || "");
      setAdmin(ctx.repositories?.find(r => r.repo === "admin_ui")?.branch || "");
      setEditing(!editing);
    }}>{editing ? "收起" : "调整"}</button></div>
    {!ctx.repositories?.length && <p>执行前先读取关联需求、产品文档和部署记录。</p>}
    {ctx.requirement_id && <a href={ctx.requirement_url} target="_blank" rel="noreferrer">{ctx.requirement_title || ctx.requirement_id}</a>}
    {ctx.environment && <p>目标 <strong>{ctx.environment}</strong> · 数据库 env={ctx.env_num}</p>}
    {ctx.environment_evidence?.[0] && <small>环境依据：{ctx.environment_evidence[0].text}</small>}
    {ctx.repositories?.map(r => <div className="workflow-repository" key={r.repo}>
      <strong>{r.repo}</strong><code>{r.branch}</code><small>基准 {r.base_sha.slice(0, 10)}{r.fix_sha && ` → 修复 ${r.fix_sha.slice(0, 10)}`}</small>
      {r.worktree && <small>{r.worktree}</small>}
    </div>)}
    {ctx.frontend_verification_required === false && <p className="workflow-hint">仅后端有修改，部署核验通过即满足交付条件，无需前端验证。</p>}
    {ctx.frontend_verification_required === true && <p className="workflow-hint">包含 Admin 修改，部署后需要前端验证。</p>}
    {ctx.repositories?.length ? <ol className="workflow-steps">{workflowPhases.filter(([phase]) => phase !== "verify" || ctx.frontend_verification_required !== false).map(([phase, label]) => {
      const last = ctx.steps?.filter(s => s.phase === phase).at(-1);
      const current = ctx.phase === phase && ctx.status !== "completed_manually";
      return <li key={phase} className={current ? "current" : ""}>
        <span>{last?.completed ? "✓" : current ? "●" : "○"} {label}</span>
        {last && <details><summary>{last.completed ? "查看证据" : "需要处理"}</summary><p>{last.evidence}</p>{last.checks.map((c, i) => <p key={i}>{c}</p>)}</details>}
      </li>;
    })}</ol> : null}
    {ctx.bug_closed && <p className="workflow-hint">缺陷已解决或关闭，不会重复启动修复。</p>}
    {ctx.resolution === "no_issue" && <p className="workflow-hint">已确认无问题，直接完成。未执行修复、部署或工单回写。</p>}
    {ctx.status === "completed_manually" && <p className="workflow-hint">已手动完成，后续自动步骤已停止。保留执行记录，未完成的验收或回写不影响本地完成状态。</p>}
    {ctx.phase && ["repair", "review", "deliver", "verify"].includes(ctx.phase) && <button className="a-button small" disabled={busy(task) || loading} onClick={async () => {
      setLoading(true); setError("");
      try { await agentApi.repairWorkflow(task.id); }
      catch (e) { setError((e as Error).message); }
      finally { await client.invalidateQueries({ queryKey: ["agent-detail", task.id] }); setLoading(false); }
    }}>返回修复</button>}
    {ctx.phase === "done" && !ctx.cleaned_at && <button className="a-button small" disabled={busy(task) || loading} onClick={async () => {
      setLoading(true); setError("");
      try { await agentApi.cleanupWorkflow(task.id); await client.invalidateQueries({ queryKey: ["agent-detail", task.id] }); }
      catch (e) { setError((e as Error).message); }
      finally { setLoading(false); }
    }}>清理已交付工作目录</button>}
    {ctx.cleaned_at && <p>工作目录已清理，提交与交付记录已保留。</p>}
    {(error || ctx.error) && <p className="a-error" role="alert">{error || ctx.error}</p>}
    {editing && <div className="workflow-overrides">
      <label className="a-field">需求 ID<input value={requirement} onChange={e => setRequirement(e.target.value)} placeholder="留空自动关联" /></label>
      <label className="a-field">测试环境<select value={environment} onChange={e => setEnvironment(e.target.value)}><option value="">从需求评论识别</option>{Array.from({length: 8}, (_, i) => <option key={i}>test{i + 1}</option>)}</select></label>
      <label className="a-field">Backend 分支<input value={backend} onChange={e => setBackend(e.target.value)} placeholder="留空自动匹配，- 表示排除" /></label>
      <label className="a-field">Admin 分支<input value={admin} onChange={e => setAdmin(e.target.value)} placeholder="留空自动匹配，- 表示排除" /></label>
    </div>}
    <button className="a-button small" disabled={locked || loading} onClick={resolve}>{loading ? "正在读取需求与分支…" : "解析执行信息"}</button>
  </section>;
}
