import { useCallback, useEffect, useMemo, useState } from "react";
import { normalizePermissionMode, type PermissionMode } from "@/lib/permissionMode";
import { api } from "@/lib/api";
import { parseEnabledModels, recordConfiguredModels } from "@/lib/modelHistory";
import { toast } from "@/stores/toastStore";
import { BudgetSettingsPanel } from "@/components/settings/BudgetSettingsPanel";
import { InstructionsSettingsPanel } from "@/components/settings/InstructionsSettingsPanel";
import { ModelsSettingsPanel } from "@/components/settings/ModelsSettingsPanel";
import {
  Card,
  fmt,
  Hint,
  inputCls,
  LOOPBACK_URL_RE,
  MAGPIE_DEFAULT_BASE,
  PRESETS,
  SECRET_CLEAR_SENTINEL,
  SETTINGS_TABS,
  type CustomModelPrices,
  type DetectedMagpieGateway,
  type ExtendedSettings,
  type MagpieProbeResponse,
  type SavePayload,
  type SettingsBusyAction,
  type SettingsTab,
  type StatusInfo,
} from "@/components/settings/settingsShared";
import { StatusSettingsPanel } from "@/components/settings/StatusSettingsPanel";

interface CustomPriceRow {
  id: string;
  model: string;
  input: string;
  output: string;
}

let priceRowSeq = 0;
function nextPriceRowId(): string {
  priceRowSeq += 1;
  return `price-row-${priceRowSeq}`;
}

function parseCustomModelPrices(raw: unknown): CustomPriceRow[] {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return [];
  const rows: CustomPriceRow[] = [];
  for (const [modelName, entry] of Object.entries(raw as Record<string, unknown>)) {
    const cleanModel = modelName.trim();
    if (!cleanModel || !entry || typeof entry !== "object") continue;
    const obj = entry as { input?: unknown; output?: unknown };
    rows.push({
      id: nextPriceRowId(),
      model: cleanModel,
      input: typeof obj.input === "number" && Number.isFinite(obj.input) ? String(obj.input) : "",
      output: typeof obj.output === "number" && Number.isFinite(obj.output) ? String(obj.output) : "",
    });
  }
  return rows;
}

function serializeCustomModelPrices(rows: CustomPriceRow[]): {
  prices: CustomModelPrices;
  error: string | null;
} {
  const prices: CustomModelPrices = {};
  for (const row of rows) {
    const modelName = row.model.trim();
    const rawIn = row.input.trim();
    const rawOut = row.output.trim();
    if (!modelName && !rawIn && !rawOut) continue;
    if (!modelName) {
      return { prices, error: "自定义模型单价存在未填写模型名称的条目" };
    }
    const input = Number(rawIn);
    const output = Number(rawOut);
    if (!rawIn || !rawOut || !Number.isFinite(input) || !Number.isFinite(output) || input < 0 || output < 0) {
      return { prices, error: `模型「${modelName}」的输入/输出单价须为非负数字` };
    }
    prices[modelName] = { input, output };
  }
  return { prices, error: null };
}

/**
 * 设置页（4 分区标签页 + 单一底部吸底保存栏）：
 * 模型与分级 / 预算与安全 / 项目指令 / 运行状态。
 */
