// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ArtifactsPanel } from "@/components/chat/ArtifactsPanel";
import { Composer } from "@/components/chat/Composer";
import { FilePreviewModal } from "@/components/chat/FilePreviewModal";
import { RebuttalMatrixTab } from "@/components/research/RebuttalMatrixTab";
import { REBUTTAL_STORAGE_KEY, type RebuttalComment } from "@/components/research/researchTypes";
import { PdfReaderDrawer } from "@/components/sources/PdfReaderDrawer";
import {
  CitationWorkbench,
  parseCitationSummary,
  parseCitationVerificationReport,
  parseExemptedCitationEntries,
} from "@/components/tasks/CitationWorkbench";
import { LogDrawer } from "@/components/tasks/TaskDrawers";
import { useTaskWorkspace } from "@/components/tasks/useTaskWorkspace";
import { useChatWaitWatchdog } from "@/hooks/useChatWaitWatchdog";
import { api } from "@/lib/api";
import { applyUserMessage, emptyChat, reduceChat } from "@/lib/protocolChat";
import { emptyTask } from "@/lib/protocolTask";
import { useChatStore } from "@/stores/chatStore";
import { useToastStore } from "@/stores/toastStore";
import { WorkspaceChangesPane } from "@/components/chat/WorkspaceChangesPane";
import { ResearchView } from "@/views/ResearchView";

