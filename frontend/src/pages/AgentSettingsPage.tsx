import { FormEvent, useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Folder, Plus, X } from "lucide-react";
import { agentApi } from "../agent";
import { SettingsPage } from "./SettingsPage";
import { CodexMark } from "../components/CodexMark";
export function AgentSettingsPage() {
  const query = useQuery({
    queryKey: ["agent-settings"],
    queryFn: agentApi.settings,
  });
  const client = useQueryClient();
  const [defaultDir, setDefaultDir] = useState("");
  const [dirs, setDirs] = useState<string[]>([]);
  const [path, setPath] = useState("");
  const [notice, setNotice] = useState("");
  const [saving, setSaving] = useState(false);
  const [initialized, setInitialized] = useState(false);
  useEffect(() => {
    if (query.data && !initialized) {
      setDefaultDir(query.data.default_workdir);
      setDirs(query.data.directories);
      setInitialized(true);
    }
  }, [query.data, initialized]);
  async function save(e: FormEvent) {
    e.preventDefault();
    setSaving(true);
    try {
      await agentApi.saveSettings({
        default_workdir: defaultDir,
        directories: dirs,
      });
      await client.invalidateQueries({ queryKey: ["agent-settings"] });
      setNotice("已保存");
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setSaving(false);
    }
  }
  return (
    <div className="agent-settings">
      <header>
        <div className="page-eyebrow">MAKE YOURSELF AT HOME</div>
        <h1>设置</h1>
        <p>连接本机 Codex，把工作交给熟悉的环境。</p>
      </header>
      <form className="runtime-settings" onSubmit={save}>
        <div className="runtime-header">
          <span className="welcome-symbol"><CodexMark /></span>
          <div>
            <h2>Codex</h2>
            <p>
              {query.data?.available
                ? "已在本机检测到 Codex"
                : "尚未检测到 Codex，请先安装并登录"}
            </p>
          </div>
          <span
            className={`connection-badge ${query.data?.available ? "ready" : ""}`}
          >
            {query.data?.available ? "已连接" : "未连接"}
          </span>
        </div>
        <label className="a-field">
          默认工作目录
          <input
            placeholder="例如 /path/to/projects"
            value={defaultDir}
            onChange={(e) => setDefaultDir(e.target.value)}
          />
          <small>留空时，每个任务使用独立本地目录。启动会话后目录固定。</small>
        </label>
        <label className="a-field">常用目录</label>
        <div className="saved-paths">
          {dirs.map((dir) => (
            <div key={dir}>
              <Folder size={14} />
              <span>{dir}</span>
              <button
                type="button"
                className="a-icon"
                aria-label={`移除目录 ${dir}`}
                onClick={() => setDirs(dirs.filter((d) => d !== dir))}
              >
                <X size={13} />
              </button>
            </div>
          ))}
        </div>
        <div className="add-directory">
          <input
            aria-label="添加常用目录"
            value={path}
            onChange={(e) => setPath(e.target.value)}
            placeholder="粘贴本地目录路径"
          />
          <button
            type="button"
            className="a-button"
            onClick={() => {
              if (path.trim() && !dirs.includes(path.trim()))
                setDirs([...dirs, path.trim()]);
              setPath("");
            }}
          >
            <Plus size={14} />
            添加
          </button>
        </div>
        <footer>
          <span role="status">{notice}</span>
          <button className="a-button primary" disabled={saving}>
            <Check size={14} />
            {saving ? "保存中…" : "保存设置"}
          </button>
        </footer>
      </form>
      <a className="a-button" href="#/workflows">查看和配置工作流 →</a>
      <details className="integration-disclosure">
        <summary>
          <span>
            外部接入与数据<small>ClickUp、Slack、Alpha123 与备份</small>
          </span>
          <Plus size={16} />
        </summary>
        <SettingsPage />
      </details>
    </div>
  );
}
