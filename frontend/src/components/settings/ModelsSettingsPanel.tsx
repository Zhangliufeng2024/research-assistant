import {
  Card,
  Field,
  Hint,
  inputCls,
  LOOPBACK_URL_RE,
  NumberField,
  PRESETS,
  SecretField,
  type DetectedMagpieGateway,
  type ExtendedSettings,
  type SettingsBusyAction,
  type StatusInfo,
} from "./settingsShared";

export interface ModelsSettingsPanelProps {
  cfg: ExtendedSettings | null;
  sys: StatusInfo | null;
  busy: SettingsBusyAction;
  preset: string;
  onPickPreset: (id: string) => void;
  base: string;
  onBaseChange: (v: string) => void;
  model: string;
  onModelChange: (v: string) => void;
  keyValue: string;
  onKeyChange: (v: string) => void;
  keyPlaceholder: string;
  provider: string;
  onProviderChange: (v: string) => void;
  status: { kind: "" | "ok" | "err"; text: string };
  onTestConn: () => void;
  onFetchSiteModels: () => void;
  onProbeMagpie: () => void;
  magpieProbe: { state: "" | "checking" | "ok" | "offline"; text: string };
  detectedMagpie: DetectedMagpieGateway | null;
  onApplyMagpieOneClick: () => void;
  onUseMagpieForImage: () => void;
  fetchNote: { kind: "" | "ok" | "err"; text: string };
  enabledModels: string[];
  onClearEnabledModels: () => void;
  onToggleEnabledModel: (id: string) => void;
  onSelectAllFilteredModels: (ids: string[]) => void;
  fetchedModels: string[];
  modelQuery: string;
  onModelQueryChange: (v: string) => void;
  fastModel: string;
  onFastModelChange: (v: string) => void;
  writingModel: string;
  onWritingModelChange: (v: string) => void;
  contextWindow: string;
  onContextWindowChange: (v: string) => void;
  openalexEmail: string;
  onOpenalexEmailChange: (v: string) => void;
  elsevierKey: string;
  onElsevierKeyChange: (v: string) => void;
  elsevierInsttoken: string;
  onElsevierInsttokenChange: (v: string) => void;
  springerKey: string;
  onSpringerKeyChange: (v: string) => void;
  semanticScholarKey: string;
  onSemanticScholarKeyChange: (v: string) => void;
  parallelKey: string;
  onParallelKeyChange: (v: string) => void;
  tavilyKey: string;
  onTavilyKeyChange: (v: string) => void;
  imageKey: string;
  onImageKeyChange: (v: string) => void;
  imageModel: string;
  onImageModelChange: (v: string) => void;
  imageBase: string;
  onImageBaseChange: (v: string) => void;
  onFetchImageModels: () => void;
  imageFetchNote: { kind: "" | "ok" | "err"; text: string };
  imageFetchedModels: string[];
  imageRecommendedModels: string[];
  imageModelFilter: "recommended" | "all";
  onImageModelFilterChange: (v: "recommended" | "all") => void;
  imageModelQuery: string;
  onImageModelQueryChange: (v: string) => void;
  clearedSecrets: Record<string, boolean>;
  onToggleClearSecret: (field: string) => void;
  enableDynamicWorkflow: boolean;
  onEnableDynamicWorkflowChange: (v: boolean) => void;
}