function deferred<T>() {
  let resolve!: (val: T) => void;
  let reject!: (err: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  useToastStore.setState({ toasts: [] });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("P0 CitationWorkbench 解析与状态归类", () => {
  it("解析后端 _format_report 标题块、跳过 Summary 2列表、且未知状态绝不默认 verified", () => {
    const report = [
      "# Citation Verification Report",
      "",
      "**BibTeX file:** `references/references.bib`",
      "",
      "## Summary",
      "",
      "| Metric | Value |",
      "|--------|-------|",
      "| Total citations | **6** |",
      "| Verified (high confidence) | **1** |",
      "| Pass rate (verified + uncertain) | **33%** |",
      "",
      "## Detailed Results",
      "",
      "### [VERIFIED] `smith2024`",
      "- **Title**: Verified Paper",
      "- **DOI**: `10.1000/smith`",
      "- **Confidence**: 98%",
      "- **Source**: crossref",
      "- **Note**: Exact match",
      "",
      "### [VERIFIED] [RETRACTED] `doe2023`",
      "- **Title**: Retracted Paper",
      "- **DOI**: `10.1000/doe`",
      "- **Confidence**: 95%",
      "- **Note**: Retraction notice detected",
      "",
      "### [NETWORK_ERROR] `net2025`",
      "- **Title**: Timeout Paper",
      "- **Confidence**: 0%",
      "- **Note**: API unreachable",
      "",
      "### [UNVERIFIED] `fake2025`",
      "- **Title**: Fabricated Paper",
      "- **Confidence**: 10%",
      "- **Note**: Not found",
      "",
      "### [UNCERTAIN] `lee2022`",
      "- **Title**: Partial Paper",
      "- **Confidence**: 60%",
      "- **Note**: Partial title match",
      "",
      "### [MYSTERY_STATUS] `odd2025`",
      "- **Title**: Unknown Tag Paper",
      "- **Note**: Unexpected state",
    ].join("\n");

    const parsed = parseCitationVerificationReport(report);
    expect(parsed.map((e) => [e.key, e.status])).toEqual([
      ["smith2024", "verified"],
      ["doe2023", "retracted"],
      ["net2025", "network_error"],
      ["fake2025", "unverified"],
      ["lee2022", "uncertain"],
      ["odd2025", "unknown"],
    ]);
    expect(parsed.some((e) => /total citations|pass rate|metric/i.test(e.key))).toBe(false);
    expect(parsed.find((e) => e.key === "smith2024")?.detail).toContain("Exact match");
    expect(parsed.find((e) => e.key === "smith2024")?.detail).toContain("10.1000/smith");

    render(<CitationWorkbench citationReport={report} />);
    expect(screen.getByText("引文核验工作台 (6)")).toBeTruthy();
    expect(screen.getByRole("button", { name: /网络错误 \(1\)/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /未知 \(1\)/ })).toBeTruthy();
  });

  it("表格未识别状态映射到 unknown（非 verified），且独立 2 列 Metric/Value 摘要表被跳过", () => {
    const md = [
      "| Metric | Value |",
      "| --- | --- |",
      "| Total citations | **2** |",
      "| Pass rate | **50%** |",
      "",
      "| Bib Key | Status | Detail |",
      "| --- | --- | --- |",
      "| k_ok | ok | Confirmed |",
      "| k_broken | broken_token | Weird status |",
    ].join("\n");

    const parsed = parseCitationVerificationReport(md);
    expect(parsed).toEqual([
      { key: "k_ok", title: "Confirmed", status: "verified", detail: "Confirmed" },
      { key: "k_broken", title: "Weird status", status: "unknown", detail: "Weird status" },
    ]);
  });

  it("展示原始核验率、豁免调整后通过率与豁免条目（Year/Authors/Source），且不把豁免表混入主条目", () => {
    const report = [
      "# Citation Verification Report",
      "",
      "## Summary",
      "",
      "| Metric | Value |",
      "|--------|-------|",
      "| Total citations | **10** |",
      "| Verified (high confidence) | **1** |",
      "| Verification rate (verified / total) | **10%** |",
      "| Pass rate (verified + uncertain; not a verification rate) | **100%** |",
      "| Exemption-adjusted pass rate | **100%** |",
      "| Exempted entries (not independently verified) | **2** |",
      "",
      "## Exempted Entries (Not Independently Verified)",
      "",
      "| Bib Key | Year | Authors | Source | Title |",
      "|---------|------|---------|--------|-------|",
      "| `zh1` | 2023 | 张三 | cjk_no_doi_unindexed | 中文论文一 |",
      "| `zh2` | 2024 | 李四 | cjk_no_doi_unindexed | 中文论文二 |",
      "",
      "## Detailed Results",
      "",
      "### [VERIFIED] `v1`",
      "- **Title**: Verified Paper",
      "- **DOI**: `10.1000/v1`",
      "- **Year**: 2024",
      "- **Authors**: Alice Smith",
      "- **Source**: crossref_doi",
      "- **Confidence**: 98%",
      "- **Note**: Exact match",
      "",
      "### [UNCERTAIN] `zh1`",
      "- **Title**: 中文论文一",
      "- **Year**: 2023",
      "- **Authors**: 张三",
      "- **Source**: cjk_no_doi_unindexed",
      "- **Confidence**: 58%",
      "- **Note**: Chinese journal without DOI",
    ].join("\n");

    const summary = parseCitationSummary(report);
    expect(summary.verificationRate).toBe("10%");
    expect(summary.passRateIncludingUncertain).toBe("100%");
    expect(summary.exemptionAdjustedRate).toBe("100%");
    expect(summary.exemptedCount).toBe("2");

    const exempted = parseExemptedCitationEntries(report);
    expect(exempted).toEqual([
      {
        key: "zh1",
        year: "2023",
        authors: "张三",
        source: "cjk_no_doi_unindexed",
        title: "中文论文一",
      },
      {
        key: "zh2",
        year: "2024",
        authors: "李四",
        source: "cjk_no_doi_unindexed",
        title: "中文论文二",
      },
    ]);

    const parsed = parseCitationVerificationReport(report);
    expect(parsed.map((e) => [e.key, e.status])).toEqual([
      ["v1", "verified"],
      ["zh1", "uncertain"],
    ]);
    expect(parsed.find((e) => e.key === "zh1")).toMatchObject({
      year: "2023",
      authors: "张三",
      source: "cjk_no_doi_unindexed",
    });

    render(<CitationWorkbench citationReport={report} />);
    expect(screen.getByText(/原始核验率/)).toBeTruthy();
    expect(screen.getByText("10%")).toBeTruthy();
    expect(screen.getByText(/豁免调整后通过率/)).toBeTruthy();
    expect(screen.getByText(/含存疑通过率/)).toBeTruthy();
    expect(screen.getAllByText("100%").length).toBeGreaterThanOrEqual(2);
    const exemptedBlock = within(screen.getByTestId("citation-exempted"));
    expect(exemptedBlock.getByText("zh1")).toBeTruthy();
    expect(exemptedBlock.getByText("zh2")).toBeTruthy();
    expect(exemptedBlock.getByText("2023")).toBeTruthy();
    expect(exemptedBlock.getByText("张三")).toBeTruthy();
    expect(exemptedBlock.getByText("李四")).toBeTruthy();
    expect(exemptedBlock.getAllByText("cjk_no_doi_unindexed")).toHaveLength(2);
    expect(exemptedBlock.getByText("中文论文一")).toBeTruthy();
    // 主条目表仍包含 zh1，但豁免表不污染主条目解析。
    const mainEntries = parseCitationVerificationReport(report);
    expect(mainEntries.filter((e) => e.key === "zh1")).toHaveLength(1);
  });
});

describe("P0 ResearchView legacy rebuttal 迁移与局部失败保留", () => {
  it("部分迁移失败时仅保留失败项写回 localStorage，避免重复或丢数据", async () => {
    localStorage.setItem(
      REBUTTAL_STORAGE_KEY,
      JSON.stringify([
        { id: "leg-1", reviewer: "R1", severity: "Major", status: "open", comment: "First" },
        { id: "leg-2", reviewer: "R2", severity: "Minor", status: "open", comment: "Second" },
      ]),
    );

    vi.spyOn(api, "get").mockImplementation((url: string) => {
      if (url === "/api/research/overview") {
        return Promise.resolve({ counts: {}, uncovered_claims: 0 });
      }
      if (url === "/api/research/evidence-matrix") {
        return Promise.resolve({
          rows: [],
          unlinked_evidence: [],
          summary: { claims: { total: 0, supported: 0, uncovered: 0 }, ready_for_synthesis: false },
        });
      }
      return Promise.resolve([]);
    });

    vi.spyOn(api, "post").mockImplementation((_url: string, body?: unknown) => {
      const payload = body as { comment?: string };
      if (payload.comment === "First") {
        return Promise.resolve({
          id: "srv-1",
          reviewer: "R1",
          severity: "Major",
          status: "open",
          comment: "First",
        });
      }
      return Promise.reject(new Error("network down"));
    });

    render(<ResearchView />);

    await waitFor(() => {
      const remainingRaw = localStorage.getItem(REBUTTAL_STORAGE_KEY);
      expect(remainingRaw).not.toBeNull();
      const remaining = JSON.parse(remainingRaw!) as RebuttalComment[];
      expect(remaining).toHaveLength(1);
      expect(remaining[0]!.comment).toBe("Second");
    });
    expect(await screen.findByText("First")).toBeTruthy();
  });
});

describe("P0 RebuttalMatrixTab 并发 PUT 保护与状态回滚", () => {
  it("旧 PUT 返回不覆盖用户随后输入的回复文本，且失败时回滚状态", async () => {
    const putDef = deferred<Record<string, unknown>>();
    vi.spyOn(api, "put").mockReturnValueOnce(putDef.promise);

    function Harness() {
      const [rows, setRows] = useState<RebuttalComment[]>([
        {
          id: "r1",
          reviewer: "R1",
          severity: "Major",
          status: "open",
          comment: "Need ablation",
          changeSummary: "",
          response: "",
        },
      ]);
      const [busy, setBusy] = useState<string | null>(null);
      return (
        <RebuttalMatrixTab
          rebuttals={rows}
          setRebuttals={setRows}
          busy={busy}
          setBusy={setBusy}
        />
      );
    }

    render(<Harness />);

    const select = screen.getByLabelText("返修状态 R1") as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "addressed" } });

    const textarea = screen.getByPlaceholderText("填写作者回复…") as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "Locally typed reply" } });

    // 旧 PUT 返回时带有陈旧空 response，不得覆盖本地文本
    await act(async () => {
      putDef.resolve({
        id: "r1",
        reviewer: "R1",
        severity: "Major",
        status: "addressed",
        comment: "Need ablation",
        response: "",
      });
      await Promise.resolve();
    });

    expect((screen.getByPlaceholderText("填写作者回复…") as HTMLTextAreaElement).value).toBe(
      "Locally typed reply",
    );
    expect((screen.getByLabelText("返修状态 R1") as HTMLSelectElement).value).toBe("addressed");

    // 下一次状态更新失败时，状态回滚并弹出错误提示
    vi.spyOn(api, "put").mockRejectedValueOnce(new Error("PUT failed"));
    fireEvent.change(screen.getByLabelText("返修状态 R1"), { target: { value: "verified" } });

    await waitFor(() => {
      expect((screen.getByLabelText("返修状态 R1") as HTMLSelectElement).value).toBe("addressed");
    });
    expect(useToastStore.getState().toasts.some((t) => t.message.includes("更新失败"))).toBe(true);
  });
});

