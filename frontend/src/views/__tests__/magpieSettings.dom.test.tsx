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
});
