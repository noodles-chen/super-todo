import { FormEvent, useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  ArrowUp,
  ArrowUpRight,
  Check,
  ChevronDown,
  FileText,
  Folder,
  Loader2,
  MoreHorizontal,
  Paperclip,
  Pause,
  Play,
  Settings2,
  Terminal,
  X,
} from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkBreaks from "remark-breaks";
import { SessionOptions } from "../components/SessionOptions";
import { BugWorkflowPanel } from "../components/BugWorkflow";
import { CreatedTime, WorkflowBadge } from "../components/WorkflowBadge";
import { CodexMark } from "../components/CodexMark";
import {
  agentApi,
  AgentTask,
  busy,
  Mode,
  navigate,
  runtimeNames,
  SessionEvent,
  sourceNames,
  stages,
} from "../agent";
import { eventsUrl } from "../api";
import { createContext, useContext } from "react";
const TaskContext = createContext(0);

function Markdown({ text }: { text: string }) {
  const taskId = useContext(TaskContext);
  return (
    <div className="markdown-body">
      <ReactMarkdown
        remarkPlugins={[remarkBreaks]}
        components={{
          a: ({ node, ...p }) => (
            <a
              {...p}
              href={
                p.href?.startsWith("/") && !p.href.startsWith("//")
                  ? `/api/v1/agent/tasks/${taskId}/files?path=${encodeURIComponent(p.href)}`
                  : p.href
              }
              target="_blank"
              rel="noreferrer"
            />
          ),
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
function ToolEvent({ event }: { event: SessionEvent }) {
  const data = event.data;
  const label =
    data.command ||
    (data.tool ? `${data.server || ""} · ${data.tool}` : event.content);
  return (
    <details className="conversation-tool">
      <summary>
        {event.state === "running" ? (
          <Loader2 size={14} className="spin" />
        ) : (
          <Terminal size={14} />
        )}
        <span>{label}</span>
        <small>
          {event.state === "failed"
            ? "失败"
            : event.state === "running"
              ? "执行中"
              : "查看详情"}
        </small>
        <ChevronDown size={12} />
      </summary>
      <pre>
        {typeof data.aggregatedOutput === "string"
          ? data.aggregatedOutput
          : JSON.stringify(data, null, 2)}
      </pre>
    </details>
  );
}
function RequestEvent({ id, event }: { id: number; event: SessionEvent }) {
  const client = useQueryClient();
  const [answers, setAnswers] = useState<Record<string, string[]>>({});
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  const params = event.data.params || {};
  const questions = params.questions || [];
  const pending = event.state === "pending";
  const properties = params.requestedSchema?.properties || {};
  async function submit(decision = "accept") {
    setSending(true);
    try {
      await agentApi.answer(id, event.id, answers, decision);
      await client.invalidateQueries({ queryKey: ["agent-detail", id] });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSending(false);
    }
  }
  return (
    <div className={`request-card ${pending ? "pending" : ""}`}>
      <div className="request-heading">
        <span className="request-dot" />
        {pending
          ? "需要你的回应"
          : event.state === "answered"
            ? "已回应"
            : "该请求已结束"}
      </div>
      <p>{event.content}</p>
      {questions.map((q: any) => (
        <fieldset disabled={!pending || sending} key={q.id}>
          <legend>{q.question}</legend>
          {q.options?.map((option: any) => (
            <button
              type="button"
              key={option.label}
              className={`answer-option ${answers[q.id]?.[0] === option.label ? "selected" : ""}`}
              onClick={() => setAnswers({ ...answers, [q.id]: [option.label] })}
            >
              <span>{option.label}</span>
              {option.description && <small>{option.description}</small>}
            </button>
          ))}
          <input
            aria-label={q.question}
            placeholder="输入你的回答…"
            value={answers[q.id]?.[0] || ""}
            onChange={(e) =>
              setAnswers({ ...answers, [q.id]: [e.target.value] })
            }
          />
        </fieldset>
      ))}
      {!questions.length && (
        <>
          {params.command && <pre>{params.command}</pre>}
          {params.grantRoot && <code>{params.grantRoot}</code>}
          {params.permissions && (
            <pre>{JSON.stringify(params.permissions, null, 2)}</pre>
          )}
          {params.networkApprovalContext && (
            <pre>{JSON.stringify(params.networkApprovalContext, null, 2)}</pre>
          )}
          {params.url && (
            <a
              className="a-button"
              href={params.url}
              target="_blank"
              rel="noreferrer"
            >
              打开请求链接
              <ArrowUpRight size={13} />
            </a>
          )}
          {Object.entries(properties).map(([key, schema]: [string, any]) => (
            <label className="request-field" key={key}>
              {schema.title || key}
              <input
                disabled={!pending || sending}
                value={answers[key]?.[0] || ""}
                onChange={(e) =>
                  setAnswers({ ...answers, [key]: [e.target.value] })
                }
              />
            </label>
          ))}
        </>
      )}
      {pending && (
        <div className="request-actions">
          {!questions.length && (
            <button
              className="a-button quiet"
              disabled={sending}
              onClick={() => submit("decline")}
            >
              拒绝
            </button>
          )}
          <button
            className="a-button primary"
            disabled={sending}
            onClick={() => submit()}
          >
            {sending
              ? "提交中…"
              : questions.length
                ? "回答并继续"
                : "允许本次操作"}
          </button>
        </div>
      )}
      {error && (
        <div className="a-error" role="alert">
          {error}
        </div>
      )}
    </div>
  );
}
export function TaskDetail({ id }: { id: number }) {
  const client = useQueryClient();
  const query = useQuery({
    queryKey: ["agent-detail", id],
    queryFn: () => agentApi.detail(id),
    refetchInterval: 3000,
  });
  const task = query.data?.task;
  const events = query.data?.events || [];
  const [draft, setDraft] = useState(
    () => localStorage.getItem(`task-draft:${id}`) || "",
  );
  const [mode, setMode] = useState<Mode>("discuss");
  const modeInitialized = useRef(false);
  const [attachments, setAttachments] = useState<
    { name: string; label: string }[]
  >(() => {
    try {
      return JSON.parse(localStorage.getItem(`task-files:${id}`) || "[]");
    } catch {
      return [];
    }
  });
  const [sending, setSending] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [savingOptions, setSavingOptions] = useState(false);
  const optionSaveLock = useRef(false);
  const [error, setError] = useState("");
  const [live, setLive] = useState<Record<string, string>>({});
  const [asideOpen, setAsideOpen] = useState(() => window.innerWidth > 850);
  const [editing, setEditing] = useState(false);
  const [menu, setMenu] = useState(false);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [actionBusy, setActionBusy] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const [unread, setUnread] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const sendIdentity = useRef<string | null>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    localStorage.setItem(`task-draft:${id}`, draft);
  }, [draft, id]);
  useEffect(() => {
    localStorage.setItem(`task-files:${id}`, JSON.stringify(attachments));
  }, [attachments, id]);
  useEffect(() => {
    if (task && !modeInitialized.current) {
      setMode(
        task.stage === "executing" || task.stage === "needs_input"
          ? "execute"
          : "discuss",
      );
      modeInitialized.current = true;
    }
  }, [task]);
  useEffect(() => {
    const es = new EventSource(eventsUrl);
    es.addEventListener("agent_delta", (e) => {
      const data = JSON.parse((e as MessageEvent).data);
      if (data.task_id === id)
        setLive((old) => ({ ...old, [data.item_id]: data.text }));
    });
    return () => es.close();
  }, [id]);
  const savedItems = new Set(events.map((e) => e.data.item_id).filter(Boolean));
  const liveEntries = busy(task || ({ runtime_status: "idle" } as AgentTask))
    ? Object.entries(live).filter(([key]) => !savedItems.has(key))
    : [];
  useEffect(() => {
    if (follow.current) {
      scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight });
      setUnread(false);
    } else setUnread(true);
  }, [events.length, JSON.stringify(live)]);
  const invalidate = async () => {
    await Promise.all([
      client.invalidateQueries({ queryKey: ["agent-detail", id] }),
      client.invalidateQueries({ queryKey: ["agent-tasks"] }),
    ]);
  };
  async function action(name: string) {
    if (optionSaveLock.current) return;
    setError("");
    setActionBusy(true);
    try {
      await agentApi.action(id, name);
      if (name === "start") setMode("execute");
      if (name === "retry") setMode(task?.mode || "discuss");
      if (name === "pause" || name === "complete") setMode("discuss");
      await invalidate();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setActionBusy(false);
    }
  }
  async function send(e?: FormEvent) {
    e?.preventDefault();
    if (
      !draft.trim() ||
      sending ||
      uploading ||
      optionSaveLock.current ||
      events.some(
        (event) => event.kind === "request" && event.state === "pending",
      ) ||
      task?.runtime_status === "stopping"
    )
      return;
    setSending(true);
    setError("");
    const content = draft;
    sendIdentity.current ||= crypto.randomUUID();
    try {
      await agentApi.send(id, {
        content,
        mode,
        attachments: attachments.map((a) => a.name),
        client_id: sendIdentity.current,
      });
      setDraft("");
      setAttachments([]);
      sendIdentity.current = null;
      follow.current = true;
      await invalidate();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSending(false);
    }
  }
  async function saveOptions(values: Record<string, string>) {
    if (optionSaveLock.current || sending) return false;
    optionSaveLock.current = true;
    setSavingOptions(true);
    setError("");
    try {
      await agentApi.edit(id, values);
      await invalidate();
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    } finally {
      optionSaveLock.current = false;
      setSavingOptions(false);
    }
  }
  async function upload(files: FileList | File[] | null) {
    if (!files) return;
    setUploading(true);
    try {
      for (const file of Array.from(files)) {
        const result = await agentApi.upload(id, file);
        setAttachments((old) => [...old, result]);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  }
  async function saveDescription() {
    try {
      await agentApi.edit(id, { title, body });
      setEditing(false);
      await invalidate();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  if (query.isPending)
    return (
      <div className="a-empty">
        <Loader2 className="spin" size={20} />
        正在打开对话…
      </div>
    );
  if (!task)
    return (
      <div className="a-empty">
        无法打开任务
        <button className="a-button" onClick={() => navigate("/")}>
          返回看板
        </button>
      </div>
    );
  const stage = stages.find((s) => s.id === task.stage)!;
  const tools = events.filter((e) => e.kind === "tool");
  const diffs = events.filter((e) => e.kind === "diff");
  const usage = events.filter((e) => e.kind === "usage").at(-1)?.data;
  const waiting = events.some(
    (e) => e.kind === "request" && e.state === "pending",
  );
  return (
    <TaskContext.Provider value={id}>
      <div className="task-detail-view">
        <header className="detail-topbar">
          <button
            className="a-icon"
            aria-label="返回看板"
            onClick={() => navigate("/")}
          >
            <ArrowLeft size={17} />
          </button>
          <span className="breadcrumb">
            任务 <span>/</span>{" "}
            <strong>{task.clickup_task_id || `ST-${id}`}</strong>
          </span>
          <span
            className="detail-stage"
            style={{ "--column-color": stage.color } as React.CSSProperties}
          >
            <span className="stage-dot" />
            {stage.label}
          </span>
          <div className="detail-actions">
            {task.stage !== "completed" && (
              <button
                className="a-button primary small"
                disabled={actionBusy}
                onClick={() => action("complete")}
              >
                <Check size={14} />
                标记完成
              </button>
            )}
            {task.stage === "executing" ||
            task.stage === "needs_input" ||
            busy(task) ? (
              <button
                className="a-button quiet small"
                disabled={actionBusy || task.runtime_status === "stopping"}
                onClick={() => action("pause")}
              >
                <Pause size={13} />
                {actionBusy ? "正在挂起…" : "挂起"}
              </button>
            ) : task.stage === "completed" ? (
              <button
                className="a-button quiet small"
                onClick={() => action("reopen")}
                disabled={actionBusy}
              >
                重新打开
              </button>
            ) : (
              task.stage === "collecting" && (
                <button
                  className="a-button primary small"
                  onClick={() => action("start")}
                  disabled={actionBusy}
                >
                  <Play size={13} />
                  开始执行
                </button>
              )
            )}
            <button
              className="a-icon"
              aria-label="切换任务属性"
              onClick={() => setAsideOpen(!asideOpen)}
            >
              <Settings2 size={16} />
            </button>
            <div className="filter-wrap">
              <button
                className="a-icon"
                aria-label="更多操作"
                aria-expanded={menu}
                onClick={() => setMenu(!menu)}
              >
                <MoreHorizontal size={18} />
              </button>
              {menu && (
                <div className="task-menu">
                  <button
                    onClick={() => {
                      setEditing(true);
                      setTitle(task.title);
                      setBody(task.body);
                      setMenu(false);
                    }}
                  >
                    编辑任务说明
                  </button>
                  <button
                    onClick={() => {
                      navigator.clipboard.writeText(location.href);
                      setMenu(false);
                    }}
                  >
                    复制任务链接
                  </button>
                  {task.stage !== "completed" && (
                    <button
                      onClick={() => {
                        action("complete");
                        setMenu(false);
                      }}
                    >
                      标记完成
                    </button>
                  )}
                  <button
                    className="danger-text"
                    disabled={busy(task)}
                    onClick={async () => {
                      if (confirm("删除任务及本地对话记录？")) {
                        try {
                          await agentApi.remove(id);
                          localStorage.removeItem(`task-draft:${id}`);
                          localStorage.removeItem(`task-files:${id}`);
                          await client.invalidateQueries({
                            queryKey: ["agent-tasks"],
                          });
                          navigate("/");
                        } catch (e) {
                          setError((e as Error).message);
                        }
                      }
                    }}
                  >
                    删除任务
                  </button>
                </div>
              )}
            </div>
            {["failed", "interrupted"].includes(task.runtime_status) &&
              !busy(task) && (
                <button
                  className="a-button small"
                  disabled={actionBusy}
                  onClick={() => action("retry")}
                >
                  重试
                </button>
              )}
          </div>
        </header>
        {error && (
          <div className="a-error" role="alert">
            {error}
            <button aria-label="关闭错误" onClick={() => setError("")}>
              <X size={14} />
            </button>
          </div>
        )}
        <div className={`detail-body ${asideOpen ? "" : "aside-hidden"}`}>
          <section className="conversation-area">
            <div
              className="conversation-scroll"
              ref={scrollRef}
              onScroll={() => {
                const el = scrollRef.current!;
                follow.current =
                  el.scrollHeight - el.scrollTop - el.clientHeight < 80;
                if (follow.current) setUnread(false);
              }}
            >
              <div className="conversation-inner">
                <div className="task-introduction">
                  {editing ? (
                    <div className="description-editor">
                      <input
                        aria-label="编辑任务标题"
                        value={title}
                        onChange={(e) => setTitle(e.target.value)}
                      />
                      <textarea
                        aria-label="编辑任务说明"
                        rows={6}
                        value={body}
                        onChange={(e) => setBody(e.target.value)}
                      />
                      <div>
                        <button
                          className="a-button quiet"
                          onClick={() => setEditing(false)}
                        >
                          取消
                        </button>
                        <button
                          className="a-button primary"
                          onClick={saveDescription}
                        >
                          保存说明
                        </button>
                      </div>
                    </div>
                  ) : (
                    <>
                      <h1>{task.title}</h1>
                      {task.body ? (
                        <details className="task-description" open>
                          <summary>
                            <FileText size={14} />
                            <span>任务说明</span>
                            <ChevronDown size={13} />
                          </summary>
                          <Markdown text={task.body} />
                          <button
                            className="text-action"
                            onClick={() => {
                              setTitle(task.title);
                              setBody(task.body);
                              setEditing(true);
                            }}
                          >
                            编辑说明
                          </button>
                        </details>
                      ) : (
                        <button
                          className="text-action"
                          onClick={() => {
                            setTitle(task.title);
                            setBody("");
                            setEditing(true);
                          }}
                        >
                          ＋ 补充任务说明
                        </button>
                      )}
                    </>
                  )}
                </div>
                {!events.length && (
                  <div className="conversation-welcome">
                    <span className="welcome-symbol"><CodexMark /></span>
                    <h2>从一个想法开始</h2>
                    <p>
                      在这里和 Codex 沟通。背景、过程与结果，
                      <br />
                      都会留在同一段对话里。
                    </p>
                    <div className="conversation-suggestions">
                      <button
                        onClick={() => {
                          setDraft("先帮我梳理一下这项任务的思路。");
                          setMode("discuss");
                          textarea.current?.focus();
                        }}
                      >
                        一起理清思路
                      </button>
                      <button
                        onClick={() => {
                          setDraft("请评估这项任务，条件充分就直接完成。");
                          setMode("execute");
                          textarea.current?.focus();
                        }}
                      >
                        交给 Codex 推进
                        <ArrowUpRight size={12} />
                      </button>
                    </div>
                  </div>
                )}
                <div className="conversation-events">
                  {events
                    .filter((e) => !["usage", "diff"].includes(e.kind))
                    .map((event) =>
                      event.kind === "tool" ? (
                        <ToolEvent key={event.id} event={event} />
                      ) : event.kind === "request" ? (
                        <RequestEvent key={event.id} id={id} event={event} />
                      ) : event.kind === "system" ? (
                        <div className="conversation-system" key={event.id}>
                          <span />
                          {event.content}
                        </div>
                      ) : (
                        <article
                          key={event.id}
                          className={`conversation-message ${event.kind === "user" ? "from-user" : event.kind === "error" ? "from-error" : "from-codex"}`}
                        >
                          <div className="message-byline">
                            <span
                              className={
                                event.kind === "user"
                                  ? "user-avatar"
                                  : "codex-avatar"
                              }
                            >
                              {event.kind === "user" ? "你" : <CodexMark />}
                            </span>
                            <strong>
                              {event.kind === "user"
                                ? "你"
                                : event.kind === "error"
                                  ? "执行提示"
                                  : "Codex"}
                            </strong>
                            <time>
                              {new Date(event.created_at).toLocaleTimeString(
                                "zh-CN",
                                { hour: "2-digit", minute: "2-digit" },
                              )}
                            </time>
                            {event.kind === "result" &&
                              event.data.outcome === "review" && (
                                <span className="result-badge">结果已就绪</span>
                              )}
                          </div>
                          <Markdown text={event.content} />
                          {event.data.attachments?.length > 0 && (
                            <div className="message-files">
                              {event.data.attachments.map((f: any) => (
                                <a key={f.name} href={`/api/v1/agent/tasks/${id}/files?path=${encodeURIComponent(f.path)}`} target="_blank" rel="noreferrer">
                                  {f.image && <img className="task-image-preview" src={`/api/v1/agent/tasks/${id}/files?path=${encodeURIComponent(f.path)}`} alt={f.label || f.name.replace(/^[a-f0-9]+-/, "")} />}
                                  <Paperclip size={12} />
                                  {f.name.replace(/^[a-f0-9]+-/, "")}
                                </a>
                              ))}
                            </div>
                          )}
                          {event.kind === "user" &&
                            !["delivered", "completed"].includes(
                              event.state,
                            ) && (
                              <div
                                className={`delivery-state ${["failed", "uncertain"].includes(event.state) ? "delivery-error" : ""}`}
                              >
                                {(
                                  {
                                    queued: "等待处理",
                                    sending: "正在送达",
                                    cancelled: "已挂起，尚未发送",
                                    failed: "本轮未完成",
                                    uncertain: "送达状态不确定，请核对后再发送",
                                    interrupted: "执行中断",
                                  } as Record<string, string>
                                )[event.state] || event.state}
                              </div>
                            )}
                        </article>
                      ),
                    )}
                  {liveEntries.map(([key, text]) => (
                    <article
                      className="conversation-message from-codex"
                      key={key}
                    >
                      <div className="message-byline">
                        <span className="codex-avatar"><CodexMark /></span>
                        <strong>Codex</strong>
                        <span className="typing-dots">•••</span>
                      </div>
                      <Markdown text={text} />
                    </article>
                  ))}
                  {busy(task) && !waiting && (
                    <div className="conversation-running">
                      <Loader2 className="spin" size={14} />
                      {task.mode === "discuss"
                        ? "Codex 正在思考与回复"
                        : runtimeNames[task.runtime_status]}
                      <span>对话会自动更新</span>
                    </div>
                  )}
                </div>
              </div>
            </div>
            <div className="composer-region">
              {unread && (
                <button
                  className="new-messages"
                  onClick={() => {
                    follow.current = true;
                    scrollRef.current?.scrollTo({
                      top: scrollRef.current.scrollHeight,
                      behavior: "smooth",
                    });
                    setUnread(false);
                  }}
                >
                  有新消息
                  <ChevronDown size={13} />
                </button>
              )}
              <form className="agent-composer" onSubmit={send}>
                {attachments.length > 0 && (
                  <div className="composer-files">
                    {attachments.map((file) => (
                      <span key={file.name}>
                        <Paperclip size={12} />
                        {file.label}
                        <button
                          type="button"
                          aria-label={`移除附件 ${file.label}`}
                          onClick={() =>
                            setAttachments((old) =>
                              old.filter((f) => f.name !== file.name),
                            )
                          }
                        >
                          <X size={12} />
                        </button>
                      </span>
                    ))}
                  </div>
                )}
                <textarea
                  ref={textarea}
                  aria-label="和 Codex 沟通"
                  placeholder={
                    waiting
                      ? "请先回答上方的问题…"
                      : task.stage === "collecting"
                        ? "讨论想法，或准备好后让 Codex 开始…"
                        : "补充要求，或和 Codex 继续沟通…"
                  }
                  rows={3}
                  value={draft}
                  disabled={sending}
                  onPaste={(e) => {
                    const images = Array.from(e.clipboardData.files).filter(f => f.type.startsWith("image/"));
                    if (images.length) {
                      e.preventDefault();
                      if (!uploading && !sending) upload(images);
                    }
                  }}
                  onChange={(e) => {
                    setDraft(e.target.value);
                    sendIdentity.current = null;
                  }}
                  onKeyDown={(e) => {
                    if (
                      e.key === "Enter" &&
                      !e.shiftKey &&
                      !e.nativeEvent.isComposing &&
                      e.keyCode !== 229
                    ) {
                      e.preventDefault();
                      if (!e.repeat) send();
                    }
                  }}
                />
                <div className="composer-toolbar">
                  <button
                    type="button"
                    className="a-icon"
                    aria-label="添加附件"
                    onClick={() => fileRef.current?.click()}
                    disabled={uploading || sending}
                  >
                    <Paperclip size={16} />
                  </button>
                  <input
                    type="file"
                    ref={fileRef}
                    hidden
                    multiple
                    onChange={(e) => upload(e.target.files)}
                  />
                  <select
                    aria-label="沟通模式"
                    value={mode}
                    disabled={sending || busy(task)}
                    onChange={(e) => setMode(e.target.value as Mode)}
                  >
                    <option value="discuss">仅讨论</option>
                    <option value="execute">执行任务</option>
                  </select>
                  <SessionOptions
                    task={task}
                    disabled={sending || savingOptions || busy(task)}
                    save={saveOptions}
                  />
                  <button
                    className="composer-send"
                    aria-label={mode === "discuss" ? "发送消息" : "发送并执行"}
                    disabled={
                      !draft.trim() ||
                      sending ||
                      uploading ||
                      savingOptions ||
                      waiting ||
                      task.runtime_status === "stopping"
                    }
                  >
                    {sending ? (
                      <Loader2 size={17} className="spin" />
                    ) : (
                      <ArrowUp size={18} />
                    )}
                  </button>
                </div>
              </form>
              <div className="composer-foot">
                <span>Codex · 本地会话{task.thread_id ? "已保存" : ""}</span>
                <span>Enter 发送 · Shift+Enter 换行</span>
              </div>
            </div>
          </section>
          {asideOpen && (
            <aside className="task-properties">
              <BugWorkflowPanel task={task} />
              <div className="property-section">
                <h3>任务属性</h3>
                <WorkflowBadge task={task} />
                <CreatedTime value={task.created_at} />
                <div className="property-workdir">
                  <span>工作目录</span>
                  <div>
                    <Folder size={13} />
                    <input
                      aria-label="任务工作目录"
                      disabled={!!task.workflow?.repositories?.length}
                      title={task.workdir}
                      key={task.workdir}
                      defaultValue={task.workdir}
                      placeholder="独立任务目录"
                      readOnly={busy(task) || sending || savingOptions}
                      onBlur={async (e) => {
                        if (e.target.value !== task.workdir) {
                          await saveOptions({ workdir: e.target.value });
                        }
                      }}
                    />
                  </div>
                </div>
                {task.external_url && (
                  <a
                    className="source-link"
                    href={task.external_url}
                    target="_blank"
                    rel="noreferrer"
                  >
                    {sourceNames[task.source_type || ""] || "任务来源"}
                    <ArrowUpRight size={14} />
                  </a>
                )}
              </div>
              {(tools.length > 0 || diffs.length > 0) && (
                <div className="property-section">
                  <h3>
                    执行记录 <small>{tools.length}</small>
                  </h3>
                  {diffs.length > 0 && (
                    <details className="artifact-diff">
                      <summary>
                        <FileText size={14} />
                        查看文件改动
                        <ChevronDown size={12} />
                      </summary>
                      <pre>{diffs.at(-1)?.content}</pre>
                    </details>
                  )}
                  <details>
                    <summary>
                      历史操作
                      <ChevronDown size={13} />
                    </summary>
                    <div className="run-history">
                      {tools.map((tool) => (
                        <div key={tool.id}>
                          <span className="history-dot" />
                          <span>{tool.content}</span>
                          <small>
                            {new Date(tool.created_at).toLocaleTimeString(
                              "zh-CN",
                              { hour: "2-digit", minute: "2-digit" },
                            )}
                          </small>
                        </div>
                      ))}
                    </div>
                  </details>
                </div>
              )}
              {usage && (
                <details className="property-section">
                  <summary>
                    用量
                    <ChevronDown size={13} />
                  </summary>
                  <small>
                    {Number(usage.total?.totalTokens || 0).toLocaleString()}{" "}
                    tokens
                  </small>
                </details>
              )}
              <div className="session-note">
                <span><CodexMark /></span>
                <p>
                  一段持续的对话
                  <br />
                  <small>讨论、执行与修改，共享上下文。</small>
                </p>
              </div>
            </aside>
          )}
        </div>
      </div>
    </TaskContext.Provider>
  );
}
