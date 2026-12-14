// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SettingsView } from "@/views/SettingsView";

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("SettingsView · Magpie 网关自动探测、主模型与生图模型拉取", () => {
  const realFetch = globalThis.fetch;

  beforeEach(() => {
    localStorage.clear();
  });

  afterEach(() => {
    cleanup();
    globalThis.fetch = realFetch;
  });

  it("检测到本机 Magpie 在线时展示横幅并支持一键接入主模型与生图模型", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/settings/magpie/probe")) {
        return jsonResp({
          ok: true,
          reachable: true,
          base_url: "http://127.0.0.1:3425/v1",
          models: ["claude-sonnet-4-6", "gpt-5.2", "gpt-image-1"],
          image_models: ["gpt-image-1"],
          count: 3,
        });
      }
      if (url === "/api/settings") {
        return jsonResp({
          configured: false,
          llm_provider: "",
          llm_model: "",
          llm_base_url: "",
          llm_api_key_masked: "",
        });
      }
      if (url === "/api/status") return jsonResp({ model: "", model_profiles: {} });
      return jsonResp({});
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <SettingsView />
      </MemoryRouter>,
    );

    const banner = await screen.findByTestId("magpie-autodetect-banner");
    expect(banner.textContent).toContain("3 个对话模型");
    expect(banner.textContent).toContain("1 个生图模型");

    fireEvent.click(screen.getByTestId("magpie-oneclick-btn"));

    const presetSelect = screen.getByLabelText("服务商预设") as HTMLSelectElement;
    expect(presetSelect.value).toBe("magpie");
    expect((screen.getByLabelText("接口地址（Base URL）") as HTMLInputElement).value).toBe(
      "http://127.0.0.1:3425/v1",
    );
    expect((screen.getByLabelText("模型名称") as HTMLInputElement).value).toBe("claude-sonnet-4-6");
    expect((screen.getByLabelText("生图接口地址") as HTMLInputElement).value).toBe(
      "http://127.0.0.1:3425/v1",
    );
    expect((screen.getByLabelText("生图模型名称") as HTMLInputElement).value).toBe("gpt-image-1");
  });

  it("本机 Magpie 离线时不展示自动探测横幅，但仍可点击「从 Magpie 拉取生图模型」", async () => {
    const postCalls: Array<{ url: string; body: Record<string, unknown> }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.startsWith("/api/settings/magpie/probe")) {
        return jsonResp({ ok: false, reachable: false, models: [], image_models: [] });
      }
      if (url === "/api/settings/models" && init?.method === "POST") {
        const body = JSON.parse(String(init.body || "{}")) as Record<string, unknown>;
        postCalls.push({ url, body });
        return jsonResp({
          ok: true,
          models: ["claude-sonnet-4-6", "workbuddy/hunyuan-image-alpha"],
          image_models: ["workbuddy/hunyuan-image-alpha"],
          count: 2,
        });
      }
      if (url === "/api/settings") {
        return jsonResp({
          configured: true,
          llm_provider: "openai",
          llm_model: "gpt-4o",
          llm_base_url: "https://api.openai.com/v1",
          llm_api_key_masked: "sk-1***9",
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
    expect(screen.queryByTestId("magpie-autodetect-banner")).toBeNull();

    fireEvent.click(screen.getByTestId("use-magpie-image-btn"));

    await waitFor(() => {
      expect(postCalls).toHaveLength(1);
    });
    expect(postCalls[0].body.image_base_url).toBe("http://127.0.0.1:3425/v1");
    expect(postCalls[0].body.image_api_key).toBe("magpie");
    expect(postCalls[0].body.llm_base_url).toBeUndefined();
    expect(postCalls[0].body.llm_api_key).toBeUndefined();
    expect(postCalls[0].body.target).toBe("image");

    const picker = await screen.findByTestId("image-models-picker");
    expect(picker.textContent).toContain("workbuddy/hunyuan-image-alpha");
  });

  it("从 Magpie 切到自定义或 DeepSeek 预设时会清理残留协议与占位密钥，且 DeepSeek 默认模型为 deepseek-flash", async () => {
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/settings/magpie/probe")) {
        return jsonResp({
          ok: true,
          reachable: true,
          base_url: "http://127.0.0.1:3425/v1",
          models: ["claude-sonnet-4-6"],
          image_models: [],
          count: 1,
        });
      }
      if (url === "/api/settings") {
        return jsonResp({
          configured: false,
          llm_provider: "",
          llm_model: "",
          llm_base_url: "",
          llm_api_key_masked: "",
        });
      }
      if (url === "/api/status") return jsonResp({ model: "", model_profiles: {} });
      return jsonResp({});
    }) as typeof globalThis.fetch;

    render(
      <MemoryRouter>
        <SettingsView />
      </MemoryRouter>,
    );

    await screen.findByTestId("magpie-autodetect-banner");
    fireEvent.click(screen.getByTestId("magpie-oneclick-btn"));

    const presetSelect = screen.getByLabelText("服务商预设") as HTMLSelectElement;
    const providerSelect = screen.getByLabelText("协议类型") as HTMLSelectElement;
    const baseInput = screen.getByLabelText("接口地址（Base URL）") as HTMLInputElement;
    const modelInput = screen.getByLabelText("模型名称") as HTMLInputElement;
    const keyInput = screen.getByLabelText("API Key") as HTMLInputElement;

    expect(providerSelect.value).toBe("magpie");
    expect(keyInput.value).toBe("magpie");

    // 切到 DeepSeek 预设：默认模型为 deepseek-flash，且清除 magpie 占位密钥
    fireEvent.change(presetSelect, { target: { value: "deepseek" } });
    expect(baseInput.value).toBe("https://api.deepseek.com");
    expect(modelInput.value).toBe("deepseek-flash");
    expect(providerSelect.value).toBe("openai");
    expect(keyInput.value).toBe("");

    // 再切到自定义：协议类型重置为自动识别 ("")
    fireEvent.change(presetSelect, { target: { value: "custom" } });
    expect(providerSelect.value).toBe("");

    // 从 Magpie 一键接入后直接手动改 Base URL 为远程地址：自动切回 custom 并清除 magpie 协议与占位密钥
    fireEvent.click(screen.getByTestId("magpie-oneclick-btn"));
    expect(providerSelect.value).toBe("magpie");
    expect(keyInput.value).toBe("magpie");

    fireEvent.change(baseInput, { target: { value: "https://relay.example.com/api/v3" } });
    expect(presetSelect.value).toBe("custom");
    expect(providerSelect.value).toBe("");
    expect(keyInput.value).toBe("");
  });
});
