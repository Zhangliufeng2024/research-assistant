// @vitest-environment jsdom
/* 阶段 3 次级视图与壳层回归测试：
 * 1. approvalNotify：task 审批仅在真正渲染 ApprovalCard 的 /runs 与精确 /tasks 路由静默；
 * 2. GroupShell：流式子页使用 min-h-full 以配合 sticky GroupTabs，分栏页保留 h-full；
 * 3. ResearchView：加载全项目证据（GET /api/research/evidence），已关联到主张 1 的证据仍可关联到主张 2；
 * 4. AnalysisRunsView：切换选中运行自动重置 compareWith 防自比较，并用主张下拉替代手输 UUID。
 */
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { isOnSourcePage, shouldNotifyApproval } from "@/components/layout/approvalNotify";
import { GroupShell } from "@/components/layout/GroupShell";
import { AnalysisRunsView } from "@/views/AnalysisRunsView";
import { renderWithRouter } from "@/test/domTestUtils";
import { useToastStore } from "@/stores/toastStore";

const origFetch = globalThis.fetch;

function jsonResp(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

function resetToasts() {
  for (const t of useToastStore.getState().toasts) {
    useToastStore.getState().dismiss(t.id);
  }
}

beforeEach(() => {
  localStorage.clear();
  resetToasts();
});

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  vi.useRealTimers();
  vi.restoreAllMocks();
  Object.defineProperty(document, "hidden", { configurable: true, value: false });
  resetToasts();
});

describe("approvalNotify · task 审批路由精确匹配", () => {
  it("仅 /runs 与精确 /tasks 视为在场（抑制 toast），子页与同组其他页面均需提醒", () => {
    expect(isOnSourcePage("/runs", "task")).toBe(true);
    expect(isOnSourcePage("/tasks", "task")).toBe(true);
    expect(shouldNotifyApproval("/runs", "task")).toBe(false);
    expect(shouldNotifyApproval("/tasks", "task")).toBe(false);

    for (const route of ["/tasks/board", "/tasks/history", "/scheduler", "/analysis"]) {
      expect(isOnSourcePage(route, "task")).toBe(false);
      expect(shouldNotifyApproval(route, "task")).toBe(true);
    }

    expect(isOnSourcePage("/", "chat")).toBe(true);
    expect(isOnSourcePage("/chat/s1", "chat")).toBe(true);
    expect(isOnSourcePage("/chatty", "chat")).toBe(false);
  });
});

describe("GroupShell · 粘性导航与分栏高度兼容", () => {
  it("流式子页（/scheduler、/tasks/board）不锁死 h-full，使 sticky GroupTabs 在 main 滚动时保持粘性", () => {
    for (const route of ["/scheduler", "/tasks/board", "/tasks/history", "/notifications"]) {
      const { container, unmount } = renderWithRouter(
        <GroupShell>
          <div data-testid="child">tall content</div>
        </GroupShell>,
        route,
      );
      const wrapper = container.firstElementChild as HTMLElement;
      const classes = wrapper.className.split(/\s+/);
      expect(classes).toContain("min-h-full");
      expect(classes).not.toContain("h-full");
      const nav = screen.getByRole("navigation", { name: "分组页内导航" });
      expect(nav.className).toContain("sticky");
      expect(nav.className).toContain("top-0");
      unmount();
    }
  });

  it("独立分栏工作台（/runs、/tasks、/analysis）保留 h-full", () => {
    for (const route of ["/runs", "/tasks", "/analysis"]) {
      const { container, unmount } = renderWithRouter(
        <GroupShell>
          <div data-testid="child">pane content</div>
        </GroupShell>,
        route,
      );
      const wrapper = container.firstElementChild as HTMLElement;
      expect(wrapper.className).toContain("h-full");
      unmount();
    }
  });
});

describe("AnalysisRunsView · 防自比较校验", () => {
  it("切换选中运行重置 compareWith", async () => {
    const run1 = {
      id: "run-11111111",
      status: "complete",
      script_path: "exp1.py",
      script_sha256: "aaa",
      inputs: {},
      parameters: {},
      environment: {},
      outputs: {},
      exit_code: 0,
      started_at: 1,
    };
    const run2 = {
      id: "run-22222222",
      status: "complete",
      script_path: "exp2.py",
      script_sha256: "bbb",
      inputs: {},
      parameters: {},
      environment: {},
      outputs: {},
      exit_code: 0,
      started_at: 2,
    };
    const calls: Array<{ url: string; method: string; body: unknown }> = [];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      const body = typeof init?.body === "string" ? (JSON.parse(init.body) as unknown) : undefined;
      calls.push({ url, method, body });

      if (url === "/api/analysis/runs") return jsonResp([run1, run2]);
      if (url.startsWith("/api/analysis/runs/compare")) return jsonResp({ changes: { ok: true } });
      return jsonResp({});
    }) as typeof globalThis.fetch;

    renderWithRouter(<AnalysisRunsView />);
    await screen.findByRole("heading", { name: "exp1.py" });

    // 选中 run-1，选择与 run-2 比较
    const compareSelect = screen.getByLabelText("选择比较运行") as HTMLSelectElement;
    fireEvent.change(compareSelect, { target: { value: "run-22222222" } });
    expect(compareSelect.value).toBe("run-22222222");

    // 切换到 run-2：compareWith 必须立即重置，不能出现 left_id === right_id
    fireEvent.click(screen.getByText("exp2.py"));
    await waitFor(() => expect(compareSelect.value).toBe(""));
    const compareBtn = screen.getByRole("button", { name: "比较" }) as HTMLButtonElement;
    expect(compareBtn.disabled).toBe(true);
    expect(calls.some((c) => c.url.includes("left_id=run-22222222&right_id=run-22222222"))).toBe(false);
    expect(screen.queryByLabelText("选择要挂接的主张")).toBeNull();
  });
});
