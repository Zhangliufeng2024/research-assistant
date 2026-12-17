import { useEffect, useId, useState } from "react";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import { api } from "@/lib/api";
import { loadRecentWorkspaces, recordRecentWorkspace } from "@/lib/workspaceHistory";
import type { WorkspaceInfo, WorkspaceProfileId } from "@/lib/types";
import { toast } from "@/stores/toastStore";
import { useWorkspaceStore } from "@/stores/workspaceStore";

/**
 * 工作区与系统设置弹窗（双 Tab 隔离）：
 * - 「工作区系统」Tab：先选中目标系统预览，再点击「应用切换」确认保存并关闭；未改动时仅显示「关闭」。
 * - 「更换工作目录」Tab：支持原生选夹、最近打开与手动输入路径，右下角明确为「切换目录」。
 */

export type WorkspaceModalTab = "profile" | "directory";

const PROFILE_CARDS: ReadonlyArray<{
  id: WorkspaceProfileId;
  title: string;
  desc: string;
}> = [
  {
    id: "sci_en",
    title: "国际学术系统 · SCI",
    desc: "英文 SCI / 国际期刊 · 8 源引文核验 · Rebuttal 返修 · 引文豁免上限 15%",
  },
  {
    id: "cn_eng",
    title: "中文工程与学术系统 · CN",
    desc: "中文工程/职称与学术论文 · 本地资料/规范库 · GB/T 7714 · 引文豁免上限 75%",
  },
];

const inputCls =
  "w-full rounded-xl border border-edge bg-canvas px-3 py-2 text-[13px] font-mono outline-none transition-colors placeholder:text-ink-3 placeholder:font-sans focus:border-accent/60";

