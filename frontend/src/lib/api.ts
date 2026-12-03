/* REST 封装：超时 + 错误归一（移植自旧前端 api.js）。
 *
 * P1-3：所有请求自动附带本地 API token（后端在入口 HTML 注入到 window）。
 * token 缺失时不附加头——裸跑后端（测试/嵌入）不启用 token，行为不变。
 * 用 Headers 合并而不是展开对象：upload 不能手设 Content-Type（边界由
 * 浏览器生成），合并方式必须保留这一特性。
 */
import { apiToken } from "./apiToken";
import type { StageRerunRequest, StageRerunResponse } from "./types";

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
      let detail = "";
      try {
        detail = ((await res.json()) as { detail?: string })?.detail || "";
      } catch {
        /* 非 JSON 错误体 */
      }
      throw new Error(detail || `HTTP ${res.status}`);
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
  get: <T>(url: string) => request<T>(url),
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
  put: <T>(url: string, body?: unknown) =>
    request<T>(url, {
      method: "PUT",
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    }),
  patch: <T>(url: string, body?: unknown) =>
    request<T>(url, {
      method: "PATCH",
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    }),
  del: <T>(url: string) => request<T>(url, { method: "DELETE" }),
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
      setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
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

/** 研究工作台：证据/主张/决策的请求体与响应类型（字段与后端 routes.py 严格对应）。 */
export interface ResearchEvidencePayload {
  source_id?: string | null;
  source_anchor?: string;
  excerpt?: string;
  artifact_path?: string | null;
  kind?: string;
  metadata?: Record<string, unknown>;
}

export interface ResearchEvidence {
  id: string;
  project_id?: string;
  source_id?: string | null;
  source_anchor: string;
  excerpt: string;
  artifact_path?: string | null;
  kind: string;
  metadata?: Record<string, unknown>;
}

export interface ResearchEvidenceLinkPayload {
  /** 证据 id（必填，后端校验缺失返回 422）。 */
  evidence_id: string;
  /** 关系：supports / contradicts，缺省后端按 supports 处理。 */
  relation?: string;
  strength?: number | null;
}

export interface ResearchEvidenceLink {
  claim_id: string;
  evidence_id: string;
  relation: string;
  strength: number | null;
  created_at: number;
}

export interface ResearchDecisionPayload {
  title: string;
  rationale?: string;
  status?: string;
  metadata?: Record<string, unknown>;
}

export interface ResearchDecision {
  id: string;
  project_id?: string;
  title: string;
  rationale: string;
  status: string;
}

/** 编辑主张：只提交需要变更的字段（后端 PATCH 对 None 字段跳过）。 */
export interface ResearchClaimUpdatePayload {
  text?: string;
  status?: string;
  confidence?: number | null;
}

/** 创建证据（POST /api/research/evidence）。 */
export function createResearchEvidence(
  payload: ResearchEvidencePayload,
): Promise<ResearchEvidence> {
  return api.post<ResearchEvidence>("/api/research/evidence", payload);
}

/** 关联证据到主张（POST /api/research/claims/{claimId}/evidence）。 */
export function linkEvidenceToClaim(
  claimId: string,
  payload: ResearchEvidenceLinkPayload,
): Promise<ResearchEvidenceLink> {
  return api.post<ResearchEvidenceLink>(
    `/api/research/claims/${encodeURIComponent(claimId)}/evidence`,
    payload,
  );
}

/** 记录决策（POST /api/research/decisions）。 */
export function createResearchDecision(
  payload: ResearchDecisionPayload,
): Promise<ResearchDecision> {
  return api.post<ResearchDecision>("/api/research/decisions", payload);
}

/** 编辑主张文本/状态/置信度（PATCH /api/research/claims/{claimId}）。 */
export function updateResearchClaim(
  claimId: string,
  payload: ResearchClaimUpdatePayload,
): Promise<Record<string, unknown>> {
  return api.patch<Record<string, unknown>>(
    `/api/research/claims/${encodeURIComponent(claimId)}`,
    payload,
  );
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
