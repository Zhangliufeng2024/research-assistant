import { useId, type ReactNode } from "react";
import type { SettingsData } from "@/lib/types";

export const MAGPIE_DEFAULT_BASE = "http://127.0.0.1:3425/v1";
export const LOOPBACK_URL_RE = /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(\/|$)/i;

/** 服务商预设：选择后自动填 Base URL 与模型名（均可再改）。 */
export const PRESETS = [
  { id: "custom", label: "自定义", base: "", model: "", provider: "" },
  {
    id: "magpie",
    label: "Magpie 开源本地网关（混合协议 · 127.0.0.1:3425）",
    base: MAGPIE_DEFAULT_BASE,
    model: "",
    provider: "magpie",
  },
  { id: "deepseek", label: "DeepSeek 深度求索", base: "https://api.deepseek.com", model: "deepseek-flash", provider: "openai" },
  { id: "qwen", label: "通义千问（百炼）", base: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen-plus", provider: "openai" },
  { id: "openai", label: "OpenAI 官方", base: "https://api.openai.com/v1", model: "gpt-4o", provider: "openai" },
  { id: "anthropic", label: "Anthropic 官方", base: "", model: "claude-sonnet-5", provider: "anthropic" },
] as const;

export type SettingsTab = "models" | "budget" | "instructions" | "status";

export const SETTINGS_TABS: ReadonlyArray<{ key: SettingsTab; label: string }> = [
  { key: "models", label: "模型与分级" },
  { key: "budget", label: "预算与安全" },
  { key: "instructions", label: "项目指令" },
  { key: "status", label: "运行状态" },
];

export type StatusInfo = Record<string, any> & {
  workspace_profile?: string | null;
  workspace_profile_label?: string | null;
};

export const SECRET_CLEAR_SENTINEL = "__CLEAR__";

export type CustomModelPrice = {
  input: number;
  output: number;
};

export type CustomModelPrices = Record<string, CustomModelPrice>;

export type ExtendedSettings = SettingsData & {
  parallel_api_key_masked?: string;
  image_api_key_masked?: string;
  image_base_url?: string;
  image_model?: string;
  ra_fast_model?: string;
  ra_writing_model?: string;
  ra_enabled_models?: string;
  ra_context_window?: number | string | null;
  ra_max_cost_usd?: number | string | null;
  ra_max_tokens?: number | string | null;
  ra_max_turns?: number | string | null;
  ra_max_wall_seconds?: number | string | null;
  llm_request_interval?: number | string | null;
  ra_llm_first_byte_timeout?: number | string | null;
  ra_approval_mode?: string;
  ra_permission_mode?: string;
  effective_permission_mode?: string;
  openalex_email?: string;
  elsevier_api_key_masked?: string;
  elsevier_insttoken_masked?: string;
  springer_api_key_masked?: string;
  semantic_scholar_api_key_masked?: string;
  tavily_api_key_masked?: string;
  custom_model_prices?: CustomModelPrices;
};

export type SavePayload = {
  llm_api_key: string;
  llm_base_url: string;
  llm_model: string;
  llm_provider: string;
  ra_fast_model: string;
  ra_writing_model: string;
  ra_enabled_models: string;
  ra_context_window: string;
  parallel_api_key: string;
  image_api_key: string;
  image_base_url: string;
  image_model: string;
  ra_max_cost_usd: string;
  ra_max_tokens: string;
  ra_max_turns: string;
  ra_max_wall_seconds: string;
  llm_request_interval: string;
  ra_llm_first_byte_timeout: string;
  ra_approval_mode: string;
  ra_permission_mode: string;
  openalex_email: string;
  elsevier_api_key: string;
  elsevier_insttoken: string;
  springer_api_key: string;
  semantic_scholar_api_key: string;
  tavily_api_key: string;
  custom_model_prices?: CustomModelPrices;
};

export interface MagpieProbeResponse {
  ok: boolean;
  reachable?: boolean;
  base_url?: string;
  models?: string[];
  image_models?: string[];
  count?: number;
  error?: string;
}

export interface DetectedMagpieGateway {
  baseUrl: string;
  models: string[];
  imageModels: string[];
}

export type SettingsBusyAction =
  | ""
  | "test"
  | "models"
  | "magpie-probe"
  | "image-models"
  | "save"
  | "instructions";

export const inputCls =
  "w-full rounded-xl border border-edge bg-canvas px-3 py-2 text-[14px] outline-none transition-colors placeholder:text-ink-3 focus:border-accent/60";

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1.5 block text-[13px] font-medium text-ink-2">{label}</span>
      {children}
    </label>
  );
}

export function Hint({ children }: { children: ReactNode }) {
  return <p className="text-[12px] leading-5 text-ink-3">{children}</p>;
}

export function SecretField({
  label,
  value,
  onChange,
  masked,
  cleared,
  onToggleClear,
  defaultPlaceholder,
  hint,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  masked?: string;
  cleared: boolean;
  onToggleClear: () => void;
  defaultPlaceholder: string;
  hint?: ReactNode;
}) {
  const id = useId();
  const placeholder = cleared
    ? "已标记清除，点击保存后将移除"
    : masked
      ? `已配置（${masked}），留空则沿用现有`
      : defaultPlaceholder;
  return (
    <div>
      <div className="mb-1.5 flex items-center justify-between gap-2">
        <label htmlFor={id} className="text-[13px] font-medium text-ink-2">
          {label}
        </label>
        {masked && (
          <button
            type="button"
            onClick={onToggleClear}
            className={`shrink-0 rounded-md px-1.5 py-0.5 text-[11px] font-medium transition-colors ${
              cleared
                ? "bg-accent-tint text-accent hover:brightness-95"
                : "text-ink-3 hover:bg-surface-2 hover:text-danger"
            }`}
          >
            {cleared ? "撤销清除" : "清除"}
          </button>
        )}
      </div>
      <input
        id={id}
        type="password"
        value={cleared ? "" : value}
        disabled={cleared}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        className={`${inputCls} disabled:cursor-not-allowed disabled:opacity-60`}
      />
      {hint && <div className="mt-1.5">{hint}</div>}
    </div>
  );
}

export function InfoRow({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  if (!value) return null;
  return (
    <div className="flex items-baseline justify-between gap-4 border-b border-edge/60 py-2 last:border-0">
      <span className="shrink-0 text-[13px] text-ink-2">{label}</span>
      <span className={`min-w-0 truncate text-right text-[13px] ${mono ? "font-mono" : ""}`}>
        {value}
      </span>
    </div>
  );
}

export function Card({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="overflow-hidden rounded-2xl border border-edge bg-surface shadow-card">
      <h2 className="border-b border-edge px-5 py-3 text-[14px] font-semibold">{title}</h2>
      <div className="p-5">{children}</div>
    </section>
  );
}

export function NumberField({
  label,
  unit,
  value,
  onChange,
  min,
  step,
}: {
  label: string;
  unit: string;
  value: string;
  onChange: (v: string) => void;
  min?: string;
  step?: string;
}) {
  return (
    <Field label={label}>
      <input
        type="number"
        value={value}
        min={min}
        step={step ?? "any"}
        onChange={(e) => onChange(e.target.value)}
        placeholder={`留空 = 用默认（${unit}）`}
        className={inputCls}
      />
    </Field>
  );
}

export const onoff = (v: unknown) =>
  v === true || v === "true" || v === 1 ? "开启" : String(v ?? "关闭");

export const fmt = (v: number | string | null | undefined) =>
  v === null || v === undefined ? "" : String(v);
