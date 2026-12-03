// @vitest-environment jsdom
/* 项目总览的数据加载 effect（A+ 1.2）。
 *
 * 历史：这组用例原本锁的是已删除的旧落地页视图。它的 useEffect 依赖数组里
 * 放了 `home?.project`——而 `home` 来自 `api.get(...).then(setHome)`，**每次请求
 * 都是全新对象**，引用必变。于是形成 refresh → setHome(新对象) → effect 重跑
 * → refresh ……落地页会以网络速度无限轮询 `/api/project/home`。
 *
 * 隐蔽之处：响应内容不变，界面看起来完全正常，只有 Network 面板能看出异常——
 * 这也是它能长期存活的原因。
 *
 * 现在 `/overview` 渲染的是 `<LibraryView defaultTab="overview" />`，其内部
 * `LibraryOverviewPanel` 复刻了同一套加载逻辑（home + approvals 各一次、写入
 * `ra.recentProjects`）。旧视图已删除，但**缺陷模式完全相同**，所以
 * 这组断言整体迁移到 LibraryView 上——它们仍然是该缺陷唯一的机检信号。
 *
 * 本文件核心断言是「**恰好 1 次**」，不能用上限断言替代。
 */
import { cleanup, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { LibraryView } from "@/views/LibraryView";
import { renderWithRouter } from "@/test/domTestUtils";

const HOME = {
  project: { id: "p1", name: "测试项目", root: "D:/ws/proj", instructions: "" },
  overview: { counts: {}, uncovered_claims: 0 },
  quality: {
    ready_for_synthesis: true,
    failed_runs: 0,
    orphan_evidence: 0,
    claims: { total: 3, supported: 3, uncovered: 0 },
  },
  threads: [],
  tasks: [],
  quality_items: [],
  artifacts: [],
  decisions: [],
  usage: { summary: { cost_usd: 0.5, total_tokens: 1000, turns: 4, runs: 1, failed_runs: 0, seconds: 12.3 } },
  notifications: [],
  activity: [],
};

let calls: string[] = [];

function stubFetch() {
  calls = [];
  globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    calls.push(url);
    const body = url.includes("/api/approvals") ? [] : HOME;
    return {
      ok: true,
      status: 200,
      headers: { get: () => "application/json" },
      json: async () => body,
      text: async () => JSON.stringify(body),
    } as unknown as Response;
  }) as typeof globalThis.fetch;
}

function countOf(fragment: string) {
  return calls.filter((u) => u.includes(fragment)).length;
}

/** 让微任务与 effect 链充分展开——若有轮询循环，这段时间足以累积上百次。 */
async function settle(ms = 250) {
  await new Promise((r) => setTimeout(r, ms));
}

function renderView() {
  return renderWithRouter(<LibraryView defaultTab="overview" />);
}

/** 概览面板加载完成的信号：项目名出现在标题里。 */
function awaitHome() {
  return waitFor(() => expect(screen.getByRole("heading", { name: "测试项目" })).toBeTruthy());
}

describe("LibraryView 项目概览数据加载", () => {
  beforeEach(() => {
    localStorage.clear();
    stubFetch();
  });
  afterEach(() => {
    cleanup();
    localStorage.clear();
  });

  it("挂载后 /api/project/home 恰好请求 1 次（无限轮询回归锁）", async () => {
    renderView();
    await awaitHome();
    await settle();

    expect(countOf("/api/project/home")).toBe(1);
  });

  it("挂载后 /api/approvals 恰好请求 1 次", async () => {
    renderView();
    await awaitHome();
    await settle();

    expect(countOf("/api/approvals")).toBe(1);
  });

  it("总请求数恰为 2（两个端点各一次）", async () => {
    renderView();
    await awaitHome();
    await settle();

    // 精确断言而非上限断言：写成 `toBeLessThanOrEqual(4)` 时，缺陷版本的
    // 2 次 home + 2 次 approvals 也落在范围内 —— 那条断言是**假绿**的，
    // 抓不到缺陷。这里必须与修复后行为严格一致。
    // （若日后启用 StrictMode，开发态会双调用，届时需同步调整为 4。）
    expect(calls.length).toBe(2);
  });

  it("仍会把当前项目写入最近项目列表（拆分 effect 未丢功能）", async () => {
    renderView();
    await awaitHome();
    await settle();

    const stored = JSON.parse(localStorage.getItem("ra.recentProjects") || "[]");
    expect(stored).toEqual([{ name: "测试项目", root: "D:/ws/proj" }]);
  });

  it("数据正常渲染：就绪门禁与累计花费都在", async () => {
    renderView();
    await awaitHome();

    // 旧视图的「资源消耗」卡片在 LibraryView 里被精简为指标卡；
    // 门禁卡片保留，且带显式 testid，比原来的文案断言更稳。
    expect(screen.getByTestId("readiness-gate")).toBeTruthy();
    expect(screen.getByText("证据条件已就绪，可进入综合写作")).toBeTruthy();
    expect(screen.getByText("$0.500")).toBeTruthy();
  });
});