export function SettingsView() {
  const [tab, setTab] = useState<SettingsTab>("models");
  const [cfg, setCfg] = useState<ExtendedSettings | null>(null);
  const [loadingSettings, setLoadingSettings] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [savedSettingsSnap, setSavedSettingsSnap] = useState<string | null>(null);
  const [savedInstructions, setSavedInstructions] = useState<string | null>(null);
  const [sys, setSys] = useState<StatusInfo | null>(null);
  const [preset, setPreset] = useState("custom");
  const [base, setBase] = useState("");
  const [model, setModel] = useState("");
  const [key, setKey] = useState("");
  const [provider, setProvider] = useState("");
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
  const [detectedMagpie, setDetectedMagpie] = useState<DetectedMagpieGateway | null>(null);
  const [contextWindow, setContextWindow] = useState("");
  const [parallelKey, setParallelKey] = useState("");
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
  const [openalexEmail, setOpenalexEmail] = useState("");
  const [elsevierKey, setElsevierKey] = useState("");
  const [elsevierInsttoken, setElsevierInsttoken] = useState("");
  const [springerKey, setSpringerKey] = useState("");
  const [semanticScholarKey, setSemanticScholarKey] = useState("");
  const [tavilyKey, setTavilyKey] = useState("");
  const [clearedSecrets, setClearedSecrets] = useState<Record<string, boolean>>({});
  const [maxCost, setMaxCost] = useState("");
  const [maxTokens, setMaxTokens] = useState("");
  const [maxTurns, setMaxTurns] = useState("");
  const [maxWallSeconds, setMaxWallSeconds] = useState("");
  const [reqInterval, setReqInterval] = useState("");
  const [firstByteTimeout, setFirstByteTimeout] = useState("");
  const [permissionMode, setPermissionMode] = useState<PermissionMode>("auto");
  const [customPriceRows, setCustomPriceRows] = useState<CustomPriceRow[]>([]);
  const [instructions, setInstructions] = useState("");
  const [status, setStatus] = useState<{ kind: "" | "ok" | "err"; text: string }>({
    kind: "",
    text: "",
  });
  const [instrStatus, setInstrStatus] = useState("");
  const [busy, setBusy] = useState<SettingsBusyAction>("");
  const [statusBusy, setStatusBusy] = useState(false);

  const loadAll = useCallback(() => {
    setLoadingSettings(true);
    setLoadError(null);
    api
      .get<ExtendedSettings>("/api/settings")
      .then((c) => {
        setCfg(c);
        setBase(c.llm_base_url || "");
        setModel(c.llm_model || "");
        setProvider(c.llm_provider || "");
        const isMagpie =
          c.llm_provider === "magpie" ||
          c.llm_base_url === MAGPIE_DEFAULT_BASE ||
          c.llm_base_url === "http://127.0.0.1:3425";
        const hit = isMagpie
          ? PRESETS.find((p) => p.id === "magpie")
          : PRESETS.find((p) => p.base && p.base === c.llm_base_url);
        setPreset(
          hit
            ? hit.id
            : c.llm_provider === "anthropic" && !c.llm_base_url
              ? "anthropic"
              : "custom",
        );
        setFastModel(c.ra_fast_model || "");
        setWritingModel(c.ra_writing_model || "");
        setEnabledModels(parseEnabledModels(c.ra_enabled_models));
        setContextWindow(fmt(c.ra_context_window));
        setImageBase(c.image_base_url || "");
        setImageModel(c.image_model || "");
        setClearedSecrets({});
        setOpenalexEmail(c.openalex_email || "");
        setMaxCost(fmt(c.ra_max_cost_usd));
        setMaxTokens(fmt(c.ra_max_tokens));
        setMaxTurns(fmt(c.ra_max_turns));
        setMaxWallSeconds(fmt(c.ra_max_wall_seconds));
        setReqInterval(fmt(c.llm_request_interval));
        setFirstByteTimeout(fmt(c.ra_llm_first_byte_timeout));
        const nextMode = normalizePermissionMode(
          c.effective_permission_mode ?? c.ra_permission_mode,
          c.ra_approval_mode,
        );
        const nextPriceRows = parseCustomModelPrices(c.custom_model_prices);
        const nextBase = c.llm_base_url || "";
        const nextModel = c.llm_model || "";
        const nextProvider = c.llm_provider || "";
        const nextFastModel = c.ra_fast_model || "";
        const nextWritingModel = c.ra_writing_model || "";
        const nextEnabledModels = parseEnabledModels(c.ra_enabled_models);
        const nextContextWindow = fmt(c.ra_context_window);
        const nextImageBase = c.image_base_url || "";
        const nextImageModel = c.image_model || "";
        const nextOpenalexEmail = c.openalex_email || "";
        const nextMaxCost = fmt(c.ra_max_cost_usd);
        const nextMaxTokens = fmt(c.ra_max_tokens);
        const nextMaxTurns = fmt(c.ra_max_turns);
        const nextMaxWallSeconds = fmt(c.ra_max_wall_seconds);
        const nextReqInterval = fmt(c.llm_request_interval);
        const nextFirstByteTimeout = fmt(c.ra_llm_first_byte_timeout);
        setPermissionMode(nextMode);
        setCustomPriceRows(nextPriceRows);
        setSavedSettingsSnap(
          JSON.stringify({
            key: "",
            base: nextBase.trim(),
            model: nextModel.trim(),
            provider: nextProvider.trim(),
            fastModel: nextFastModel.trim(),
            writingModel: nextWritingModel.trim(),
            enabledModels: nextEnabledModels,
            contextWindow: nextContextWindow.trim(),
            parallelKey: "",
            imageKey: "",
            imageBase: nextImageBase.trim(),
            imageModel: nextImageModel.trim(),
            maxCost: nextMaxCost.trim(),
            maxTokens: nextMaxTokens.trim(),
            maxTurns: nextMaxTurns.trim(),
            maxWallSeconds: nextMaxWallSeconds.trim(),
            reqInterval: nextReqInterval.trim(),
            firstByteTimeout: nextFirstByteTimeout.trim(),
            permissionMode: nextMode,
            openalexEmail: nextOpenalexEmail.trim(),
            elsevierKey: "",
            elsevierInsttoken: "",
            springerKey: "",
            semanticScholarKey: "",
            tavilyKey: "",
            clearedSecrets: {},
            customPriceRows: nextPriceRows.map((r) => ({
              model: r.model,
              input: r.input,
              output: r.output,
            })),
          }),
        );
        setLoadingSettings(false);
      })
      .catch((err: unknown) => {
        const msg = err instanceof Error ? err.message : "无法读取当前配置";
        setLoadError(msg);
        setLoadingSettings(false);
        toast.error(`读取配置失败：${msg}`);
      });

    api.get<StatusInfo>("/api/status").then(setSys).catch(() => {});
    api
      .get<{ instructions: string }>("/api/project/instructions")
      .then((res) => {
        const text = res.instructions || "";
        setInstructions(text);
        setSavedInstructions(text);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    document.title = "研究助手 · 设置";
    loadAll();
    let cancelled = false;
    api
      .get<MagpieProbeResponse>("/api/settings/magpie/probe", { timeoutMs: 1200 })
      .then((r) => {
        if (cancelled) return;
        if (r?.ok && r.reachable && Array.isArray(r.models) && r.models.length > 0) {
          setDetectedMagpie({
            baseUrl: (r.base_url || MAGPIE_DEFAULT_BASE).trim() || MAGPIE_DEFAULT_BASE,
            models: r.models,
            imageModels: Array.isArray(r.image_models) ? r.image_models : [],
          });
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [loadAll]);

  async function refreshStatusOnly() {
    setStatusBusy(true);
    try {
      const s = await api.get<StatusInfo>("/api/status");
      setSys(s);
      toast.success("系统运行状态已刷新");
    } catch (e) {
      toast.error(`刷新状态失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setStatusBusy(false);
    }
  }

  async function probeMagpie(targetBase?: string) {
    const probeBase = (targetBase ?? base).trim() || MAGPIE_DEFAULT_BASE;
    setBusy("magpie-probe");
    setMagpieProbe({ state: "checking", text: "正在检测本地 Magpie 网关…" });
    try {
      const r = await api.get<MagpieProbeResponse>(
        `/api/settings/magpie/probe?base_url=${encodeURIComponent(probeBase)}`,
        { timeoutMs: 6_000 },
      );
      if (r.ok && r.reachable && Array.isArray(r.models)) {
        const imgs = Array.isArray(r.image_models) ? r.image_models : [];
        setFetchedModels(r.models);
        if (imgs.length > 0) {
          setImageFetchedModels(r.models);
          setImageRecommendedModels(imgs);
          setImageModelFilter("recommended");
        }
        setMagpieProbe({
          state: "ok",
          text: `✓ 本地 Magpie 网关在线（${r.models.length} 个对话模型${imgs.length > 0 ? ` · ${imgs.length} 个生图模型` : ""}）`,
        });
        setFetchNote({
          kind: "ok",
          text:
            r.models.length > 0
              ? `✓ 已从 Magpie 拉取 ${r.models.length} 个模型，勾选并保存后即可在对话框切换。`
              : "Magpie 在线但暂未返回模型，请检查 Magpie 内是否已添加 Provider。",
        });
      } else {
        setMagpieProbe({
          state: "offline",
          text: `✗ ${r.error || "本机未检测到运行中的 Magpie 网关"}`,
        });
      }
    } catch (e) {
      setMagpieProbe({
        state: "offline",
        text: `✗ 探测失败：${(e as Error).message}`,
      });
    } finally {
      setBusy("");
    }
  }

  function applyMagpieOneClick() {
    if (!detectedMagpie) return;
    const targetUrl = detectedMagpie.baseUrl;
    setPreset("magpie");
    setBase(targetUrl);
    setProvider("magpie");
    const switchingLlm = (cfg?.llm_base_url || "").trim() !== targetUrl;
    if (!key.trim() && (switchingLlm || !cfg?.configured)) {
      setKey("magpie");
    }
    setFetchedModels(detectedMagpie.models);
    if (!model.trim() && detectedMagpie.models.length > 0) {
      setModel(detectedMagpie.models[0]);
    }
    setFetchNote({
      kind: "ok",
      text: `✓ 已从本地 Magpie 拉取 ${detectedMagpie.models.length} 个主模型，勾选并保存后即可切换使用。`,
    });
    setMagpieProbe({
      state: "ok",
      text: `✓ 本地 Magpie 网关在线（${detectedMagpie.models.length} 个对话模型 · ${detectedMagpie.imageModels.length} 个生图模型）`,
    });

    // 同步配置生图模型接入
    setImageBase(targetUrl);
    setClearedSecrets((prev) => ({ ...prev, image_api_key: false }));
    const switchingImg = (cfg?.image_base_url || "").trim() !== targetUrl;
    if (!imageKey.trim() && (switchingImg || !cfg?.image_api_key_masked)) {
      setImageKey("magpie");
    }
    setImageFetchedModels(detectedMagpie.models);
    setImageRecommendedModels(detectedMagpie.imageModels);
    setImageModelFilter(detectedMagpie.imageModels.length > 0 ? "recommended" : "all");
    if (!imageModel.trim() && detectedMagpie.imageModels.length > 0) {
      setImageModel(detectedMagpie.imageModels[0]);
    }
    setImageFetchNote({
      kind: "ok",
      text: `✓ 已从 Magpie 拉取 ${detectedMagpie.models.length} 个模型（生图推荐 ${detectedMagpie.imageModels.length} 个），点击即可填入。`,
    });
    toast.success("已一键接入本地 Magpie 主模型与生图配置，请点击下方「保存配置」生效");
  }

  function useMagpieForImage() {
    setImageBase(MAGPIE_DEFAULT_BASE);
    setClearedSecrets((prev) => ({ ...prev, image_api_key: false }));
    const switchingFromOtherBase = (cfg?.image_base_url || "").trim() !== MAGPIE_DEFAULT_BASE;
    const effectiveKey =
      imageKey.trim() ||
      (switchingFromOtherBase || !cfg?.image_api_key_masked ? "magpie" : "");
    if (!imageKey.trim() && (switchingFromOtherBase || !cfg?.image_api_key_masked)) {
      setImageKey("magpie");
    }
    void fetchImageModels(MAGPIE_DEFAULT_BASE, effectiveKey);
  }

  function pickPreset(id: string) {
    setPreset(id);
    setStatus({ kind: "", text: "" });
    if (id !== "magpie" && key.trim() === "magpie") {
      setKey("");
    }
    if (id === "custom") {
      setProvider("");
      return;
    }
    const p = PRESETS.find((x) => x.id === id);
    if (p) {
      setBase(p.base);
      if (p.model) setModel(p.model);
      setProvider(p.provider);
      if (p.id === "magpie") {
        const switchingFromOther = (cfg?.llm_base_url || "").trim() !== MAGPIE_DEFAULT_BASE;
        if (!key.trim() && (switchingFromOther || !cfg?.configured)) {
          setKey("magpie");
        }
        void probeMagpie(MAGPIE_DEFAULT_BASE);
      }
    }
  }

  function handleBaseChange(nextBase: string) {
    setBase(nextBase);
    const trimmed = nextBase.trim();
    const matched = PRESETS.find(
      (p) => p.id !== "custom" && p.base && p.base === trimmed,
    );
    if (matched) {
      setPreset(matched.id);
      return;
    }
    if (preset !== "custom" && !(preset === "anthropic" && trimmed === "")) {
      setPreset("custom");
      if (!LOOPBACK_URL_RE.test(trimmed)) {
        if (provider === "magpie") setProvider("");
        if (key.trim() === "magpie") setKey("");
      }
    }
  }

  const secretPayloadValue = (field: string, raw: string) =>
    clearedSecrets[field] ? SECRET_CLEAR_SENTINEL : raw.trim();

  const toggleClearSecret = (field: string) => {
    setClearedSecrets((prev) => ({ ...prev, [field]: !prev[field] }));
  };

  const addCustomPriceRow = () => {
    setCustomPriceRows((prev) => [
      ...prev,
      { id: nextPriceRowId(), model: "", input: "", output: "" },
    ]);
  };

  const updateCustomPriceRow = (
    id: string,
    field: "model" | "input" | "output",
    value: string,
  ) => {
    setCustomPriceRows((prev) =>
      prev.map((row) => (row.id === id ? { ...row, [field]: value } : row)),
    );
  };

  const removeCustomPriceRow = (id: string) => {
    setCustomPriceRows((prev) => prev.filter((row) => row.id !== id));
  };

  function formValues(): SavePayload {
    const { prices } = serializeCustomModelPrices(customPriceRows);
    return {
      llm_api_key: key.trim(),
      llm_base_url: base.trim(),
      llm_model: model.trim(),
      llm_provider: provider.trim(),
      ra_fast_model: fastModel.trim(),
      ra_writing_model: writingModel.trim(),
      ra_enabled_models: enabledModels.join(","),
      ra_context_window: contextWindow.trim(),
      parallel_api_key: secretPayloadValue("parallel_api_key", parallelKey),
      image_api_key: secretPayloadValue("image_api_key", imageKey),
      image_base_url: imageBase.trim(),
      image_model: imageModel.trim(),
      ra_max_cost_usd: maxCost.trim(),
      ra_max_tokens: maxTokens.trim(),
      ra_max_turns: maxTurns.trim(),
      ra_max_wall_seconds: maxWallSeconds.trim(),
      llm_request_interval: reqInterval.trim(),
      ra_llm_first_byte_timeout: firstByteTimeout.trim(),
      ra_approval_mode: permissionMode === "supervised" ? "interactive" : "off",
      ra_permission_mode: permissionMode,
      openalex_email: openalexEmail.trim(),
      elsevier_api_key: secretPayloadValue("elsevier_api_key", elsevierKey),
      elsevier_insttoken: secretPayloadValue("elsevier_insttoken", elsevierInsttoken),
      springer_api_key: secretPayloadValue("springer_api_key", springerKey),
      semantic_scholar_api_key: secretPayloadValue("semantic_scholar_api_key", semanticScholarKey),
      tavily_api_key: secretPayloadValue("tavily_api_key", tavilyKey),
      custom_model_prices: prices,
    };
  }

  async function testConn() {
    setBusy("test");
    setStatus({ kind: "", text: "正在测试连接（耗时数秒）…" });
    try {
      const r = await api.post<{ ok: boolean; latency_ms?: number; reply?: string; error?: string }>(
        "/api/settings/test",
        formValues(),
        35_000,
      );
      const latencyText = typeof r.latency_ms === "number" ? `（${r.latency_ms} ms）` : "";
      const replyText = typeof r.reply === "string" && r.reply ? ` — 模型返回「${r.reply}」` : "";
      setStatus(
        r.ok
          ? { kind: "ok", text: `✓ 连接成功${latencyText}${replyText}` }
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
          llm_api_key: key.trim(),
          llm_base_url: base.trim(),
          llm_provider: provider.trim(),
          target: "llm",
        },
        18_000,
      );
      if (r.ok && Array.isArray(r.models)) {
        setFetchedModels(r.models);
        setFetchNote({
          kind: "ok",
          text:
            r.models.length > 0
              ? `✓ 已从站点拉取 ${r.models.length} 个模型，勾选并保存后即可在对话框切换。`
              : "站点返回 0 个模型，请手动填写模型名或检查站点 /v1/models 端点。",
        });
      } else {
        setFetchNote({ kind: "err", text: `✗ ${r.error || "拉取模型失败"}` });
      }
    } catch (e) {
      setFetchNote({ kind: "err", text: `✗ ${(e as Error).message}` });
    } finally {
      setBusy("");
    }
  }

  async function fetchImageModels(overrideBase?: string, overrideKey?: string) {
    setBusy("image-models");
    setImageFetchNote({ kind: "", text: "" });
    try {
      const imgKey =
        overrideKey !== undefined
          ? overrideKey.trim()
          : secretPayloadValue("image_api_key", imageKey);
      const r = await api.post<{
        ok: boolean;
        models?: string[];
        image_models?: string[];
        count?: number;
        error?: string;
      }>(
        "/api/settings/models",
        {
          image_api_key: imgKey,
          image_base_url: (overrideBase ?? imageBase).trim(),
          target: "image",
        },
        18_000,
      );
      if (r.ok && Array.isArray(r.models)) {
        const all = r.models;
        const rec = Array.isArray(r.image_models) ? r.image_models : [];
        setImageFetchedModels(all);
        setImageRecommendedModels(rec);
        setImageModelFilter(rec.length > 0 ? "recommended" : "all");
        setImageFetchNote({
          kind: "ok",
          text:
            all.length > 0
              ? `✓ 已拉取 ${all.length} 个模型（生图推荐 ${rec.length} 个），点击即可填入生图模型。`
              : "站点返回 0 个模型，请检查生图接口地址与 Key。",
        });
      } else {
        setImageFetchNote({ kind: "err", text: `✗ ${r.error || "拉取生图模型失败"}` });
      }
    } catch (e) {
      setImageFetchNote({ kind: "err", text: `✗ ${(e as Error).message}` });
    } finally {
      setBusy("");
    }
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

  async function save() {
    if (loadingSettings || cfg === null || busy !== "" || loadError !== null) return;
    const priceValidation = serializeCustomModelPrices(customPriceRows);
    if (priceValidation.error) {
      setStatus({ kind: "err", text: `✗ ${priceValidation.error}` });
      toast.error(priceValidation.error);
      return;
    }
    setBusy("save");
    try {
      const payload = formValues();
      const r = await api.post<
        { env_file: string; llm_api_key_masked: string } & Partial<ExtendedSettings>
      >("/api/settings", payload);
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
      setSavedSettingsSnap(
        JSON.stringify({
          key: "",
          base: base.trim(),
          model: model.trim(),
          provider: provider.trim(),
          fastModel: fastModel.trim(),
          writingModel: writingModel.trim(),
          enabledModels,
          contextWindow: contextWindow.trim(),
          parallelKey: "",
          imageKey: "",
          imageBase: imageBase.trim(),
          imageModel: imageModel.trim(),
          maxCost: maxCost.trim(),
          maxTokens: maxTokens.trim(),
          maxTurns: maxTurns.trim(),
          maxWallSeconds: maxWallSeconds.trim(),
          reqInterval: reqInterval.trim(),
          firstByteTimeout: firstByteTimeout.trim(),
          permissionMode,
          openalexEmail: openalexEmail.trim(),
          elsevierKey: "",
          elsevierInsttoken: "",
          springerKey: "",
          semanticScholarKey: "",
          tavilyKey: "",
          clearedSecrets: {},
          customPriceRows: customPriceRows.map((row) => ({
            model: row.model,
            input: row.input,
            output: row.output,
          })),
        }),
      );
      setStatus({ kind: "ok", text: `✓ 已保存到 ${r.env_file}，即刻生效（${r.llm_api_key_masked}）` });
      toast.success(`配置已保存到 ${r.env_file}，即刻生效`);
      const saved = formValues();
      recordConfiguredModels([saved.llm_model, saved.ra_fast_model, saved.ra_writing_model]);
      window.dispatchEvent(new CustomEvent("ra:settings-updated"));
      window.dispatchEvent(
        new CustomEvent("ra:permission-mode-default-changed", { detail: permissionMode }),
      );
      api.get<ExtendedSettings>("/api/settings").then(setCfg).catch(() => {});
      api.get<StatusInfo>("/api/status").then(setSys).catch(() => {});
    } catch (e) {
      setStatus({ kind: "err", text: `✗ 保存失败：${(e as Error).message}` });
      toast.error(`配置保存失败：${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  }

  async function saveInstructions() {
    setBusy("instructions");
    try {
      await api.put("/api/project/instructions", { instructions });
      setSavedInstructions(instructions);
      setInstrStatus("项目指令已保存，下一次任务即刻生效。");
      toast.success("项目指令已保存");
    } catch (e) {
      toast.error(`保存项目指令失败：${e instanceof Error ? e.message : "未知错误"}`);
    } finally {
      setBusy("");
    }
  }

  const currentSettingsSnap = useMemo(
    () =>
      JSON.stringify({
        key: key.trim(),
        base: base.trim(),
        model: model.trim(),
        provider: provider.trim(),
        fastModel: fastModel.trim(),
        writingModel: writingModel.trim(),
        enabledModels,
        contextWindow: contextWindow.trim(),
        parallelKey: parallelKey.trim(),
        imageKey: imageKey.trim(),
        imageBase: imageBase.trim(),
        imageModel: imageModel.trim(),
        maxCost: maxCost.trim(),
        maxTokens: maxTokens.trim(),
        maxTurns: maxTurns.trim(),
        maxWallSeconds: maxWallSeconds.trim(),
        reqInterval: reqInterval.trim(),
        firstByteTimeout: firstByteTimeout.trim(),
        permissionMode,
        openalexEmail: openalexEmail.trim(),
        elsevierKey: elsevierKey.trim(),
        elsevierInsttoken: elsevierInsttoken.trim(),
        springerKey: springerKey.trim(),
        semanticScholarKey: semanticScholarKey.trim(),
        tavilyKey: tavilyKey.trim(),
        clearedSecrets,
        customPriceRows: customPriceRows.map((row) => ({
          model: row.model,
          input: row.input,
          output: row.output,
        })),
      }),
    [
      key,
      base,
      model,
      provider,
      fastModel,
      writingModel,
      enabledModels,
      contextWindow,
      parallelKey,
      imageKey,
      imageBase,
      imageModel,
      maxCost,
      maxTokens,
      maxTurns,
      maxWallSeconds,
      reqInterval,
      firstByteTimeout,
      permissionMode,
      openalexEmail,
      elsevierKey,
      elsevierInsttoken,
      springerKey,
      semanticScholarKey,
      tavilyKey,
      clearedSecrets,
      customPriceRows,
    ],
  );
  const settingsDirty = savedSettingsSnap !== null && currentSettingsSnap !== savedSettingsSnap;
  const instructionsDirty = savedInstructions !== null && instructions !== savedInstructions;
  const hasUnsavedChanges = settingsDirty || instructionsDirty;

  const isLocalGateway = LOOPBACK_URL_RE.test(base.trim());

  const keyPlaceholder =
    isLocalGateway && (!cfg?.configured || (cfg.llm_base_url || "").trim() !== base.trim())
      ? "本地兼容网关可留空"
      : cfg?.configured
        ? `已配置（${cfg.llm_api_key_masked || "***"}），留空则沿用现有`
        : "sk-…";

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* 顶部标签栏 */}
      <header className="sticky top-0 z-10 flex min-h-[52px] shrink-0 flex-wrap items-center gap-3 border-b border-edge/80 bg-canvas/85 px-6 py-2 backdrop-blur-md group-data-[sidebar-expand=1]/main:pl-14">
        <h1 className="text-[14px] font-semibold tracking-[-0.015em] text-ink">系统设置</h1>
        <div className="flex flex-wrap gap-1" role="tablist" aria-label="设置分类">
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
            <ModelsSettingsPanel
              cfg={cfg}
              sys={sys}
              busy={busy}
              preset={preset}
              onPickPreset={pickPreset}
              base={base}
              onBaseChange={handleBaseChange}
              model={model}
              onModelChange={setModel}
              keyValue={key}
              onKeyChange={setKey}
              keyPlaceholder={keyPlaceholder}
              provider={provider}
              onProviderChange={setProvider}
              status={status}
              onTestConn={() => void testConn()}
              onFetchSiteModels={() => void fetchSiteModels()}
              onProbeMagpie={() => void probeMagpie()}
              magpieProbe={magpieProbe}
              detectedMagpie={detectedMagpie}
              onApplyMagpieOneClick={applyMagpieOneClick}
              onUseMagpieForImage={useMagpieForImage}
              fetchNote={fetchNote}
              enabledModels={enabledModels}
              onClearEnabledModels={() => setEnabledModels([])}
              onToggleEnabledModel={toggleEnabledModel}
              onSelectAllFilteredModels={selectAllFilteredModels}
              fetchedModels={fetchedModels}
              modelQuery={modelQuery}
              onModelQueryChange={setModelQuery}
              fastModel={fastModel}
              onFastModelChange={setFastModel}
              writingModel={writingModel}
              onWritingModelChange={setWritingModel}
              contextWindow={contextWindow}
              onContextWindowChange={setContextWindow}
              openalexEmail={openalexEmail}
              onOpenalexEmailChange={setOpenalexEmail}
              elsevierKey={elsevierKey}
              onElsevierKeyChange={setElsevierKey}
              elsevierInsttoken={elsevierInsttoken}
              onElsevierInsttokenChange={setElsevierInsttoken}
              springerKey={springerKey}
              onSpringerKeyChange={setSpringerKey}
              semanticScholarKey={semanticScholarKey}
              onSemanticScholarKeyChange={setSemanticScholarKey}
              parallelKey={parallelKey}
              onParallelKeyChange={setParallelKey}
              tavilyKey={tavilyKey}
              onTavilyKeyChange={setTavilyKey}
              imageKey={imageKey}
              onImageKeyChange={setImageKey}
              imageModel={imageModel}
              onImageModelChange={setImageModel}
              imageBase={imageBase}
              onImageBaseChange={setImageBase}
              onFetchImageModels={() => void fetchImageModels()}
              imageFetchNote={imageFetchNote}
              imageFetchedModels={imageFetchedModels}
              imageRecommendedModels={imageRecommendedModels}
              imageModelFilter={imageModelFilter}
              onImageModelFilterChange={setImageModelFilter}
              imageModelQuery={imageModelQuery}
              onImageModelQueryChange={setImageModelQuery}
              clearedSecrets={clearedSecrets}
              onToggleClearSecret={toggleClearSecret}
            />
          )}

          {tab === "budget" && (
            <>
              <BudgetSettingsPanel
                maxCost={maxCost}
                onMaxCostChange={setMaxCost}
                maxTokens={maxTokens}
                onMaxTokensChange={setMaxTokens}
                maxTurns={maxTurns}
                onMaxTurnsChange={setMaxTurns}
                maxWallSeconds={maxWallSeconds}
                onMaxWallSecondsChange={setMaxWallSeconds}
                reqInterval={reqInterval}
                onReqIntervalChange={setReqInterval}
                firstByteTimeout={firstByteTimeout}
                onFirstByteTimeoutChange={setFirstByteTimeout}
                permissionMode={permissionMode}
                onPermissionModeChange={setPermissionMode}
              />

              <Card title="自定义模型单价（USD / 百万 tokens）">
                <div className="space-y-3">
                  <Hint>
                    为内置价目表未覆盖的自建或代理模型配置单价（美元 / 1M tokens），保存后将用于成本估算与预算控制。
                  </Hint>

                  {customPriceRows.length === 0 ? (
                    <div className="rounded-xl border border-dashed border-edge px-3.5 py-3 text-[12px] text-ink-3">
                      尚未配置自定义模型单价；点击下方按钮新增模型条目。
                    </div>
                  ) : (
                    <div className="space-y-2" data-testid="custom-model-prices-list">
                      <div className="hidden grid-cols-[1fr_116px_116px_52px] gap-2 px-1 text-[11px] font-medium text-ink-3 sm:grid">
                        <span>模型名称</span>
                        <span>输入 ($/1M)</span>
                        <span>输出 ($/1M)</span>
                        <span className="sr-only">操作</span>
                      </div>
                      {customPriceRows.map((row, idx) => (
                        <div
                          key={row.id}
                          className="grid grid-cols-1 items-center gap-2 sm:grid-cols-[1fr_116px_116px_52px]"
                        >
                          <input
                            value={row.model}
                            onChange={(e) => updateCustomPriceRow(row.id, "model", e.target.value)}
                            placeholder="模型名称，如 my-model-pro"
                            aria-label={`自定义单价模型名称 ${idx + 1}`}
                            className={inputCls}
                          />
                          <input
                            type="number"
                            min="0"
                            step="any"
                            value={row.input}
                            onChange={(e) => updateCustomPriceRow(row.id, "input", e.target.value)}
                            placeholder="输入单价"
                            aria-label={`自定义输入单价 ${idx + 1}`}
                            className={inputCls}
                          />
                          <input
                            type="number"
                            min="0"
                            step="any"
                            value={row.output}
                            onChange={(e) => updateCustomPriceRow(row.id, "output", e.target.value)}
                            placeholder="输出单价"
                            aria-label={`自定义输出单价 ${idx + 1}`}
                            className={inputCls}
                          />
                          <button
                            type="button"
                            onClick={() => removeCustomPriceRow(row.id)}
                            aria-label={`删除模型单价 ${row.model || idx + 1}`}
                            className="rounded-xl border border-edge bg-canvas px-2.5 py-2 text-[12px] text-ink-3 transition-colors hover:border-danger/40 hover:text-danger"
                          >
                            删除
                          </button>
                        </div>
                      ))}
                    </div>
                  )}

                  <div>
                    <button
                      type="button"
                      onClick={addCustomPriceRow}
                      className="rounded-xl border border-edge bg-canvas px-3.5 py-1.5 text-[12.5px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent"
                    >
                      + 添加模型单价
                    </button>
                  </div>
                </div>
              </Card>
            </>
          )}

          {tab === "instructions" && (
            <InstructionsSettingsPanel
              instructions={instructions}
              onInstructionsChange={setInstructions}
              instrStatus={instrStatus}
            />
          )}

          {tab === "status" && <StatusSettingsPanel sys={sys} />}
        </div>
      </div>

      {/* 唯一吸底保存栏 */}
      <footer
        data-testid="settings-save-bar"
        className="sticky bottom-0 z-10 flex shrink-0 items-center justify-between gap-4 border-t border-edge bg-canvas/95 px-6 py-3 backdrop-blur"
      >
        <span className="flex min-w-0 items-center gap-2 truncate text-[12px] text-ink-3">
          {hasUnsavedChanges && (
            <span
              data-testid="settings-unsaved-badge"
              className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-warn/15 px-2 py-0.5 text-[11px] font-medium text-warn"
            >
              <span className="h-1.5 w-1.5 rounded-full bg-warn" aria-hidden />
              存在未保存修改
            </span>
          )}
          <span className="truncate">
            {tab === "instructions"
              ? instrStatus || "项目指令随工作区保存，下一次任务即刻生效。"
              : status.text || "全局配置保存后即刻生效。"}
          </span>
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
    </div>
  );
}
