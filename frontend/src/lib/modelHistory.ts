const CONFIGURED_MODELS_KEY = "ra.configured-models.v1";
const MAX_MODELS = 12;

export interface ModelOption {
  id: string;
  badge?: string;
}

export function loadRecentModels(): string[] {
  try {
    const raw = globalThis.localStorage?.getItem(CONFIGURED_MODELS_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const seen = new Set<string>();
    const out: string[] = [];
    for (const item of parsed) {
      if (typeof item !== "string") continue;
      const trimmed = item.trim();
      if (!trimmed || seen.has(trimmed)) continue;
      seen.add(trimmed);
      out.push(trimmed);
      if (out.length >= MAX_MODELS) break;
    }
    return out;
  } catch {
    return [];
  }
}

export function recordConfiguredModels(
  models: Array<string | null | undefined>,
): string[] {
  const existing = loadRecentModels();
  const merged: string[] = [];
  const seen = new Set<string>();

  for (const raw of models) {
    if (typeof raw !== "string") continue;
    const trimmed = raw.trim();
    if (!trimmed || seen.has(trimmed)) continue;
    seen.add(trimmed);
    merged.push(trimmed);
  }
  for (const prev of existing) {
    if (seen.has(prev)) continue;
    seen.add(prev);
    merged.push(prev);
    if (merged.length >= MAX_MODELS) break;
  }
  const sliced = merged.slice(0, MAX_MODELS);
  try {
    globalThis.localStorage?.setItem(CONFIGURED_MODELS_KEY, JSON.stringify(sliced));
  } catch {
    /* 隐私模式或无 storage 时忽略 */
  }
  return sliced;
}

export function parseEnabledModels(raw: unknown): string[] {
  const items = Array.isArray(raw)
    ? raw
    : typeof raw === "string"
      ? raw.split(",")
      : [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of items) {
    if (typeof item !== "string") continue;
    const trimmed = item.trim();
    if (!trimmed || seen.has(trimmed)) continue;
    seen.add(trimmed);
    out.push(trimmed);
  }
  return out;
}

export function buildModelOptions(
  settings: {
    llm_model?: unknown;
    ra_fast_model?: unknown;
    ra_writing_model?: unknown;
    ra_enabled_models?: unknown;
  } | null,
): ModelOption[] {
  const out: ModelOption[] = [];
  const seen = new Set<string>();

  const push = (raw: unknown, badge?: string) => {
    if (typeof raw !== "string") return;
    const id = raw.trim();
    if (!id || seen.has(id)) return;
    seen.add(id);
    out.push(badge ? { id, badge } : { id });
  };

  if (settings) {
    push(settings.llm_model, "当前");
    push(settings.ra_fast_model, "快速");
    push(settings.ra_writing_model, "写作");
  }

  const enabled = parseEnabledModels(settings?.ra_enabled_models);
  if (enabled.length > 0) {
    for (const id of enabled) {
      push(id, "已启用");
    }
    return out;
  }

  for (const prev of loadRecentModels()) {
    push(prev, "已配置");
  }

  return out;
}
