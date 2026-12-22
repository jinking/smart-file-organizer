import { useCallback, useEffect, useState } from "react";
import { errorText, get } from "./api";
import type { Meta } from "./types";
import TaskPage from "./pages/TaskPage";
import ReviewPage from "./pages/ReviewPage";
import PreviewPage from "./pages/PreviewPage";
import ExecutionPage from "./pages/ExecutionPage";

export type Page = "task" | "review" | "preview" | "execution";
export type Route = { page: "home" } | { page: Page; taskId: string };

function parseHash(): Route {
  const raw = window.location.hash.replace(/^#\/?/, "");
  const parts = raw.split("/").filter(Boolean);
  if (parts[0] === "task" && parts[1]) {
    const page = (parts[2] as Page) || "task";
    if (page === "task" || page === "review" || page === "preview" || page === "execution") {
      return { page, taskId: decodeURIComponent(parts[1]) };
    }
    return { page: "task", taskId: decodeURIComponent(parts[1]) };
  }
  return { page: "home" };
}

export function toHash(route: Route): string {
  if (route.page === "home") return "#/";
  return route.page === "task" ? `#/task/${encodeURIComponent(route.taskId)}` : `#/task/${encodeURIComponent(route.taskId)}/${route.page}`;
}

const STEPS: { page: Page; label: string }[] = [
  { page: "task", label: "① 任务与分析" },
  { page: "review", label: "② 分类审核" },
  { page: "preview", label: "③ 整理预览" },
  { page: "execution", label: "④ 执行与报告" },
];

export default function App() {
  const [route, setRoute] = useState<Route>(parseHash);
  const [meta, setMeta] = useState<Meta | null>(null);
  const [bootError, setBootError] = useState<string | null>(null);

  useEffect(() => {
    const onHash = () => setRoute(parseHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    get<Meta>("/api/v1/meta")
      .then(setMeta)
      .catch((e) => setBootError(errorText(e)));
  }, []);

  const navigate = useCallback((r: Route) => {
    const h = toHash(r);
    if (window.location.hash !== h) window.location.hash = h;
    else setRoute(r);
  }, []);

  const taskId = route.page === "home" ? null : route.taskId;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo">SFO</span>
          <div>
            <div className="brand-title">智能文件整理工作台</div>
            <div className="brand-sub">分析 → 人工审核 → 确认 → 仅复制整理 · 原件只读</div>
          </div>
        </div>
        <nav className="steps" aria-label="流程步骤">
          <a
            className={`step ${route.page === "task" || route.page === "home" ? "active" : ""}`}
            href={taskId ? toHash({ page: "task", taskId }) : "#/"}
          >
            {STEPS[0].label}
          </a>
          {STEPS.slice(1).map((s) => (
            <a
              key={s.page}
              className={`step ${route.page === s.page ? "active" : ""} ${taskId ? "" : "disabled"}`}
              href={taskId ? toHash({ page: s.page, taskId }) : "#/"}
              aria-disabled={!taskId}
              onClick={(e) => {
                if (!taskId) e.preventDefault();
              }}
            >
              {s.label}
            </a>
          ))}
        </nav>
        <div className="provider-chip" title={meta ? `${meta.provider.provider} / ${meta.provider.base_url}` : ""}>
          {meta ? (
            <>
              <span className="dot" />
              {meta.provider.model}
            </>
          ) : (
            "连接本地服务…"
          )}
        </div>
      </header>

      {bootError && (
        <div className="banner error" role="alert">
          无法连接本地服务：{bootError}
        </div>
      )}

      <main className="main">
        {route.page === "home" && <TaskPage meta={meta} taskId={null} navigate={navigate} />}
        {route.page === "task" && <TaskPage meta={meta} taskId={route.taskId} navigate={navigate} />}
        {route.page === "review" && <ReviewPage taskId={route.taskId} navigate={navigate} />}
        {route.page === "preview" && <PreviewPage taskId={route.taskId} navigate={navigate} />}
        {route.page === "execution" && <ExecutionPage taskId={route.taskId} navigate={navigate} />}
      </main>

      <footer className="footer">
        本地回环服务 · 分析阶段不创建目标目录 · 仅固定界面确认后复制 · 不覆盖、不删除、不移动原件
      </footer>
    </div>
  );
}
