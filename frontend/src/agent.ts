import { ApiError } from "./api";
import type { Task } from "./types";

export type Stage =
  | "collecting"
  | "executing"
  | "needs_input"
  | "review"
  | "completed";
export type Mode = "discuss" | "execute";
export interface AgentTask extends Task {
  stage: Stage;
  thread_id: string | null;
  workdir: string;
  model: string;
  reasoning_effort: string;
  runtime_status: string;
  summary: string;
  mode: Mode;
  workflow?: BugWorkflow;
  bug_workflow_available?: boolean;
}
export interface BugWorkflow {
  frontend_verification_required?: boolean;
  resolution?: string;
  kind?: string;
  phase?: string;
  status?: string;
  error?: string;
  root?: string;
  bug_closed?: boolean;
  cleaned_at?: string;
  requirement_id?: string;
  requirement_title?: string;
  requirement_url?: string;
  environment?: string;
  env_num?: number;
  repositories?: { repo: string; branch: string; base_sha: string; worktree?: string; fix_sha?: string }[];
  environment_evidence?: { comment_id: string; text: string; date: string }[];
  steps?: { phase: string; completed: boolean; evidence: string; checks: string[]; at: string }[];
}
export interface BugWorkflowSettings {
  enabled: boolean;
  root: string;
  allowed_environments: string[];
}
export interface SessionEvent {
  id: number;
  kind: string;
  content: string;
  state: string;
  turn_id: string | null;
  created_at: string;
  data: Record<string, any>;
}
export interface AgentSettings {
  default_workdir: string;
  directories: string[];
  available: boolean;
  busy: boolean;
}
export interface CodexModel {
  model: string;
  displayName: string;
  description: string;
  defaultReasoningEffort: string;
  supportedReasoningEfforts: { reasoningEffort: string; description: string }[];
}
export interface ModelCatalog {
  models: CodexModel[];
  default_model: string;
  default_reasoning_effort: string;
}
export const stages: {
  id: Stage;
  label: string;
  color: string;
  hint: string;
}[] = [
  {
    id: "collecting",
    label: "收集中",
    color: "#92959e",
    hint: "留住想法，准备好再开始",
  },
  {
    id: "executing",
    label: "执行中",
    color: "#bd9654",
    hint: "Codex 正在推进的工作",
  },
  {
    id: "needs_input",
    label: "需要你",
    color: "#d97b61",
    hint: "等待你的回答或决定",
  },
  {
    id: "review",
    label: "待验收",
    color: "#8c83c4",
    hint: "检查结果，完成最后一步",
  },
  {
    id: "completed",
    label: "已完成",
    color: "#659980",
    hint: "每一次完成，都值得留下",
  },
];
export const runtimeNames: Record<string, string> = {
  idle: "",
  queued: "等待执行资源",
  starting: "连接 Codex",
  running: "正在处理",
  waiting: "等待回答",
  stopping: "正在挂起",
  failed: "执行失败",
  interrupted: "执行已中断",
};
export const sourceNames: Record<string, string> = {
  clickup: "ClickUp",
  slack: "Slack",
  alpha123: "Alpha123",
};
export const busy = (task: AgentTask) =>
  ["queued", "starting", "running", "waiting", "stopping"].includes(
    task.runtime_status,
  );
export function navigate(path: string) {
  window.location.hash = path;
}
async function request<T>(
  path: string,
  method = "GET",
  body?: unknown,
): Promise<T> {
  const res = await fetch(`/api/v1/agent${path}`, {
    method,
    headers:
      body instanceof FormData ? {} : { "Content-Type": "application/json" },
    body:
      body instanceof FormData
        ? body
        : body === undefined
          ? undefined
          : JSON.stringify(body),
  });
  if (!res.ok) {
    const value = await res.json().catch(() => ({}));
    throw new ApiError(
      typeof value.detail === "string"
        ? value.detail
        : value.error?.message || "请求失败，请重试",
      res.status,
    );
  }
  return res.status === 204 ? (undefined as T) : res.json();
}
export const agentApi = {
  cleanupWorkflow: (id: number) => request<BugWorkflow>(`/tasks/${id}/workflow/cleanup`, "POST"),
  repairWorkflow: (id: number) => request<BugWorkflow>(`/tasks/${id}/workflow/repair`, "POST"),
  workflowSettings: () => request<BugWorkflowSettings>("/workflow/settings"),
  saveWorkflowSettings: (body: BugWorkflowSettings) => request<BugWorkflowSettings>("/workflow/settings", "PUT", body),
  resolveWorkflow: (id: number, body: { requirement_id?: string; environment?: string; branches?: Record<string, string> }) => request<BugWorkflow>(`/tasks/${id}/workflow/resolve`, "POST", body),
  models: () => request<ModelCatalog>("/models"),
  directories: (path: string) =>
    request<{
      path: string;
      parent: string | null;
      directories: { name: string; path: string }[];
    }>(`/directories?path=${encodeURIComponent(path)}`),
  tasks: () => request<AgentTask[]>("/tasks"),
  detail: (id: number) =>
    request<{ task: AgentTask; events: SessionEvent[] }>(`/tasks/${id}`),
  create: (body: {
    title: string;
    body: string;
    workdir: string;
    start: boolean;
  }, files: File[] = []) => {
    if (!files.length) return request<AgentTask>("/tasks", "POST", body);
    const form = new FormData();
    form.append("payload", JSON.stringify(body));
    files.forEach(file => form.append("files", file));
    return request<AgentTask>("/tasks/with-attachments", "POST", form);
  },
  edit: (id: number, body: unknown) =>
    request<AgentTask>(`/tasks/${id}`, "PATCH", body),
  action: (id: number, action: string) =>
    request<AgentTask>(`/tasks/${id}/actions`, "POST", { action }),
  send: (
    id: number,
    body: {
      content: string;
      client_id: string;
      mode: Mode;
      attachments: string[];
    },
  ) => request<SessionEvent>(`/tasks/${id}/messages`, "POST", body),
  answer: (
    id: number,
    eventId: number,
    answers: Record<string, string[]>,
    decision: string,
  ) =>
    request(`/tasks/${id}/requests/${eventId}`, "POST", { answers, decision }),
  upload: (id: number, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<{ name: string; label: string }>(
      `/tasks/${id}/attachments`,
      "POST",
      form,
    );
  },
  remove: (id: number) => request(`/tasks/${id}`, "DELETE"),
  settings: () => request<AgentSettings>("/settings"),
  saveSettings: (body: { default_workdir: string; directories: string[] }) =>
    request<AgentSettings>("/settings", "PUT", body),
};
