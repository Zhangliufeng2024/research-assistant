/* REST 封装：超时 + 错误归一（移植自旧前端 api.js）。
 *
 * P1-3：所有请求自动附带本地 API token（后端在入口 HTML 注入到 window）。
 * token 缺失时不附加头——裸跑后端（测试/嵌入）不启用 token，行为不变。
 * 用 Headers 合并而不是展开对象：upload 不能手设 Content-Type（边界由
 * 浏览器生成），合并方式必须保留这一特性。
 */
import { apiToken } from "./apiToken";
import type { StageRerunRequest, StageRerunResponse } from "./types";

export interface ApiRequestOptions {
  signal?: AbortSignal;
  timeoutMs?: number;
}

/** HTTP 非 2xx 错误：保留状态码与原始 detail，便于调用方区分 4xx/5xx 并呈现可读校验信息。 */
export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

function formatApiDetail(detail: unknown): string {
  if (typeof detail === "string") return detail.trim();
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (typeof item === "string") return item.trim();
        if (item && typeof item === "object") {
          const obj = item as { loc?: unknown; msg?: unknown; message?: unknown };
          const loc = Array.isArray(obj.loc) ? obj.loc.map(String).join(".") : "";
          const msg =
            typeof obj.msg === "string"
              ? obj.msg.trim()
              : typeof obj.message === "string"
                ? obj.message.trim()
                : "";
          if (loc && msg) return `${loc}: ${msg}`;
          if (msg) return msg;
          try {
            return JSON.stringify(item);
          } catch {
            return "";
          }
        }
        return item == null ? "" : String(item);
      })
      .filter(Boolean);
    return parts.join("; ");
  }
  if (detail && typeof detail === "object") {
    const obj = detail as { msg?: unknown; message?: unknown };
    if (typeof obj.message === "string" && obj.message.trim()) return obj.message.trim();
    if (typeof obj.msg === "string" && obj.msg.trim()) return obj.msg.trim();
    try {
      return JSON.stringify(detail);
    } catch {
      return "";
    }
  }
  return "";
}

export async function authedFetch(
  url: string,
  opts: RequestInit = {},
  timeoutMs = 15000,
): Promise<Response> {
  const ctrl = new AbortController();
  const extSignal = opts.signal;
  const onExtAbort = () => ctrl.abort(extSignal?.reason);
  if (extSignal) {
    if (extSignal.aborted) {
      ctrl.abort(extSignal.reason);
    } else {
      extSignal.addEventListener("abort", onExtAbort, { once: true });
    }
  }
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  const headers = new Headers(opts.headers);
  const token = apiToken();
  if (token) headers.set("X-RA-Token", token);
  try {
    const res = await fetch(url, { ...opts, headers, signal: ctrl.signal });
    if (!res.ok) {
      let rawDetail: unknown = undefined;
      let message = "";
      try {
        const body = (await res.json()) as { detail?: unknown; message?: unknown };
        rawDetail = body?.detail !== undefined ? body.detail : body?.message;
        message = formatApiDetail(rawDetail);
      } catch {
        /* 非 JSON 错误体 */
      }
      throw new ApiError(res.status, message || `HTTP ${res.status}`, rawDetail);
    }
    return res;
  } finally {
    clearTimeout(timer);
    extSignal?.removeEventListener("abort", onExtAbort);
  }
}

async function request<T>(
  url: string,
  opts: RequestInit = {},
  timeoutMs = 15000,
): Promise<T> {
  const res = await authedFetch(url, opts, timeoutMs);
  const ct = res.headers.get("content-type") || "";
  return (ct.includes("application/json")
    ? await res.json()
    : await res.text()) as T;
}

function filenameFromDisposition(header: string | null, fallback: string): string {
  if (!header) return fallback;
  const utf8 = header.match(/filename\*=UTF-8''([^;]+)/i);
  if (utf8?.[1]) {
    try {
      return decodeURIComponent(utf8[1].trim());
    } catch {
      /* 畸形编码回退普通文件名 */
    }
  }
  const plain = header.match(/filename="([^"]+)"/i) || header.match(/filename=([^;]+)/i);
  return plain?.[1]?.trim() || fallback;
}

