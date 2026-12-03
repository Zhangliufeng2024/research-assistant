import { describe, expect, it } from "vitest";
import {
  APPROVAL_TIMEOUT_S,
  applyApprovalResponse,
  applySendFailure,
  applyUserMessage,
  emptyChat,
  historyToItems,
  reduceChat,
} from "../protocolChat";

describe("reduceChat", () => {
  it("emptyChat 初始 outputsDir 为 null（R12 C3）", () => {
    expect(emptyChat().outputsDir).toBeNull();
  });

  it("connected 设置 sessionId；同 id 幂等返回原引用", () => {
    const s0 = emptyChat();
    const s1 = reduceChat(s0, { type: "connected", session_id: "s1" });
    expect(s1.sessionId).toBe("s1");
    expect(reduceChat(s1, { type: "connected", session_id: "s1" })).toBe(s1);
    expect(reduceChat(s1, { type: "connected" })).toBe(s1);
  });

  it("connected 带 outputs_dir 写入 state；缺省/空串归 null（R12 B4 帧）", () => {
    let s = emptyChat();
    s = reduceChat(s, {
      type: "connected", session_id: "s1",
      outputs_dir: "outputs/s1",
    });
    expect(s.outputsDir).toBe("outputs/s1");

    // 同 id 同目录：幂等
    expect(
      reduceChat(s, { type: "connected", session_id: "s1", outputs_dir: "outputs/s1" }),
    ).toBe(s);

    // 换会话：新目录覆盖
    const s2 = reduceChat(s, {
      type: "connected", session_id: "s2", outputs_dir: "outputs/s2",
    });
    expect(s2.outputsDir).toBe("outputs/s2");

    // 旧服务端帧无该字段 / 空串 → null，不残留上一会话的值
    const s3 = reduceChat(emptyChat(), { type: "connected", session_id: "s3" });
    expect(s3.outputsDir).toBeNull();
    const s4 = reduceChat(emptyChat(), {
      type: "connected", session_id: "s4", outputs_dir: "",
    });
    expect(s4.outputsDir).toBeNull();
  });

  it("text 增量接续最后一个 text 气泡；空 delta 不产生变化", () => {
    let s = reduceChat(emptyChat(), { type: "text", delta: "你好" });
    s = reduceChat(s, { type: "text", delta: "，世界" });
    expect(s.items).toEqual([{ kind: "text", text: "你好，世界", t: expect.any(Number) }]);
    expect(reduceChat(s, { type: "text", delta: "" })).toBe(s);
  });

  it("tool_card 首推建卡+占位；后续按 id 合并 status/preview/files 去重", () => {
    let s = reduceChat(emptyChat(), {
      type: "tool_card", id: "c1", tool: "write_file",
      arguments: { file_path: "a.md" }, status: "running",
      result_preview: "", files: [],
    });
    expect(s.items).toEqual([{ kind: "tool", ref: "c1", t: expect.any(Number) }]);
    expect(s.cards.c1.status).toBe("running");

    s = reduceChat(s, {
      type: "tool_card", id: "c1", tool: "write_file", status: "done",
      result_preview: "ok", files: [{ path: "a.md" }, { path: "fig.png" }],
    });
    // 卡片合并在同一位置：items 不新增
    expect(s.items).toHaveLength(1);
    expect(s.cards.c1.status).toBe("done");
    expect(s.cards.c1.preview).toBe("ok");
    expect(s.cards.c1.files.map((f) => f.path)).toEqual(["a.md", "fig.png"]);

    // 重复文件不去重入
    s = reduceChat(s, {
      type: "tool_card", id: "c1", status: "done", files: [{ path: "fig.png" }],
    });
    expect(s.cards.c1.files).toHaveLength(2);
  });

  it("工具卡打断后 text 另起新气泡", () => {
    let s = reduceChat(emptyChat(), { type: "text", delta: "前" });
    s = reduceChat(s, { type: "tool_card", id: "c1", tool: "bash", status: "running" });
    s = reduceChat(s, { type: "text", delta: "后" });
    expect(s.items.map((i) => i.kind)).toEqual(["text", "tool", "text"]);
  });

  it("usage 更新 budget", () => {
    const s = reduceChat(emptyChat(), {
      type: "usage",
      budget: { total_cost_usd: 0.1, cost_cap_enforceable: true },
    });
    expect(s.budget).toEqual({ total_cost_usd: 0.1, cost_cap_enforceable: true });
  });

  it("approval_request 记录 120s 截止时间", () => {
    const before = Date.now();
    const s = reduceChat(emptyChat(), {
      type: "approval_request", id: "a1", tool: "bash", summary: "ls",
    });
    expect(s.approval!.id).toBe("a1");
    expect(s.approval!.deadline - before).toBeGreaterThanOrEqual(
      APPROVAL_TIMEOUT_S * 1000 - 50,
    );
  });

  it("result 收尾：phase=done、turns 回填、审批清空、stopReason 保留", () => {
    let s = reduceChat(emptyChat(), {
      type: "approval_request", id: "a1", tool: "x", summary: "",
    });
    s = reduceChat(s, { type: "result", stop_reason: "complete", turns: 3 });
    expect(s.phase).toBe("done");
    expect(s.turns).toBe(3);
    expect(s.stopReason).toBe("complete");
    expect(s.approval).toBeNull();
  });

  it("error 是伴随通知不翻相位；result(stop_reason=error) 才是出错终态", () => {
    // 后端口径：失败回合先发 error 再发 result——error 只记录消息，
    // 相位由唯一收尾帧 result 决定（否则绿点「已完成」与红横幅并存）。
    let s = reduceChat(emptyChat(), { type: "error", message: "boom" });
    expect(s.phase).toBe("idle"); // 请求级拒绝：无收尾帧，相位不动
    expect(s.error).toBe("boom");

    let run = applyUserMessage(emptyChat(), "hi");
    run = reduceChat(run, { type: "error", message: "模型调用失败" });
    expect(run.phase).toBe("running");
    run = reduceChat(run, { type: "result", stop_reason: "error" });
    expect(run.phase).toBe("error");
    expect(run.stopReason).toBe("error");

    // 正常完成不受影响
    let ok = applyUserMessage(emptyChat(), "hi");
    ok = reduceChat(ok, { type: "result", stop_reason: "completed" });
    expect(ok.phase).toBe("done");
  });

  it("chat 通道没有 done 帧：未知帧型一律原样返回（§9 容忍）", () => {
    const idle = emptyChat();
    expect(reduceChat(idle, { type: "done" })).toBe(idle);
    const run = applyUserMessage(emptyChat(), "hi");
    expect(reduceChat(run, { type: "done" })).toBe(run);
  });

  it("未知帧型原样返回", () => {
    const s = emptyChat();
    expect(reduceChat(s, { type: "mystery" })).toBe(s);
  });
});

