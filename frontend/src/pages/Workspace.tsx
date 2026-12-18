import { FormEvent, useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  DndContext,
  DragEndEvent,
  PointerSensor,
  useDraggable,
  useDroppable,
  useSensor,
  useSensors,
} from "@dnd-kit/core";
import {
  ArrowUpRight,
  Check,
  CheckCircle2,
  Loader2,
  Pause,
  Play,
  ChevronDown,
  Folder,
  Paperclip,
  Plus,
  X,
} from "lucide-react";
import {
  AgentTask,
  Stage,
  agentApi,
  busy,
  navigate,
  runtimeNames,
  sourceNames,
  stages,
} from "../agent";
import { CreatedTime, WorkflowBadge } from "../components/WorkflowBadge";

function summary(text: string) {
  return text
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/[#*`>|]/g, "")
    .trim();
}
export function TaskTile({ task }: { task: AgentTask }) {
  const drag = useDraggable({ id: task.id, data: { task } });
  const client = useQueryClient();
  const [pending, setPending] = useState("");
  const [error, setError] = useState("");
  const inFlight = useRef(false);
  async function quickAction(action: string) {
    if (inFlight.current) return;
    inFlight.current = true;
    setPending(action); setError("");
    try {
      await agentApi.action(task.id, action);
      await Promise.all([
        client.invalidateQueries({ queryKey: ["agent-tasks"] }),
        client.invalidateQueries({ queryKey: ["agent-detail", task.id] }),
      ]);
    } catch (e) { setError((e as Error).message); }
    finally { inFlight.current = false; setPending(""); }
  }
  return (
    <article
      ref={drag.setNodeRef}
      {...drag.attributes}
      {...drag.listeners}
      role="button"
      tabIndex={0}
      aria-label={`打开任务：${task.title}`}
      className={`agent-card ${drag.isDragging ? "is-dragging" : ""}`}
      onClick={() => navigate(`/tasks/${task.id}`)}
      onKeyDown={(e) => {
        if (e.target !== e.currentTarget) return;
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          navigate(`/tasks/${task.id}`);
        }
      }}
    >
      <div className="card-topline">
        <span className="task-reference">
          {task.clickup_task_id || `ST-${task.id}`}
        </span>
        <WorkflowBadge task={task} />
        {task.stage === "completed" && (
          <Check size={13} className="status-online" />
        )}
      </div>
      <h2>{task.title}</h2>
      {(task.summary || task.body) && (
        <p className="card-preview">{summary(task.summary || task.body)}</p>
      )}
      {task.runtime_status !== "idle" && (
        <div className={`card-runtime ${busy(task) ? "live" : "issue"}`}>
          <span />
          {runtimeNames[task.runtime_status] || task.runtime_status}
        </div>
      )}
      <div className="card-footer">
        <span className="card-source">
          {task.source_type
            ? sourceNames[task.source_type] || task.source_type
            : "本地任务"}
        </span>
        <span className="card-footer-right">
          {task.workdir && (
            <span title={task.workdir}>
              <Folder size={11} />
              {task.workdir.split("/").pop()}
            </span>
          )}
          <ArrowUpRight size={13} className="card-open-icon" />
        </span>
      </div>
      <div className="card-bottomline">
        <CreatedTime value={task.created_at} />
        <div className="card-quick-actions" onPointerDown={e => e.stopPropagation()}
          onKeyDown={e => e.stopPropagation()} onClick={e => e.stopPropagation()}>
          <button className="a-icon" aria-label={busy(task) ? "挂起任务" : "开始执行"}
            title={busy(task) ? "挂起任务" : "开始执行"}
            disabled={!!pending || task.stage === "completed" || task.runtime_status === "stopping" || (!busy(task) && !!task.workflow?.bug_closed)}
            onClick={() => quickAction(busy(task) ? "pause" : "start")}>
            {pending && pending !== "complete" ? <Loader2 size={14} className="spin" /> : busy(task) ? <Pause size={14} /> : <Play size={14} />}
          </button>
          <button className={`a-icon ${task.stage === "completed" ? "status-online" : ""}`}
            aria-label={task.stage === "completed" ? "已完成" : "标记完成"}
            title={task.stage === "completed" ? "已完成" : busy(task) ? "停止执行并标记完成" : "标记完成"}
            disabled={!!pending || task.stage === "completed"} onClick={() => quickAction("complete")}>
            {pending === "complete" ? <Loader2 size={14} className="spin" /> : <CheckCircle2 size={15} />}
          </button>
        </div>
      </div>
      {error && <p className="card-action-error" role="alert" onClick={e => e.stopPropagation()}>{error}</p>}
    </article>
  );
}
function Column({
  stage,
  tasks,
  onNew,
}: {
  stage: (typeof stages)[number];
  tasks: AgentTask[];
  onNew: () => void;
}) {
  const drop = useDroppable({ id: stage.id });
  const [expanded, setExpanded] = useState(false);
  const shown =
    stage.id === "completed" && !expanded ? tasks.slice(0, 8) : tasks;
  return (
    <section
      className={`agent-column ${drop.isOver ? "drop-over" : ""}`}
      style={{ "--column-color": stage.color } as React.CSSProperties}
      aria-label={stage.label}
    >
      <header>
        <span
          className={`stage-dot ${stage.id === "executing" ? "half" : ""}`}
        />
        <h2>{stage.label}</h2>
        <span className="column-count">{tasks.length}</span>
        {stage.id === "collecting" && (
          <button className="a-icon" aria-label="添加收集任务" onClick={onNew}>
            <Plus size={15} />
          </button>
        )}
      </header>
      <div className="column-scroll" ref={drop.setNodeRef}>
        {shown.map((task) => (
          <TaskTile key={task.id} task={task} />
        ))}
        {tasks.length === 0 && (
          <div className="column-empty">
            <span className="empty-dash" />
            {stage.hint}
          </div>
        )}
        {stage.id === "completed" && tasks.length > 8 && (
          <button
            className="column-more"
            onClick={() => setExpanded(!expanded)}
          >
            {expanded ? "收起历史" : `查看另外 ${tasks.length - 8} 项`}
            <ChevronDown size={13} />
          </button>
        )}
        {stage.id === "collecting" && (
          <button className="column-add" onClick={onNew}>
            <Plus size={14} />
            收集一个想法
          </button>
        )}
      </div>
    </section>
  );
}
export function Workspace({ search }: { search: string }) {
  const client = useQueryClient();
  const query = useQuery({
    queryKey: ["agent-tasks"],
    queryFn: agentApi.tasks,
  });
  const [newTask, setNewTask] = useState<boolean | null>(null);
  const [source, setSource] = useState("");
  const [error, setError] = useState("");
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 8 } }),
  );
  const tasks = query.data || [];
  const filtered = tasks.filter(
    (t) =>
      (!source || (t.source_type || "local") === source) &&
      (!search ||
        `${t.title} ${t.body} ${t.summary} ${t.clickup_task_id || ""}`
          .toLowerCase()
          .includes(search.toLowerCase())),
  );
  const active = tasks.filter((t) => t.stage === "executing").length;
  async function drop(e: DragEndEvent) {
    const task = e.active.data.current?.task as AgentTask;
    const target = e.over?.id as Stage;
    if (!task || !target || target === task.stage) return;
    const action =
      target === "collecting"
        ? "pause"
        : target === "executing"
          ? "start"
          : target === "completed"
            ? "complete"
            : null;
    if (!action) {
      setError("“需要你”和“待验收”由实际执行结果更新");
      return;
    }
    try {
      await agentApi.action(task.id, action);
      await client.invalidateQueries({ queryKey: ["agent-tasks"] });
    } catch (e) {
      setError((e as Error).message);
    }
  }
  return (
    <div className="workspace-view">
      <header className="workspace-header">
        <div>
          <div className="page-eyebrow">YOUR PERSONAL COMMAND CENTER</div>
          <h1>
            让想法，持续向前<span className="heading-period">.</span>
          </h1>
          <p>
            {active
              ? `${active} 项任务正在推进`
              : "收集想法，与 Codex 一起把事情做完。"}
          </p>
        </div>
        <button className="a-button primary" onClick={() => setNewTask(true)}>
          <Plus size={16} />
          新建任务
        </button>
      </header>
      <div className="board-toolbar">
        <div className="board-tabs">
          <span className="board-tab active">
            全部任务 <small>{tasks.length}</small>
          </span>
        </div>
        <div className="board-controls">
          {search && (
            <span className="search-count">找到 {filtered.length} 项</span>
          )}
          <select
            aria-label="按来源筛选"
            value={source}
            onChange={(e) => setSource(e.target.value)}
          >
            <option value="">全部来源</option>
            <option value="local">本地任务</option>
            {Array.from(
              new Set(tasks.map((t) => t.source_type).filter(Boolean)),
            ).map((s) => (
              <option key={s!} value={s!}>
                {sourceNames[s!] || s}
              </option>
            ))}
          </select>
        </div>
      </div>
      {error && (
        <div className="a-error" role="alert">
          {error}
          <button aria-label="关闭错误" onClick={() => setError("")}>
            <X size={14} />
          </button>
        </div>
      )}
      {query.isPending ? (
        <div className="board-skeleton">
          {stages.map((s) => (
            <div key={s.id} />
          ))}
        </div>
      ) : query.isError ? (
        <div className="a-empty">
          无法连接本地服务
          <button className="a-button" onClick={() => query.refetch()}>
            重试
          </button>
        </div>
      ) : (
        <DndContext sensors={sensors} onDragEnd={drop}>
          <div className="agent-board">
            {stages.map((stage) => (
              <Column
                key={stage.id}
                stage={stage}
                tasks={filtered.filter((t) => t.stage === stage.id)}
                onNew={() => setNewTask(false)}
              />
            ))}
          </div>
        </DndContext>
      )}
      <footer className="board-foot">
        <span>
          <span className="mini-dot" />
          一个任务，一段持续的对话
        </span>
        <span>
          {tasks.filter((t) => t.stage === "completed").length} 项已完成
        </span>
      </footer>
      {newTask !== null && (
        <CreateTask start={newTask} onClose={() => setNewTask(null)} />
      )}
    </div>
  );
}
function CreateTask({
  start,
  onClose,
}: {
  start: boolean;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const settings = useQuery({
    queryKey: ["agent-settings"],
    queryFn: agentApi.settings,
  });
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [files, setFiles] = useState<{ file: File; url: string }[]>([]);
  const filesRef = useRef(files);
  filesRef.current = files;
  const fileInput = useRef<HTMLInputElement>(null);
  const submitting = useRef(false);
  useEffect(() => () => filesRef.current.forEach(f => URL.revokeObjectURL(f.url)), []);
  function addFiles(incoming: File[]) {
    if (submitting.current) return;
    if (filesRef.current.length + incoming.length > 10) {
      setError("最多添加 10 个附件"); return;
    }
    if (incoming.some(file => file.size > 20 * 1024 * 1024)) {
      setError("附件不能超过 20 MB"); return;
    }
    setError("");
    const added = incoming.map(file => ({ file, url: URL.createObjectURL(file) }));
    filesRef.current = [...filesRef.current, ...added];
    setFiles(filesRef.current);
  }
  const [workdir, setWorkdir] = useState(settings.data?.default_workdir || "");
  const [execute, setExecute] = useState(start);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const formRef = useRef<HTMLFormElement>(null);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement;
    formRef.current?.querySelector("input")?.focus();
    return () => previous?.focus();
  }, []);
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!title.trim() || submitting.current) return;
    submitting.current = true;
    setSaving(true);
    try {
      const task = await agentApi.create({
        title: title.trim(),
        body,
        workdir,
        start: execute,
      }, files.map(f => f.file));
      await client.invalidateQueries({ queryKey: ["agent-tasks"] });
      onClose();
      navigate(`/tasks/${task.id}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      submitting.current = false;
      setSaving(false);
    }
  }
  return (
    <div
      className="a-overlay"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !saving) onClose();
      }}
    >
      <form
        ref={formRef}
        className="create-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="新建任务"
        onSubmit={submit}
        onPaste={(e) => {
          const images = Array.from(e.clipboardData.files).filter(f => f.type.startsWith("image/"));
          if (images.length) { e.preventDefault(); addFiles(images); }
        }}
        onDragOver={(e) => {
          if (e.dataTransfer.types.includes("Files")) e.preventDefault();
        }}
        onDrop={(e) => {
          if (e.dataTransfer.files.length) { e.preventDefault(); addFiles(Array.from(e.dataTransfer.files)); }
        }}
        onKeyDown={(e) => {
          if (e.key === "Escape" && !saving) onClose();
          if (e.key === "Tab") {
            const nodes = formRef.current?.querySelectorAll<HTMLElement>(
              "input:not([hidden]):not(:disabled),textarea:not(:disabled),select:not(:disabled),button:not(:disabled)",
            );
            if (nodes?.length) {
              const first = nodes[0],
                last = nodes[nodes.length - 1];
              if (e.shiftKey && document.activeElement === first) {
                e.preventDefault();
                last.focus();
              } else if (!e.shiftKey && document.activeElement === last) {
                e.preventDefault();
                first.focus();
              }
            }
          }
        }}
      >
        <div className="dialog-heading">
          <span className="page-eyebrow">NEW TASK</span>
          <button
            type="button"
            className="a-icon"
            aria-label="关闭"
            onClick={onClose}
            disabled={saving}
          >
            <X size={17} />
          </button>
        </div>
        <input
          className="create-title"
          aria-label="任务标题"
          placeholder="你想完成什么？"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          maxLength={300}
          required
        />
        <textarea
          aria-label="任务说明"
          placeholder="补充背景、目标或验收条件…"
          value={body}
          onChange={(e) => setBody(e.target.value)}
          rows={5}
          disabled={saving}
        />
        <div className="create-attachments">
          {files.map(({ file, url }) => (
            <div className="create-attachment" key={url}>
              {file.type.startsWith("image/") && <img src={url} alt={file.name} />}
              <span>{file.name}</span>
              <button type="button" className="a-icon" aria-label={`移除 ${file.name}`} disabled={saving}
                onClick={() => {
                  URL.revokeObjectURL(url);
                  filesRef.current = filesRef.current.filter(f => f.url !== url);
                  setFiles(filesRef.current);
                }}><X size={14} /></button>
            </div>
          ))}
          <button type="button" className="a-button quiet" disabled={saving}
            onClick={() => fileInput.current?.click()}><Paperclip size={15} />添加图片或附件</button>
          <small>支持粘贴或拖入图片，最多 10 个附件，单个不超过 20 MB</small>
          <input type="file" aria-label="选择任务附件" ref={fileInput} hidden multiple disabled={saving}
            onChange={e => { addFiles(Array.from(e.target.files || [])); e.target.value = ""; }} />
        </div>
        <label className="directory-field">
          <Folder size={15} />
          <input
            aria-label="工作目录"
            placeholder="工作目录（可选）"
            list="saved-directories"
            value={workdir}
            onChange={(e) => setWorkdir(e.target.value)}
          />
          <datalist id="saved-directories">
            {settings.data?.directories.map((d) => (
              <option key={d} value={d} />
            ))}
          </datalist>
        </label>
        <label className="execute-choice">
          <input
            type="checkbox"
            checked={execute}
            onChange={(e) => setExecute(e.target.checked)}
          />
          <div>
            <strong>立即交给 Codex</strong>
            <small>
              {execute ? "自动评估并推进任务" : "先放入收集中，准备好再开始"}
            </small>
          </div>
        </label>
        {error && (
          <div className="a-error" role="alert">
            {error}
          </div>
        )}
        <footer>
          <button
            type="button"
            className="a-button quiet"
            onClick={onClose}
            disabled={saving}
          >
            取消
          </button>
          <button
            className="a-button primary"
            disabled={saving || !title.trim()}
          >
            {saving ? "正在创建…" : execute ? "创建并执行" : "收集任务"}
          </button>
        </footer>
      </form>
    </div>
  );
}
