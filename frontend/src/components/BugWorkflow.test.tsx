import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, expect, it, vi } from "vitest";
import { agentApi, AgentTask } from "../agent";
import { BugWorkflowPanel } from "./BugWorkflow";

vi.mock("../agent", async (original) => ({
  ...(await original<typeof import("../agent")>()),
  agentApi: { resolveWorkflow: vi.fn(), repairWorkflow: vi.fn(), cleanupWorkflow: vi.fn() },
}));

const task: AgentTask = {
  id: 103, title: "缺陷", body: "", mode: "execute", stage: "needs_input",
  thread_id: null, workdir: "", model: "", reasoning_effort: "", summary: "",
  created_at: "2026-09-07T00:00:00Z", runtime_status: "idle", bug_workflow_available: true,
  status: "todo", position: 0, start_at: null, due_at: null,
  all_day: false, reminder_at: null, reminder_fired_at: null, notification_error: null,
  completed_at: null, review_required: false, source_type: "clickup", external_url: null,
  updated_at: "2026-09-07T00:00:00Z",
  workflow: { kind: "clickup_bug", phase: "verify", environment: "test2", env_num: 1,
    requirement_id: "demo-task", requirement_title: "示例功能",
    repositories: [{ repo: "backend", branch: "feature/sample", base_sha: "a".repeat(40) }],
    steps: [],
  },
};

function mount(value: AgentTask) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><BugWorkflowPanel task={value} /></QueryClientProvider>);
}

beforeEach(() => vi.clearAllMocks());

it("keeps bindings locked after repair and lets an idle failed verification return to repair", async () => {
  mount(task);
  expect(screen.getByRole("button", { name: "调整" })).toBeDisabled();
  expect(screen.getByText("test2")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "返回修复" }));
  await waitFor(() => expect(agentApi.repairWorkflow).toHaveBeenCalledWith(103));
  expect(agentApi.resolveWorkflow).not.toHaveBeenCalled();
});

it("does not permit cleanup or rebinding during an active task", () => {
  mount({ ...task, runtime_status: "running", workflow: { ...task.workflow, phase: "done" } });
  expect(screen.getByRole("button", { name: "调整" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "清理已交付工作目录" })).toBeDisabled();
});

it("does not show a bug workflow on unrelated tasks", () => {
  mount({ ...task, workflow: undefined, bug_workflow_available: false });
  expect(screen.queryByRole("region", { name: "缺陷执行信息" })).not.toBeInTheDocument();
});


it("omits frontend verification when only backend changed", () => {
  mount({ ...task, workflow: { ...task.workflow, phase: "report", frontend_verification_required: false } });
  expect(screen.getByText(/仅后端有修改/)).toBeInTheDocument();
  expect(screen.queryByText(/○ 前端验证/)).not.toBeInTheDocument();
  expect(screen.getByText(/● 回写工单/)).toBeInTheDocument();
});

it("requires frontend verification for Admin changes", () => {
  mount({ ...task, workflow: { ...task.workflow, frontend_verification_required: true } });
  expect(screen.getByText(/包含 Admin 修改/)).toBeInTheDocument();
  expect(screen.getByText(/● 前端验证/)).toBeInTheDocument();
});
