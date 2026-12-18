import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Check, ChevronDown, Folder, ArrowUp, X } from "lucide-react";
import { agentApi, AgentTask } from "../agent";

const effortNames: Record<string, string> = {
  none: "无",
  minimal: "最低",
  low: "低",
  medium: "中",
  high: "高",
  xhigh: "超高",
  max: "最高",
  ultra: "极致",
};

export function SessionOptions({
  task,
  disabled,
  save,
}: {
  task: AgentTask;
  disabled: boolean;
  save: (values: Record<string, string>) => Promise<boolean>;
}) {
  const [panel, setPanel] = useState<"model" | "directory" | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const [path, setPath] = useState(task.workdir);
  const [browsePath, setBrowsePath] = useState(task.workdir);
  const catalog = useQuery({
    queryKey: ["agent-models"],
    queryFn: agentApi.models,
    staleTime: 60000,
  });
  const settings = useQuery({
    queryKey: ["agent-settings"],
    queryFn: agentApi.settings,
  });
  const folders = useQuery({
    queryKey: ["agent-directories", browsePath],
    queryFn: () => agentApi.directories(browsePath),
    enabled: panel === "directory",
    retry: false,
  });
  const selected = catalog.data?.models.find(
    (m) => m.model === (task.model || catalog.data.default_model),
  );
  const effort =
    task.reasoning_effort ||
    (!task.model && catalog.data?.default_reasoning_effort) ||
    selected?.defaultReasoningEffort;
  useEffect(() => {
    if (!panel) return;
    const outside = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setPanel(null);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPanel(null);
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape);
    };
  }, [panel]);
  useEffect(() => {
    if (disabled) setPanel(null);
  }, [disabled]);
  function browse(value: string) {
    setPath(value);
    setBrowsePath(value);
  }
  async function choose(values: Record<string, string>) {
    if (await save(values)) setPanel(null);
  }
  return (
    <div className="session-options" ref={root}>
      <button
        type="button"
        className="session-option"
        aria-label="选择模型"
        aria-expanded={panel === "model"}
        disabled={disabled}
        onClick={() => setPanel(panel === "model" ? null : "model")}
      >
        <span>
          {selected?.displayName.replace(/-(Astra|Sol|Terra|Luna)$/, " $1") ||
            task.model ||
            "Codex 默认"}
        </span>
        {effort && <small>{effortNames[effort] || effort}</small>}
        <ChevronDown size={12} />
      </button>
      <button
        type="button"
        className="session-option directory-option"
        aria-label="选择工作目录"
        title={task.workdir || "独立任务目录"}
        aria-expanded={panel === "directory"}
        disabled={disabled || !!task.workflow?.repositories?.length}
        onClick={() => {
          browse(task.workdir || settings.data?.default_workdir || "");
          setPanel(panel === "directory" ? null : "directory");
        }}
      >
        <Folder size={14} />
        <span>
          {task.workdir?.split("/").filter(Boolean).at(-1) || "工作目录"}
        </span>
        <ChevronDown size={12} />
      </button>
      {panel === "model" && (
        <div
          className="session-popover model-popover"
          role="dialog"
          aria-label="模型与思考强度"
        >
          <div className="session-popover-heading">
            模型
            <button
              type="button"
              aria-label="关闭模型选择"
              onClick={() => setPanel(null)}
            >
              <X size={14} />
            </button>
          </div>
          {catalog.isPending && <p>正在读取本机 Codex 模型…</p>}
          {catalog.isError && (
            <p role="alert">
              {catalog.error.message}
              <button type="button" onClick={() => catalog.refetch()}>
                重试
              </button>
            </p>
          )}
          {catalog.data?.models.map((model) => (
            <button
              type="button"
              className="model-choice"
              key={model.model}
              aria-pressed={selected?.model === model.model}
              onClick={() =>
                choose({
                  model: model.model,
                  reasoning_effort: model.defaultReasoningEffort,
                })
              }
            >
              <span>
                {model.displayName.replace(/-(Astra|Sol|Terra|Luna)$/, " $1")}
              </span>
              {selected?.model === model.model && <Check size={14} />}
            </button>
          ))}
          {selected && (
            <div className="effort-options">
              <span>思考强度</span>
              <div>
                {selected.supportedReasoningEfforts.map((option) => (
                  <button
                    type="button"
                    key={option.reasoningEffort}
                    title={option.description}
                    aria-pressed={effort === option.reasoningEffort}
                    onClick={() =>
                      choose({
                        model: selected.model,
                        reasoning_effort: option.reasoningEffort,
                      })
                    }
                  >
                    {effortNames[option.reasoningEffort] ||
                      option.reasoningEffort}
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
      {panel === "directory" && (
        <div
          className="session-popover directory-popover"
          role="dialog"
          aria-label="工作目录选择"
        >
          <div className="session-popover-heading">
            工作目录
            <button
              type="button"
              aria-label="关闭目录选择"
              onClick={() => setPanel(null)}
            >
              <X size={14} />
            </button>
          </div>
          <div className="directory-path">
            <input
              aria-label="目录路径"
              value={path}
              placeholder="输入本机绝对路径"
              onChange={(e) => setPath(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  e.stopPropagation();
                  if (!e.nativeEvent.isComposing) setBrowsePath(path);
                }
              }}
            />
            <button type="button" onClick={() => setBrowsePath(path)}>
              前往
            </button>
          </div>
          {!!settings.data?.directories.length && (
            <div className="directory-saved">
              <small>常用目录</small>
              {settings.data.directories.map((value) => (
                <button
                  type="button"
                  key={value}
                  title={value}
                  onClick={() => browse(value)}
                >
                  <Folder size={13} />
                  {value}
                </button>
              ))}
            </div>
          )}
          <div className="directory-list">
            {folders.isPending && <p>正在读取目录…</p>}
            {folders.isError && <p role="alert">{folders.error.message}</p>}
            {folders.data && (
              <>
                <small title={folders.data.path}>{folders.data.path}</small>
                {folders.data.parent && (
                  <button
                    type="button"
                    onClick={() => browse(folders.data!.parent!)}
                  >
                    <ArrowUp size={13} />
                    上一级
                  </button>
                )}
                {folders.data.directories.map((folder) => (
                  <button
                    type="button"
                    key={folder.path}
                    onClick={() => browse(folder.path)}
                  >
                    <Folder size={13} />
                    {folder.name}
                  </button>
                ))}
                {!folders.data.directories.length && (
                  <p>此目录下没有子文件夹</p>
                )}
              </>
            )}
          </div>
          <button
            type="button"
            className="a-button primary directory-confirm"
            disabled={disabled}
            onClick={() =>
              choose({ workdir: path || folders.data?.path || "" })
            }
          >
            使用此目录
          </button>
        </div>
      )}
    </div>
  );
}
