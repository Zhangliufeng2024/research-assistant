/* taskStore 回归（R13-E，此前该 store 零测试）。
 *
 * 覆盖三块：
 * - respondApproval 的 null/过期守卫与「先发后清」（E① / R13-C）；
 * - observe 握手帧不得清零持久化 seq（E②，lastAction 标记区分路径）；
 * - start → progress/result 的基本 reduceTask 编排接线。
 * api / ws 层整体 mock（同 chatStore.test.ts 手法），localStorage 用 Map 替身。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { emptyTask } from "@/lib/protocolTask";
import type { ServerFrame } from "@/lib/types";
import { useTaskStore } from "@/stores/taskStore";

const h = vi.hoisted(() => ({
  wsConnect: vi.fn(),
  wsConnected: vi.fn(),
  wsSend: vi.fn(),
  wsClose: vi.fn(),
}));

vi.mock("@/lib/ws", () => h);
vi.mock("@/lib/api", () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), del: vi.fn() },
}));

/** node 测试环境无 localStorage：Map 后备替身，返回底层 Map 供断言。 */
function stubStorage(): Map<string, string> {
  const map = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => (map.has(k) ? map.get(k)! : null),
    setItem: (k: string, v: string) => void map.set(k, v),
    removeItem: (k: string) => void map.delete(k),
  });
  return map;
}

/** 捕获 onMessage 并让建连立即 open——模拟服务端推帧的入口。 */
let deliverFrame: ((msg: ServerFrame) => void) | null = null;
let deliverStatus: ((status: string) => void) | null = null;

function fakeOpenChannel(): void {
  h.wsConnect.mockImplementation(
    (opts: { onMessage?: (m: ServerFrame) => void; onStatus?: (s: string) => void }) => {
      deliverFrame = opts.onMessage ?? null;
      deliverStatus = opts.onStatus ?? null;
      opts.onStatus?.("open");
    },
  );
  h.wsSend.mockReturnValue(true);
}