describe("P0 useChatWaitWatchdog + reduceChat usage 帧回归", () => {
  it("每 1s 喂入 usage 帧保持 items/cards 引用不变，20s 等待超时仍准时触发", async () => {
    vi.useFakeTimers();
    let state = applyUserMessage(emptyChat(), "请分析数据");
    const { result, rerender } = renderHook(({ chat }) => useChatWaitWatchdog(chat), {
      initialProps: { chat: state },
    });

    const initialItemsRef = state.items;
    const initialCardsRef = state.cards;

    for (let sec = 1; sec <= 19; sec += 1) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      state = reduceChat(state, {
        type: "usage",
        budget: { used_usd: sec * 0.01, max_usd: 10 },
      });
      expect(state.items).toBe(initialItemsRef);
      expect(state.cards).toBe(initialCardsRef);
      rerender({ chat: state });
      expect(result.current).toBe(0);
    }

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(result.current).toBe(20);
  });
});

describe("P1 竞态与交互修复", () => {
  it("WorkspaceChangesPane 切换选区时 openChange 忽略乱序响应", async () => {
    const ch1Def = deferred<{ id: string; path: string; tool: string; created_at: number; status: string; size_before: number; size_after: number; diff: string }>();
    const ch2Def = deferred<{ id: string; path: string; tool: string; created_at: number; status: string; size_before: number; size_after: number; diff: string }>();

    vi.spyOn(api, "get").mockImplementation((url: string) => {
      if (url === "/api/workspace/changes") {
        return Promise.resolve([
          { id: "chg1", path: "c1.py", tool: "edit", created_at: 1, status: "applied", size_before: 1, size_after: 2 },
          { id: "chg2", path: "c2.py", tool: "edit", created_at: 2, status: "applied", size_before: 1, size_after: 2 },
        ]);
      }
      if (url === "/api/workspace/changes/chg1") return ch1Def.promise;
      if (url === "/api/workspace/changes/chg2") return ch2Def.promise;
      return Promise.resolve({});
    });

    render(<WorkspaceChangesPane rootRelPath={null} refreshKey={0} />);

    // 先点 chg1，立即返回列表并点 chg2，chg1 晚到不得覆盖 chg2
    fireEvent.click(await screen.findByText("c1.py"));
    fireEvent.click(await screen.findByText("c2.py"));
    await act(async () => {
      ch2Def.resolve({ id: "chg2", path: "c2.py", tool: "edit", created_at: 2, status: "applied", size_before: 1, size_after: 2, diff: "@@ -1 +1 @@\n-old2\n+new2" });
      await Promise.resolve();
    });
    expect(await screen.findByText("new2")).toBeTruthy();

    await act(async () => {
      ch1Def.resolve({ id: "chg1", path: "c1.py", tool: "edit", created_at: 1, status: "applied", size_before: 1, size_after: 2, diff: "@@ -1 +1 @@\n-old1\n+new1" });
      await Promise.resolve();
    });
    expect(screen.queryByText("new1")).toBeNull();
  });

  it("useTaskWorkspace 切换 run 时重置旧数据，同 run 轮询不闪烁且空 content 清空 planData", async () => {
    const getSpy = vi.spyOn(api, "get").mockImplementation((url: string) => {
      if (url.includes("/api/papers/run-a")) {
        return Promise.resolve({ name: "run-a", title: "Paper A", files: [] });
      }
      if (url.includes("/api/papers/run-b")) {
        return new Promise(() => {}); // pending
      }
      if (url.includes("plan.json")) {
        if (url.includes("run-a")) {
          return Promise.resolve({
            kind: "text",
            content: JSON.stringify({ sections: [{ name: "IntroPlan" }], figures: [{ name: "fig1" }] }),
          });
        }
        return Promise.resolve({ kind: "text", content: "" });
      }
      return Promise.resolve({ total: 0, events: [] });
    });

    const mkRun = (name: string) => ({
      name,
      query: name,
      mode: null,
      status: "done",
      stage: null,
      created_at: 1,
      updated_at: 1,
      paper: null,
    });
    const runs = [mkRun("run-a"), mkRun("run-b")];

    const refreshRuns = vi.fn().mockResolvedValue(undefined);
    const refreshDurableTasks = vi.fn().mockResolvedValue(undefined);
    const refreshWorkflows = vi.fn().mockResolvedValue(undefined);
    const onSelectComplete = vi.fn();

    const { result, rerender } = renderHook(
      ({ taskState }) =>
        useTaskWorkspace({
          task: taskState,
          runs,
          durableTasks: [],
          workflows: [],
          deepId: null,
          listFilter: "",
          statusFilter: "all",
          refreshRuns,
          refreshDurableTasks,
          refreshWorkflows,
          onSelectComplete,
        }),
      { initialProps: { taskState: emptyTask() } },
    );

    act(() => {
      result.current.selectRun(runs[0]!);
    });
    await waitFor(() => {
      expect(result.current.paperDetail?.title).toBe("Paper A");
      expect(result.current.rfSubTargets.some((t) => t.label === "fig1")).toBe(true);
    });

    // 同 run 触发 dockRefreshKey（phase 由 running -> done）不清空 paperDetail
    rerender({ taskState: { ...emptyTask(), phase: "running" } });
    rerender({ taskState: { ...emptyTask(), phase: "done" } });
    expect(result.current.paperDetail?.title).toBe("Paper A");

    // 切到 run-b 时立即清空旧数据，且空 content 清空 planData
    act(() => {
      result.current.selectRun(runs[1]!);
    });
    expect(result.current.paperDetail).toBeNull();
    expect(result.current.rfSubTargets).toEqual([]);
    expect(getSpy).toHaveBeenCalled();
  });

  it("PdfReaderDrawer 乱序分页响应被 reqGenRef / AbortController 丢弃", async () => {
    const p1 = deferred<{ source_id: string; page: number; total_pages: number; text: string }>();
    const p2 = deferred<{ source_id: string; page: number; total_pages: number; text: string }>();
    const signals: AbortSignal[] = [];

    vi.spyOn(api, "get").mockImplementation((url: string, opts?: { signal?: AbortSignal }) => {
      if (opts?.signal) signals.push(opts.signal);
      if (url.endsWith("/pages/1")) return p1.promise;
      if (url.endsWith("/pages/2")) return p2.promise;
      return Promise.resolve({});
    });

    const { rerender } = render(
      <PdfReaderDrawer open sourceId="src1" initialPage={1} sourceName="demo.pdf" onClose={vi.fn()} />,
    );
    expect(signals).toHaveLength(1);

    // 外部跳页（或切换 sourceId）：旧请求 signal 被中止
    rerender(
      <PdfReaderDrawer open sourceId="src1" initialPage={2} sourceName="demo.pdf" onClose={vi.fn()} />,
    );
    expect(signals[0]?.aborted).toBe(true);

    await act(async () => {
      p2.resolve({ source_id: "src1", page: 2, total_pages: 5, text: "PAGE_TWO_TEXT" });
      await Promise.resolve();
    });
    expect(await screen.findByText("PAGE_TWO_TEXT")).toBeTruthy();

    await act(async () => {
      p1.resolve({ source_id: "src1", page: 1, total_pages: 5, text: "STALE_PAGE_ONE" });
      await Promise.resolve();
    });
    expect(screen.queryByText("STALE_PAGE_ONE")).toBeNull();
    expect(screen.getByText("PAGE_TWO_TEXT")).toBeTruthy();

    // 关闭抽屉会中止任何后续新请求
    rerender(
      <PdfReaderDrawer open={false} sourceId="src1" initialPage={2} sourceName="demo.pdf" onClose={vi.fn()} />,
    );
  });

  it("ArtifactsPanel 切根只拉取一次且忽略旧根延迟响应", async () => {
    const rootADef = deferred<{ items: Array<{ name: string; path: string; type: "file"; size: number; mtime: number }> }>();
    const rootBDef = deferred<{ items: Array<{ name: string; path: string; type: "file"; size: number; mtime: number }> }>();

    const getSpy = vi.spyOn(api, "get").mockImplementation((url: string) => {
      if (url.includes("run-a")) return rootADef.promise;
      return rootBDef.promise;
    });

    const { rerender } = render(<ArtifactsPanel rootRelPath="outputs/run-a" refreshKey={0} />);
    rerender(<ArtifactsPanel rootRelPath="outputs/run-b" refreshKey={0} />);

    const bCalls = getSpy.mock.calls.filter(([u]) => String(u).includes("run-b"));
    expect(bCalls).toHaveLength(1);

    await act(async () => {
      rootBDef.resolve({ items: [{ name: "paper-b.md", path: "outputs/run-b/paper-b.md", type: "file", size: 10, mtime: 1 }] });
      rootADef.resolve({ items: [{ name: "stale-a.md", path: "outputs/run-a/stale-a.md", type: "file", size: 10, mtime: 1 }] });
      await Promise.resolve();
    });

    expect(await screen.findByText("paper-b.md")).toBeTruthy();
    expect(screen.queryByText("stale-a.md")).toBeNull();
  });

  it("chatStore.openSession 对同一 sessionId 并发调用合并为单次请求", async () => {
    const histDef = deferred<{ messages: [] }>();
    const getSpy = vi.spyOn(api, "get").mockReturnValue(histDef.promise);
    useChatStore.getState().newSession();

    const p1 = useChatStore.getState().openSession("s-same");
    const p2 = useChatStore.getState().openSession("s-same");
    expect(getSpy).toHaveBeenCalledTimes(1);

    histDef.resolve({ messages: [] });
    await Promise.all([p1, p2]);
  });

  it("Composer enhance 在请求期间切换会话或改写文本时不覆盖新内容", async () => {
    const enhDef = deferred<{ ok: true; text: string }>();
    const onEnhance = vi.fn().mockReturnValue(enhDef.promise);

    const { rerender } = render(
      <Composer
        running={false}
        pendingAttachments={[]}
        attaching={false}
        draftKey="sess-1"
        onSend={vi.fn()}
        onAttach={vi.fn()}
        onRemoveAttachment={vi.fn()}
        onEnhance={onEnhance}
      />,
    );

    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "original prompt" } });
    fireEvent.click(screen.getByRole("button", { name: /增强提示词/ }));

    // 切换到 sess-2
    rerender(
      <Composer
        running={false}
        pendingAttachments={[]}
        attaching={false}
        draftKey="sess-2"
        onSend={vi.fn()}
        onAttach={vi.fn()}
        onRemoveAttachment={vi.fn()}
        onEnhance={onEnhance}
      />,
    );
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "sess-2 text" } });

    await act(async () => {
      enhDef.resolve({ ok: true, text: "ENHANCED_SESS_1" });
      await Promise.resolve();
    });

    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("sess-2 text");
  });

  it("FilePreviewModal 打开聚焦关闭按钮、Tab 循环锁定焦点、关闭恢复原焦点", async () => {
    vi.spyOn(api, "get").mockResolvedValue({
      kind: "text",
      content: "hello",
      truncated: false,
      size: 5,
    });

    function ModalHost() {
      const [open, setOpen] = useState(false);
      return (
        <div>
          <button type="button" onClick={() => setOpen(true)}>
            打开预览
          </button>
          {open && <FilePreviewModal paths={["readme.md"]} onClose={() => setOpen(false)} />}
        </div>
      );
    }

    render(<ModalHost />);
    const trigger = screen.getByRole("button", { name: "打开预览" });
    trigger.focus();
    fireEvent.click(trigger);

    const closeBtn = await screen.findByRole("button", { name: "关闭预览" });
    expect(document.activeElement).toBe(closeBtn);

    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Tab" });
    expect(document.activeElement).toBe(closeBtn);

    fireEvent.click(closeBtn);
    expect(document.activeElement).toBe(trigger);
  });

  it("LogDrawer 向上滚动取消自动置底并显示「跳至最新」按钮", () => {
    const entries = Array.from({ length: 20 }, (_, i) => ({
      kind: "info" as const,
      text: `log line ${i}`,
      t: i,
    }));

    const { container, rerender } = render(
      <LogDrawer open onToggle={vi.fn()} entries={entries} />,
    );

    const scrollBox = container.querySelector(".overflow-y-auto") as HTMLDivElement;
    Object.defineProperty(scrollBox, "scrollHeight", { value: 500, configurable: true });
    Object.defineProperty(scrollBox, "clientHeight", { value: 200, configurable: true });
    scrollBox.scrollTop = 100;
    fireEvent.scroll(scrollBox);

    expect(screen.getByRole("button", { name: "跳至最新" })).toBeTruthy();

    rerender(
      <LogDrawer
        open
        onToggle={vi.fn()}
        entries={[...entries, { kind: "info", text: "log line 20", t: 20 }]}
      />,
    );
    // 用户上翻后新增日志不得把 scrollTop 拽回底部
    expect(scrollBox.scrollTop).toBe(100);

    fireEvent.click(screen.getByRole("button", { name: "跳至最新" }));
    expect(scrollBox.scrollTop).toBe(500);
    expect(screen.queryByRole("button", { name: "跳至最新" })).toBeNull();
  });
});
