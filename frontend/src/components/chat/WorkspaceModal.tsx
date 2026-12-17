import { useEffect, useId, useState } from "react";
import { useEscapeStack } from "@/hooks/useEscapeStack";
import { api } from "@/lib/api";
import { loadRecentWorkspaces, recordRecentWorkspace } from "@/lib/workspaceHistory";
import type { WorkspaceInfo, WorkspaceProfileId } from "@/lib/types";
import { useWorkspaceStore } from "@/stores/workspaceStore";

/**
 * 更换工作目录（R8 反馈 #1，Claude Desktop 式）：
 * - 桌面壳内优先走原生选夹（pywebview js_api → DesktopBridge.select_folder）；
 * - 桥不可用（浏览器直连 / 注入竞态）时降级为手动输入绝对路径；
 * - 确认后 POST /api/workspace/root 运行时切换（os.chdir + app.state 刷新）。
 */

const PROFILE_CARDS: ReadonlyArray<{
  id: WorkspaceProfileId;
  title: string;
  desc: string;
}> = [
  {
    id: "sci_en",
    title: "国际学术系统 · SCI",
    desc: "英文 SCI / 国际期刊成稿、8 源引文核验与 Rebuttal 返修",
  },
  {
    id: "cn_eng",
    title: "中文工程与学术系统 · CN",
    desc: "中文工程/职称与学术论文、本地资料/规范库与 GB/T 7714 成稿",
  },
];

const inputCls =
  "w-full rounded-xl border border-edge bg-canvas px-3 py-2 text-[13px] font-mono outline-none transition-colors placeholder:text-ink-3 placeholder:font-sans focus:border-accent/60";

export function WorkspaceModal({
  info,
  onClose,
  onSwitched,
}: {
  info: WorkspaceInfo;
  onClose: () => void;
  /** 切换成功回调：父组件负责刷新工作区名片 + 会话列表 + 轻提示。 */
  onSwitched: (next: WorkspaceInfo) => void;
}) {
  const storeInfo = useWorkspaceStore((s) => s.info);
  const savingProfile = useWorkspaceStore((s) => s.savingProfile);
  const [localInfo, setLocalInfo] = useState<WorkspaceInfo>(info);
  const [path, setPath] = useState("");
  const [targetProfile, setTargetProfile] = useState<"" | WorkspaceProfileId>("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [nativeOk, setNativeOk] = useState(false);
  const titleId = useId();

  useEffect(() => {
    setLocalInfo(info);
  }, [info]);

  const activeInfo =
    storeInfo && storeInfo.root === localInfo.root ? storeInfo : localInfo;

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

  async function handleSelectProfile(profileId: WorkspaceProfileId) {
    if (busy || savingProfile) return;
    setError("");
    try {
      if (!useWorkspaceStore.getState().info) {
        useWorkspaceStore.getState().setInfo(activeInfo);
      }
      const updated = await useWorkspaceStore.getState().setProfile(profileId);
      setLocalInfo(updated ?? { ...activeInfo, profile: profileId });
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
      const payload: { path: string; profile?: WorkspaceProfileId } = { path: trimmed };
      if (targetProfile) {
        payload.profile = targetProfile;
      }
      await api.post<{ ok: boolean; root: string }>("/api/workspace/root", payload);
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
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="flex max-h-[90vh] w-full max-w-lg flex-col overflow-hidden rounded-2xl border border-edge bg-surface shadow-card"
      >
        <div className="shrink-0 border-b border-edge px-5 py-3.5">
          <h2 id={titleId} className="text-[15px] font-semibold">更换工作目录</h2>
          <p className="mt-0.5 text-[12px] text-ink-3">
            会话产物与文件操作都发生在这里；不更换也能正常对话。
          </p>
        </div>

        <div className="space-y-4 overflow-y-auto px-5 py-4">
          <div className="rounded-xl bg-surface-2 px-3.5 py-2.5 text-[13px]">
            <div className="text-ink-3">当前</div>
            <div className="mt-0.5 truncate font-mono" title={activeInfo.root}>
              {activeInfo.root}
            </div>
          </div>

          <div>
            <span className="mb-1.5 block text-[12px] font-medium text-ink-2">
              当前工作区所属系统
            </span>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              {PROFILE_CARDS.map((item) => {
                const selected = activeInfo.profile === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    disabled={busy || savingProfile}
                    aria-pressed={selected}
                    onClick={() => void handleSelectProfile(item.id)}
                    className={`flex flex-col rounded-xl border p-3 text-left transition-colors disabled:opacity-50 ${
                      selected
                        ? "border-accent bg-accent-tint/55 ring-1 ring-accent/30"
                        : "border-edge bg-canvas hover:border-accent/40 hover:bg-surface-2"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[12.5px] font-semibold text-ink">
                        {item.title}
                      </span>
                      {selected && (
                        <span className="shrink-0 rounded-full bg-accent-tint px-1.5 py-0.5 text-[10px] font-semibold text-accent">
                          当前
                        </span>
                      )}
                    </div>
                    <span className="mt-1 text-[11.5px] leading-4 text-ink-3">
                      {item.desc}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>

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

          <div>
            <label className="block">
              <span className="mb-1.5 block text-[12px] text-ink-2">
                切换目录时绑定系统（可选）
              </span>
              <select
                value={targetProfile}
                disabled={busy}
                onChange={(e) => setTargetProfile(e.target.value as "" | WorkspaceProfileId)}
                className="w-full rounded-xl border border-edge bg-canvas px-3 py-2 text-[12.5px] text-ink outline-none transition-colors focus:border-accent/60 disabled:opacity-50"
              >
                <option value="">保持目标目录原配置</option>
                <option value="sci_en">国际学术系统 · SCI</option>
                <option value="cn_eng">中文工程与学术系统 · CN</option>
              </select>
            </label>
          </div>

          {error && (
            <div className="rounded-xl bg-danger/10 px-3.5 py-2.5 text-[13px] text-danger">
              ✗ {error}
            </div>
          )}
        </div>

        <div className="flex shrink-0 justify-end gap-2.5 border-t border-edge px-5 py-3.5">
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
            {busy ? "切换中…" : "切换"}
          </button>
        </div>
      </div>
    </div>
  );
}
