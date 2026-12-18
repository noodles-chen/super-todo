export type TaskStatus = "todo" | "in_progress" | "completed";

export interface Task {
  id: number;
  title: string;
  body: string;
  status: TaskStatus;
  position: number;
  start_at: string | null;
  due_at: string | null;
  all_day: boolean;
  reminder_at: string | null;
  reminder_fired_at: string | null;
  notification_error: string | null;
  completed_at: string | null;
  review_required: boolean;
  source_type: string | null;
  external_url: string | null;
  clickup_task_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface TaskPayload {
  title: string;
  body: string;
  status: TaskStatus;
  start_at: string | null;
  due_at: string | null;
  all_day: boolean;
  reminder_at: string | null;
  review_required?: boolean;
}

export interface Integration {
  kind: "alpha123" | "clickup" | "slack" | "weixin";
  enabled: boolean;
  config: Record<string, unknown>;
  last_sync_at: string | null;
  last_error: string | null;
  updated_at: string;
}

export interface WeixinSession {
  session_key: string;
  remark: string;
  connected: boolean;
  can_send: boolean;
  send_url: string;
  last_inbound_at: string | null;
  updated_at: string;
}

export type SortBy = "manual" | "created" | "status";
