/* 导航收敛模型（Phase 5 · 3 工作面 IA）：段边界前缀匹配、3 主项侧栏定义、二级兼容路由条。 */
import { describe, expect, it } from "vitest";
import {
  findGroupLayout,
  isChatEntry,
  isNavActive,
  isPathWithin,
  NAV_ITEMS,
} from "@/components/layout/navModel";

describe("isPathWithin（段边界感知前缀匹配）", () => {
  it("精确命中与子路径命中", () => {
    expect(isPathWithin("/tasks", ["/tasks"])).toBe(true);
    expect(isPathWithin("/tasks/", ["/tasks"])).toBe(true);
    expect(isPathWithin("/runs", ["/runs"])).toBe(true);
    expect(isPathWithin("/threads/deep-id", ["/threads"])).toBe(true);
  });

  it("同前缀兄弟路径不误命中（/tasks vs /tasksx）", () => {
    expect(isPathWithin("/tasksx", ["/tasks"])).toBe(false);
    expect(isPathWithin("/artifacts", ["/artifact"])).toBe(false);
  });

  it("根路径只匹配根自身", () => {
    expect(isPathWithin("/", ["/"])).toBe(true);
    expect(isPathWithin("/chat", ["/"])).toBe(false);
    expect(isPathWithin("/anything", ["/"])).toBe(false);
  });
});

describe("NAV_ITEMS（Phase 5 · 3 工作面主导航）", () => {
  it("共 3 项（对话 / 任务 / 资料）且入口路由唯一", () => {
    expect(NAV_ITEMS).toHaveLength(3);
    const tos = NAV_ITEMS.map((n) => n.to);
    expect(new Set(tos).size).toBe(3);
    expect(tos).toEqual(["/", "/runs", "/library"]);
    expect(NAV_ITEMS.map((n) => n.label)).toEqual(["对话", "任务", "资料"]);
  });

  it("覆盖全部成员路由（含旧深链兼容别名）", () => {
    const byTo = new Map(NAV_ITEMS.map((n) => [n.to, n]));
    expect(byTo.get("/")!.match).toEqual(["/", "/chat"]);
    expect(byTo.get("/runs")!.match).toEqual([
      "/runs",
      "/tasks",
      "/scheduler",
      "/analysis",
      "/notifications",
    ]);
    expect(byTo.get("/library")!.match).toEqual([
      "/library",
      "/papers",
      "/sources",
      "/overview",
      "/changes",
      "/artifacts",
      "/research",
    ]);
  });

  it("对话入口被标记为审批角标承载者", () => {
    const chat = NAV_ITEMS.find((n) => n.to === "/")!;
    expect(isChatEntry(chat)).toBe(true);
    expect(isChatEntry(NAV_ITEMS[1]!)).toBe(false);
  });
});

describe("isNavActive（3 工作面侧栏激活态）", () => {
  const byTo = new Map(NAV_ITEMS.map((n) => [n.to, n]));
  const chat = byTo.get("/")!;
  const runs = byTo.get("/runs")!;
  const library = byTo.get("/library")!;

  it("默认根路径 / 与 /chat/:id 均高亮「对话」", () => {
    expect(isNavActive("/", chat)).toBe(true);
    expect(isNavActive("/chat", chat)).toBe(true);
    expect(isNavActive("/chat/sess-1", chat)).toBe(true);
    expect(isNavActive("/runs", chat)).toBe(false);
  });

  it("任务组：覆盖 /runs、/tasks、/scheduler、/analysis、/notifications 且互不串扰", () => {
    expect(isNavActive("/runs", runs)).toBe(true);
    expect(isNavActive("/tasks", runs)).toBe(true);
    expect(isNavActive("/scheduler", runs)).toBe(true);
    expect(isNavActive("/analysis", runs)).toBe(true);
    expect(isNavActive("/scheduler", library)).toBe(false);
    expect(isNavActive("/changes", runs)).toBe(false);
  });

  it("资料组：覆盖 /library、/papers、/sources、/overview、/artifacts、/research、/changes", () => {
    expect(isNavActive("/library", library)).toBe(true);
    expect(isNavActive("/papers", library)).toBe(true);
    expect(isNavActive("/sources", library)).toBe(true);
    expect(isNavActive("/overview", library)).toBe(true);
    expect(isNavActive("/artifacts", library)).toBe(true);
    expect(isNavActive("/research", library)).toBe(true);
    expect(isNavActive("/threads/t-123", library)).toBe(false);
    expect(isNavActive("/changes", library)).toBe(true);
  });
});

describe("findGroupLayout（主工作面无冗余 tab 条，仅二级兼容路由提供返回条）", () => {
  it("任务二级页面提供返回 /runs 的辅助导航", () => {
    const layout = findGroupLayout("/scheduler");
    expect(layout?.key).toBe("task-secondary");
    expect(layout?.tabs.map((t) => t.to)).toEqual([
      "/runs",
      "/tasks/board",
      "/scheduler",
      "/tasks/history",
      "/analysis",
    ]);
  });

  it("线程页已下线：不再提供辅助导航（/threads → /runs 兼容重定向）", () => {
    expect(findGroupLayout("/threads")).toBeNull();
    expect(findGroupLayout("/threads/t-abc")).toBeNull();
  });

  it("任务工作面与 4 个二级页共用同一 tab 栏（B-2：入口可发现）", () => {
    // /runs 必须自带 tab 栏，否则 4 个二级页无任何可视化入口
    for (const p of ["/runs", "/tasks", "/scheduler", "/analysis"]) {
      const layout = findGroupLayout(p);
      expect(layout?.key).toBe("task-secondary");
      expect(layout?.tabs.map((tab) => tab.to)).toEqual([
        "/runs",
        "/tasks/board",
        "/scheduler",
        "/tasks/history",
        "/analysis",
      ]);
    }
  });

  it("非任务工作面返回 null（避免双层 tab 条堆叠）", () => {
    for (const p of [
      "/",
      "/chat",
      "/chat/s1",
      "/library",
      "/papers",
      "/sources",
      "/overview",
      "/settings",
      "/threads",
    ]) {
      expect(findGroupLayout(p)).toBeNull();
    }
  });
});