describe("taskStore（R13-E）", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    deliverFrame = null;
    deliverStatus = null;
    stubStorage();
    useTaskStore.setState({
      conn: "idle",
      task: emptyTask(),
      lastSeq: 0,
      runs: [],
      runsLoading: false,
      durableTasks: [],
      durableLoading: false,
      workflows: [],
      workflowsLoading: false,
    });
  });
  afterEach(() => {
    useTaskStore.getState().reset();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  /* ---- E①：respondApproval 守卫 ---- */

  it("无待审时早退：不发空帧、不动状态", () => {
    expect(useTaskStore.getState().task.approval).toBeNull();
    useTaskStore.getState().respondApproval(true);
    expect(h.wsSend).not.toHaveBeenCalled();
  });

  it("正常审批：先发后清；发送失败保留卡片可重试", () => {
    const live = { id: "a1", tool: "bash", summary: "", deadline: Date.now() + 60_000 };
    useTaskStore.setState({ task: { ...emptyTask(), approval: live } });
    h.wsSend.mockReturnValueOnce(true);
    useTaskStore.getState().respondApproval(true);
    expect(h.wsSend).toHaveBeenCalledWith(
      { action: "approval", id: "a1", approved: true },
      "task",
    );
    expect(useTaskStore.getState().task.approval).toBeNull();

    const retry = { id: "a2", tool: "bash", summary: "", deadline: Date.now() + 60_000 };
    useTaskStore.setState({ task: { ...emptyTask(), approval: retry } });
    h.wsSend.mockReturnValueOnce(false);
    useTaskStore.getState().respondApproval(false);
    expect(useTaskStore.getState().task.approval?.id).toBe("a2");
  });

  it("过期审批 no-op（后端 120s 已自动 deny，R13-C）", () => {
    useTaskStore.setState({
      task: {
        ...emptyTask(),
        approval: { id: "a-old", tool: "bash", summary: "", deadline: Date.now() - 1000 },
      },
    });
    useTaskStore.getState().respondApproval(true);
    expect(h.wsSend).not.toHaveBeenCalled();
    // 卡片保留：由视图呈现「已超时」置灰态
    expect(useTaskStore.getState().task.approval?.id).toBe("a-old");
  });

  /* ---- E②：observe 握手不清零持久化 seq ---- */

  it("observe 的握手帧（带 task_id 无 seq）不清零已存水位", async () => {
    const map = stubStorage();
    fakeOpenChannel();
    expect(await useTaskStore.getState().observe("t-bg", 42)).toBe("ok");

    deliverFrame!({ type: "connected", task_id: "t-bg" });

    expect(map.get("ra.activeTaskId")).toBe("t-bg");
    expect(map.get("ra.activeTaskSeq")).toBe("42"); // 绝不许被抹成 0
    expect(useTaskStore.getState().lastSeq).toBe(42);
  });

  it("对照组：start 的握手帧落 taskId 且 seq 从 0 起持久化", async () => {
    const map = stubStorage();
    fakeOpenChannel();
    expect(await useTaskStore.getState().start({ query: "钙钛矿稳定性" })).toBe("ok");

    deliverFrame!({ type: "connected", task_id: "t-new" });

    expect(map.get("ra.activeTaskId")).toBe("t-new");
    expect(map.get("ra.activeTaskSeq")).toBe("0");
  });

  it("seq>0 帧推进 lastSeq 并同步持久化水位", async () => {
    const map = stubStorage();
    fakeOpenChannel();
    await useTaskStore.getState().start({ query: "主题" });
    deliverFrame!({ type: "connected", task_id: "t-new" });
    deliverFrame!({ type: "usage", seq: 7, budget: { cost_usd: 0.5 } });

    expect(useTaskStore.getState().lastSeq).toBe(7);
    expect(map.get("ra.activeTaskSeq")).toBe("7");
  });

  it("运行中断线会自动 observe 并从 lastSeq 回放", async () => {
    vi.useFakeTimers();
    fakeOpenChannel();
    await useTaskStore.getState().start({ query: "断线恢复" });
    deliverFrame!({ type: "connected", task_id: "t-reconnect" });
    deliverFrame!({ type: "usage", seq: 9, budget: { cost_usd: 0.1 } });

    deliverStatus!("closed");
    expect(useTaskStore.getState().conn).toBe("reconnecting");
    expect(useTaskStore.getState().task.phase).toBe("running");

    await vi.advanceTimersByTimeAsync(800);
    expect(h.wsSend).toHaveBeenCalledWith(
      { action: "observe", task_id: "t-reconnect", after: 9 },
      "task",
    );
    expect(useTaskStore.getState().conn).toBe("open");
  });

  /* ---- 基本 reduceTask 编排 ---- */

  it("start → progress → result 全程驱动任务态", async () => {
    fakeOpenChannel();
    await useTaskStore.getState().start({ query: "量子点研究" });
    expect(useTaskStore.getState().task.phase).toBe("idle"); // connected 前保持本地初值

    deliverFrame!({ type: "connected", task_id: "t-1" });
    expect(useTaskStore.getState().task.phase).toBe("running");
    expect(useTaskStore.getState().task.taskId).toBe("t-1");

    deliverFrame!({ type: "progress", stage: "planning", message: "规划中" });
    expect(useTaskStore.getState().task.timeline[0]).toBe("active");

    deliverFrame!({ type: "result", status: "complete", metadata: { title: "论文" } });
    const done = useTaskStore.getState().task;
    expect(done.phase).toBe("done");
    expect(done.approval).toBeNull();
    expect(done.activity.at(-1)?.kind).toBe("ok");
  });

  it("resume 复用 launch 通道：以 start 帧携带 resume_run 字段（现状线格式）", async () => {
    fakeOpenChannel();
    expect(await useTaskStore.getState().resume("run_1")).toBe("ok");
    expect(h.wsConnect).toHaveBeenCalled();
    expect(h.wsSend).toHaveBeenCalledWith(
      expect.objectContaining({ action: "start", resume_run: "run_1" }),
      "task",
    );
    expect(useTaskStore.getState().task.resumeRun).toBe("run_1");
  });

  it("观察另一任务时不复用上一任务的 stale lastSeq，且能识别已完成终态", async () => {
    const map = stubStorage();
    map.set("ra.activeTaskId", "t-prev");
    map.set("ra.activeTaskSeq", "500");
    fakeOpenChannel();

    expect(await useTaskStore.getState().observe("t-next")).toBe("ok");
    expect(h.wsSend).toHaveBeenCalledWith(
      { action: "observe", task_id: "t-next", after: 0 },
      "task",
    );

    deliverFrame!({
      type: "connected",
      task_id: "t-next",
      observing: true,
      status: "complete",
    });
    expect(useTaskStore.getState().task.phase).toBe("done");
  });

  /* ---- Phase 5：rerunFromStage 与 lastSeq 重置 ---- */

  it("rerunFromStage（taskId 路径）：POST /api/tasks/:id/rerun 并立即 observe 新任务", async () => {
    fakeOpenChannel();
    vi.mocked(api.post).mockResolvedValueOnce({
      ok: true,
      task_id: "t-rerun-2",
      rerun_from: "t-old-1",
      start_from_stage: "assemble",
      rerun_targets: [],
    });
    vi.mocked(api.get).mockResolvedValue([]);

    const res = await useTaskStore.getState().rerunFromStage({
      taskId: "t-old-1",
      startFromStage: "assemble",
      instructions: "加强表3对比",
    });

    expect(res).toBe("ok");
    expect(api.post).toHaveBeenCalledWith(
      "/api/tasks/t-old-1/rerun",
      {
        start_from_stage: "assemble",
        instructions: "加强表3对比",
      },
    );
    expect(h.wsSend).toHaveBeenCalledWith(
      { action: "observe", task_id: "t-rerun-2", after: 0 },
      "task",
    );
    expect(useTaskStore.getState().task.taskId).toBe("t-rerun-2");
  });

  it("rerunFromStage（resumeRun WS 路径）：发 start 帧携带 start_from_stage / rerun_targets / instructions", async () => {
    fakeOpenChannel();
    const res = await useTaskStore.getState().rerunFromStage({
      resumeRun: "20261202_paper",
      startFromStage: "research_figures",
      rerunTargets: ["figure_fig2.png"],
      instructions: "调整图2排版",
    });

    expect(res).toBe("ok");
    expect(h.wsSend).toHaveBeenCalledWith(
      expect.objectContaining({
        action: "start",
        resume_run: "20261202_paper",
        start_from_stage: "research_figures",
        rerun_targets: ["figure_fig2.png"],
        instructions: "调整图2排版",
      }),
      "task",
    );
    expect(useTaskStore.getState().task.resumeRun).toBe("20261202_paper");
  });

  it("start 会清空上一任务的 stale lastSeq", async () => {
    const map = stubStorage();
    map.set("ra.activeTaskId", "t-old");
    map.set("ra.activeTaskSeq", "99");
    useTaskStore.setState({ lastSeq: 99 });
    fakeOpenChannel();

    await useTaskStore.getState().start({ query: "新主题" });
    expect(useTaskStore.getState().lastSeq).toBe(0);
  });

  /* ---- DD-09：taskToken 并发代数守卫 ---- */

  it("observe 被后发 observe 取代后，旧连接失败与延迟 open 均不污染状态或误发 wsSend", async () => {
    const handlers: Array<{ onStatus?: (s: string) => void }> = [];
    h.wsConnect.mockImplementation(
      (opts: { onStatus?: (s: string) => void }) => {
        handlers.push(opts);
      },
    );
    h.wsSend.mockReturnValue(true);

    const p1 = useTaskStore.getState().observe("t-stale", 1);
    const p2 = useTaskStore.getState().observe("t-fresh", 5);

    // 新连接正常打开
    handlers[1]!.onStatus?.("open");
    expect(await p2).toBe("ok");
    expect(useTaskStore.getState().conn).toBe("open");

    // 旧连接随后以 error 失败：不得把 conn 盖成 error
    handlers[0]!.onStatus?.("error");
    expect(await p1).toBe("offline");
    expect(useTaskStore.getState().conn).toBe("open");
    expect(useTaskStore.getState().task.taskId).toBe("t-fresh");
    expect(h.wsSend).toHaveBeenCalledTimes(1);
    expect(h.wsSend).toHaveBeenCalledWith(
      { action: "observe", task_id: "t-fresh", after: 5 },
      "task",
    );
  });

  it("start 建连期间被 reset 取消后，延迟 open 不发 start 帧", async () => {
    let firstOnStatus: ((s: string) => void) | undefined;
    h.wsConnect.mockImplementationOnce(
      (opts: { onStatus?: (s: string) => void }) => {
        firstOnStatus = opts.onStatus;
      },
    );
    h.wsSend.mockReturnValue(true);

    const p = useTaskStore.getState().start({ query: "会被重置" });
    useTaskStore.getState().reset();
    firstOnStatus?.("open");

    expect(await p).toBe("offline");
    expect(h.wsSend).not.toHaveBeenCalled();
    expect(useTaskStore.getState().conn).toBe("idle");
  });

  it("rerunFromStage 在 POST 返回前被 start 取代，不得回写 query 或调用 observe", async () => {
    let resolveRerun!: (v: unknown) => void;
    vi.mocked(api.post).mockImplementationOnce(
      () =>
        new Promise((res) => {
          resolveRerun = res;
        }),
    );
    fakeOpenChannel();

    const rerunP = useTaskStore.getState().rerunFromStage({
      taskId: "t-old",
      startFromStage: "assemble",
      query: "旧重跑",
    });

    expect(await useTaskStore.getState().start({ query: "新任务" })).toBe("ok");
    resolveRerun({
      ok: true,
      task_id: "t-rerun-stale",
      start_from_stage: "assemble",
      rerun_targets: [],
    });

    expect(await rerunP).toBe("offline");
    expect(useTaskStore.getState().task.query).toBe("新任务");
    expect(h.wsSend).not.toHaveBeenCalledWith(
      expect.objectContaining({ action: "observe", task_id: "t-rerun-stale" }),
      "task",
    );
  });

  it("reset 在同步触发 closed 回调时仍保持 conn=idle", async () => {
    fakeOpenChannel();
    h.wsClose.mockImplementation(() => {
      deliverStatus?.("closed");
    });

    await useTaskStore.getState().start({ query: "运行中" });
    deliverFrame?.({ type: "connected", task_id: "t-live" });
    useTaskStore.getState().reset();

    expect(useTaskStore.getState().conn).toBe("idle");
    expect(useTaskStore.getState().task.taskId).toBeNull();
  });

  it("手动重连失败放弃时不把运行中任务 phase 误改为 error（对齐 chatStore 回落 idle）", async () => {
    h.wsConnect.mockImplementation((opts: { onStatus?: (s: string) => void }) => {
      opts.onStatus?.("error");
    });
    useTaskStore.setState({
      conn: "closed",
      reconnectGaveUp: false,
      task: { ...emptyTask(), taskId: "t-bg-run", phase: "running" },
    });

    useTaskStore.getState().reconnectNow();
    await vi.waitFor(() => {
      expect(useTaskStore.getState().conn).toBe("closed");
      expect(useTaskStore.getState().reconnectGaveUp).toBe(true);
    });
    expect(useTaskStore.getState().task.phase).toBe("idle");
    expect(useTaskStore.getState().task.phase).not.toBe("error");
  });
});