export const api = {
  get: <T>(url: string, opts?: ApiRequestOptions) =>
    request<T>(url, opts?.signal ? { signal: opts.signal } : {}, opts?.timeoutMs),
  /** timeoutMs 可选：默认 15s 不足以覆盖较慢的一次性生成（如提示词增强
   * 后端 45s），调用方按需放宽；与 upload 的尾部可选超时同风格。 */
  post: <T>(url: string, body?: unknown, timeoutMs?: number) =>
    request<T>(
      url,
      {
        method: "POST",
        headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
        body: body !== undefined ? JSON.stringify(body) : undefined,
      },
      timeoutMs,
    ),
  put: <T>(url: string, body?: unknown, opts?: ApiRequestOptions) =>
    request<T>(
      url,
      {
        method: "PUT",
        headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
        body: body !== undefined ? JSON.stringify(body) : undefined,
        ...(opts?.signal ? { signal: opts.signal } : {}),
      },
      opts?.timeoutMs,
    ),
  patch: <T>(url: string, body?: unknown, opts?: ApiRequestOptions) =>
    request<T>(
      url,
      {
        method: "PATCH",
        headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
        body: body !== undefined ? JSON.stringify(body) : undefined,
        ...(opts?.signal ? { signal: opts.signal } : {}),
      },
      opts?.timeoutMs,
    ),
  del: <T>(url: string, opts?: ApiRequestOptions) =>
    request<T>(
      url,
      { method: "DELETE", ...(opts?.signal ? { signal: opts.signal } : {}) },
      opts?.timeoutMs,
    ),
  /** multipart 上传（R16 附件）：不可手设 Content-Type——边界由浏览器生成。
   * 超时放宽：附件可能远大于 JSON 负载。 */
  upload: <T>(url: string, form: FormData, timeoutMs = 120_000) =>
    request<T>(url, { method: "POST", body: form }, timeoutMs),
  /** 携带本地 API token 拉取二进制资源并创建临时 Blob URL（调用方负责 revoke）。 */
  fetchBlobUrl: async (url: string, timeoutMs = 60_000): Promise<string> => {
    const res = await authedFetch(url, {}, timeoutMs);
    const blob = await res.blob();
    return URL.createObjectURL(blob);
  },
  /** 携带本地 API token 触发文件下载，替代裸 <a href> 以兼容 token 鉴权。 */
  download: async (
    url: string,
    fallbackName: string,
    timeoutMs = 120_000,
  ): Promise<void> => {
    const res = await authedFetch(url, {}, timeoutMs);
    const blob = await res.blob();
    const filename = filenameFromDisposition(
      res.headers.get("content-disposition"),
      fallbackName,
    );
    const objectUrl = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = objectUrl;
    anchor.download = filename;
    document.body.appendChild(anchor);
    try {
      anchor.click();
    } finally {
      anchor.remove();
      setTimeout(() => {
        if (typeof URL.revokeObjectURL === "function") {
          URL.revokeObjectURL(objectUrl);
        }
      }, 1000);
    }
  },
};

/** 构造阶段重跑请求体（REST / WS 共用）。 */
export function buildStageRerunPayload(opts: StageRerunRequest): Record<string, unknown> {
  const payload: Record<string, unknown> = {
    start_from_stage: opts.start_from_stage,
  };
  if (opts.rerun_targets && opts.rerun_targets.length > 0) {
    payload.rerun_targets = opts.rerun_targets;
  }
  const inst = typeof opts.instructions === "string" ? opts.instructions.trim() : "";
  if (inst) {
    payload.instructions = inst;
  }
  if (opts.stage_instructions) {
    payload.stage_instructions = opts.stage_instructions;
  }
  return payload;
}

/** 从指定流水线阶段重跑已有任务（POST /api/tasks/{taskId}/rerun）。 */
export function rerunTaskStage(
  taskId: string,
  opts: StageRerunRequest,
): Promise<StageRerunResponse> {
  return api.post<StageRerunResponse>(
    `/api/tasks/${encodeURIComponent(taskId)}/rerun`,
    buildStageRerunPayload(opts),
  );
}
