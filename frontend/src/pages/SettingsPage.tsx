import { ChangeEvent, FormEvent, useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  Clipboard,
  CloudDownload,
  KeyRound,
  MessageCircle,
  MessageSquare,
  RefreshCw,
  Save,
  Settings2,
  Upload,
} from "lucide-react";
import { api, backupUrl } from "../api";
import { Alpha123Mark } from "../components/SourceIcon";
import type { Integration } from "../types";

interface ClickUpForm {
  token: string;
  workspace_id: string;
  enabled: boolean;
}

interface SlackForm {
  scan_interval_minutes: string;
  initial_lookback_hours: string;
  high_confidence_threshold: string;
  review_confidence_threshold: string;
  enabled: boolean;
}

interface Alpha123Form {
  poll_interval_seconds: string;
  fresh_interval_seconds: string;
  include_warnings: boolean;
  enabled: boolean;
}

interface WeixinForm {
  service_url: string;
  session_keys: string[];
  enabled: boolean;
}

function getIntegration(
  items: Integration[] | undefined,
  kind: string,
): Integration | undefined {
  return items?.find((item) => item.kind === kind);
}

export function SettingsPage() {
  const queryClient = useQueryClient();
  const integrationsQuery = useQuery({
    queryKey: ["integrations"],
    queryFn: api.listIntegrations,
  });
  const weixinSessionsQuery = useQuery({
    queryKey: ["weixin-sessions"],
    queryFn: api.listWeixinSessions,
  });
  const tokenQuery = useQuery({
    queryKey: ["ingest-token"],
    queryFn: api.getIngestToken,
  });
  const notificationQuery = useQuery({
    queryKey: ["notification-status"],
    queryFn: api.getNotificationStatus,
  });
  const [clickup, setClickup] = useState<ClickUpForm>({
    token: "",
    workspace_id: "",
    enabled: false,
  });
  const [slack, setSlack] = useState<SlackForm>({
    scan_interval_minutes: "15",
    initial_lookback_hours: "24",
    high_confidence_threshold: "0.85",
    review_confidence_threshold: "0.60",
    enabled: false,
  });
  const [alpha123, setAlpha123] = useState<Alpha123Form>({
    poll_interval_seconds: "120",
    fresh_interval_seconds: "600",
    include_warnings: false,
    enabled: false,
  });
  const [weixin, setWeixin] = useState<WeixinForm>({
    service_url: "http://127.0.0.1:18911",
    session_keys: [],
    enabled: false,
  });
  const hydrated = useRef(new Set<string>());
  const [feedback, setFeedback] = useState<Record<string, string>>({});
  const [testing, setTesting] = useState<Record<string, boolean>>({});

  useEffect(() => {
    const row = getIntegration(integrationsQuery.data, "clickup");
    if (!row || hydrated.current.has("clickup")) return;
    hydrated.current.add("clickup");
    const config = row.config;
    setClickup({
      token: "",
      workspace_id: String(config.workspace_id ?? ""),
      enabled: row.enabled,
    });
  }, [integrationsQuery.data]);

  useEffect(() => {
    const row = getIntegration(integrationsQuery.data, "weixin");
    if (!row || hydrated.current.has("weixin")) return;
    hydrated.current.add("weixin");
    setWeixin({
      service_url: String(row.config.service_url ?? "http://127.0.0.1:18911"),
      session_keys: Array.isArray(row.config.session_keys)
        ? row.config.session_keys.map(String)
        : [],
      enabled: row.enabled,
    });
  }, [integrationsQuery.data]);

  useEffect(() => {
    const row = getIntegration(integrationsQuery.data, "alpha123");
    if (!row || hydrated.current.has("alpha123")) return;
    hydrated.current.add("alpha123");
    const config = row.config;
    setAlpha123({
      poll_interval_seconds: String(config.poll_interval_seconds ?? "120"),
      fresh_interval_seconds: String(config.fresh_interval_seconds ?? "600"),
      include_warnings: Boolean(config.include_warnings ?? false),
      enabled: row.enabled,
    });
  }, [integrationsQuery.data]);

  useEffect(() => {
    const row = getIntegration(integrationsQuery.data, "slack");
    if (!row || hydrated.current.has("slack")) return;
    hydrated.current.add("slack");
    const config = row.config;
    setSlack({
      scan_interval_minutes: String(config.scan_interval_minutes ?? "15"),
      initial_lookback_hours: String(config.initial_lookback_hours ?? "24"),
      high_confidence_threshold: String(
        config.high_confidence_threshold ?? "0.85",
      ),
      review_confidence_threshold: String(
        config.review_confidence_threshold ?? "0.60",
      ),
      enabled: row.enabled,
    });
  }, [integrationsQuery.data]);

  async function persist(
    kind: Integration["kind"],
    enabled: boolean,
    config: Record<string, unknown>,
  ) {
    try {
      await api.saveIntegration(kind, enabled, {
        ...getIntegration(integrationsQuery.data, kind)?.config,
        ...config,
      });
      return true;
    } catch (e) {
      setFeedback((old) => ({ ...old, [kind]: (e as Error).message }));
      return false;
    }
  }

  async function saveClickUp(event: FormEvent) {
    event.preventDefault();
    const previous =
      getIntegration(integrationsQuery.data, "clickup")?.config || {};
    const config = {
      ...(clickup.token.trim() ? { token: clickup.token.trim() } : {}),
      workspace_id: clickup.workspace_id.trim(),
      poll_interval_seconds: previous.poll_interval_seconds ?? 300,
    };
    if (!(await persist("clickup", clickup.enabled, config))) return;
    setClickup(current => ({ ...current, token: "" }));
    setFeedback((old) => ({ ...old, clickup: "配置已保存" }));
    queryClient.invalidateQueries({ queryKey: ["integrations"] });
  }

  async function saveSlack(event: FormEvent) {
    event.preventDefault();
    const config = slackConfig();
    if (!(await persist("slack", slack.enabled, config))) return;
    setFeedback((old) => ({
      ...old,
      slack: "配置已保存，启用后会按计划调用 Codex 扫描",
    }));
    queryClient.invalidateQueries({ queryKey: ["integrations"] });
  }

  async function saveAlpha123(event: FormEvent) {
    event.preventDefault();
    const saved = await Promise.all([
      persist("alpha123", alpha123.enabled, alpha123Config()),
      persist("weixin", weixin.enabled, {
        service_url: weixin.service_url.trim(),
        session_keys: weixin.session_keys,
      }),
    ]);
    if (!saved.every(Boolean)) return;
    setFeedback((old) => ({
      ...old,
      alpha123: "Alpha123 与微信提醒配置已保存",
      weixin: "",
    }));
    queryClient.invalidateQueries({ queryKey: ["integrations"] });
  }

  function alpha123Config(): Record<string, unknown> {
    return {
      poll_interval_seconds: Number(alpha123.poll_interval_seconds) || 120,
      fresh_interval_seconds: Number(alpha123.fresh_interval_seconds) || 600,
      include_warnings: alpha123.include_warnings,
    };
  }

  function toggleWeixinSession(sessionKey: string) {
    setWeixin((current) => ({
      ...current,
      session_keys: current.session_keys.includes(sessionKey)
        ? current.session_keys.filter((key) => key !== sessionKey)
        : [...current.session_keys, sessionKey],
    }));
  }

  function slackConfig(): Record<string, unknown> {
    return {
      scan_interval_minutes: Number(slack.scan_interval_minutes) || 15,
      initial_lookback_hours: Number(slack.initial_lookback_hours) || 24,
      high_confidence_threshold: Number(slack.high_confidence_threshold),
      review_confidence_threshold: Number(slack.review_confidence_threshold),
    };
  }

  async function test(kind: "alpha123" | "clickup" | "slack" | "weixin") {
    setTesting((old) => ({ ...old, [kind]: true }));
    setFeedback((old) => ({ ...old, [kind]: "正在测试连接…" }));
    try {
      const config: Record<string, unknown> =
        kind === "weixin"
          ? {
              service_url: weixin.service_url.trim(),
              session_keys: weixin.session_keys,
            }
          : kind === "clickup"
            ? { ...clickup }
            : kind === "slack"
              ? slackConfig()
              : alpha123Config();
      const result = await api.testIntegration(kind, config);
      setFeedback((old) => ({
        ...old,
        [kind]: `连接成功：${JSON.stringify(result.identity)}`,
      }));
    } catch (error) {
      setFeedback((old) => ({
        ...old,
        [kind]: error instanceof Error ? error.message : "连接失败",
      }));
    } finally {
      await queryClient.invalidateQueries({ queryKey: ["integrations"] });
      setTesting((old) => ({ ...old, [kind]: false }));
    }
  }

  async function restore(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) return;
    if (
      !window.confirm(
        "恢复会替换当前任务及本地对话记录。系统会先自动保存当前快照，是否继续？",
      )
    )
      return;
    try {
      const payload = JSON.parse(await file.text());
      const result = await api.restoreBackup(payload);
      hydrated.current.clear();
      setFeedback((old) => ({
        ...old,
        backup: `恢复完成：${result.tasks} 个任务`,
      }));
      queryClient.invalidateQueries();
    } catch (error) {
      setFeedback((old) => ({
        ...old,
        backup: error instanceof Error ? error.message : "恢复失败",
      }));
    } finally {
      event.target.value = "";
    }
  }

  const clickupRow = getIntegration(integrationsQuery.data, "clickup");
  const slackRow = getIntegration(integrationsQuery.data, "slack");
  const alpha123Row = getIntegration(integrationsQuery.data, "alpha123");
  const weixinRow = getIntegration(integrationsQuery.data, "weixin");

  return (
    <div className="page settings-page">
      <div className="page-heading">
        <div>
          <div className="heading-icon">
            <Settings2 size={18} />
          </div>
          <h1>设置与连接器</h1>
          <p>把其他工具中的行动项汇聚到一个本地工作台</p>
        </div>
      </div>

      <div className="settings-grid">
        <section className="settings-card wide">
          <div className="settings-card-header">
            <div className="integration-logo alpha123-logo">
              <Alpha123Mark size={30} />
            </div>
            <div>
              <h2>Alpha123 空投通知</h2>
              <p>
                轮询 Alpha123 日历，将今日和未来空投导入收集中，保留自动提醒
              </p>
            </div>
            <label className="switch">
              <input
                type="checkbox"
                checked={alpha123.enabled}
                onChange={(event) =>
                  setAlpha123({ ...alpha123, enabled: event.target.checked })
                }
              />
              <span />
            </label>
          </div>
          <form onSubmit={saveAlpha123}>
            <div className="field-grid two">
              <label className="field">
                <span>检查间隔（秒，最少 60）</span>
                <input
                  type="number"
                  min="60"
                  max="3600"
                  value={alpha123.poll_interval_seconds}
                  onChange={(event) =>
                    setAlpha123({
                      ...alpha123,
                      poll_interval_seconds: event.target.value,
                    })
                  }
                />
              </label>
              <label className="field">
                <span>强制刷新间隔（秒，建议 600）</span>
                <input
                  type="number"
                  min="60"
                  max="3600"
                  value={alpha123.fresh_interval_seconds}
                  onChange={(event) =>
                    setAlpha123({
                      ...alpha123,
                      fresh_interval_seconds: event.target.value,
                    })
                  }
                />
              </label>
            </div>
            <div className="field-grid two alpha123-options">
              <div className="alpha123-reminder-rule">
                <strong>自动卖出点提醒</strong>
                <span>
                  T+3 定基准 · +30% 卖 40% · +50% 卖 30% · +80% 卖 20% ·
                  高点回撤 20% 卖 10% · 48 小时清仓提醒
                </span>
              </div>
              <label className="check-row alpha123-warning-option">
                <input
                  type="checkbox"
                  checked={alpha123.include_warnings}
                  onChange={(event) =>
                    setAlpha123({
                      ...alpha123,
                      include_warnings: event.target.checked,
                    })
                  }
                />
                同步预测项目并标记为待确认
              </label>
            </div>
            <p className="alpha123-meta-note">
              正式空投按创建时间去重，日期与时间按北京时间解析；已有任务会持续检查上游变化。
            </p>

            <div className="alpha123-weixin-panel">
              <div className="alpha123-weixin-header">
                <div className="weixin-mini-logo">
                  <MessageCircle size={16} />
                </div>
                <div>
                  <strong>微信提醒</strong>
                  <span>将 Alpha123 提醒发送到本地微信机器人</span>
                </div>
                <div className="alpha123-weixin-tools">
                  <button
                    type="button"
                    className="compact-button"
                    disabled={weixinSessionsQuery.isFetching}
                    onClick={() => weixinSessionsQuery.refetch()}
                  >
                    <RefreshCw size={13} />
                    刷新会话
                  </button>
                  <button
                    type="button"
                    className="compact-button"
                    disabled={testing.weixin}
                    onClick={() => test("weixin")}
                  >
                    <CheckCircle2 size={13} />
                    测试微信
                  </button>
                </div>
                <label className="switch compact-switch">
                  <input
                    type="checkbox"
                    checked={weixin.enabled}
                    onChange={(event) =>
                      setWeixin({ ...weixin, enabled: event.target.checked })
                    }
                  />
                  <span />
                </label>
              </div>
              <div className="alpha123-weixin-config">
                <label className="field compact-field">
                  <span>本地服务地址</span>
                  <input
                    value={weixin.service_url}
                    onChange={(event) =>
                      setWeixin({ ...weixin, service_url: event.target.value })
                    }
                    placeholder="http://127.0.0.1:18911"
                  />
                </label>
                <div className="weixin-session-field">
                  <div className="weixin-session-label">
                    <span>发送会话</span>
                    <small>已选 {weixin.session_keys.length} 个</small>
                  </div>
                  <div className="weixin-session-grid">
                    {(weixinSessionsQuery.data?.sessions ?? []).map(
                      (session) => {
                        const selected = weixin.session_keys.includes(
                          session.session_key,
                        );
                        const selectable = session.can_send || selected;
                        return (
                          <label
                            key={session.session_key}
                            title={
                              session.can_send
                                ? "可发送"
                                : selected
                                  ? "当前不可发送，可取消选择"
                                  : "需先从微信发送一条消息"
                            }
                            className={`weixin-session-card${selected ? " selected" : ""}${session.can_send ? "" : " unavailable"}${selectable ? "" : " disabled"}`}
                          >
                            <span className="session-status-dot" />
                            <strong>{session.remark}</strong>
                            <input
                              type="checkbox"
                              checked={selected}
                              disabled={!selectable}
                              onChange={() =>
                                toggleWeixinSession(session.session_key)
                              }
                            />
                          </label>
                        );
                      },
                    )}
                    {!weixinSessionsQuery.isLoading &&
                      !weixinSessionsQuery.data?.sessions.length && (
                        <div className="weixin-session-empty">暂无可选会话</div>
                      )}
                  </div>
                </div>
              </div>
              <p className="weixin-context-note">
                首次使用前，需先在微信中给机器人发送一条消息以建立会话。
              </p>
            </div>

            {weixinSessionsQuery.isError && (
              <div className="integration-error">
                读取微信会话失败：{weixinSessionsQuery.error.message}
              </div>
            )}
            <div className="integration-status-list">
              {alpha123Row?.last_sync_at && (
                <span>
                  上次同步{" "}
                  {new Date(alpha123Row.last_sync_at).toLocaleString("zh-CN")}
                </span>
              )}
              {weixinRow?.last_sync_at && (
                <span>
                  最近发送{" "}
                  {new Date(weixinRow.last_sync_at).toLocaleString("zh-CN")}
                </span>
              )}
            </div>
            {alpha123Row?.last_error &&
              !testing.alpha123 &&
              !feedback.alpha123?.startsWith("连接失败") && (
                <div className="integration-error">
                  {alpha123Row.last_error}
                </div>
              )}
            {weixinRow?.last_error && !feedback.weixin && (
              <div className="integration-error">{weixinRow.last_error}</div>
            )}
            {feedback.alpha123 && (
              <div
                className={
                  feedback.alpha123.startsWith("连接失败") ||
                  feedback.alpha123.startsWith("同步失败")
                    ? "integration-error"
                    : "compact-feedback"
                }
              >
                {feedback.alpha123}
              </div>
            )}
            {feedback.weixin && (
              <div
                className={
                  feedback.weixin.includes("失败")
                    ? "integration-error"
                    : "compact-feedback"
                }
              >
                {feedback.weixin}
              </div>
            )}

            <div className="card-actions alpha123-actions">
              <button
                type="button"
                className="button ghost"
                disabled={testing.alpha123}
                onClick={() => test("alpha123")}
              >
                <CheckCircle2 size={15} />
                测试 Alpha123
              </button>
              <button
                type="button"
                className="button ghost"
                onClick={async () => {
                  setFeedback((old) => ({
                    ...old,
                    alpha123: "正在同步 Alpha123…",
                  }));
                  try {
                    const result = await api.syncAlpha123();
                    setFeedback((old) => ({
                      ...old,
                      alpha123: `同步完成，新建 ${result.created} 个任务`,
                    }));
                    queryClient.invalidateQueries({
                      queryKey: ["agent-tasks"],
                    });
                    queryClient.invalidateQueries({
                      queryKey: ["integrations"],
                    });
                  } catch (error) {
                    setFeedback((old) => ({
                      ...old,
                      alpha123:
                        error instanceof Error
                          ? `同步失败：${error.message}`
                          : "同步失败",
                    }));
                  }
                }}
              >
                <RefreshCw size={15} />
                立即同步
              </button>
              <button
                type="button"
                className="button ghost"
                onClick={async () => {
                  setFeedback((old) => ({
                    ...old,
                    weixin: "正在发送最新 Alpha123 任务…",
                  }));
                  try {
                    const result = await api.sendLatestAlpha123ToWeixin();
                    const ids = result.message_ids
                      .map((item) => item.message_id ?? "-")
                      .join("、");
                    setFeedback((old) => ({
                      ...old,
                      weixin: `发送成功：任务 #${result.task_id}，消息 ${ids}`,
                    }));
                    queryClient.invalidateQueries({
                      queryKey: ["integrations"],
                    });
                  } catch (error) {
                    setFeedback((old) => ({
                      ...old,
                      weixin:
                        error instanceof Error
                          ? `发送失败：${error.message}`
                          : "发送失败",
                    }));
                  }
                }}
              >
                <MessageCircle size={15} />
                发送测试
              </button>
              <button className="button primary">
                <Save size={15} />
                保存全部
              </button>
            </div>
          </form>
        </section>

        <section className="settings-card wide">
          <div className="settings-card-header">
            <div className="integration-logo clickup-logo">CU</div>
            <div>
              <h2>ClickUp</h2>
              <p>每 5 分钟导入分配给你的待确认/待排期需求和新建/重新打开 Bug</p>
            </div>
            <label className="switch">
              <input
                type="checkbox"
                checked={clickup.enabled}
                onChange={(event) =>
                  setClickup({ ...clickup, enabled: event.target.checked })
                }
              />
              <span />
            </label>
          </div>
          <form onSubmit={saveClickUp}>
            <div className="field-grid two">
              <label className="field">
                <span>Personal Token</span>
                <input
                  type="password"
                  value={clickup.token}
                  onChange={(event) =>
                    setClickup({ ...clickup, token: event.target.value })
                  }
                  autoComplete="off"
                  placeholder={clickupRow?.config.has_token ? "已保存，留空保留原值" : "输入个人访问令牌"}
                />
              </label>
              <label className="field">
                <span>Workspace ID</span>
                <input
                  value={clickup.workspace_id}
                  onChange={(event) =>
                    setClickup({ ...clickup, workspace_id: event.target.value })
                  }
                />
              </label>
            </div>
            <div className="inline-feedback">
              需求范围：Product / 实现中（待确认、待排期）；Bug 范围：QA
              / 缺陷列表（新、重新打开）。新增任务由 Codex
              自动评估推进，原有任务保留在收集中。
            </div>
            {clickupRow?.last_error &&
              !testing.clickup &&
              !feedback.clickup?.startsWith("连接失败") && (
                <div className="integration-error">{clickupRow.last_error}</div>
              )}
            {feedback.clickup && (
              <div
                className={
                  feedback.clickup.startsWith("连接失败")
                    ? "integration-error"
                    : "inline-feedback"
                }
              >
                {feedback.clickup}
              </div>
            )}
            <div className="card-actions">
              <button
                type="button"
                className="button ghost"
                onClick={() => test("clickup")}
              >
                <CheckCircle2 size={15} />
                测试连接
              </button>
              <button
                type="button"
                className="button ghost"
                onClick={async () => {
                  const result = await api.syncClickUp();
                  setFeedback((old) => ({
                    ...old,
                    clickup: `同步完成，新建 ${result.created} 个任务`,
                  }));
                }}
              >
                <RefreshCw size={15} />
                立即同步
              </button>
              <button className="button primary">
                <Save size={15} />
                保存 ClickUp
              </button>
            </div>
          </form>
        </section>

        <section className="settings-card wide">
          <div className="settings-card-header">
            <div className="integration-logo slack-logo">
              <MessageSquare size={19} />
            </div>
            <div>
              <h2>Codex Slack Bridge</h2>
              <p>
                定时使用你已授权的 Codex Slack Connector，识别真正需要跟进的消息
              </p>
            </div>
            <label className="switch">
              <input
                type="checkbox"
                checked={slack.enabled}
                onChange={(event) =>
                  setSlack({ ...slack, enabled: event.target.checked })
                }
              />
              <span />
            </label>
          </div>
          <form onSubmit={saveSlack}>
            <div className="field-grid two">
              <label className="field">
                <span>扫描间隔（分钟，最少 5）</span>
                <input
                  type="number"
                  min="5"
                  value={slack.scan_interval_minutes}
                  onChange={(event) =>
                    setSlack({
                      ...slack,
                      scan_interval_minutes: event.target.value,
                    })
                  }
                />
              </label>
              <label className="field">
                <span>首次回看（小时）</span>
                <input
                  type="number"
                  min="1"
                  max="168"
                  value={slack.initial_lookback_hours}
                  onChange={(event) =>
                    setSlack({
                      ...slack,
                      initial_lookback_hours: event.target.value,
                    })
                  }
                />
              </label>
            </div>
            <div className="field-grid two">
              <label className="field">
                <span>自动创建阈值</span>
                <input
                  type="number"
                  min="0"
                  max="1"
                  step="0.05"
                  value={slack.high_confidence_threshold}
                  onChange={(event) =>
                    setSlack({
                      ...slack,
                      high_confidence_threshold: event.target.value,
                    })
                  }
                />
              </label>
              <label className="field">
                <span>待确认阈值</span>
                <input
                  type="number"
                  min="0"
                  max="1"
                  step="0.05"
                  value={slack.review_confidence_threshold}
                  onChange={(event) =>
                    setSlack({
                      ...slack,
                      review_confidence_threshold: event.target.value,
                    })
                  }
                />
              </label>
            </div>
            <div className="inline-feedback">
              每次成功扫描会记录截止时间，下次从该时间前 2
              分钟增量补扫；消息按来源和消息 ID 幂等去重。扫描所有可访问频道中
              @你的消息，以及私聊和群私聊。
            </div>
            {slackRow?.last_sync_at && (
              <div className="inline-feedback">
                上次成功扫描：
                {new Date(slackRow.last_sync_at).toLocaleString("zh-CN")}
              </div>
            )}
            {slackRow?.last_error &&
              !testing.slack &&
              !feedback.slack?.startsWith("连接失败") && (
                <div className="integration-error">{slackRow.last_error}</div>
              )}
            {feedback.slack && (
              <div
                className={
                  feedback.slack.startsWith("连接失败")
                    ? "integration-error"
                    : "inline-feedback"
                }
              >
                {feedback.slack}
              </div>
            )}
            <div className="card-actions">
              <button
                type="button"
                className="button ghost"
                onClick={() => test("slack")}
              >
                <CheckCircle2 size={15} />
                测试 Codex + Slack
              </button>
              <button
                type="button"
                className="button ghost"
                onClick={async () => {
                  setFeedback((old) => ({
                    ...old,
                    slack: "Codex 正在扫描 Slack…",
                  }));
                  try {
                    const result = await api.syncSlack();
                    setFeedback((old) => ({
                      ...old,
                      slack: `扫描完成：新建 ${result.created}，其中待确认 ${result.review_required}，重复 ${result.duplicates}，忽略 ${result.ignored}`,
                    }));
                    queryClient.invalidateQueries({
                      queryKey: ["agent-tasks"],
                    });
                    queryClient.invalidateQueries({
                      queryKey: ["integrations"],
                    });
                  } catch (error) {
                    setFeedback((old) => ({
                      ...old,
                      slack:
                        error instanceof Error ? error.message : "扫描失败",
                    }));
                  }
                }}
              >
                <RefreshCw size={15} />
                立即扫描
              </button>
              <button className="button primary">
                <Save size={15} />
                保存 Bridge
              </button>
            </div>
          </form>
        </section>

        <section className="settings-card">
          <div className="settings-card-header">
            <div className="integration-logo api-logo">
              <KeyRound size={19} />
            </div>
            <div>
              <h2>通用接入 API</h2>
              <p>供 Email、Codex 和其他自动化工具创建任务</p>
            </div>
          </div>
          <label className="field">
            <span>Bearer Token</span>
            <div className="token-field">
              <input type="password" readOnly aria-label="通用接入 Token" value={tokenQuery.data?.token ?? ""} />
              <button
                className="icon-button"
                aria-label="复制 Token"
                onClick={() =>
                  navigator.clipboard.writeText(tokenQuery.data?.token ?? "")
                }
              >
                <Clipboard size={16} />
              </button>
            </div>
          </label>
          <div className="card-actions">
            <button
              className="button ghost"
              onClick={async () => {
                await api.regenerateIngestToken();
                queryClient.invalidateQueries({ queryKey: ["ingest-token"] });
              }}
            >
              <RefreshCw size={15} />
              重新生成
            </button>
          </div>
        </section>

        <section className="settings-card">
          <div className="settings-card-header">
            <div className="integration-logo backup-logo">
              <CloudDownload size={19} />
            </div>
            <div>
              <h2>备份与恢复</h2>
              <p>
                备份包含任务和对话记录，不含连接器 Token；Codex
                原始会话及附件保存在本机
              </p>
            </div>
          </div>
          {feedback.backup && (
            <div className="inline-feedback">{feedback.backup}</div>
          )}
          <div className="backup-actions">
            <a className="button primary" href={backupUrl}>
              <CloudDownload size={15} />
              导出备份
            </a>
            <label className="button ghost file-button">
              <Upload size={15} />
              从备份恢复
              <input
                type="file"
                accept="application/json,.json"
                onChange={restore}
              />
            </label>
          </div>
          <div
            className={`notification-health ${notificationQuery.data?.ok === false ? "failed" : ""}`}
          >
            <CheckCircle2 size={14} />
            {notificationQuery.data?.ok === false
              ? `macOS 通知有 ${notificationQuery.data.failed_count} 次失败：${notificationQuery.data.latest_error}`
              : "macOS 系统通知通道正常"}
          </div>
        </section>
      </div>
    </div>
  );
}
