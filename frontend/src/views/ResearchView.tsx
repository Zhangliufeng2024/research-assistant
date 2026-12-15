import { useCallback, useEffect, useRef, useState } from "react";
import { RebuttalMatrixTab } from "@/components/research/RebuttalMatrixTab";
import {
  errText,
  loadLegacyRebuttalComments,
  normalizeRebuttalRow,
  REBUTTAL_STORAGE_KEY,
  type RawRebuttalRow,
  type RebuttalComment,
} from "@/components/research/researchTypes";
import { api } from "@/lib/api";
import { toast } from "@/stores/toastStore";

export function ResearchView() {
  const [busy, setBusy] = useState<string | null>(null);
  const [rebuttals, setRebuttals] = useState<RebuttalComment[]>([]);
  const migratingLegacyRef = useRef(false);

  const refresh = useCallback(async () => {
    const reb = await api.get<RawRebuttalRow[]>("/api/research/rebuttal");
    let nextRebuttals = Array.isArray(reb) ? reb.map(normalizeRebuttalRow) : [];
    const legacy = loadLegacyRebuttalComments();
    if (legacy.length > 0 && !migratingLegacyRef.current) {
      migratingLegacyRef.current = true;
      try {
        const migrated: RebuttalComment[] = [];
        const failed: RebuttalComment[] = [];
        for (const item of legacy) {
          try {
            const created = await api.post<RawRebuttalRow>("/api/research/rebuttal", {
              reviewer: item.reviewer,
              severity: item.severity,
              status: item.status,
              comment: item.comment,
              change_summary: item.changeSummary,
              response: item.response,
            });
            if (created && created.id) {
              migrated.push(normalizeRebuttalRow(created));
            } else {
              failed.push(item);
            }
          } catch {
            failed.push(item);
          }
        }
        if (migrated.length > 0) {
          nextRebuttals = [...migrated, ...nextRebuttals];
        }
        try {
          if (failed.length === 0) {
            localStorage.removeItem(REBUTTAL_STORAGE_KEY);
          } else {
            localStorage.setItem(REBUTTAL_STORAGE_KEY, JSON.stringify(failed));
          }
        } catch {
          /* ignore */
        }
      } finally {
        migratingLegacyRef.current = false;
      }
    }
    setRebuttals(nextRebuttals);
  }, []);

  useEffect(() => {
    refresh().catch((e: unknown) => {
      toast.error(`加载审稿返修工作台失败：${errText(e)}`);
    });
  }, [refresh]);

  return (
    <div className="mx-auto max-w-6xl p-6">
      <div className="mb-4">
        <h2 className="text-xl font-semibold">审稿返修工作台</h2>
        <p className="mt-1 text-sm text-ink-2">
          逐条记录审稿人意见、稿件修改位置与作者回复，支持导出点对点回复信或一键触发 Rebuttal 返修任务。
        </p>
      </div>

      <RebuttalMatrixTab
        rebuttals={rebuttals}
        setRebuttals={setRebuttals}
        busy={busy}
        setBusy={setBusy}
      />
    </div>
  );
}
