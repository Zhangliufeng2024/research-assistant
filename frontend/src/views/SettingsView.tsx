import { useCallback, useEffect, useId, useState } from "react";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { api } from "@/lib/api";
import { parseEnabledModels, recordConfiguredModels } from "@/lib/modelHistory";
import type { SettingsData } from "@/lib/types";
import { toast } from "@/stores/toastStore";

const MAGPIE_DEFAULT_BASE = "http://127.0.0.1:3425/v1";
const LOOPBACK_URL_RE = /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(\/|$)/i;

/** 服务商预设：选择后自动填 Base URL 与模型名（均可再改）。 */
const PRESETS = [
  { id: "custom", label: "自定义", base: "", model: "", provider: "" },
  {
    id: "magpie",
    label: "Magpie 本地网关（混合协议 · 127.0.0.1:3425）",
    base: MAGPIE_DEFAULT_BASE,
    model: "",
    provider: "magpie",
  },
  { id: "deepseek", label: "DeepSeek 深度求索", base: "https://api.deepseek.com", model: "deepseek-chat", provider: "openai" },
  { id: "qwen", label: "通义千问（百炼）", base: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen-plus", provider: "openai" },
  { id: "openai", label: "OpenAI 官方", base: "https://api.openai.com/v1", model: "gpt-4o", provider: "openai" },
  { id: "anthropic", label: "Anthropic 官方", base: "", model: "claude-sonnet-5", provider: "anthropic" },
] as const;

type SettingsTab = "models" | "budget" | "instructions" | "status";

const SETTINGS_TABS: ReadonlyArray<{ key: SettingsTab; label: string }> = [
  { key: "models", label: "模型与分级" },
  { key: "budget", label: "预算与安全" },
  { key: "instructions", label: "项目指令" },
  { key: "status", label: "运行状态" },
];

type StatusInfo = Record<string, any>;

const SECRET_CLEAR_SENTINEL = "__CLEAR__";

type ExtendedSettings = SettingsData & {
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
  openalex_email?: string;
  elsevier_api_key_masked?: string;
  elsevier_insttoken_masked?: string;
  springer_api_key_masked?: string;
  semantic_scholar_api_key_masked?: string;
  tavily_api_key_masked?: string;
};

type SavePayload = {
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
};

const inputCls =
  "w-full rounded-xl border border-edge bg-canvas px-3 py-2 text-[14px] outline-none transition-colors placeholder:text-ink-3 focus:border-accent/60";

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1.5 block text-[13px] font-medium text-ink-2">{label}</span>
      {children}
    </label>
  );
}

function Hint({ children }: { children: React.ReactNode }) {
  return <p className="text-[12px] leading-5 text-ink-3">{children}</p>;
}

