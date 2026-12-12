// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ChatExecutionPanel } from "@/components/chat/ChatExecutionPanel";
import { useChatWaitWatchdog } from "@/hooks/useChatWaitWatchdog";
import { emptyChat } from "@/lib/protocolChat";
import { emptyTask } from "@/lib/protocolTask";
import type { ChatState, DerivedTask, TaskState } from "@/lib/types";
import { SettingsView } from "@/views/SettingsView";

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

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

afterEach(() => {
  cleanup();
  globalThis.fetch = origFetch;
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("DD-09 Part B：SettingsView 加载保存守卫与 ChatExecutionPanel IME 守卫", () => {
  it("SettingsView 在 loadAll() 请求未完成时禁用保存按钮且不触发 POST /api/settings", async () => {
    let settingsReq = deferred<Response>();
    let statusReq = deferred<Response>();
    const postPayloads: unknown[] = [];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/settings" && init?.method === "POST") {
        postPayloads.push(JSON.parse(String(init.body || "{}")));
        return jsonResp({ ok: true, env_file: ".env", llm_api_key_masked: "sk-1***9" });
      }
      if (url === "/api/settings") {
        return settingsReq.promise;
      }
      if (url === "/api/status") {
        return statusReq.promise;
      }
      if (url === "/api/project/instructions") {
        return jsonResp({ instructions: "" });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <SettingsView />
      </MemoryRouter>,
    );

    const saveBtn = screen.getByRole("button", { name: "保存配置" }) as HTMLButtonElement;
    expect(saveBtn.disabled).toBe(true);

    // 模拟在加载未完成时尝试点击保存按钮，确保不会覆盖已有 .env 配置
    fireEvent.click(saveBtn);
    expect(postPayloads).toHaveLength(0);

    // 完成初始化加载后，保存按钮恢复可用
    settingsReq.resolve(
      jsonResp({
        configured: true,
        llm_provider: "openai",
        llm_model: "gpt-4o",
        llm_base_url: "https://api.openai.com/v1",
        llm_api_key_masked: "sk-1***9",
      }),
    );
    statusReq.resolve(
      jsonResp({
        model: "gpt-4o",
        provider: "openai",
        active_tasks: 0,
      }),
    );

    expect(await screen.findByDisplayValue("gpt-4o")).toBeTruthy();
    await waitFor(() => {
      expect((screen.getByRole("button", { name: "保存配置" }) as HTMLButtonElement).disabled).toBe(false);
    });
    expect(postPayloads).toHaveLength(0);

    // 再次验证首次加载失败 → 点击重试进入 in-flight 时同样保持禁用
    cleanup();
    settingsReq = deferred<Response>();
    statusReq = deferred<Response>();
    let attempt = 0;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/settings" && init?.method === "POST") {
        postPayloads.push(JSON.parse(String(init.body || "{}")));
        return jsonResp({ ok: true });
      }
      if (url === "/api/settings") {
        attempt += 1;
        if (attempt === 1) {
          return jsonResp({ detail: "temporary failure" }, 500);
        }
        return settingsReq.promise;
      }
      if (url === "/api/status") {
        return jsonResp({ model: "gpt-4o", provider: "openai", active_tasks: 0 });
      }
      if (url === "/api/project/instructions") {
        return jsonResp({ instructions: "" });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <SettingsView />
      </MemoryRouter>,
    );

    await screen.findByTestId("settings-load-error");
    expect((screen.getByRole("button", { name: "保存配置" }) as HTMLButtonElement).disabled).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect((screen.getByRole("button", { name: "保存配置" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
    expect(postPayloads).toHaveLength(0);

    settingsReq.resolve(
      jsonResp({
        configured: false,
        llm_provider: "",
        llm_model: "",
        llm_base_url: "",
      }),
    );
    await waitFor(() => {
      expect((screen.getByRole("button", { name: "保存配置" }) as HTMLButtonElement).disabled).toBe(false);
    });
  });

  it("ChatExecutionPanel 引导输入框在 IME 组合输入（isComposing / keyCode=229）按 Enter 不触发 onSteer", () => {
    const task: DerivedTask = {
      id: "task-running-1",
      title: "运行中实验任务",
      query: "执行数据分析",
      mode: "workflow:data_analysis",
      workflow_id: "data_analysis",
      status: "running",
      created_at: 1000,
      updated_at: 1010,
      output_dir_rel: "writing_outputs/run1",
      steps: [],
      artifacts: [],
    };
    const liveTask: TaskState = {
      ...emptyTask(),
      taskId: "task-running-1",
      phase: "running",
      approval: null,
    };
    const onSteer = vi.fn();

    render(
      <MemoryRouter>
        <ChatExecutionPanel
          tasks={[task]}
          jobs={[]}
          liveTask={liveTask}
          onObserve={() => {}}
          onStop={() => {}}
          onSteer={onSteer}
          onRespondApproval={() => {}}
          onOpenFile={() => {}}
          onBringToChat={() => {}}
        />
      </MemoryRouter>,
    );

    const input = screen.getByPlaceholderText("临时补充引导指令（Enter 注入任务下一步）…") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "请补充灵敏度分析" } });

    // 1) nativeEvent.isComposing = true
    const composingEvent = new KeyboardEvent("keydown", {
      key: "Enter",
      bubbles: true,
      cancelable: true,
    });
    Object.defineProperty(composingEvent, "isComposing", { value: true });
    input.dispatchEvent(composingEvent);
    expect(onSteer).not.toHaveBeenCalled();
    expect(input.value).toBe("请补充灵敏度分析");

    // 2) keyCode = 229（部分输入法仅上报 229）
    fireEvent.keyDown(input, { key: "Enter", keyCode: 229 });
    expect(onSteer).not.toHaveBeenCalled();
    expect(input.value).toBe("请补充灵敏度分析");

    // 3) 正常 Enter 提交
    fireEvent.keyDown(input, { key: "Enter", keyCode: 13 });
    expect(onSteer).toHaveBeenCalledTimes(1);
    expect(onSteer).toHaveBeenCalledWith("请补充灵敏度分析");
    expect(input.value).toBe("");
  });

  it("useChatWaitWatchdog 监听 chat.phase 并在 phase 切为 running 时重置基准且不返回负数", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T00:00:00.000Z"));

    function WatchdogProbe({ chat }: { chat: ChatState }) {
      const waitSec = useChatWaitWatchdog(chat);
      return <span data-testid="wait-sec">{waitSec}</span>;
    }

    const baseChat = emptyChat();
    const { rerender } = render(<WatchdogProbe chat={{ ...baseChat, phase: "idle" }} />);
    expect(screen.getByTestId("wait-sec").textContent).toBe("0");

    // 空闲 15 秒后才启动任务，不应直接跳出 15s 静默等待
    act(() => {
      vi.advanceTimersByTime(15_000);
    });
    rerender(<WatchdogProbe chat={{ ...baseChat, phase: "running" }} />);
    const afterStart = Number(screen.getByTestId("wait-sec").textContent);
    expect(afterStart).toBeGreaterThanOrEqual(0);
    expect(afterStart).toBe(0);

    // 推进 3 秒尚未达到静默阈值，不触发宿主重渲染（保持 0）
    act(() => {
      vi.advanceTimersByTime(3_000);
    });
    expect(Number(screen.getByTestId("wait-sec").textContent)).toBe(0);

    // 推进到 20 秒静默阈值后，一次性触发提示（返回 20）
    act(() => {
      vi.advanceTimersByTime(17_000);
    });
    expect(Number(screen.getByTestId("wait-sec").textContent)).toBe(20);
  });
});
