import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight, GitBranch } from "lucide-react";
import { agentApi } from "../agent";
import { BugWorkflowSettings } from "../components/BugWorkflow";
import { CreatedTime, workflowPhases, workflowStage } from "../components/WorkflowBadge";

export function WorkflowsPage() {
  const tasks = useQuery({ queryKey: ["agent-tasks"], queryFn: agentApi.tasks });
  const settings = useQuery({ queryKey: ["bug-workflow-settings"], queryFn: agentApi.workflowSettings });
  const managed = (tasks.data || []).filter(task => task.workflow?.kind === "clickup_bug");
  return <div className="agent-settings workflows-page">
    <header><div className="page-eyebrow">WORKFLOWS</div><h1>工作流</h1><p>查看自动处理流程，跟踪每张工单的执行进度。</p></header>
    <section className="workflow-overview" aria-label="ClickUp 缺陷工作流">
      <div className="workflow-overview-heading"><GitBranch size={22} /><h2>ClickUp 缺陷修复</h2>
        <span className={`connection-badge ${settings.data?.enabled ? "ready" : ""}`}>{settings.isPending ? "加载中" : settings.isError ? "状态不可用" : settings.data?.enabled ? "已启用" : "已停用"}</span>
      </div>
      <p>读取关联需求和部署记录，匹配仓库分支，再修复、审查并交付到测试环境。</p>
      <ol className="workflow-flow">{workflowPhases.map(([id, label], index) => <li key={id}><span>{index + 1}</span>{label}</li>)}</ol>
      <p className="workflow-hint">仅后端有修改：部署核验通过即满足交付条件。包含 Admin 修改：部署后增加前端验证。验证范围按实际代码差异确定。</p>
      <p className="workflow-hint">每步保留执行证据。你可以随时手动标记完成，停止后续步骤；验收和回写不作为手动完成的前提。</p>
    </section>
    <section className="workflow-task-section" aria-label="工作流接管工单">
      <h2>接管工单 <small>{managed.length}</small></h2>
      {tasks.isPending ? <p>正在读取工单…</p> : tasks.isError ? <p role="alert">无法读取工单，请刷新重试。</p> : managed.length ?
        <div className="workflow-task-list">{managed.map(task => <a key={task.id} href={`#/tasks/${task.id}`}>
          <GitBranch size={16} /><div><strong>{task.title}</strong><small>{task.clickup_task_id || `ST-${task.id}`} · {task.workflow?.environment || "环境待确认"}</small><CreatedTime value={task.created_at} /></div>
          <span className="workflow-task-stage">{workflowStage(task)}{task.workflow?.status === "blocked" && " · 需要处理"}</span><ArrowUpRight size={15} />
        </a>)}</div> : <p className="workflow-hint">暂无接管工单。新的 ClickUp Bug 开始执行后会显示在这里。</p>}
    </section>
    <details className="workflow-config"><summary>工作流配置</summary><BugWorkflowSettings /></details>
  </div>;
}
