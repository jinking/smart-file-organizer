// Minimal same-origin API client. The CSRF token lives only in memory; the
// session id is an HttpOnly cookie set by POST /api/v1/session.

let csrfToken: string | null = null;
// Single-flight guard: a page load fires several API calls in parallel. Without
// it every call would POST /session on its own, each overwriting the shared
// HttpOnly cookie, and all but the last token would mismatch (CSRF_INVALID).
let sessionPromise: Promise<string> | null = null;

export class ApiError extends Error {
  status: number;
  code: string;
  details: unknown;
  constructor(status: number, code: string, message: string, details?: unknown) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export function errorText(e: unknown): string {
  if (e instanceof ApiError) return `${e.code}：${e.message}`;
  if (e instanceof Error) return e.message;
  return String(e);
}

export function errorCode(e: unknown): string {
  return e instanceof ApiError ? e.code : "";
}

async function createSession(): Promise<string> {
  if (sessionPromise) return sessionPromise;
  sessionPromise = (async () => {
    try {
      const r = await fetch("/api/v1/session", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) {
        throw new ApiError(r.status, data?.code || "SESSION_FAILED", data?.message || "无法建立本地会话");
      }
      const token = data.csrf_token as string;
      csrfToken = token;
      return token;
    } finally {
      sessionPromise = null;
    }
  })();
  return sessionPromise;
}

export async function ensureSession(): Promise<void> {
  if (!csrfToken) await createSession();
}

export async function api<T>(method: string, path: string, body?: unknown): Promise<T> {
  const extra: Record<string, string> = {};
  if (body !== undefined) extra["Content-Type"] = "application/json";
  const payload = body !== undefined ? JSON.stringify(body) : undefined;

  let r: Response | null = null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    await ensureSession();
    const usedToken = csrfToken as string;
    r = await fetch(path, {
      method,
      credentials: "same-origin",
      headers: { ...extra, "X-CSRF-Token": usedToken },
      body: payload,
    });
    if (r.status !== 403) break;
    // Session may have expired (server restarted) or another tab re-created it.
    // Re-create once (single-flight) and retry; this only re-establishes the
    // local session, it never approves anything.
    const peek = await r.clone().json().catch(() => ({}));
    if (peek?.code !== "APPROVAL_REQUIRED" && peek?.code !== "CSRF_INVALID") break;
    // If another in-flight call already refreshed the token, just retry with it.
    if (csrfToken === usedToken) {
      csrfToken = null;
      await createSession();
    }
  }
  if (r === null) throw new ApiError(0, "NETWORK_ERROR", "请求未发送");
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("application/json") ? await r.json() : await r.text();
  if (!r.ok) {
    const code = (data && data.code) || `HTTP_${r.status}`;
    const message = (data && data.message) || String(data);
    throw new ApiError(r.status, code, message, data && data.details);
  }
  return data as T;
}

export function get<T>(path: string): Promise<T> {
  return api<T>("GET", path);
}

export function post<T>(path: string, body?: unknown): Promise<T> {
  return api<T>("POST", path, body ?? {});
}

export function put<T>(path: string, body?: unknown): Promise<T> {
  return api<T>("PUT", path, body ?? {});
}

export function patch<T>(path: string, body?: unknown): Promise<T> {
  return api<T>("PATCH", path, body ?? {});
}

export function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export async function downloadWithAuth(path: string, filename: string): Promise<void> {
  await ensureSession();
  const r = await fetch(path, {
    method: "GET",
    credentials: "same-origin",
    headers: { "X-CSRF-Token": csrfToken as string },
  });
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    throw new ApiError(r.status, data?.code || `HTTP_${r.status}`, data?.message || "下载失败");
  }
  const blob = await r.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export function formatBytes(n: number | null | undefined): string {
  const v = Number(n || 0);
  if (v < 1024) return `${v} B`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
  return `${(v / 1024 / 1024).toFixed(2)} MB`;
}

export function shortSha(s: string | null | undefined): string {
  if (!s) return "—";
  return s.length > 12 ? `${s.slice(0, 12)}…` : s;
}

export function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("zh-CN", { hour12: false });
}