export function WorkspaceModal({
  info,
  initialTab = "directory",
  onClose,
  onSwitched,
}: {
  info: WorkspaceInfo;
  initialTab?: WorkspaceModalTab;
  onClose: () => void;
  /** 切换目录成功回调：父组件负责刷新工作区名片 + 会话列表 + 轻提示。 */
  onSwitched: (next: WorkspaceInfo) => void;
}) {
  const storeInfo = useWorkspaceStore((s) => s.info);
  const savingProfile = useWorkspaceStore((s) => s.savingProfile);
  const [localInfo, setLocalInfo] = useState<WorkspaceInfo>(info);
  const [tab, setTab] = useState<WorkspaceModalTab>(initialTab);
  const [draftProfile, setDraftProfile] = useState<WorkspaceProfileId | null>(info.profile ?? null);
  const [path, setPath] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [nativeOk, setNativeOk] = useState(false);
  const titleId = useId();

  useEffect(() => {
    setLocalInfo(info);
  }, [info]);

  useEffect(() => {
    setTab(initialTab);
  }, [initialTab]);

  const activeInfo =
    storeInfo && storeInfo.root === localInfo.root ? storeInfo : localInfo;

  useEffect(() => {
    setDraftProfile(activeInfo.profile ?? null);
  }, [activeInfo.profile, activeInfo.root]);

  const recentWorkspaces = loadRecentWorkspaces().filter(
    (w) => w.root.replace(/[\\/]+$/, "").toLowerCase() !== activeInfo.root.replace(/[\\/]+$/, "").toLowerCase(),
  );

  // Esc 关闭走层级栈（R14-E）：叠在其它浮层之上时只有本层响应；
  // 切换进行中冻结关闭路径，避免请求落地后状态错位（同 ConfirmDialog）。
  useEscapeStack(!busy && !savingProfile, onClose);

  useEffect(() => {
    // pywebview 对象是窗口加载后异步注入的：立即探测一次，
    // 未就绪则监听官方 ready 事件补探测。
    const w = window;
    if (w.pywebview?.api?.select_folder) {
      setNativeOk(true);
      return;
    }
    const onReady = () => setNativeOk(!!w.pywebview?.api?.select_folder);
    window.addEventListener("pywebviewready", onReady);
    return () => window.removeEventListener("pywebviewready", onReady);
  }, []);

  const hasProfileChange =
    draftProfile !== null && draftProfile !== (activeInfo.profile ?? null);

  async function handleApplyProfile() {
    if (!hasProfileChange || !draftProfile || busy || savingProfile) return;
    setError("");
    try {
      if (!useWorkspaceStore.getState().info) {
        useWorkspaceStore.getState().setInfo(activeInfo);
      }
      const updated = await useWorkspaceStore.getState().setProfile(draftProfile);
      setLocalInfo(updated ?? { ...activeInfo, profile: draftProfile });
      const label =
        PROFILE_CARDS.find((c) => c.id === draftProfile)?.title ?? draftProfile;
      toast.success(`已切换为「${label}」`);
      onClose();
    } catch (e) {
      setError((e as Error).message || "切换工作区系统失败");
    }
  }

  async function doSwitch(p: string) {
    const trimmed = p.trim();
    if (!trimmed || busy) return;
    setError("");
    setBusy(true);
    try {
      await api.post<{ ok: boolean; root: string }>("/api/workspace/root", {
        path: trimmed,
      });
      // 名片以服务端最新状态为准重新拉取
      const next = await api.get<WorkspaceInfo>("/api/workspace");
      useWorkspaceStore.getState().setInfo(next);
      if (next?.root && next?.name) {
        recordRecentWorkspace({ root: next.root, name: next.name });
      }
      onSwitched(next);
    } catch (e) {
      setError((e as Error).message || "切换失败");
    } finally {
      setBusy(false);
    }
  }

  async function pickNative() {
    try {
      const chosen = (await window.pywebview?.api?.select_folder("选择工作目录")) ?? "";
      if (chosen) void doSwitch(chosen);
    } catch {
      setError("无法打开系统文件夹选择器，请手动输入路径");
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-[1px]"
      role="presentation"
      onMouseDown={(e) => {
        // 仅「按在遮罩上」才算关闭：弹窗内开始拖选、松手落到遮罩上时
        // e.target 是弹窗子节点，不会误关（UI-3）。
        if (e.target === e.currentTarget && !busy && !savingProfile) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="flex max-h-[90vh] w-full max-w-lg flex-col overflow-hidden rounded-2xl border border-edge bg-surface shadow-card"
      >
        <div className="shrink-0 border-b border-edge px-5 pb-3 pt-3.5">
          <h2 id={titleId} className="text-[15px] font-semibold">工作区与系统设置</h2>
          <p className="mt-0.5 text-[12px] text-ink-3">
            系统类型按工作区目录独立保存，不同目录互不干扰。
          </p>
          <div
            role="tablist"
            aria-label="工作区设置分页"
            className="mt-3 grid grid-cols-2 gap-1 rounded-xl bg-surface-2 p-1"
          >
            <button
              type="button"
              role="tab"
              aria-selected={tab === "profile"}
              disabled={busy || savingProfile}
              onClick={() => {
                setError("");
                setTab("profile");
              }}
              className={`rounded-lg px-3 py-1.5 text-[12.5px] font-medium transition-colors ${
                tab === "profile"
                  ? "bg-surface text-ink shadow-xs"
                  : "text-ink-3 hover:text-ink"
              }`}
            >
              工作区系统
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "directory"}
              disabled={busy || savingProfile}
              onClick={() => {
                setError("");
                setTab("directory");
              }}
              className={`rounded-lg px-3 py-1.5 text-[12.5px] font-medium transition-colors ${
                tab === "directory"
                  ? "bg-surface text-ink shadow-xs"
                  : "text-ink-3 hover:text-ink"
              }`}
            >
              更换工作目录
            </button>
          </div>
        </div>

        <div className="space-y-4 overflow-y-auto px-5 py-4">
          <div className="rounded-xl bg-surface-2 px-3.5 py-2.5 text-[13px]">
            <div className="text-ink-3">当前工作目录</div>
            <div className="mt-0.5 truncate font-mono" title={activeInfo.root}>
              {activeInfo.root}
            </div>
          </div>

          {tab === "profile" ? (
            <div>
              <span className="mb-1.5 block text-[12px] font-medium text-ink-2">
                选择该工作区使用的系统
              </span>
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                {PROFILE_CARDS.map((item) => {
                  const isCurrent = activeInfo.profile === item.id;
                  const isSelected = draftProfile === item.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      disabled={busy || savingProfile}
                      aria-pressed={isSelected}
                      onClick={() => {
                        setError("");
                        setDraftProfile(item.id);
                      }}
                      className={`flex flex-col rounded-xl border p-3 text-left transition-colors disabled:opacity-50 ${
                        isSelected
                          ? "border-accent bg-accent-tint/55 ring-1 ring-accent/30"
                          : "border-edge bg-canvas hover:border-accent/40 hover:bg-surface-2"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[12.5px] font-semibold text-ink">
                          {item.title}
                        </span>
                        {isCurrent ? (
                          <span className="shrink-0 rounded-full bg-accent-tint px-1.5 py-0.5 text-[10px] font-semibold text-accent">
                            当前
                          </span>
                        ) : isSelected ? (
                          <span className="shrink-0 rounded-full bg-surface-2 px-1.5 py-0.5 text-[10px] font-semibold text-ink-2">
                            待切换
                          </span>
                        ) : null}
                      </div>
                      <span className="mt-1.5 text-[11.5px] leading-4 text-ink-3">
                        {item.desc}
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>
          ) : (
            <>
              {nativeOk ? (
                <button
                  type="button"
                  onClick={() => void pickNative()}
                  disabled={busy}
                  className="w-full rounded-xl border border-edge bg-canvas px-4 py-2.5 text-[13px] font-medium transition-colors hover:bg-surface-2 disabled:opacity-50"
                >
                  📁 选择文件夹…（系统对话框）
                </button>
              ) : null}

              {recentWorkspaces.length > 0 && (
                <div>
                  <span className="mb-1.5 block text-[12px] text-ink-2">最近打开</span>
                  <div className="space-y-1">
                    {recentWorkspaces.map((item) => (
                      <button
                        key={item.root}
                        type="button"
                        disabled={busy}
                        onClick={() => void doSwitch(item.root)}
                        title={item.root}
                        className="flex w-full items-center justify-between gap-2 rounded-xl border border-edge/80 bg-canvas px-3 py-2 text-left text-[12.5px] transition-colors hover:border-accent/40 hover:bg-surface-2 disabled:opacity-50"
                      >
                        <span className="shrink-0 font-medium text-ink">{item.name}</span>
                        <span className="min-w-0 truncate font-mono text-[11px] text-ink-3">
                          {item.root}
                        </span>
                      </button>
                    ))}
                  </div>
                </div>
              )}

              <div>
                <span className="mb-1.5 block text-[12px] text-ink-2">
                  或直接输入绝对路径
                </span>
                <input
                  value={path}
                  onChange={(e) => setPath(e.target.value)}
                  onKeyDown={(e) => {
                    // 中文输入法回车用于上屏，不应当直接触发切换
                    if (e.key === "Enter" && !e.nativeEvent.isComposing) void doSwitch(path);
                  }}
                  placeholder="D:\\papers\\我的研究"
                  className={inputCls}
                />
              </div>
            </>
          )}

          {error && (
            <div className="rounded-xl bg-danger/10 px-3.5 py-2.5 text-[13px] text-danger">
              ✗ {error}
            </div>
          )}
        </div>

        <div className="flex shrink-0 justify-end gap-2.5 border-t border-edge px-5 py-3.5">
          {tab === "profile" ? (
            hasProfileChange ? (
              <>
                <button
                  type="button"
                  onClick={onClose}
                  disabled={busy || savingProfile}
                  className="rounded-xl border border-edge bg-surface px-4 py-2 text-[13px] font-medium transition-colors hover:bg-surface-2 disabled:opacity-50"
                >
                  取消
                </button>
                <button
                  type="button"
                  onClick={() => void handleApplyProfile()}
                  disabled={busy || savingProfile}
                  className="rounded-xl bg-accent-solid px-4 py-2 text-[13px] font-semibold text-on-accent transition-colors hover:bg-accent-solid-hover disabled:opacity-50"
                >
                  {savingProfile ? "切换中…" : "应用切换"}
                </button>
              </>
            ) : (
              <button
                type="button"
                onClick={onClose}
                disabled={busy || savingProfile}
                className="rounded-xl border border-edge bg-surface px-4 py-2 text-[13px] font-medium transition-colors hover:bg-surface-2 disabled:opacity-50"
              >
                关闭
              </button>
            )
          ) : (
            <>
              <button
                type="button"
                onClick={onClose}
                disabled={busy}
                className="rounded-xl border border-edge bg-surface px-4 py-2 text-[13px] font-medium transition-colors hover:bg-surface-2 disabled:opacity-50"
              >
                取消
              </button>
              <button
                type="button"
                onClick={() => void doSwitch(path)}
                disabled={busy || !path.trim()}
                className="rounded-xl bg-accent-solid px-4 py-2 text-[13px] font-semibold text-on-accent transition-colors hover:bg-accent-solid-hover disabled:opacity-50"
              >
                {busy ? "切换中…" : "切换目录"}
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