export function ModelsSettingsPanel(props: ModelsSettingsPanelProps) {
  const {
    cfg,
    sys,
    busy,
    preset,
    onPickPreset,
    base,
    onBaseChange,
    model,
    onModelChange,
    keyValue,
    onKeyChange,
    keyPlaceholder,
    provider,
    onProviderChange,
    status,
    onTestConn,
    onFetchSiteModels,
    onProbeMagpie,
    magpieProbe,
    detectedMagpie,
    onApplyMagpieOneClick,
    onUseMagpieForImage,
    fetchNote,
    enabledModels,
    onClearEnabledModels,
    onToggleEnabledModel,
    onSelectAllFilteredModels,
    fetchedModels,
    modelQuery,
    onModelQueryChange,
    fastModel,
    onFastModelChange,
    writingModel,
    onWritingModelChange,
    contextWindow,
    onContextWindowChange,
    openalexEmail,
    onOpenalexEmailChange,
    elsevierKey,
    onElsevierKeyChange,
    elsevierInsttoken,
    onElsevierInsttokenChange,
    springerKey,
    onSpringerKeyChange,
    semanticScholarKey,
    onSemanticScholarKeyChange,
    parallelKey,
    onParallelKeyChange,
    tavilyKey,
    onTavilyKeyChange,
    imageKey,
    onImageKeyChange,
    imageModel,
    onImageModelChange,
    imageBase,
    onImageBaseChange,
    onFetchImageModels,
    imageFetchNote,
    imageFetchedModels,
    imageRecommendedModels,
    imageModelFilter,
    onImageModelFilterChange,
    imageModelQuery,
    onImageModelQueryChange,
    clearedSecrets,
    onToggleClearSecret,
    enableDynamicWorkflow,
    onEnableDynamicWorkflowChange,
  } = props;

  const showMagpieProbe =
    preset === "magpie" || provider === "magpie" || LOOPBACK_URL_RE.test(base.trim());

  return (
    <>
      {detectedMagpie && (
        <div
          data-testid="magpie-autodetect-banner"
          className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-ok/35 bg-ok/10 px-4 py-3 text-[13px]"
        >
          <div className="min-w-0">
            <div className="font-medium text-ink">
              检测到本机开源 Magpie 网关在线（{detectedMagpie.models.length} 个对话模型
              {detectedMagpie.imageModels.length > 0
                ? ` · ${detectedMagpie.imageModels.length} 个生图模型`
                : ""}
              ）
            </div>
            <div className="mt-0.5 text-[12px] text-ink-2">
              {detectedMagpie.baseUrl} — 支持一键同时接入主模型与生图模型
            </div>
          </div>
          <button
            type="button"
            data-testid="magpie-oneclick-btn"
            onClick={onApplyMagpieOneClick}
            className="shrink-0 rounded-xl bg-accent-solid px-3.5 py-2 text-[12.5px] font-semibold text-on-accent transition-colors hover:bg-accent-solid-hover"
          >
            一键接入主模型与生图模型
          </button>
        </div>
      )}

      <Card title="主模型接入">
        <div className="space-y-4">
          <Field label="服务商预设">
            <select value={preset} onChange={(e) => onPickPreset(e.target.value)} className={inputCls}>
              {PRESETS.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}
                </option>
              ))}
            </select>
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="接口地址（Base URL）">
              <input
                value={base}
                onChange={(e) => onBaseChange(e.target.value)}
                placeholder="https://api.deepseek.com（Anthropic 可留空）"
                className={inputCls}
              />
            </Field>
            <Field label="模型名称">
              <input
                value={model}
                onChange={(e) => onModelChange(e.target.value)}
                placeholder="claude-sonnet-5"
                className={inputCls}
              />
            </Field>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="API Key">
              <input
                type="password"
                value={keyValue}
                onChange={(e) => onKeyChange(e.target.value)}
                placeholder={keyPlaceholder}
                className={inputCls}
              />
            </Field>
            <Field label="协议类型">
              <select value={provider} onChange={(e) => onProviderChange(e.target.value)} className={inputCls}>
                <option value="">自动识别</option>
                <option value="openai">OpenAI 兼容</option>
                <option value="anthropic">Anthropic</option>
                <option value="magpie">Magpie 混合协议（Claude 走 Anthropic，其余走 OpenAI）</option>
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
              onClick={onTestConn}
              disabled={busy !== ""}
              className="rounded-xl border border-edge bg-surface px-4 py-2 text-[13px] font-medium transition-colors hover:bg-surface-2 disabled:opacity-50"
            >
              {busy === "test" ? "测试中…" : "测试连接"}
            </button>
            <button
              type="button"
              data-testid="fetch-models-btn"
              onClick={onFetchSiteModels}
              disabled={busy !== ""}
              className="rounded-xl border border-accent/40 bg-accent-tint/70 px-4 py-2 text-[13px] font-medium text-accent transition-colors hover:bg-accent-tint disabled:opacity-50"
            >
              {busy === "models" ? "拉取中…" : "拉取站点模型"}
            </button>
            {showMagpieProbe && (
              <button
                type="button"
                data-testid="probe-magpie-btn"
                onClick={onProbeMagpie}
                disabled={busy !== ""}
                className="rounded-xl border border-edge bg-surface px-4 py-2 text-[13px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-50"
              >
                {busy === "magpie-probe" ? "检测中…" : "检测并拉取 Magpie"}
              </button>
            )}
            <Hint>试连与拉取不会落盘；修改后请在下方统一保存。</Hint>
          </div>

          {magpieProbe.text && (
            <div
              data-testid="magpie-probe-note"
              className={`rounded-xl px-3.5 py-2.5 text-[13px] ${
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
                    onClick={onClearEnabledModels}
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
                          onClick={() => onModelChange(id)}
                          title={isPrimary ? "当前主模型" : "点击设为主模型"}
                          className="hover:text-accent"
                        >
                          {isPrimary ? `★ ${id}` : id}
                        </button>
                        <button
                          type="button"
                          aria-label={`移除启用模型 ${id}`}
                          onClick={() => onToggleEnabledModel(id)}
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
                        onChange={(e) => onModelQueryChange(e.target.value)}
                        placeholder="搜索筛选站点模型…"
                        aria-label="搜索筛选站点模型"
                        className="min-w-0 flex-1 rounded-lg border border-edge bg-surface px-2.5 py-1.5 text-[12.5px] outline-none placeholder:text-ink-3 focus:border-accent/60"
                      />
                      <button
                        type="button"
                        onClick={() => onSelectAllFilteredModels(filtered)}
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
                                  onChange={() => onToggleEnabledModel(id)}
                                  className="accent-[var(--ra-accent)]"
                                />
                                <span className="truncate font-mono text-[12px] text-ink">
                                  {id}
                                </span>
                              </label>
                              <button
                                type="button"
                                onClick={() => {
                                  onModelChange(id);
                                  if (!checked) onToggleEnabledModel(id);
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
          <Field label="快速模型（规划与质检）">
            <input
              list="ra-available-models-datalist"
              value={fastModel}
              onChange={(e) => onFastModelChange(e.target.value)}
              placeholder={sys?.model_profiles?.fast ? `默认：${sys.model_profiles.fast}` : "留空 = 沿用主模型"}
              className={inputCls}
            />
          </Field>
          <Field label="写作模型（调研与长文）">
            <input
              list="ra-available-models-datalist"
              value={writingModel}
              onChange={(e) => onWritingModelChange(e.target.value)}
              placeholder="留空 = 沿用主模型"
              className={inputCls}
            />
          </Field>
        </div>
        <div className="mt-4">
          <NumberField
            label="上下文窗口上限（Tokens）"
            unit="tokens，≥ 1024（自定义代理端点可手动指定）"
            value={contextWindow}
            onChange={onContextWindowChange}
            min="1024"
            step="1024"
          />
        </div>
        <div className="mt-3">
          <Hint>
            规划与质量审核阶段自动路由至快速模型以降低延迟与成本；
            章节撰写与组装走写作模型。上下文窗口留空时由模型注册表自动推导。
          </Hint>
        </div>
      </Card>

      <Card title="学术文献检索与防限流增强（可选）">
        <div className="space-y-4">
          <div className="rounded-xl border border-accent/20 bg-accent-tint/55 px-3.5 py-2.5 text-[12px] leading-5 text-ink">
            OpenAlex、Crossref 与 arXiv 无需配置即可开箱即用，内置结果缓存、礼貌节流与 429 冷却熔断保护；
            填写下方免费个人凭证可解锁 SCI 核心数据库与 Polite Pool 高速通道。
          </div>

          <Field label="学术联系邮箱（OpenAlex / Crossref）">
            <input
              value={openalexEmail}
              onChange={(e) => onOpenalexEmailChange(e.target.value)}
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
              label="爱思唯尔 API Key"
              value={elsevierKey}
              onChange={onElsevierKeyChange}
              masked={cfg?.elsevier_api_key_masked}
              cleared={Boolean(clearedSecrets.elsevier_api_key)}
              onToggleClear={() => onToggleClearSecret("elsevier_api_key")}
              defaultPlaceholder="填个人 API Key（留空 = 不启用）"
              hint={<Hint>dev.elsevier.com 免费申请，Scopus / ScienceDirect 工科 SCI 核心库</Hint>}
            />
            <SecretField
              label="爱思唯尔机构令牌"
              value={elsevierInsttoken}
              onChange={onElsevierInsttokenChange}
              masked={cfg?.elsevier_insttoken_masked}
              cleared={Boolean(clearedSecrets.elsevier_insttoken)}
              onToggleClear={() => onToggleClearSecret("elsevier_insttoken")}
              defaultPlaceholder="留空 = 仅使用 API Key"
              hint={<Hint>可选，校外网络获取全量摘要令牌</Hint>}
            />
            <SecretField
              label="Springer Nature API Key"
              value={springerKey}
              onChange={onSpringerKeyChange}
              masked={cfg?.springer_api_key_masked}
              cleared={Boolean(clearedSecrets.springer_api_key)}
              onToggleClear={() => onToggleClearSecret("springer_api_key")}
              defaultPlaceholder="填个人 API Key（留空 = 不启用）"
              hint={<Hint>dev.springernature.com 免费申请，Springer / Nature 摘要</Hint>}
            />
            <SecretField
              label="Semantic Scholar API Key"
              value={semanticScholarKey}
              onChange={onSemanticScholarKeyChange}
              masked={cfg?.semantic_scholar_api_key_masked}
              cleared={Boolean(clearedSecrets.semantic_scholar_api_key)}
              onToggleClear={() => onToggleClearSecret("semantic_scholar_api_key")}
              defaultPlaceholder="填个人 API Key（留空 = 匿名公共池）"
              hint={<Hint>独立配额与论文 TLDR，规避匿名池 429</Hint>}
            />
          </div>

          <div className="border-t border-edge/60 pt-4">
            <div className="grid gap-4 sm:grid-cols-2">
              <SecretField
                label="Parallel 深度联网检索 API Key"
                value={parallelKey}
                onChange={onParallelKeyChange}
                masked={cfg?.parallel_api_key_masked}
                cleared={Boolean(clearedSecrets.parallel_api_key)}
                onToggleClear={() => onToggleClearSecret("parallel_api_key")}
                defaultPlaceholder="留空 = 不启用联网检索"
              />
              <SecretField
                label="Tavily 网页检索 API Key"
                value={tavilyKey}
                onChange={onTavilyKeyChange}
                masked={cfg?.tavily_api_key_masked}
                cleared={Boolean(clearedSecrets.tavily_api_key)}
                onToggleClear={() => onToggleClearSecret("tavily_api_key")}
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
              label="生图接口 API Key"
              value={imageKey}
              onChange={onImageKeyChange}
              masked={cfg?.image_api_key_masked}
              cleared={Boolean(clearedSecrets.image_api_key)}
              onToggleClear={() => onToggleClearSecret("image_api_key")}
              defaultPlaceholder="nvapi-… / sk-…（本地兼容网关可留空）"
            />
            <Field label="生图模型名称">
              <input
                value={imageModel}
                onChange={(e) => onImageModelChange(e.target.value)}
                placeholder="gpt-image-1 / gemini-2.5-flash-image-preview"
                className={inputCls}
              />
            </Field>
          </div>
          <Field label="生图接口地址">
            <input
              value={imageBase}
              onChange={(e) => onImageBaseChange(e.target.value)}
              placeholder="https://api.openai.com/v1"
              className={inputCls}
            />
          </Field>

          <div className="flex flex-wrap items-center gap-3">
            <button
              type="button"
              data-testid="fetch-image-models-btn"
              onClick={onFetchImageModels}
              disabled={busy !== ""}
              className="rounded-xl border border-edge bg-surface px-3.5 py-2 text-[13px] font-medium text-ink-2 transition-colors hover:border-accent/40 hover:text-accent disabled:opacity-50"
            >
              {busy === "image-models" ? "拉取中…" : "拉取生图站点模型"}
            </button>
            <button
              type="button"
              data-testid="use-magpie-image-btn"
              onClick={onUseMagpieForImage}
              disabled={busy !== ""}
              className="rounded-xl border border-accent/40 bg-accent-tint/70 px-3.5 py-2 text-[13px] font-medium text-accent transition-colors hover:bg-accent-tint disabled:opacity-50"
            >
              从 Magpie 拉取生图模型
            </button>
            <Hint>支持从 OpenAI 兼容站点或本地 Magpie 网关拉取并点选生图模型。</Hint>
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
                        onClick={() => onImageModelFilterChange("recommended")}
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
                      onClick={() => onImageModelFilterChange("all")}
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
                    onChange={(e) => onImageModelQueryChange(e.target.value)}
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
                          onClick={() => onImageModelChange(id)}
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
                  点击模型即可填入生图模型；gpt-image / dall-e / hunyuan-image / flux 等模型自动走图像生成端点，Gemini 等多模态模型自动走对话端点。
                </Hint>
              </div>
            );
          })()}
        </div>
      </Card>

      <Card title="工作流与高级设置">
        <label className="flex cursor-pointer items-start gap-3 select-none">
          <input
            type="checkbox"
            checked={enableDynamicWorkflow}
            onChange={(e) => onEnableDynamicWorkflowChange(e.target.checked)}
            className="mt-1 h-4 w-4 shrink-0 accent-[var(--ra-accent)]"
          />
          <div className="space-y-1">
            <span className="block text-[13px] font-medium text-ink">
              启用动态工作流（实验性，默认关闭；开启后可用于快速起草中文工程职称论文等灵活多阶段任务）
            </span>
            <Hint>
              开启后，对话助手将获准调用动态编排工具，且任务启动面板与一键落地弹窗会开放「动态编排」模式。
            </Hint>
          </div>
        </label>
      </Card>
    </>
  );
}