describe("本地动作", () => {
  it("applyUserMessage 空闲发送：重置回合状态并置 running", () => {
    let s = emptyChat();
    s = reduceChat(s, { type: "error", message: "旧错误" });
    s = applyUserMessage(s, "新问题");
    expect(s.phase).toBe("running");
    expect(s.error).toBeNull();
    expect(s.turns).toBe(0);
    expect(s.startedAt).not.toBeNull();
    expect(s.items[0]).toMatchObject({ kind: "user", text: "新问题", steer: false });
  });

  it("applyUserMessage 运行中发送：标记 steer 且不重置计时", () => {
    let s = applyUserMessage(emptyChat(), "第一问");
    const startedAt = s.startedAt;
    s = applyUserMessage(s, "补充一点");
    expect(s.items[1]).toMatchObject({ kind: "user", steer: true });
    expect(s.startedAt).toBe(startedAt);
    expect(applyUserMessage(s, "")).toBe(s);
  });

  it("applyApprovalResponse 清除当前审批", () => {
    let s = reduceChat(emptyChat(), {
      type: "approval_request", id: "a1", tool: "x", summary: "",
    });
    s = applyApprovalResponse(s);
    expect(s.approval).toBeNull();
  });
});

describe("自动记忆候选", () => {
  it("候选帧去重，裁决帧按 id 移除", () => {
    let s = reduceChat(emptyChat(), {
      type: "memory_candidates",
      candidates: [{ id: "c1", text: "用户偏好中文", tag: "preference" }],
    });
    s = reduceChat(s, {
      type: "memory_candidates",
      candidates: [{ id: "c1", text: "用户偏好中文", tag: "preference" }],
    });
    expect(s.memoryCandidates).toHaveLength(1);
    s = reduceChat(s, { type: "memory_candidate_resolved", id: "c1", saved: true });
    expect(s.memoryCandidates).toEqual([]);
  });
});

describe("historyToItems", () => {
  it("恢复历史为 user/text 气泡序列", () => {
    const items = historyToItems([
      { role: "user", content: "q" },
      { role: "assistant", content: "a" },
    ]);
    expect(items).toEqual([
      { kind: "user", text: "q", t: 0 },
      { kind: "text", text: "a", t: 0 },
    ]);
  });
});

describe("applySendFailure（R9 发送失败兜底）", () => {
  it("running 落到 error 并带原因，不再停留「思考中」", () => {
    const s1 = reduceChat(emptyChat(), { type: "connected", session_id: "s1" });
    const running = applyUserMessage(s1, "你好");
    expect(running.phase).toBe("running");
    const failed = applySendFailure(running, "无法建立与服务端的连接");
    expect(failed.phase).toBe("error");
    expect(failed.error).toContain("无法建立");
    expect(failed.finishedAt).not.toBeNull();
  });

  it("非 running 状态原样返回（幂等）", () => {
    const idle = emptyChat();
    expect(applySendFailure(idle, "x")).toBe(idle);
  });
});


describe("command 与 reset_phase error 归约", () => {
  it("command 帧标记 command:true 且不置 running", () => {
    const s = reduceChat(emptyChat(), {
      type: "command",
      raw: "/help",
      message: "可用命令列表",
    });
    expect(s.phase).toBe("idle");
    expect(s.items[0]).toMatchObject({ kind: "user", text: "/help", command: true });
    expect(s.items[1]).toMatchObject({ kind: "text", text: "可用命令列表" });
  });

  it("error 帧带 reset_phase:true 时从 running 回落到 error", () => {
    const running = applyUserMessage(emptyChat(), "/plan");
    expect(running.phase).toBe("running");
    const err = reduceChat(running, {
      type: "error",
      message: "用法：/plan <请求内容>",
      reset_phase: true,
    });
    expect(err.phase).toBe("error");
    expect(err.error).toContain("/plan");
  });
});
