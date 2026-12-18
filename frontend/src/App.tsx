import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowUpRight,
  Bell,
  Check,
  Circle,
  LayoutDashboard,
  GitBranch,
  Moon,
  Search,
  Settings2,
  Sun,
  X,
} from "lucide-react";
import { api, eventsUrl } from "./api";
import { agentApi, navigate } from "./agent";
import { Workspace } from "./pages/Workspace";
import { TaskDetail } from "./pages/TaskDetail";
import { AgentSettingsPage } from "./pages/AgentSettingsPage";
import { WorkflowsPage } from "./pages/WorkflowsPage";
import { CodexMark } from "./components/CodexMark";

function useRoute() {
  const [route, setRoute] = useState(() => location.hash.slice(1) || "/");
  useEffect(() => {
    const update = () => setRoute(location.hash.slice(1) || "/");
    window.addEventListener("hashchange", update);
    return () => window.removeEventListener("hashchange", update);
  }, []);
  return route;
}
export default function App() {
  const route = useRoute();
  const client = useQueryClient();
  const [search, setSearch] = useState("");
  const [online, setOnline] = useState(false);
  const [theme, setTheme] = useState(
    () => localStorage.getItem("theme") || "system",
  );
  const [reminders, setReminders] = useState<{ id: number; title: string }[]>(
    [],
  );
  const searchRef = useRef<HTMLInputElement>(null);
  const settings = useQuery({
    queryKey: ["agent-settings"],
    queryFn: agentApi.settings,
  });
  const match = route.match(/^\/tasks\/(\d+)$/);
  const detailId = match ? Number(match[1]) : null;
  const isSettings = route === "/settings";
  const isWorkflows = route === "/workflows";
  useEffect(() => {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const apply = () => {
      document.documentElement.dataset.theme =
        theme === "system" ? (media.matches ? "dark" : "light") : theme;
    };
    apply();
    localStorage.setItem("theme", theme);
    media.addEventListener("change", apply);
    return () => media.removeEventListener("change", apply);
  }, [theme]);
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === "k") {
        e.preventDefault();
        navigate("/");
        searchRef.current?.focus();
      }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, []);
  useEffect(() => {
    const source = new EventSource(eventsUrl);
    const refresh = () => {
      client.invalidateQueries({ queryKey: ["agent-tasks"] });
      client.invalidateQueries({ queryKey: ["agent-detail"] });
    };
    source.onopen = () => {
      setOnline(true);
      refresh();
    };
    source.onerror = () => setOnline(false);
    source.addEventListener("agent_update", refresh);
    source.addEventListener("connector_sync", () => {
      refresh();
      client.invalidateQueries({ queryKey: ["integrations"] });
    });
    source.addEventListener("reminder", (e) => {
      const data = JSON.parse((e as MessageEvent).data);
      setReminders((old) => [...old.filter((r) => r.id !== data.id), data]);
      refresh();
    });
    return () => source.close();
  }, [client]);
  return (
    <div className="agent-app">
      <aside className="agent-sidebar">
        <a className="agent-brand" href="#/" aria-label="Super Todo 首页">
          <span className="agent-logo">
            <Check size={19} strokeWidth={2.7} />
          </span>
          <strong>
            super todo<span className="brand-dot">.</span>
          </strong>
        </a>
        <div className="workspace-caption">PERSONAL WORKSPACE</div>
        <label className="agent-search">
          <Search size={15} />
          <input
            ref={searchRef}
            aria-label="搜索任务"
            placeholder="搜索任务…"
            value={search}
            onFocus={() => navigate("/")}
            onChange={(e) => setSearch(e.target.value)}
          />
          {search ? (
            <button aria-label="清除搜索" onClick={() => setSearch("")}>
              <X size={12} />
            </button>
          ) : (
            <kbd>⌘ K</kbd>
          )}
        </label>
        <nav aria-label="主导航">
          <a className={!isSettings && !isWorkflows ? "selected" : ""} href="#/">
            <LayoutDashboard size={17} />
            任务看板
            <span className="nav-current-dot" />
          </a>
          <a className={isWorkflows ? "selected" : ""} href="#/workflows">
            <GitBranch size={17} />工作流
          </a>
          <a className={isSettings ? "selected" : ""} href="#/settings">
            <Settings2 size={17} />
            设置
          </a>
        </nav>
        <div className="sidebar-bottom">
          <div className="codex-identity">
            <span className="codex-symbol"><CodexMark /></span>
            <div>
              <strong>Codex</strong>
              <small>
                <Circle
                  size={6}
                  fill="currentColor"
                  className={
                    online && settings.data?.available ? "status-online" : ""
                  }
                />
                {!online
                  ? "正在连接本地服务"
                  : settings.data?.available
                    ? "本地已连接"
                    : "尚未找到 Codex"}
              </small>
            </div>
          </div>
          <div className="sidebar-bottom-line">
            <span>只属于你的工作空间</span>
            <button
              className="a-icon"
              aria-label="切换深浅色"
              title={
                theme === "system"
                  ? "跟随系统"
                  : theme === "light"
                    ? "浅色模式"
                    : "深色模式"
              }
              onClick={() =>
                setTheme(
                  theme === "system"
                    ? "light"
                    : theme === "light"
                      ? "dark"
                      : "system",
                )
              }
            >
              {theme === "dark" ? <Moon size={15} /> : <Sun size={15} />}
            </button>
          </div>
        </div>
      </aside>
      <main className="agent-main">
        <div hidden={Boolean(detailId) || isSettings || isWorkflows}>
          <Workspace search={search} />
        </div>
        {detailId && <TaskDetail key={detailId} id={detailId} />}
        {isSettings && <AgentSettingsPage />}
        {isWorkflows && <WorkflowsPage />}
      </main>
      <div className="reminder-stack">
        {reminders.map((item) => (
          <article className="reminder-toast" key={item.id}>
            <Bell size={18} />
            <div>
              <strong>{item.title}</strong>
              <div className="reminder-actions">
                <button
                  onClick={() => {
                    navigate(`/tasks/${item.id}`);
                    setReminders((old) => old.filter((r) => r.id !== item.id));
                  }}
                >
                  查看任务 <ArrowUpRight size={12} />
                </button>
                <button
                  onClick={async () => {
                    await api.snoozeTask(item.id, 10);
                    setReminders((old) => old.filter((r) => r.id !== item.id));
                  }}
                >
                  10 分钟后
                </button>
                <button
                  onClick={() =>
                    setReminders((old) => old.filter((r) => r.id !== item.id))
                  }
                >
                  知道了
                </button>
              </div>
            </div>
          </article>
        ))}
      </div>
    </div>
  );
}
