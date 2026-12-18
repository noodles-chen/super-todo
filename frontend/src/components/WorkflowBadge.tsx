import { GitBranch } from "lucide-react";
import { AgentTask } from "../agent";

export const workflowPhases = [
  ["inspect", "核对部署现场"], ["repair", "修复与测试"], ["review", "代码审查"],
  ["deliver", "集成与部署"], ["verify", "前端验证"], ["report", "回写工单"],
];

export function workflowStage(task: AgentTask) {
  if (task.workflow?.resolution === "no_issue") return "确认无问题，已完成";
  if (task.workflow?.status === "completed_manually") return "已手动完成";
  if (task.workflow?.bug_closed && task.workflow.phase !== "done") return "已解决，保留记录";
  if (task.workflow?.phase === "done") return "已交付";
  return workflowPhases.find(([phase]) => phase === task.workflow?.phase)?.[1] || "等待解析";
}

export function WorkflowBadge({ task }: { task: AgentTask }) {
  if (task.workflow?.kind !== "clickup_bug") return null;
  return <a className="workflow-badge" href="#/workflows"
    aria-label={`ClickUp 缺陷工作流 · ${workflowStage(task)}`}
    title={`ClickUp 缺陷工作流 · ${workflowStage(task)}`}
    onPointerDown={e => e.stopPropagation()} onKeyDown={e => e.stopPropagation()}
    onClick={e => e.stopPropagation()}>
    <GitBranch size={12} /><span>工作流</span>
  </a>;
}

export function CreatedTime({ value }: { value: string }) {
  const date = new Date(value);
  const label = date.toLocaleString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
  return <time className="task-created-time" dateTime={value} title={`创建时间：${label}`}>创建于 {label}</time>;
}
