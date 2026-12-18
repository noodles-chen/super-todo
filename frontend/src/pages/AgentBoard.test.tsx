import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TaskDetail } from "./TaskDetail";
import { Workspace } from "./Workspace";
import { WorkflowsPage } from "./WorkflowsPage";
import { agentApi, AgentTask, SessionEvent } from "../agent";
vi.mock("../agent", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../agent")>()),
  agentApi: {
    detail: vi.fn(),
    tasks: vi.fn(),
    settings: vi.fn(),
    send: vi.fn(),
    create: vi.fn(),
    answer: vi.fn(),
    edit: vi.fn(),
    models: vi.fn(),
    directories: vi.fn(),
    action: vi.fn(),
    workflowSettings: vi.fn(),
  },
}));
const task = {
  id: 7,
  title: "一段持续的对话",
  body: "这是完整任务正文\n\n第二段详细验收条件。",
  stage: "collecting",
  runtime_status: "idle",
  mode: "discuss",
  workdir: "",
  model: "",
  reasoning_effort: "",
  thread_id: null,
  summary: "",
  created_at: "2026-09-07T00:00:00Z",
} as AgentTask;
function mount(component: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>{component}</QueryClientProvider>,
  );
}
beforeEach(() => {
  vi.clearAllMocks();
  const storage = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, String(value)),
    removeItem: (key: string) => storage.delete(key),
    clear: () => storage.clear(),
  });
  vi.stubGlobal(
    "EventSource",
    class {
      addEventListener() {}
      close() {}
    },
  );
  HTMLElement.prototype.scrollTo = vi.fn();
  vi.mocked(agentApi.detail).mockResolvedValue({ task, events: [] });
  vi.mocked(agentApi.settings).mockResolvedValue({
    available: true,
    busy: false,
    default_workdir: "",
    directories: [],
  });
  vi.mocked(agentApi.tasks).mockResolvedValue([task]);
  vi.mocked(agentApi.action).mockResolvedValue(task);
  vi.mocked(agentApi.workflowSettings).mockResolvedValue({ enabled: true, root: "/dedicated", allowed_environments: ["test2"] });
  vi.mocked(agentApi.models).mockResolvedValue({
    default_model: "demo-model",
    default_reasoning_effort: "high",
    models: [
      {
        model: "demo-model",
        displayName: "demo-model",
        description: "",
        defaultReasoningEffort: "medium",
        supportedReasoningEfforts: [
          { reasoningEffort: "medium", description: "" },
          { reasoningEffort: "high", description: "" },
        ],
      },
    ],
  });
  vi.mocked(agentApi.directories).mockResolvedValue({
    path: "/tmp",
    parent: "/",
    directories: [{ name: "project", path: "/tmp/project" }],
  });
});
describe("Agent task conversation", () => {
  it("sends on Enter but preserves Shift+Enter and IME confirmation", async () => {
    vi.mocked(agentApi.send).mockResolvedValue({} as SessionEvent);
    mount(<TaskDetail id={7} />);
    const composer = await screen.findByRole("textbox", {
      name: "和 Codex 沟通",
    });
    fireEvent.change(composer, { target: { value: "中文消息" } });
    fireEvent.keyDown(composer, { key: "Enter", shiftKey: true });
    fireEvent.keyDown(composer, { key: "Enter", isComposing: true });
    fireEvent.keyDown(composer, { key: "Enter", keyCode: 229 });
    fireEvent.keyDown(composer, { key: "Enter", repeat: true });
    expect(agentApi.send).not.toHaveBeenCalled();
    fireEvent.keyDown(composer, { key: "Enter" });
    await waitFor(() => expect(agentApi.send).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(composer).toHaveValue(""));
  });
  it("persists model and reasoning choice", async () => {
    vi.mocked(agentApi.edit).mockResolvedValue(task);
    mount(<TaskDetail id={7} />);
    fireEvent.click(await screen.findByRole("button", { name: "选择模型" }));
    fireEvent.click(await screen.findByRole("button", { name: "中" }));
    await waitFor(() =>
      expect(agentApi.edit).toHaveBeenCalledWith(7, {
        model: "demo-model",
        reasoning_effort: "medium",
      }),
    );
  });
  it("browses and persists a directory for an existing idle conversation", async () => {
    vi.mocked(agentApi.edit).mockResolvedValue(task);
    vi.mocked(agentApi.detail).mockResolvedValue({
      task: { ...task, thread_id: "existing" },
      events: [],
    });
    mount(<TaskDetail id={7} />);
    fireEvent.click(
      await screen.findByRole("button", { name: "选择工作目录" }),
    );
    fireEvent.click(await screen.findByRole("button", { name: "project" }));
    fireEvent.click(screen.getByRole("button", { name: "使用此目录" }));
    await waitFor(() =>
      expect(agentApi.edit).toHaveBeenCalledWith(7, {
        workdir: "/tmp/project",
      }),
    );
  });
  it("shows full task description by default", async () => {
    mount(<TaskDetail id={7} />);
    expect(await screen.findByText("第二段详细验收条件。")).toBeVisible();
    expect(screen.getByText("任务说明").closest("details")).toHaveAttribute(
      "open",
    );
    expect(screen.getByRole("combobox", { name: "沟通模式" })).toHaveValue(
      "discuss",
    );
  });
  it("keeps a failed-send draft and reuses its idempotency key", async () => {
    vi.mocked(agentApi.send).mockRejectedValue(new Error("网络中断"));
    mount(<TaskDetail id={7} />);
    const composer = await screen.findByRole("textbox", {
      name: "和 Codex 沟通",
    });
    fireEvent.change(composer, { target: { value: "保留这段补充" } });
    fireEvent.click(screen.getByRole("button", { name: "发送消息" }));
    await screen.findByRole("alert");
    expect(composer).toHaveValue("保留这段补充");
    const first = vi.mocked(agentApi.send).mock.calls[0][1].client_id;
    fireEvent.click(screen.getByRole("button", { name: "发送消息" }));
    await waitFor(() => expect(agentApi.send).toHaveBeenCalledTimes(2));
    expect(vi.mocked(agentApi.send).mock.calls[1][1].client_id).toBe(first);
    expect(localStorage.getItem("task-draft:7")).toBe("保留这段补充");
  });
  it("restores a draft when returning to the task", async () => {
    localStorage.setItem("task-draft:7", "尚未发送");
    mount(<TaskDetail id={7} />);
    expect(
      await screen.findByRole("textbox", { name: "和 Codex 沟通" }),
    ).toHaveValue("尚未发送");
  });
  it("answers native questions and prevents sending around a pending request", async () => {
    const event = {
      id: 1,
      kind: "request",
      turn_id: null,
      state: "pending",
      content: "请确定范围",
      created_at: "2026-09-07T00:00:00Z",
      data: {
        params: {
          questions: [
            {
              id: "scope",
              question: "在哪个目录？",
              options: [{ label: "当前目录", description: "继续当前任务" }],
            },
          ],
        },
      },
    } as SessionEvent;
    vi.mocked(agentApi.detail).mockResolvedValue({
      task: { ...task, stage: "needs_input", runtime_status: "waiting" },
      events: [event],
    });
    mount(<TaskDetail id={7} />);
    await screen.findByText("在哪个目录？");
    fireEvent.change(screen.getByRole("textbox", { name: "和 Codex 沟通" }), {
      target: { value: "绕过问题" },
    });
    expect(screen.getByRole("button", { name: "发送并执行" })).toBeDisabled();
    fireEvent.click(
      screen.getByRole("button", { name: "当前目录 继续当前任务" }),
    );
    fireEvent.click(screen.getByRole("button", { name: "回答并继续" }));
    await waitFor(() =>
      expect(agentApi.answer).toHaveBeenCalledWith(
        7,
        1,
        { scope: ["当前目录"] },
        "accept",
      ),
    );
  });
});
describe("Agent board", () => {
  it("shows creation time, workflow membership and direct completion without navigating", async () => {
    vi.mocked(agentApi.tasks).mockResolvedValue([{ ...task, runtime_status: "running", workflow: {kind: "clickup_bug", phase: "repair"} }]);
    window.location.hash = "#/";
    mount(<Workspace search="" />);
    const complete = await screen.findByRole("button", {name: "标记完成"});
    expect(complete).toBeEnabled();
    expect(screen.getByText(/创建于/)).toBeVisible();
    expect(screen.getByRole("link", { name: /ClickUp 缺陷工作流/ })).toHaveAttribute("href", "#/workflows");
    fireEvent.pointerDown(complete);
    fireEvent.click(complete);
    await waitFor(() => expect(agentApi.action).toHaveBeenCalledWith(7, "complete"));
    expect(window.location.hash).toBe("#/");
  });
  it("starts from the card and shows failures without opening the task", async () => {
    vi.mocked(agentApi.action).mockRejectedValueOnce(new Error("暂时无法启动"));
    mount(<Workspace search="" />);
    fireEvent.click(await screen.findByRole("button", {name: "开始执行"}));
    expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法启动");
    expect(agentApi.action).toHaveBeenCalledWith(7, "start");
  });
  it("shows the workflow steps and only managed tasks on the workflow page", async () => {
    vi.mocked(agentApi.tasks).mockResolvedValue([task, {...task, id: 103, title: "接管的 Bug", workflow: {kind: "clickup_bug", phase: "repair"}}]);
    mount(<WorkflowsPage />);
    expect(await screen.findByText("接管的 Bug")).toBeVisible();
    expect(screen.queryByText(task.title)).not.toBeInTheDocument();
    expect(screen.getByText("已启用")).toBeVisible();
    expect(screen.getByText("集成与部署")).toBeVisible();
  });
  it("renders five fixed columns and filters tasks", async () => {
    mount(<Workspace search="不存在的关键词" />);
    await screen.findByRole("heading", { name: "收集中" });
    for (const label of ["执行中", "需要你", "待验收", "已完成"])
      expect(screen.getByRole("heading", { name: label })).toBeVisible();
    expect(screen.queryByText(task.title)).not.toBeInTheDocument();
  });
  it("collects an idea without automatically executing it", async () => {
    mount(<Workspace search="" />);
    await screen.findByRole("heading", { name: "收集中" });
    fireEvent.click(screen.getByRole("button", { name: "添加收集任务" }));
    expect(screen.getByRole("checkbox")).not.toBeChecked();
    expect(screen.getByRole("button", { name: "收集任务" })).toBeDisabled();
  });
});