function SecretField({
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
  hint?: React.ReactNode;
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

function InfoRow({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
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

function Card({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="overflow-hidden rounded-2xl border border-edge bg-surface shadow-card">
      <h2 className="border-b border-edge px-5 py-3 text-[14px] font-semibold">{title}</h2>
      <div className="p-5">{children}</div>
    </section>
  );
}

function NumberField({
  label, unit, value, onChange, min, step,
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

const onoff = (v: unknown) =>
  v === true || v === "true" || v === 1 ? "开启" : String(v ?? "关闭");

const fmt = (v: number | string | null | undefined) =>
  v === null || v === undefined ? "" : String(v);

/**
 * 设置页（Phase 5 · 4 分区标签页 + 单一底部吸底保存栏）：
 * 模型与分级 / 预算与安全 / 项目指令 / 运行状态。
 */
export function SettingsView() {
  const [tab, setTab] = useState<SettingsTab>("models");
  const [cfg, setCfg] = useState<ExtendedSettings | null>(null);
  const [sys, setSys] = useState<StatusInfo | null>(null);
  const [preset, setPreset] = useState("custom");
  const [base, setBase] = useState("");
  const [model, setModel] = useState("");
  const [key, setKey] = useState("");
  const [provider, setProvider] = useState("");
  // —— 分级模型与上下文窗口 ——
  const [fastModel, setFastModel] = useState("");
  const [writingModel, setWritingModel] = useState("");
  const [enabledModels, setEnabledModels] = useState<string[]>([]);
  const [fetchedModels, setFetchedModels] = useState<string[]>([]);
  const [modelQuery, setModelQuery] = useState("");
  const [fetchNote, setFetchNote] = useState<{ kind: "" | "ok" | "err"; text: string }>({
    kind: "",
    text: "",
  });
  const [magpieProbe, setMagpieProbe] = useState<{
    state: "" | "checking" | "ok" | "offline";
    text: string;
  }>({ state: "", text: "" });
  const [contextWindow, setContextWindow] = useState("");
  // —— 学术文献检索与联网研究 ——
  const [openalexEmail, setOpenalexEmail] = useState("");
  const [elsevierKey, setElsevierKey] = useState("");
  const [elsevierInsttoken, setElsevierInsttoken] = useState("");
  const [springerKey, setSpringerKey] = useState("");
  const [semanticScholarKey, setSemanticScholarKey] = useState("");
  const [parallelKey, setParallelKey] = useState("");
  const [tavilyKey, setTavilyKey] = useState("");
  const [clearedSecrets, setClearedSecrets] = useState<Record<string, boolean>>({});
  // —— 图像生成 ——
  const [imageKey, setImageKey] = useState("");
  const [imageBase, setImageBase] = useState("");
  const [imageModel, setImageModel] = useState("");
  const [imageFetchedModels, setImageFetchedModels] = useState<string[]>([]);
  const [imageRecommendedModels, setImageRecommendedModels] = useState<string[]>([]);
  const [imageModelFilter, setImageModelFilter] = useState<"recommended" | "all">("recommended");
  const [imageModelQuery, setImageModelQuery] = useState("");
  const [imageFetchNote, setImageFetchNote] = useState<{ kind: "" | "ok" | "err"; text: string }>({
    kind: "",
    text: "",
  });
  // —— 预算与节奏 ——
  const [maxCost, setMaxCost] = useState("");
  const [maxTokens, setMaxTokens] = useState("");
  const [maxTurns, setMaxTurns] = useState("");
  const [maxWallSeconds, setMaxWallSeconds] = useState("");
  const [reqInterval, setReqInterval] = useState("");
  const [firstByteTimeout, setFirstByteTimeout] = useState("");
  // —— 审批与权限 ——
  const [approvalMode, setApprovalMode] = useState("off");
  const [permissionMode, setPermissionMode] = useState("deny_dangerous");
  const [status, setStatus] = useState<{ kind: "" | "ok" | "err" | "pending"; text: string }>({
    kind: "",
    text: "",
  });
  const [busy, setBusy] = useState<
    "" | "test" | "models" | "magpie-probe" | "image-models" | "save" | "instructions"
  >("");
  const [instructions, setInstructions] = useState("");
  const [instrStatus, setInstrStatus] = useState("");
  const [confirmOverwrite, setConfirmOverwrite] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadingSettings, setLoadingSettings] = useState(true);
  const [statusBusy, setStatusBusy] = useState(false);

  const loadAll = useCallback(() => {
    setLoadingSettings(true);
    setLoadError(null);
    Promise.allSettled([api.get<StatusInfo>("/api/status"), api.get<ExtendedSettings>("/api/settings")])
      .then(([r1, r2]) => {
        if (r1.status === "fulfilled") setSys(r1.value);
        if (r2.status === "fulfilled") {
          const c = r2.value;
          setCfg(c);
          const isMagpie =
            c.llm_provider === "magpie" ||
            c.llm_base_url === MAGPIE_DEFAULT_BASE ||
            c.llm_base_url === "http://127.0.0.1:3425";
          const hit = isMagpie
            ? PRESETS.find((p) => p.id === "magpie")
            : PRESETS.find((p) => p.base && p.base === c.llm_base_url);
          setPreset(hit ? hit.id : "custom");
          setBase(c.llm_base_url || "");
          setModel(c.llm_model || "");
          setProvider(c.llm_provider || "");
          setFastModel(c.ra_fast_model || "");
          setWritingModel(c.ra_writing_model || "");
          setEnabledModels(parseEnabledModels(c.ra_enabled_models));
          setContextWindow(fmt(c.ra_context_window));
          setOpenalexEmail(c.openalex_email || "");
          setClearedSecrets({});
          setImageBase(c.image_base_url || "");
          setImageModel(c.image_model || "");
          setMaxCost(fmt(c.ra_max_cost_usd));
          setMaxTokens(fmt(c.ra_max_tokens));
          setMaxTurns(fmt(c.ra_max_turns));
          setMaxWallSeconds(fmt(c.ra_max_wall_seconds));
          setReqInterval(fmt(c.llm_request_interval));
          setFirstByteTimeout(fmt(c.ra_llm_first_byte_timeout));
          setApprovalMode(c.ra_approval_mode || "off");
          setPermissionMode(c.ra_permission_mode || "deny_dangerous");
          setLoadError(null);
        } else {
          const reason = r2.reason;
          const msg = reason instanceof Error ? reason.message : String(reason || "无法加载当前配置");
          setLoadError(msg || "无法加载当前配置");
        }
      })
      .finally(() => {
        setLoadingSettings(false);
      });
  }, []);

  const refreshStatusOnly = useCallback(async () => {
    setStatusBusy(true);
    try {
      const next = await api.get<StatusInfo>("/api/status");
      setSys(next);
    } catch (e) {
      toast.error(`刷新运行状态失败：${(e as Error).message}`);
    } finally {
      setStatusBusy(false);
    }
  }, []);

  useEffect(() => {
    document.title = "研究助手 · 设置";
    loadAll();
    api.get<{ instructions: string }>("/api/project/instructions")
      .then((r) => setInstructions(r.instructions || ""))
      .catch(() => {});
  }, [loadAll]);

  async function saveInstructions() {
    setBusy("instructions");
    setInstrStatus("保存中…");
    try {
      await api.put("/api/project/instructions", { instructions });
      setInstrStatus("✓ 已保存，下一次生成任务即刻生效");
      toast.success("项目指令已保存，下一次生成任务即刻生效");
    } catch (e) {
      setInstrStatus(`✗ 保存失败：${(e as Error).message}`);
      toast.error(`项目指令保存失败：${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  }

  async function probeMagpie(targetBase?: string) {
    const probeBase = (targetBase ?? base).trim() || MAGPIE_DEFAULT_BASE;
    setBusy("magpie-probe");
    setMagpieProbe({ state: "checking", text: "正在检测本地 Magpie 网关…" });
    try {
      const r = await api.get<{
        ok: boolean;
        reachable?: boolean;
        models?: string[];
        image_models?: string[];
        count?: number;
        error?: string;
      }>(`/api/settings/magpie/probe?base_url=${encodeURIComponent(probeBase)}`, { timeoutMs: 6_000 });
      if (r.ok && r.reachable && Array.isArray(r.models)) {
        setFetchedModels(r.models);
        setMagpieProbe({
          state: "ok",
          text: `✓ 本地 Magpie 网关在线（共 ${r.models.length} 个可用模型）`,
        });
        setFetchNote({
          kind: "ok",
          text:
            r.models.length > 0
              ? `已检测到本地 Magpie 网关，共 ${r.models.length} 个可用模型，勾选并保存后即可在对话框切换。`
              : "已检测到本地 Magpie 网关，但暂未返回模型，请检查 Magpie 内是否已添加订阅/API。",
        });
      } else {
        setMagpieProbe({
          state: "offline",
          text: r.error || "未检测到本地 Magpie 网关（请先启动 Magpie）",
        });
      }
    } catch (e) {
      setMagpieProbe({
        state: "offline",
        text: (e as Error).message || "本地 Magpie 网关探活失败",
      });
    } finally {
      setBusy("");
    }
  }

  function pickPreset(id: string) {
    setPreset(id);
    const p = PRESETS.find((x) => x.id === id) || PRESETS[0];
    setBase(p.base);
    setProvider(p.provider);
    if (id === "magpie") {
      setStatus({ kind: "", text: "" });
      if (!model.trim()) setModel("");
      void probeMagpie(p.base);
      return;
    }
    setModel(p.model);
    setMagpieProbe({ state: "", text: "" });
  }

  const toggleClearSecret = (field: string) => {
    setClearedSecrets((prev) => ({ ...prev, [field]: !prev[field] }));
  };

  const secretPayloadVal = (field: string, value: string) =>
    clearedSecrets[field] ? SECRET_CLEAR_SENTINEL : value.trim();

  const formValues = (): SavePayload => ({
    llm_base_url: base.trim(),
    llm_model: model.trim(),
    llm_provider: provider,
    llm_api_key: key.trim(),
    ra_fast_model: fastModel.trim(),
    ra_writing_model: writingModel.trim(),
    ra_enabled_models: enabledModels.join(","),
    ra_context_window: contextWindow.trim(),
    parallel_api_key: secretPayloadVal("parallel_api_key", parallelKey),
    image_api_key: secretPayloadVal("image_api_key", imageKey),
    image_base_url: imageBase.trim(),
    image_model: imageModel.trim(),
    ra_max_cost_usd: maxCost.trim(),
    ra_max_tokens: maxTokens.trim(),
    ra_max_turns: maxTurns.trim(),
    ra_max_wall_seconds: maxWallSeconds.trim(),
    llm_request_interval: reqInterval.trim(),
    ra_llm_first_byte_timeout: firstByteTimeout.trim(),
    ra_approval_mode: approvalMode,
    ra_permission_mode: permissionMode,
    openalex_email: openalexEmail.trim(),
    elsevier_api_key: secretPayloadVal("elsevier_api_key", elsevierKey),
    elsevier_insttoken: secretPayloadVal("elsevier_insttoken", elsevierInsttoken),
    springer_api_key: secretPayloadVal("springer_api_key", springerKey),
    semantic_scholar_api_key: secretPayloadVal("semantic_scholar_api_key", semanticScholarKey),
    tavily_api_key: secretPayloadVal("tavily_api_key", tavilyKey),
  });

  async function testConn() {
    setStatus({ kind: "pending", text: "连接测试中…" });
    setBusy("test");
    try {
      const r = await api.post<{ ok: boolean; model?: string; reply?: string; error?: string }>(
        "/api/settings/test",
        formValues(),
        35_000,
      );
      setStatus(
        r.ok
          ? { kind: "ok", text: `✓ 连接成功（${r.model}）${r.reply ? ` · 回复：${r.reply}` : ""}` }
          : { kind: "err", text: `✗ ${r.error || "连接失败"}` },
      );
    } catch (e) {
      setStatus({ kind: "err", text: `✗ ${(e as Error).message}` });
    } finally {
      setBusy("");
    }
  }

  async function fetchSiteModels() {
    setBusy("models");
    setFetchNote({ kind: "", text: "" });
    try {
      const r = await api.post<{
        ok: boolean;
        models?: string[];
        count?: number;
        error?: string;
      }>(
        "/api/settings/models",
        {
          llm_base_url: base.trim(),
          llm_api_key: key.trim(),
          llm_provider: provider,
        },
        20_000,
      );
      if (r.ok && Array.isArray(r.models)) {
        setFetchedModels(r.models);
        setFetchNote({
          kind: "ok",
          text:
            r.models.length > 0
              ? `已拉取 ${r.models.length} 个站点模型，勾选并保存后即可在对话框快速切换。`
              : "连接成功，但该站点未返回任何模型条目，请手动填写模型名称。",
        });
      } else {
        setFetchNote({ kind: "err", text: r.error || "拉取站点模型失败" });
      }
    } catch (e) {
      setFetchNote({ kind: "err", text: (e as Error).message || "拉取站点模型失败" });
    } finally {
      setBusy("");
    }
  }

  async function fetchImageModels(overrideBase?: string, overrideKey?: string) {
    const targetBase = (overrideBase ?? imageBase).trim();
    const targetKey = (overrideKey ?? imageKey).trim();
    setBusy("image-models");
    setImageFetchNote({ kind: "", text: "" });
    try {
      const r = await api.post<{
        ok: boolean;
        models?: string[];
        image_models?: string[];
        count?: number;
        error?: string;
      }>(
        "/api/settings/models",
        {
          target: "image",
          image_base_url: targetBase,
          image_api_key: clearedSecrets.image_api_key ? "" : targetKey,
        },
        20_000,
      );
      if (r.ok && Array.isArray(r.models)) {
        const recommended = Array.isArray(r.image_models) ? r.image_models : [];
        setImageFetchedModels(r.models);
        setImageRecommendedModels(recommended);
        setImageModelFilter(recommended.length > 0 ? "recommended" : "all");
        setImageFetchNote({
          kind: "ok",
          text:
            r.models.length > 0
              ? `已拉取 ${r.models.length} 个模型${recommended.length > 0 ? `（含 ${recommended.length} 个推荐生图模型）` : ""}，点击下方模型即可填入 IMAGE_MODEL。`
              : "连接成功，但该站点未返回模型条目，请手动填写 IMAGE_MODEL。",
        });
      } else {
        setImageFetchNote({ kind: "err", text: r.error || "拉取生图站点模型失败" });
      }
    } catch (e) {
      setImageFetchNote({ kind: "err", text: (e as Error).message || "拉取生图站点模型失败" });
    } finally {
      setBusy("");
    }
  }

  function useMagpieForImage() {
    setImageBase(MAGPIE_DEFAULT_BASE);
    setClearedSecrets((prev) => ({ ...prev, image_api_key: false }));
    const switchingFromOtherBase =
      (cfg?.image_base_url || "").trim() !== MAGPIE_DEFAULT_BASE;
    const effectiveKey =
      imageKey.trim() ||
      (switchingFromOtherBase || !cfg?.image_api_key_masked ? "magpie" : "");
    if (!imageKey.trim() && (switchingFromOtherBase || !cfg?.image_api_key_masked)) {
      setImageKey("magpie");
    }
    void fetchImageModels(MAGPIE_DEFAULT_BASE, effectiveKey);
  }

  const toggleEnabledModel = (id: string) => {
    setEnabledModels((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id],
    );
  };

  const selectAllFilteredModels = (ids: string[]) => {
    setEnabledModels((prev) => {
      const seen = new Set(prev);
      const next = [...prev];
      for (const id of ids) {
        if (!seen.has(id)) {
          seen.add(id);
          next.push(id);
        }
      }
      return next;
    });
  };

  async function performSave() {
    setBusy("save");
    try {
      const r = await api.post<
        { env_file: string; llm_api_key_masked: string } & Partial<ExtendedSettings>
      >(
        "/api/settings",
        formValues(),
      );
      setCfg((prev) => {
        if (!prev) return prev;
        const next: ExtendedSettings = { ...prev, configured: true };
        for (const k of [
          "llm_api_key_masked",
          "parallel_api_key_masked",
          "image_api_key_masked",
          "elsevier_api_key_masked",
          "elsevier_insttoken_masked",
          "springer_api_key_masked",
          "semantic_scholar_api_key_masked",
          "tavily_api_key_masked",
        ] as const) {
          if (typeof r[k] === "string") next[k] = r[k];
        }
        return next;
      });
      setKey("");
      setParallelKey("");
      setImageKey("");
      setElsevierKey("");
      setElsevierInsttoken("");
      setSpringerKey("");
      setSemanticScholarKey("");
      setTavilyKey("");
      setClearedSecrets({});
      setStatus({ kind: "ok", text: `✓ 已保存到 ${r.env_file}，即刻生效（${r.llm_api_key_masked}）` });
      toast.success(`配置已保存到 ${r.env_file}，即刻生效`);
      const saved = formValues();
      recordConfiguredModels([saved.llm_model, saved.ra_fast_model, saved.ra_writing_model]);
      window.dispatchEvent(new CustomEvent("ra:settings-updated"));
      api.get<ExtendedSettings>("/api/settings").then(setCfg).catch(() => {});
      api.get<StatusInfo>("/api/status").then(setSys).catch(() => {});
    } catch (e) {
      setStatus({ kind: "err", text: `✗ 保存失败：${(e as Error).message}` });
      toast.error(`配置保存失败：${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  }

  async function save() {
    if (loadingSettings || cfg === null || busy !== "" || loadError !== null) return;
    if (cfg.configured) {
      setConfirmOverwrite(true);
      return;
    }
    await performSave();
  }

  const isLocalGateway =
    preset === "magpie" || provider === "magpie" || LOOPBACK_URL_RE.test(base.trim());

  const keyPlaceholder = isLocalGateway && (!cfg?.configured || (cfg.llm_base_url || "").trim() !== base.trim())
    ? "可留空（本地 Magpie 默认使用 magpie）"
    : cfg?.configured
      ? `已配置（${cfg.llm_api_key_masked || "***"}），留空则沿用现有`
      : "sk-…";

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* 顶部标签栏 */}
      <header className="sticky top-0 z-10 flex min-h-[52px] shrink-0 flex-wrap items-center gap-3 border-b border-edge/80 bg-canvas/85 px-6 py-2 backdrop-blur-md group-data-[sidebar-expand=1]/main:pl-14">
        <h1 className="text-[14px] font-semibold tracking-[-0.015em] text-ink">系统设置</h1>
        <div
          className="flex flex-wrap gap-1"
          role="tablist"
          aria-label="设置分类"
        >
          {SETTINGS_TABS.map((t) => (
            <button
              key={t.key}
              type="button"
              role="tab"
              aria-selected={tab === t.key}
              onClick={() => setTab(t.key)}
              className={`rounded-lg px-3 py-1.5 text-[13px] font-medium transition-all duration-150 ${
                tab === t.key
                  ? "bg-accent-tint font-semibold text-accent ring-1 ring-accent/15"
                  : "text-ink-2 hover:bg-surface-2 hover:text-ink"
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>
      </header>

      {/* 内容区 */}
      <div className="min-h-0 flex-1 overflow-y-auto px-6 py-6">
        <div className="mx-auto max-w-3xl space-y-5">
          {loadError && (
            <div
              role="alert"
              data-testid="settings-load-error"
              className="flex items-center justify-between gap-3 rounded-xl border border-danger/40 bg-danger/10 px-4 py-3 text-[13px] text-danger"
            >
              <span>配置加载失败：{loadError}（已禁用保存以防空表单覆盖现有配置）</span>
              <button
                type="button"
                onClick={loadAll}
                className="shrink-0 rounded-lg border border-danger/40 bg-surface px-3 py-1 text-[12px] font-medium text-danger transition-colors hover:bg-surface-2"
              >
                重试
              </button>
            </div>
          )}
          {tab === "models" && (
            <>
              <Card title="主模型接入">
                <div className="space-y-4">
                  <Field label="服务商预设">
                    <select value={preset} onChange={(e) => pickPreset(e.target.value)} className={inputCls}>
                      {PRESETS.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.label}
                        </option>
                      ))}
                    </select>
                  </Field>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <Field label="Base URL">
                      <input
                        value={base}
                        onChange={(e) => setBase(e.target.value)}
                        placeholder="https://api.deepseek.com（Anthropic 可留空）"
                        className={inputCls}
                      />
                    </Field>
                    <Field label="模型名称">
                      <input
                        value={model}
                        onChange={(e) => setModel(e.target.value)}
                        placeholder="claude-sonnet-5"
                        className={inputCls}
                      />
                    </Field>
                  </div>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <Field label="API Key">
                      <input
                        type="password"
                        value={key}
                        onChange={(e) => setKey(e.target.value)}
                        placeholder={keyPlaceholder}
                        className={inputCls}
                      />
                    </Field>
                    <Field label="Provider">
                      <select value={provider} onChange={(e) => setProvider(e.target.value)} className={inputCls}>
                        <option value="">自动识别</option>
                        <option value="magpie">magpie（混合协议：Claude 走 Anthropic，其余走 OpenAI）</option>
                        <option value="openai">openai（OpenAI 兼容）</option>
                        <option value="anthropic">anthropic</option>
                      </select>
                    </Field>
                  </div>

                  {status.text && (
                    <div
                      className={`rounded-xl px-3.5 py-2.5 text-[13px] ${
                        status.kind === "ok"
                          ? "bg-ok/10 text-ok"
                          : status.kind === "err"
                            ? "bg-danger/10 text-danger"
                            : "bg-surface-2 text-ink-2"
                      }`}
                    >
                      {status.text}
                    </div>
                  )}

                  <div className="flex flex-wrap items-center gap-3">
                    <button
                      type="button"
                      onClick={() => void testConn()}
                      disabled={busy !== ""}
                      className="rounded-xl border border-edge bg-surface px-4 py-2 text-[13px] font-medium transition-colors hover:bg-surface-2 disabled:opacity-50"
                    >
                      {busy === "test" ? "测试中…" : "测试连接"}
                    </button>
                    <button
                      type="button"
                      data-testid="fetch-models-btn"
                      onClick={() => void fetchSiteModels()}
                      disabled={busy !== ""}
                      className="rounded-xl border border-accent/40 bg-accent-tint/70 px-4 py-2 text-[13px] font-medium text-accent transition-colors hover:bg-accent-tint disabled:opacity-50"
                    >
                      {busy === "models" ? "拉取中…" : "拉取站点模型"}
                    </button>
                    {isLocalGateway && (
                      <button
                        type="button"
                        data-testid="probe-magpie-btn"
                        onClick={() => void probeMagpie()}
                        disabled={busy !== ""}
                        className="rounded-xl border border-edge bg-surface px-3.5 py-2 text-[13px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-50"
                      >
                        {busy === "magpie-probe" ? "检测中…" : "检测本地 Magpie"}
                      </button>
                    )}
                    <Hint>试连与拉取不会落盘；修改后请在下方统一保存。</Hint>
                  </div>

                  {magpieProbe.text && (
                    <div
                      data-testid="magpie-probe-status"
                      className={`rounded-xl px-3.5 py-2 text-[12.5px] ${
                        magpieProbe.state === "ok"
                          ? "bg-ok/10 text-ok"
                          : magpieProbe.state === "offline"
                            ? "bg-danger/10 text-danger"
                            : "bg-surface-2 text-ink-2"
                      }`}
                    >
                      {magpieProbe.text}
                    </div>
                  )}

                  {fetchNote.text && (
                    <div
                      data-testid="fetch-models-note"
                      className={`rounded-xl px-3.5 py-2.5 text-[13px] ${
                        fetchNote.kind === "ok"
                          ? "bg-ok/10 text-ok"
                          : "bg-danger/10 text-danger"
                      }`}
                    >
                      {fetchNote.text}
                    </div>
                  )}

                  {(enabledModels.length > 0 || fetchedModels.length > 0) && (
                    <div className="space-y-3 rounded-2xl border border-edge bg-canvas/60 p-3.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-[12.5px] font-medium text-ink-2">
                          已启用到对话框的模型（{enabledModels.length}）
                        </span>
                        {enabledModels.length > 0 && (
                          <button
                            type="button"
                            onClick={() => setEnabledModels([])}
                            className="text-[11.5px] text-ink-3 transition-colors hover:text-danger"
                          >
                            清空已选
                          </button>
                        )}
                      </div>

                      {enabledModels.length === 0 ? (
                        <div className="text-[12px] text-ink-3">
                          尚未勾选模型；未勾选时对话框将沿用主/快/写作模型与最近历史。
                        </div>
                      ) : (
                        <div className="flex flex-wrap gap-1.5" data-testid="enabled-models-chips">
                          {enabledModels.map((id) => {
                            const isPrimary = id === model.trim();
                            return (
                              <span
                                key={id}
                                className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 font-mono text-[11.5px] ${
                                  isPrimary
                                    ? "border-accent/45 bg-accent-tint text-accent"
                                    : "border-edge bg-surface text-ink-2"
                                }`}
                              >
                                <button
                                  type="button"
                                  onClick={() => setModel(id)}
                                  title={isPrimary ? "当前主模型" : "点击设为主模型"}
                                  className="hover:text-accent"
                                >
                                  {isPrimary ? `★ ${id}` : id}
                                </button>
                                <button
                                  type="button"
                                  aria-label={`移除启用模型 ${id}`}
                                  onClick={() => toggleEnabledModel(id)}
                                  className="ml-0.5 text-ink-3 transition-colors hover:text-danger"
                                >
                                  ✕
                                </button>
                              </span>
                            );
                          })}
                        </div>
                      )}

                      {fetchedModels.length > 0 && (() => {
                        const q = modelQuery.trim().toLowerCase();
                        const filtered = fetchedModels.filter(
                          (id) => !q || id.toLowerCase().includes(q),
                        );
                        return (
                          <div className="space-y-2 border-t border-edge/60 pt-3">
                            <div className="flex flex-wrap items-center gap-2">
                              <input
                                type="search"
                                value={modelQuery}
                                onChange={(e) => setModelQuery(e.target.value)}
                                placeholder="搜索筛选站点模型…"
                                aria-label="搜索筛选站点模型"
                                className="min-w-0 flex-1 rounded-lg border border-edge bg-surface px-2.5 py-1.5 text-[12.5px] outline-none placeholder:text-ink-3 focus:border-accent/60"
                              />
                              <button
                                type="button"
                                onClick={() => selectAllFilteredModels(filtered)}
                                disabled={filtered.length === 0}
                                className="shrink-0 rounded-lg border border-edge bg-surface px-2.5 py-1.5 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-40"
                              >
                                全选当前列表（{filtered.length}）
                              </button>
                            </div>
                            <div
                              data-testid="fetched-models-list"
                              className="max-h-56 space-y-1 overflow-y-auto rounded-xl border border-edge/70 bg-surface p-1.5"
                            >
                              {filtered.length === 0 ? (
                                <div className="px-2 py-3 text-center text-[12px] text-ink-3">
                                  无匹配的站点模型
                                </div>
                              ) : (
                                filtered.map((id) => {
                                  const checked = enabledModels.includes(id);
                                  const isPrimary = id === model.trim();
                                  return (
                                    <div
                                      key={id}
                                      className="flex items-center justify-between gap-2 rounded-lg px-2 py-1 text-[12.5px] hover:bg-surface-2"
                                    >
                                      <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 select-none">
                                        <input
                                          type="checkbox"
                                          checked={checked}
                                          onChange={() => toggleEnabledModel(id)}
                                          className="accent-[var(--ra-accent)]"
                                        />
                                        <span className="truncate font-mono text-[12px] text-ink">
                                          {id}
                                        </span>
                                      </label>
                                      <button
                                        type="button"
                                        onClick={() => {
                                          setModel(id);
                                          if (!checked) toggleEnabledModel(id);
                                        }}
                                        className={`shrink-0 rounded-md px-2 py-0.5 text-[11px] font-medium transition-colors ${
                                          isPrimary
                                            ? "bg-accent-tint text-accent"
                                            : "border border-edge text-ink-2 hover:border-accent/40 hover:text-accent"
                                        }`}
                                      >
                                        {isPrimary ? "主模型" : "设为主模型"}
                                      </button>
                                    </div>
                                  );
                                })
                              )}
                            </div>
                          </div>
                        );
                      })()}
                    </div>
                  )}
                </div>
              </Card>

              <Card title="模型分级与上下文窗口">
                <datalist id="ra-available-models-datalist">
                  {Array.from(new Set([...enabledModels, ...fetchedModels])).map((id) => (
                    <option key={id} value={id} />
                  ))}
                </datalist>
                <div className="grid gap-4 sm:grid-cols-2">
                  <Field label="快速模型 · RA_FAST_MODEL">
                    <input
                      list="ra-available-models-datalist"
                      value={fastModel}
                      onChange={(e) => setFastModel(e.target.value)}
                      placeholder={sys?.model_profiles?.fast ? `默认：${sys.model_profiles.fast}` : "留空 = 沿用主模型（用于规划/质检）"}
                      className={inputCls}
                    />
                  </Field>
                  <Field label="写作模型 · RA_WRITING_MODEL">
                    <input
                      list="ra-available-models-datalist"
                      value={writingModel}
                      onChange={(e) => setWritingModel(e.target.value)}
                      placeholder="留空 = 沿用主模型（用于调研/写作）"
                      className={inputCls}
                    />
                  </Field>
                </div>
                <div className="mt-4">
                  <NumberField
                    label="上下文窗口覆盖 · RA_CONTEXT_WINDOW"
                    unit="tokens，≥ 1024（自定义代理端点可手动指定）"
                    value={contextWindow}
                    onChange={setContextWindow}
                    min="1024"
                    step="1024"
                  />
                </div>
                <div className="mt-3">
                  <Hint>
                    规划（plan）与质量审核（review）阶段自动路由至 Fast Model 以降低延迟与成本；
                    章节撰写与组装走 Writing Model。上下文窗口留空时由模型注册表自动推导。
                  </Hint>
                </div>
              </Card>

              <Card title="学术文献检索与防限流增强（可选）">
                <div className="space-y-4">
                  <div className="rounded-xl border border-accent/20 bg-accent-tint/55 px-3.5 py-2.5 text-[12px] leading-5 text-ink">
                    OpenAlex、Crossref 与 arXiv 无需配置即可开箱即用，内置结果缓存、礼貌节流与 429 冷却熔断保护；
                    填写下方免费个人凭证可解锁 SCI 核心数据库与 Polite Pool 高速通道。
                  </div>

                  <Field label="学术联系邮箱 · OPENALEX_EMAIL">
                    <input
                      value={openalexEmail}
                      onChange={(e) => setOpenalexEmail(e.target.value)}
                      placeholder="researcher@university.edu"
                      className={inputCls}
                    />
                    <div className="mt-1.5">
                      <Hint>
                        用于 OpenAlex / Crossref Polite Pool 高速通道（最高 10万次/天）与 Unpaywall OA 开放获取全文链接解析。
                      </Hint>
                    </div>
                  </Field>

                  <div className="grid gap-4 sm:grid-cols-2">
                    <SecretField
                      label="爱思唯尔 API Key · ELSEVIER_API_KEY"
                      value={elsevierKey}
                      onChange={setElsevierKey}
                      masked={cfg?.elsevier_api_key_masked}
                      cleared={Boolean(clearedSecrets.elsevier_api_key)}
                      onToggleClear={() => toggleClearSecret("elsevier_api_key")}
                      defaultPlaceholder="填个人 API Key（留空 = 不启用）"
                      hint={<Hint>dev.elsevier.com 免费申请，Scopus / ScienceDirect 工科 SCI 核心库</Hint>}
                    />
                    <SecretField
                      label="爱思唯尔机构令牌 · ELSEVIER_INSTTOKEN"
                      value={elsevierInsttoken}
                      onChange={setElsevierInsttoken}
                      masked={cfg?.elsevier_insttoken_masked}
                      cleared={Boolean(clearedSecrets.elsevier_insttoken)}
                      onToggleClear={() => toggleClearSecret("elsevier_insttoken")}
                      defaultPlaceholder="留空 = 仅使用 API Key"
                      hint={<Hint>可选，校外网络获取全量摘要令牌</Hint>}
                    />
                    <SecretField
                      label="Springer Nature API Key · SPRINGER_API_KEY"
                      value={springerKey}
                      onChange={setSpringerKey}
                      masked={cfg?.springer_api_key_masked}
                      cleared={Boolean(clearedSecrets.springer_api_key)}
                      onToggleClear={() => toggleClearSecret("springer_api_key")}
                      defaultPlaceholder="填个人 API Key（留空 = 不启用）"
                      hint={<Hint>dev.springernature.com 免费申请，Springer / Nature 摘要</Hint>}
                    />
                    <SecretField
                      label="Semantic Scholar API Key · SEMANTIC_SCHOLAR_API_KEY"
                      value={semanticScholarKey}
                      onChange={setSemanticScholarKey}
                      masked={cfg?.semantic_scholar_api_key_masked}
                      cleared={Boolean(clearedSecrets.semantic_scholar_api_key)}
                      onToggleClear={() => toggleClearSecret("semantic_scholar_api_key")}
                      defaultPlaceholder="填个人 API Key（留空 = 匿名公共池）"
                      hint={<Hint>独立配额与论文 TLDR，规避匿名池 429</Hint>}
                    />
                  </div>

                  <div className="border-t border-edge/60 pt-4">
                    <div className="grid gap-4 sm:grid-cols-2">
                      <SecretField
                        label="PARALLEL_API_KEY（深度联网研究）"
                        value={parallelKey}
                        onChange={setParallelKey}
                        masked={cfg?.parallel_api_key_masked}
                        cleared={Boolean(clearedSecrets.parallel_api_key)}
                        onToggleClear={() => toggleClearSecret("parallel_api_key")}
                        defaultPlaceholder="留空 = 不启用联网检索"
                      />
                      <SecretField
                        label="TAVILY_API_KEY（网页与行业报告检索）"
                        value={tavilyKey}
                        onChange={setTavilyKey}
                        masked={cfg?.tavily_api_key_masked}
                        cleared={Boolean(clearedSecrets.tavily_api_key)}
                        onToggleClear={() => toggleClearSecret("tavily_api_key")}
                        defaultPlaceholder="留空 = 不启用 Tavily 检索"
                      />
                    </div>
                  </div>
                </div>
              </Card>

              <Card title="图像生成与视觉审阅">
                <div className="space-y-4">
                  <div className="grid gap-4 sm:grid-cols-2">
                    <SecretField
                      label="IMAGE_API_KEY"
                      value={imageKey}
                      onChange={setImageKey}
                      masked={cfg?.image_api_key_masked}
                      cleared={Boolean(clearedSecrets.image_api_key)}
                      onToggleClear={() => toggleClearSecret("image_api_key")}
                      defaultPlaceholder="nvapi-… / sk-…（本地 Magpie 可填 magpie 或留空）"
                    />
                    <Field label="IMAGE_MODEL">
                      <input
                        value={imageModel}
                        onChange={(e) => setImageModel(e.target.value)}
                        placeholder="gpt-image-1 / gemini-2.5-flash-image-preview"
                        className={inputCls}
                      />
                    </Field>
                  </div>
                  <Field label="IMAGE_BASE_URL">
                    <input
                      value={imageBase}
                      onChange={(e) => setImageBase(e.target.value)}
                      placeholder="http://127.0.0.1:3425/v1 或 https://api.openai.com/v1"
                      className={inputCls}
                    />
                  </Field>

                  <div className="flex flex-wrap items-center gap-3">
                    <button
                      type="button"
                      data-testid="image-use-magpie-btn"
                      onClick={() => useMagpieForImage()}
                      disabled={busy !== ""}
                      className="rounded-xl border border-accent/40 bg-accent-tint/70 px-3.5 py-2 text-[13px] font-medium text-accent transition-colors hover:bg-accent-tint disabled:opacity-50"
                    >
                      使用 Magpie 本地网关
                    </button>
                    <button
                      type="button"
                      data-testid="fetch-image-models-btn"
                      onClick={() => void fetchImageModels()}
                      disabled={busy !== ""}
                      className="rounded-xl border border-edge bg-surface px-3.5 py-2 text-[13px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-50"
                    >
                      {busy === "image-models" ? "拉取中…" : "拉取生图站点模型"}
                    </button>
                    <Hint>支持从 Magpie 或 OpenAI 兼容站点拉取并点选生图模型。</Hint>
                  </div>

                  {imageFetchNote.text && (
                    <div
                      data-testid="image-fetch-note"
                      className={`rounded-xl px-3.5 py-2.5 text-[13px] ${
                        imageFetchNote.kind === "ok"
                          ? "bg-ok/10 text-ok"
                          : "bg-danger/10 text-danger"
                      }`}
                    >
                      {imageFetchNote.text}
                    </div>
                  )}

                  {imageFetchedModels.length > 0 && (() => {
                    const hasRecommended = imageRecommendedModels.length > 0;
                    const pool =
                      imageModelFilter === "recommended" && hasRecommended
                        ? imageRecommendedModels
                        : imageFetchedModels;
                    const q = imageModelQuery.trim().toLowerCase();
                    const filtered = pool.filter((id) => !q || id.toLowerCase().includes(q));
                    return (
                      <div
                        data-testid="image-models-picker"
                        className="space-y-2.5 rounded-2xl border border-edge bg-canvas/60 p-3.5"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-1.5">
                            {hasRecommended && (
                              <button
                                type="button"
                                onClick={() => setImageModelFilter("recommended")}
                                className={`rounded-lg px-2.5 py-1 text-[12px] font-medium transition-colors ${
                                  imageModelFilter === "recommended"
                                    ? "bg-accent-tint text-accent ring-1 ring-accent/25"
                                    : "border border-edge bg-surface text-ink-2 hover:text-ink"
                                }`}
                              >
                                生图推荐（{imageRecommendedModels.length}）
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => setImageModelFilter("all")}
                              className={`rounded-lg px-2.5 py-1 text-[12px] font-medium transition-colors ${
                                imageModelFilter === "all" || !hasRecommended
                                  ? "bg-accent-tint text-accent ring-1 ring-accent/25"
                                  : "border border-edge bg-surface text-ink-2 hover:text-ink"
                              }`}
                            >
                              全部模型（{imageFetchedModels.length}）
                            </button>
                          </div>
                          <input
                            type="search"
                            value={imageModelQuery}
                            onChange={(e) => setImageModelQuery(e.target.value)}
                            placeholder="搜索筛选生图模型…"
                            aria-label="搜索筛选生图模型"
                            className="min-w-[160px] flex-1 rounded-lg border border-edge bg-surface px-2.5 py-1 text-[12px] outline-none placeholder:text-ink-3 focus:border-accent/60 sm:max-w-xs"
                          />
                        </div>

                        <div className="flex max-h-44 flex-wrap gap-1.5 overflow-y-auto rounded-xl border border-edge/70 bg-surface p-2">
                          {filtered.length === 0 ? (
                            <div className="w-full py-2 text-center text-[12px] text-ink-3">
                              无匹配的生图模型
                            </div>
                          ) : (
                            filtered.map((id) => {
                              const selected = id === imageModel.trim();
                              return (
                                <button
                                  key={id}
                                  type="button"
                                  onClick={() => setImageModel(id)}
                                  className={`rounded-lg border px-2.5 py-1 font-mono text-[11.5px] transition-colors ${
                                    selected
                                      ? "border-accent/50 bg-accent-tint font-medium text-accent"
                                      : "border-edge bg-canvas text-ink-2 hover:border-accent/40 hover:text-accent"
                                  }`}
                                >
                                  {selected ? `★ ${id}` : id}
                                </button>
                              );
                            })
                          )}
                        </div>
                        <Hint>
                          点击模型即可填入 IMAGE_MODEL；gpt-image / dall-e / hunyuan-image / flux 等生图模型自动走 /v1/images/generations，Gemini 等多模态生图模型自动走 /v1/chat/completions。
                        </Hint>
                      </div>
                    );
                  })()}
                </div>
              </Card>
            </>
          )}

          {tab === "budget" && (
            <>
              <Card title="预算与节奏限制">
                <div className="grid gap-4 sm:grid-cols-2">
                  <NumberField
                    label="成本预算上限（美元）· RA_MAX_COST_USD"
                    unit="美元，须大于 0"
                    value={maxCost}
                    onChange={setMaxCost}
                    min="0"
                  />
                  <NumberField
                    label="Token 总量上限 · RA_MAX_TOKENS"
                    unit="tokens，≥ 1"
                    value={maxTokens}
                    onChange={setMaxTokens}
                    min="1"
                    step="1"
                  />
                  <NumberField
                    label="轮次上限 · RA_MAX_TURNS"
                    unit="轮，≥ 1"
                    value={maxTurns}
                    onChange={setMaxTurns}
                    min="1"
                    step="1"
                  />
                  <NumberField
                    label="墙钟时长上限（秒）· RA_MAX_WALL_SECONDS"
                    unit="秒，> 0；留空 = 不限制"
                    value={maxWallSeconds}
                    onChange={setMaxWallSeconds}
                    min="0"
                    step="1"
                  />
                  <NumberField
                    label="请求间隔（秒）· LLM_REQUEST_INTERVAL"
                    unit="秒，≥ 0"
                    value={reqInterval}
                    onChange={setReqInterval}
                    min="0"
                  />
                  <NumberField
                    label="首字节超时（秒）· RA_LLM_FIRST_BYTE_TIMEOUT"
                    unit="秒，≥ 5"
                    value={firstByteTimeout}
                    onChange={setFirstByteTimeout}
                    min="5"
                  />
                </div>
                <div className="mt-4">
                  <Hint>
                    单次任务的硬性预算（超出即优雅停止并保留已产出内容）与两次模型调用之间的最小间隔。
                  </Hint>
                </div>
              </Card>

              <Card title="审批与权限策略">
                <div className="space-y-4">
                  <Field label="审批模式 · RA_APPROVAL_MODE">
                    <select value={approvalMode} onChange={(e) => setApprovalMode(e.target.value)} className={inputCls}>
                      <option value="off">off —— 工具调用直接执行，无需人工确认</option>
                      <option value="interactive">interactive —— 工具调用前逐次人工确认</option>
                    </select>
                  </Field>
                  <Field label="权限拦截 · RA_PERMISSION_MODE">
                    <select value={permissionMode} onChange={(e) => setPermissionMode(e.target.value)} className={inputCls}>
                      <option value="deny_dangerous">deny_dangerous —— 拦截灾难性命令（默认）</option>
                      <option value="off">off —— 不做权限拦截</option>
                    </select>
                  </Field>
                </div>
              </Card>
            </>
          )}

          {tab === "instructions" && (
            <Card title="项目长期指令">
              <div className="space-y-3">
                <p className="text-[12px] leading-5 text-ink-3">
                  面向整个研究项目的持久要求（领域约定、写作规范、引用风格、数据说明等）。
                  会注入到流水线每个子代理的系统提示，随项目数据一起保存。
                </p>
                <textarea
                  value={instructions}
                  onChange={(e) => setInstructions(e.target.value)}
                  rows={10}
                  placeholder={"例：本文聚焦钙钛矿太阳能电池；引用采用 Nature 格式；图表标题使用中英双语…"}
                  className={`${inputCls} resize-y font-mono text-[13px]`}
                />
                {instrStatus && <div className="text-[12px] text-ink-2">{instrStatus}</div>}
              </div>
            </Card>
          )}

          {tab === "status" && (
            <>
              {sys ? (
                <>
                  <Card title="模型与端点">
                    <InfoRow label="主模型" value={sys.model} mono />
                    <InfoRow label="快速模型" value={sys.model_profiles?.fast || ""} mono />
                    <InfoRow label="Provider" value={sys.provider} />
                    <InfoRow label="API Host" value={sys.base_url_host} mono />
                    <InfoRow label="输出目录" value={sys.output_folder} mono />
                  </Card>
                  <Card title="机制开关">
                    <InfoRow label="重复调用阈值 RA_REPEAT_TOOL_LIMIT" value={String(sys.repeat_limit ?? "")} mono />
                    <InfoRow label="流水线状态机 RA_PIPELINE" value={onoff(sys.pipeline)} />
                    <InfoRow label="自动续跑 RA_AUTO_CONTINUE" value={onoff(sys.auto_continue)} />
                  </Card>
                  <Card title="运行环境">
                    <InfoRow label="版本" value={sys.version} mono />
                    <InfoRow label="Python" value={sys.python} mono />
                    <InfoRow label="活动任务" value={String(sys.active_tasks ?? "")} />
                  </Card>
                </>
              ) : (
                <div className="py-12 text-center text-sm text-ink-3">正在获取系统运行状态…</div>
              )}
            </>
          )}
        </div>
      </div>

      {/* 唯一吸底保存栏 */}
      <footer
        data-testid="settings-save-bar"
        className="sticky bottom-0 z-10 flex shrink-0 items-center justify-between gap-4 border-t border-edge bg-canvas/95 px-6 py-3 backdrop-blur"
      >
        <span className="min-w-0 truncate text-[12px] text-ink-3">
          {tab === "instructions"
            ? instrStatus || "项目指令随工作区保存，下一次任务即刻生效。"
            : status.text || "全局配置保存在 %APPDATA%\\ResearchAssistant\\.env，保存即刻生效。"}
        </span>
        <div className="flex shrink-0 items-center gap-2.5">
          {tab === "status" ? (
            <button
              type="button"
              onClick={() => void refreshStatusOnly()}
              disabled={statusBusy}
              className="rounded-xl border border-edge bg-surface px-4 py-2 text-[13px] font-medium text-ink transition-colors hover:bg-surface-2 disabled:opacity-50"
            >
              {statusBusy ? "刷新中…" : "刷新状态"}
            </button>
          ) : tab === "instructions" ? (
            <button
              type="button"
              onClick={() => void saveInstructions()}
              disabled={busy !== ""}
              className="rounded-xl bg-accent-solid px-5 py-2 text-[13px] font-semibold text-on-accent transition-colors hover:bg-accent-solid-hover disabled:opacity-50"
            >
              {busy === "instructions" ? "保存中…" : "保存项目指令"}
            </button>
          ) : (
            <button
              type="button"
              onClick={() => void save()}
              disabled={loadingSettings || cfg === null || busy !== "" || loadError !== null}
              className="rounded-xl bg-accent-solid px-5 py-2 text-[13px] font-semibold text-on-accent transition-colors hover:bg-accent-solid-hover disabled:opacity-50"
            >
              {busy === "save" ? "保存中…" : "保存配置"}
            </button>
          )}
        </div>
      </footer>

      <ConfirmDialog
        open={confirmOverwrite}
        title="覆盖现有配置？"
        description="当前已保存过配置。保存将整体替换现有的模型接入设置，并按本页表单更新模型分级、学术检索、联网检索、图像生成、预算与审批配置，旧值不会保留；进行中的任务不受影响，新任务即刻使用新配置。"
        confirmLabel="覆盖保存"
        danger
        busy={busy === "save"}
        onCancel={() => setConfirmOverwrite(false)}
        onConfirm={() => {
          setConfirmOverwrite(false);
          void performSave();
        }}
      />
    </div>
  );
}
