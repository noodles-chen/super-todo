import type { Integration, SortBy, Task, TaskPayload, WeixinSession } from "./types";

const API = "/api/v1";

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(`${API}${path}`, {
    headers: { "Content-Type": "application/json", ...options?.headers },
    ...options,
  });
  if (!response.ok) {
    let message = `请求失败 (${response.status})`;
    try {
      const payload = await response.json();
      message = payload.detail ?? payload.error?.message ?? message;
    } catch {
      // Keep the HTTP fallback.
    }
    throw new ApiError(message, response.status);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export const api = {
  listTasks: async (params: {
    q?: string;
    status?: string;
    scheduledOnly?: boolean;
    sortBy?: SortBy;
    order?: "asc" | "desc";
  } = {}) => {
    const search = new URLSearchParams();
    if (params.q) search.set("q", params.q);
    if (params.status) search.set("status", params.status);
    if (params.scheduledOnly) search.set("scheduled_only", "true");
    if (params.sortBy) search.set("sort_by", params.sortBy);
    if (params.order) search.set("order", params.order);
    return request<{ items: Task[]; total: number }>(`/tasks?${search}`);
  },
  createTask: (payload: TaskPayload) =>
    request<Task>("/tasks", { method: "POST", body: JSON.stringify(payload) }),
  updateTask: (id: number, payload: Partial<TaskPayload>) =>
    request<Task>(`/tasks/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteTask: (id: number) => request<void>(`/tasks/${id}`, { method: "DELETE" }),
  completeTask: (id: number) => request<Task>(`/tasks/${id}/complete`, { method: "POST" }),
  restoreTask: (id: number) => request<Task>(`/tasks/${id}/restore`, { method: "POST" }),
  snoozeTask: (id: number, minutes: number) =>
    request<Task>(`/tasks/${id}/snooze`, {
      method: "POST",
      body: JSON.stringify({ minutes }),
    }),
  getIngestToken: () => request<{ token: string }>("/settings/ingest-token"),
  regenerateIngestToken: () =>
    request<{ token: string }>("/settings/ingest-token/regenerate", { method: "POST" }),
  getNotificationStatus: () =>
    request<{
      ok: boolean;
      failed_count: number;
      latest_error: string | null;
      latest_task_id: number | null;
    }>("/settings/notification-status"),
  listIntegrations: () => request<Integration[]>("/integrations"),
  listWeixinSessions: () =>
    request<{ ok: boolean; sessions: WeixinSession[] }>("/integrations/weixin/sessions"),
  saveIntegration: (kind: "alpha123" | "clickup" | "slack" | "weixin", enabled: boolean, config: Record<string, unknown>) =>
    request<Integration>(`/integrations/${kind}`, {
      method: "PUT",
      body: JSON.stringify({ enabled, config }),
    }),
  testIntegration: (kind: "alpha123" | "clickup" | "slack" | "weixin", config: Record<string, unknown>) =>
    request<{ ok: boolean; identity: Record<string, unknown> }>(`/integrations/${kind}/test`, {
      method: "POST",
      body: JSON.stringify({ enabled: false, config }),
    }),
  syncClickUp: () =>
    request<{ ok: boolean; created: number }>("/integrations/clickup/sync", { method: "POST" }),
  syncAlpha123: () =>
    request<{ ok: boolean; created: number }>("/integrations/alpha123/sync", { method: "POST" }),
  sendLatestAlpha123ToWeixin: () =>
    request<{ ok: boolean; task_id: number; title: string; message_ids: Array<{ session_key: string; message_id: number | null }> }>(
      "/integrations/weixin/send-alpha123-test",
      { method: "POST" },
    ),
  syncSlack: () =>
    request<{
      ok: boolean;
      created: number;
      review_required: number;
      duplicates: number;
      ignored: number;
      scanned: number;
    }>("/integrations/slack/sync", { method: "POST" }),
  restoreBackup: (payload: unknown) =>
    request<{ ok: boolean; tasks: number }>("/backup/restore", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};

export const backupUrl = `${API}/backup/export`;
export const eventsUrl = `${API}/events`;