it("shows detail creation time without a reminder field and permits manual completion while running", async () => {
  vi.mocked(agentApi.detail).mockResolvedValue({task: {...task, runtime_status: "running", stage: "executing"}, events: []});
  mount(<TaskDetail id={7} />);
  expect(await screen.findByText(/创建于/)).toBeVisible();
  expect(screen.queryByLabelText("任务提醒时间")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", {name: "标记完成"}));
  await waitFor(() => expect(agentApi.action).toHaveBeenCalledWith(7, "complete"));
});

describe("New task attachments", () => {
  beforeEach(() => {
    URL.createObjectURL = vi.fn(() => "blob:task-image");
    URL.revokeObjectURL = vi.fn();
    vi.mocked(agentApi.create).mockResolvedValue(task);
  });
  it("pastes and submits an image with the task", async () => {
    mount(<Workspace search="" />);
    fireEvent.click(await screen.findByRole("button", { name: "新建任务" }));
    const file = new File(["image"], "clipboard.png", { type: "image/png" });
    fireEvent.change(screen.getByRole("textbox", { name: "任务标题" }), { target: { value: "带图片任务" } });
    fireEvent.paste(screen.getByRole("textbox", { name: "任务说明" }), { clipboardData: { files: [file] } });
    expect(screen.getByAltText("clipboard.png")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "创建并执行" }));
    await waitFor(() => expect(agentApi.create).toHaveBeenCalledWith(expect.objectContaining({ title: "带图片任务", start: true }), [file]));
  });
  it("retains the image after failure and allows removal before retry", async () => {
    vi.mocked(agentApi.create).mockRejectedValueOnce(new Error("上传失败"));
    mount(<Workspace search="" />);
    fireEvent.click(await screen.findByRole("button", { name: "添加收集任务" }));
    fireEvent.change(screen.getByRole("textbox", { name: "任务标题" }), { target: { value: "稍后处理" } });
    const file = new File(["image"], "selected.png", { type: "image/png" });
    fireEvent.change(screen.getByLabelText("选择任务附件"), { target: { files: [file] } });
    fireEvent.click(screen.getByRole("button", { name: "收集任务" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("上传失败");
    expect(screen.getByAltText("selected.png")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "移除 selected.png" }));
    expect(screen.queryByAltText("selected.png")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "收集任务" }));
    await waitFor(() => expect(agentApi.create).toHaveBeenLastCalledWith(expect.objectContaining({ start: false }), []));
  });
});
