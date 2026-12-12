// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PdfReaderDrawer } from "@/components/sources/PdfReaderDrawer";
import { emptyChat } from "@/lib/protocolChat";
import { useChatStore } from "@/stores/chatStore";
import { useSessionStore } from "@/stores/sessionStore";
import { useToastStore } from "@/stores/toastStore";
import { AnalysisRunsView } from "@/views/AnalysisRunsView";
import { ArtifactReviewView } from "@/views/ArtifactReviewView";
import { ChatView } from "@/views/ChatView";
import { SettingsView } from "@/views/SettingsView";

const wsMocks = vi.hoisted(() => ({
  wsConnect: vi.fn(),
  wsConnected: vi.fn(),
  wsSend: vi.fn(),
  wsClose: vi.fn(),
}));

vi.mock("@/lib/ws", () => wsMocks);

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Wave 3.1 前端断链修复回归测试", () => {
  const realFetch = globalThis.fetch;
  const origCreateObjectURL = URL.createObjectURL;
  const origRevokeObjectURL = URL.revokeObjectURL;

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    useToastStore.setState({ toasts: [] });
    useSessionStore.setState({ drafts: {}, anchors: {} });
    useChatStore.getState().newSession();
    useChatStore.setState({ sessions: [], draftSyncTick: 0 });
    URL.createObjectURL = vi.fn(() => "blob:wave3-mock");
    URL.revokeObjectURL = vi.fn();
  });

  afterEach(() => {
    cleanup();
    globalThis.fetch = realFetch;
    URL.createObjectURL = origCreateObjectURL;
    URL.revokeObjectURL = origRevokeObjectURL;
  });

  it("SettingsView 拉取生图模型传 image_base_url 与 image_api_key（不传 llm_*）", async () => {
    const postBodies: Array<Record<string, unknown>> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.startsWith("/api/settings/magpie/probe")) {
        return jsonResp({ ok: false, reachable: false, models: [], image_models: [] });
      }
      if (url === "/api/settings/models" && init?.method === "POST") {
        const body = JSON.parse(String(init.body || "{}")) as Record<string, unknown>;
        postBodies.push(body);
        return jsonResp({
          ok: true,
          models: ["gpt-image-1"],
          image_models: ["gpt-image-1"],
          count: 1,
        });
      }
      if (url === "/api/settings") {
        return jsonResp({
          configured: true,
          llm_provider: "openai",
          llm_model: "gpt-4o",
          llm_base_url: "https://api.openai.com/v1",
          image_base_url: "https://img.example.com/v1",
          image_api_key_masked: "sk-i***12",
        });
      }
      if (url === "/api/status") return jsonResp({ model: "gpt-4o", model_profiles: {} });
      return jsonResp({});
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <SettingsView />
      </MemoryRouter>,
    );

    await screen.findByLabelText("服务商预设");
    fireEvent.change(screen.getByLabelText("生图接口 API Key"), {
      target: { value: "sk-img-key-999" },
    });
    fireEvent.click(screen.getByTestId("fetch-image-models-btn"));

    await waitFor(() => expect(postBodies).toHaveLength(1));
    expect(postBodies[0]).toEqual({
      target: "image",
      image_base_url: "https://img.example.com/v1",
      image_api_key: "sk-img-key-999",
    });
    expect(postBodies[0].llm_base_url).toBeUndefined();
    expect(postBodies[0].llm_api_key).toBeUndefined();
  });

  it("PdfReaderDrawer 引用到对话立即同步常驻 ChatView 输入框", async () => {
    useChatStore.setState({
      chat: { ...emptyChat(), sessionId: "sess-pdf-1" },
    });
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/settings") return jsonResp({ configured: true, llm_model: "gpt-4o" });
      if (url === "/api/workspace") return jsonResp({ root: "D:/ws", name: "ws", output_folder: null, has_git: false });
      if (url === "/api/status") return jsonResp({ model: "gpt-4o", model_profiles: {} });
      if (url.startsWith("/api/sources/src-1/pages/3")) {
        return jsonResp({
          source_id: "src-1",
          page: 3,
          total_pages: 5,
          text: "Page 3 shows 94.7% accuracy.",
        });
      }
      return jsonResp([]);
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter initialEntries={["/chat/sess-pdf-1"]}>
        <ChatView active={false} />
        <PdfReaderDrawer
          open
          sourceId="src-1"
          sourceName="paper.pdf"
          initialPage={3}
          onClose={() => {}}
        />
      </MemoryRouter>,
    );

    await screen.findByText("Page 3 shows 94.7% accuracy.");
    fireEvent.click(screen.getByRole("button", { name: "引用到对话" }));

    const input = await screen.findByPlaceholderText(/输入消息，与助手讨论/);
    await waitFor(() => {
      expect((input as HTMLTextAreaElement).value).toContain("@[source:paper.pdf#p3]");
      expect((input as HTMLTextAreaElement).value).toContain("Page 3 shows 94.7% accuracy.");
    });
  });

  it("chatStore.openSession 运行态自动发送 attach，ra:workspace-switched 清空并重载会话", async () => {
    let capturedOnMsg: ((msg: Record<string, unknown>) => void) | undefined;
    wsMocks.wsConnected.mockReturnValue(false);
    wsMocks.wsSend.mockReturnValue(true);
    wsMocks.wsConnect.mockImplementation(
      (opts: {
        onStatus?: (s: string) => void;
        onMessage?: (m: Record<string, unknown>) => void;
      }) => {
        capturedOnMsg = opts.onMessage;
        opts.onStatus?.("open");
      },
    );

    // 1) REST returns running status -> openSession passes attachAfter=0 and sends attach immediately
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/chat/sessions/s-run") {
        return jsonResp({
          id: "s-run",
          status: "running",
          messages: [{ role: "user", content: "跑实验" }],
        });
      }
      if (url === "/api/chat/sessions/s-connected-run") {
        return jsonResp({
          id: "s-connected-run",
          messages: [{ role: "user", content: "刷新恢复" }],
        });
      }
      if (url === "/api/chat/sessions") {
        return jsonResp([{ id: "s-new-ws", title: "新项目会话", last_message: "", turns: 1, created_at: 1, updated_at: 1 }]);
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    await useChatStore.getState().openSession("s-run");
    expect(useChatStore.getState().chat.phase).toBe("running");
    expect(wsMocks.wsSend).toHaveBeenCalledWith({ action: "attach", after: 0 }, "chat");

    // 2) REST has no status, but WS connected frame reports status="running" -> auto attach
    wsMocks.wsSend.mockClear();
    await useChatStore.getState().openSession("s-connected-run");
    expect(wsMocks.wsSend).not.toHaveBeenCalledWith(
      expect.objectContaining({ action: "attach" }),
      "chat",
    );
    capturedOnMsg?.({ type: "connected", session_id: "s-connected-run", status: "running" });
    expect(useChatStore.getState().chat.phase).toBe("running");
    expect(wsMocks.wsSend).toHaveBeenCalledWith({ action: "attach", after: 0 }, "chat");

    // 3) Workspace switch clears current session and reloads new workspace sessions
    window.dispatchEvent(new CustomEvent("ra:workspace-switched"));
    expect(useChatStore.getState().chat.sessionId).toBeNull();
    expect(useChatStore.getState().chat.items).toEqual([]);
    expect(wsMocks.wsClose).toHaveBeenCalledWith("chat");
    await waitFor(() => {
      expect(useChatStore.getState().sessions.map((s) => s.id)).toEqual(["s-new-ws"]);
    });
  });

  it("ArtifactReviewView 渲染 .docx Markdown 预览并如实提示 dispatched=false", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/artifacts/reviews") {
        return jsonResp([
          {
            id: "rev-docx",
            artifact_path: "writing_outputs/run-1/final/manuscript.docx",
            status: "pending",
            version: 1,
            comment: "",
            updated_at: 1000,
          },
        ]);
      }
      if (url === "/api/artifacts/reviews/rev-docx") {
        return jsonResp({
          review: {
            id: "rev-docx",
            artifact_path: "writing_outputs/run-1/final/manuscript.docx",
            status: "pending",
            version: 1,
            comment: "",
            updated_at: 1000,
          },
          provenance: [],
          quality_items: [],
        });
      }
      if (url === "/api/artifacts/reviews/rev-docx/preview") {
        return jsonResp({
          kind: "markdown",
          path: "writing_outputs/run-1/final/manuscript.docx",
          content: "# Word 交付标题\n\n这是来自 docx 的正文预览。",
          truncated: false,
          size: 2048,
        });
      }
      if (url === "/api/artifacts/reviews/rev-docx/diff") {
        return jsonResp({ changes: [] });
      }
      if (url === "/api/artifacts/reviews/rev-docx/request-changes" && init?.method === "POST") {
        return jsonResp({
          dispatched: false,
          task_id: null,
          reason: "后台任务中心未装配",
        });
      }
      return jsonResp({});
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <ArtifactReviewView />
      </MemoryRouter>,
    );

    await screen.findByText("Word 交付标题");
    expect(screen.getByText("这是来自 docx 的正文预览。")).toBeTruthy();
    expect(screen.queryByText("无法预览此文件类型")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "要求 Agent 修改" }));
    await waitFor(() => {
      const toasts = useToastStore.getState().toasts;
      expect(toasts.some((t) => t.kind === "error" && t.message.includes("后台任务中心未装配"))).toBe(true);
      expect(toasts.some((t) => t.kind === "success")).toBe(false);
    });
  });

  it("AnalysisRunsView 展示 stdout/stderr 并支持停止运行中任务", async () => {
    const postCalls: string[] = [];
    let currentStatus = "running";
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/analysis/runs") {
        return jsonResp([
          {
            id: "run-stop-1",
            status: currentStatus,
            script_path: "scripts/train.py",
            inputs: {},
            parameters: { lr: 0.01 },
            environment: {},
            outputs: {},
            stdout_preview: "epoch 1 loss=0.42",
            stderr_preview: "WARN: low batch size",
            exit_code: currentStatus === "cancelled" ? -1 : null,
            started_at: 1,
          },
        ]);
      }
      if (url === "/api/analysis/runs/run-stop-1/stop" && init?.method === "POST") {
        postCalls.push(url);
        currentStatus = "cancelled";
        return jsonResp({ ok: true, status: "cancelled" });
      }
      if (url === "/api/research/claims") return jsonResp([]);
      if (url === "/api/analysis/runs/matrix") return jsonResp({ runs: [], parameter_keys: [], metric_keys: [] });
      return jsonResp({});
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <AnalysisRunsView />
      </MemoryRouter>,
    );

    await screen.findByText("epoch 1 loss=0.42");
    expect(screen.getByText("WARN: low batch size")).toBeTruthy();

    const stopBtn = screen.getByRole("button", { name: "停止运行" });
    fireEvent.click(stopBtn);
    await waitFor(() => {
      expect(postCalls).toEqual(["/api/analysis/runs/run-stop-1/stop"]);
    });
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "停止运行" })).toBeNull();
    });
  });
});
