"""Agnes 生图 API 契约锁（R15 内置 agnes-image-2.0-flash）。

用户 2026-08 提供的端点契约：
    POST {base}/images/generations  body {model, prompt, size, return_base64:true}
    → {"created": ..., "data": [{"url": null, "b64_json": "...", "revised_prompt": null}]}

历史坑：两个技能脚本曾发 OpenAI 风格的 response_format/n 字段（该端点不认），
且用 ``"url" in first`` 判断下载分支——Agnes 正常响应里 url 是 **null**，
b64 缺失时会拿 None 去 requests.get 直接炸。这里把 wire 契约和两条解析路径都钉死。
"""

from __future__ import annotations

import base64
import importlib.util
import os
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
GEN_IMAGE = REPO / ".claude" / "skills" / "generate-image" / "scripts" / "generate_image.py"
SCHEMATIC_AI = REPO / ".claude" / "skills" / "scientific-schematics" / "scripts" / "generate_schematic_ai.py"

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-image-payload"


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class _FakeResponse:
    """requests.Response 的最小替身：200 + 固定 JSON。"""

    def __init__(self, payload: dict[str, Any]):
        self.status_code = 200
        self.headers: dict[str, str] = {}
        self._payload = payload
        self.text = ""

    def json(self) -> dict[str, Any]:
        return self._payload


def _agnes_response(b64: str | None = None, url: str | None = None) -> dict[str, Any]:
    return {
        "created": 1780000000,
        "data": [{"url": url, "b64_json": b64, "revised_prompt": None}],
    }


@pytest.fixture(autouse=True)
def _restore_environ():
    snapshot = dict(os.environ)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(snapshot)


@pytest.fixture()
def no_throttle(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("IMAGE_REQUEST_INTERVAL", "0")


# ---------------------------------------------------------------- generate_image.py
def test_default_model_is_standard_openai_image():
    """内置默认必须是标准 OpenAI 端点/模型，不绑定任何私有网关（RA-CORE-15）。"""
    mod = _load_module(GEN_IMAGE, "gen_image_contract")
    assert mod.DEFAULT_IMAGE_MODEL == "gpt-image-1"
    assert mod.DEFAULT_OPENAI_BASE_URL == "https://api.openai.com/v1"
    assert mod._is_images_api_model("gpt-image-1")
    assert mod._is_images_api_model("dall-e-3")
    assert not mod._is_images_api_model("gpt-4o-mini")
    assert "agnes" not in mod.DEFAULT_IMAGE_MODEL.lower()
    assert "agnes" not in mod.DEFAULT_OPENAI_BASE_URL.lower()


def test_images_api_payload_matches_agnes_contract(no_throttle, monkeypatch):
    mod = _load_module(GEN_IMAGE, "gen_image_contract2")
    captured: dict[str, Any] = {}

    def fake_post(url, headers=None, json=None, timeout=None):  # noqa: A002
        captured["url"] = url
        captured["headers"] = headers
        captured["payload"] = json
        return _FakeResponse(_agnes_response(b64=base64.b64encode(PNG_BYTES).decode()))

    import requests

    monkeypatch.setattr(requests, "post", fake_post)
    out = mod._generate_images_api(
        prompt="glass cube", model="agnes-image-2.0-flash",
        api_key="sk-test", base_url="https://apihub.agnes-ai.com/v1",
        scientific_mode=False,
    )

    assert captured["url"] == "https://apihub.agnes-ai.com/v1/images/generations"
    assert captured["headers"]["Authorization"] == "Bearer sk-test"
    # 契约字段：return_base64=true；不得再发旧版 response_format / n
    assert captured["payload"] == {
        "model": "agnes-image-2.0-flash",
        "prompt": "glass cube",
        "size": "1024x1024",
        "return_base64": True,
    }
    assert out == PNG_BYTES


def test_images_api_rejects_null_url_without_b64(no_throttle, monkeypatch):
    """url=null 且无 b64：必须报错，而不是拿 None 去 requests.get。"""
    mod = _load_module(GEN_IMAGE, "gen_image_contract3")

    def fake_post(url, headers=None, json=None, timeout=None):  # noqa: A002
        return _FakeResponse(_agnes_response(b64=None, url=None))

    import requests

    monkeypatch.setattr(requests, "post", fake_post)
    with pytest.raises(RuntimeError):
        mod._generate_images_api(
            prompt="x", model="agnes-image-2.0-flash",
            api_key="k", base_url="http://mock/v1", scientific_mode=False,
        )


# ------------------------------------------------- generate_schematic_ai.py
def test_schematic_defaults_and_payload(no_throttle, monkeypatch):
    monkeypatch.delenv("IMAGE_MODEL", raising=False)
    monkeypatch.delenv("IMAGE_REVIEW_MODEL", raising=False)
    mod = _load_module(SCHEMATIC_AI, "schematic_ai_contract")
    gen = mod.ScientificSchematicGenerator(api_key="sk-test")
    assert gen.image_model == "gpt-image-1"
    assert gen.review_model == "gpt-4o-mini"

    captured: dict[str, Any] = {}

    def fake_post(url, headers=None, json=None, timeout=None):  # noqa: A002
        captured["url"] = url
        captured["payload"] = json
        return _FakeResponse(_agnes_response(b64=base64.b64encode(PNG_BYTES).decode()))

    import requests

    monkeypatch.setattr(requests, "post", fake_post)
    out = gen._make_images_api_request(model="gpt-image-1", prompt="prism", size="1024x768")

    assert captured["url"].endswith("/images/generations")
    assert captured["payload"]["return_base64"] is True
    assert "response_format" not in captured["payload"]
    assert "n" not in captured["payload"]
    assert captured["payload"]["size"] == "1024x768"
    assert out == PNG_BYTES


# ------------------------------------------------- Batch 3.1 skill runtime
def test_generate_schematic_runs_ai_inprocess_without_subprocess(monkeypatch, tmp_path):
    schematic_wrapper = REPO / ".claude" / "skills" / "scientific-schematics" / "scripts" / "generate_schematic.py"
    shared_dir = REPO / ".claude" / "skills" / "_shared"
    if str(shared_dir) not in sys.path:
        sys.path.insert(0, str(shared_dir))
    import skill_runtime

    called: dict[str, Any] = {}

    def fake_run_inprocess(script_path, argv):
        called["script_path"] = Path(script_path)
        called["argv"] = list(argv)
        return 0

    def forbid_subprocess(*_a, **_kw):
        raise AssertionError("subprocess.run must not be called")

    monkeypatch.setattr(skill_runtime, "run_script_inprocess", fake_run_inprocess)
    import subprocess

    monkeypatch.setattr(subprocess, "run", forbid_subprocess)
    monkeypatch.setenv("IMAGE_API_KEY", "sk-test-schematic")
    out_png = tmp_path / "diag.png"
    monkeypatch.setattr(sys, "argv", ["generate_schematic.py", "flow", "-o", str(out_png)])

    mod = _load_module(schematic_wrapper, "generate_schematic_wrapper_test")
    with pytest.raises(SystemExit) as exc:
        mod.main()

    assert exc.value.code == 0
    assert called["script_path"].name == "generate_schematic_ai.py"
    assert "--api-key" in called["argv"]


def test_skill_runtime_loads_ra_config_dir_env(monkeypatch, tmp_path):
    shared_dir = REPO / ".claude" / "skills" / "_shared"
    if str(shared_dir) not in sys.path:
        sys.path.insert(0, str(shared_dir))
    import skill_runtime

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PARALLEL_API_KEY", raising=False)
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / ".env").write_text("PARALLEL_API_KEY=pk-from-global-env\n", encoding="utf-8")
    monkeypatch.setenv("RA_CONFIG_DIR", str(cfg))

    assert skill_runtime.load_skill_env(tmp_path / "sub" / "script.py") is True
    assert os.environ.get("PARALLEL_API_KEY") == "pk-from-global-env"


def test_parallel_web_uses_requests_without_openai(monkeypatch):
    parallel_script = REPO / ".claude" / "skills" / "parallel-web" / "scripts" / "parallel_web.py"
    monkeypatch.setenv("PARALLEL_API_KEY", "pk-direct-test")
    monkeypatch.setitem(sys.modules, "openai", None)

    captured: dict[str, Any] = {}

    class _Resp(_FakeResponse):
        def raise_for_status(self) -> None:
            return None

    def fake_post(url, headers=None, json=None, timeout=None):  # noqa: A002
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return _Resp({
            "choices": [{"message": {"content": "synthesized answer"}}],
            "basis": [{"field": "f", "citations": [{"url": "https://example.org", "title": "Ex"}], "confidence": "high"}],
        })

    import requests

    monkeypatch.setattr(requests, "post", fake_post)
    mod = _load_module(parallel_script, "parallel_web_no_openai_test")
    client = mod.ParallelChat()
    result = client.query("test query")

    assert result["success"] is True
    assert result["content"] == "synthesized answer"
    assert captured["url"] == "https://api.parallel.ai/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer pk-direct-test"
    assert len(result["sources"]) == 1


def test_parallel_web_cli_exits_nonzero_without_writing_dirty_output_and_falls_back_to_tavily(monkeypatch, tmp_path):
    import requests

    class _OkResp(_FakeResponse):
        def raise_for_status(self) -> None:
            return None

    parallel_script = REPO / ".claude" / "skills" / "parallel-web" / "scripts" / "parallel_web.py"
    monkeypatch.setenv("PARALLEL_API_KEY", "pk-bad")
    monkeypatch.setenv("TAVILY_API_KEY", "")

    def fail_402(url, headers=None, json=None, timeout=None):  # noqa: A002
        raise requests.HTTPError("402 Client Error: Payment Required")

    monkeypatch.setattr(requests, "post", fail_402)
    out_fail = tmp_path / "fail_out.md"
    monkeypatch.setattr(sys, "argv", ["parallel_web.py", "search", "curtain wall", "-o", str(out_fail)])
    mod = _load_module(parallel_script, "parallel_web_fail_test")
    assert mod.main() == 1
    assert not out_fail.exists()

    # Now with TAVILY_API_KEY set: 402 from Parallel falls back cleanly to Tavily.
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")

    def fake_post(url, headers=None, json=None, timeout=None):  # noqa: A002
        if "api.parallel.ai" in url:
            raise requests.HTTPError("402 Payment Required")
        assert "api.tavily.com/search" in url
        return _OkResp({
            "answer": "Tavily synthesized summary",
            "results": [{"title": "Glass Facade Review", "url": "https://example.org/p1", "content": "Details."}],
        })

    monkeypatch.setattr(requests, "post", fake_post)
    out_ok = tmp_path / "ok_out.md"
    monkeypatch.setattr(sys, "argv", ["parallel_web.py", "search", "curtain wall", "-o", str(out_ok)])
    mod2 = _load_module(parallel_script, "parallel_web_tavily_fallback_test")
    assert mod2.main() == 0
    assert out_ok.is_file()
    assert "Tavily synthesized summary" in out_ok.read_text(encoding="utf-8")


def test_research_lookup_falls_back_on_402_and_refuses_dirty_file_on_all_failure(monkeypatch, tmp_path):
    import requests

    lookup_script = REPO / ".claude" / "skills" / "research-lookup" / "scripts" / "research_lookup.py"
    monkeypatch.setenv("PARALLEL_API_KEY", "pk-402")
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    def fake_post(url, headers=None, json=None, timeout=None):  # noqa: A002
        raise requests.HTTPError("402 Payment Required")

    def fake_get(url, params=None, headers=None, timeout=None):
        if "semanticscholar.org" in url:
            class _Resp(_FakeResponse):
                def raise_for_status(self) -> None:
                    return None

            return _Resp({
                "data": [{
                    "title": "Automated Curtain Wall Crack Detection",
                    "year": 2024,
                    "venue": "Automation in Construction",
                    "citationCount": 42,
                    "externalIds": {"DOI": "10.1016/j.autcon.2024.100001"},
                    "authors": [{"name": "Alice Zhang"}],
                    "abstract": "Vision-based glass facade inspection.",
                }]
            })
        raise AssertionError(f"Unexpected GET {url}")

    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(requests, "get", fake_get)

    out_s2 = tmp_path / "s2_out.md"
    monkeypatch.setattr(sys, "argv", ["research_lookup.py", "glass facade inspection", "-o", str(out_s2)])
    mod = _load_module(lookup_script, "research_lookup_fallback_test")
    assert mod.main() == 0
    text = out_s2.read_text(encoding="utf-8")
    assert "Automated Curtain Wall Crack Detection" in text
    assert "10.1016/j.autcon.2024.100001" in text

    # Forced backend failing must return 1 and must NOT write output file.
    def fail_get(url, params=None, headers=None, timeout=None):
        raise requests.HTTPError("503 Service Unavailable")

    monkeypatch.setattr(requests, "get", fail_get)
    out_err = tmp_path / "err_out.md"
    monkeypatch.setattr(sys, "argv", ["research_lookup.py", "q", "--backend", "openalex", "-o", str(out_err)])
    mod2 = _load_module(lookup_script, "research_lookup_fail_test")
    assert mod2.main() == 1
    assert not out_err.exists()


def test_research_lookup_openalex_relevance_sort_fallback_logging_and_model_info(monkeypatch, tmp_path, capsys):
    import requests

    lookup_script = REPO / ".claude" / "skills" / "research-lookup" / "scripts" / "research_lookup.py"
    monkeypatch.setenv("PARALLEL_API_KEY", "pk-401")
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    seen_params: dict[str, Any] = {}

    def fake_post(url, headers=None, json=None, timeout=None):  # noqa: A002
        raise requests.HTTPError("401 Unauthorized")

    def fake_get(url, params=None, headers=None, timeout=None):
        if "semanticscholar.org" in url:
            raise requests.HTTPError("429 Too Many Requests")
        if "openalex.org" in url:
            seen_params.update(params or {})

            class _Resp(_FakeResponse):
                def raise_for_status(self) -> None:
                    return None

            return _Resp({
                "results": [{
                    "id": "https://openalex.org/W1",
                    "title": "Curtain Wall Inspection Review",
                    "publication_year": 2025,
                    "cited_by_count": 12,
                    "doi": "https://doi.org/10.1000/test",
                    "authorships": [{"author": {"display_name": "Bob Li"}}],
                }]
            })
        raise AssertionError(f"Unexpected GET {url}")

    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(requests, "get", fake_get)
    mod = _load_module(lookup_script, "research_lookup_openalex_test")
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    out_oa = tmp_path / "oa.md"
    monkeypatch.setattr(sys, "argv", ["research_lookup.py", "curtain wall inspection", "-o", str(out_oa)])
    assert mod.main() == 0
    assert "sort" not in seen_params
    err = capsys.readouterr().err
    assert "semantic_scholar failed (429" in err

    monkeypatch.setattr(sys, "argv", ["research_lookup.py", "--model-info"])
    assert mod.main() == 0
    info_out = capsys.readouterr().out
    assert "openalex" in info_out and "semantic_scholar" in info_out


def test_magpie_loopback_image_config_and_prefixed_model(monkeypatch):
    mod = _load_module(GEN_IMAGE, "gen_image_magpie_test")
    assert mod._is_images_api_model("openai/gpt-image-2")
    assert mod._is_images_api_model("openai/dall-e-3")
    assert not mod._is_images_api_model("google/gemini-2.5-flash-image-preview")

    monkeypatch.delenv("IMAGE_API_KEY", raising=False)
    monkeypatch.setenv("IMAGE_BASE_URL", "http://127.0.0.1:3425")
    monkeypatch.setenv("IMAGE_MODEL", "openai/gpt-image-2")
    api_key, base_url, model = mod.get_image_config()
    assert api_key == "magpie"
    assert base_url == "http://127.0.0.1:3425/v1"
    assert model == "openai/gpt-image-2"

    # Non-GPT Magpie drawer models (e.g. workbuddy/hunyuan-image-alpha) must also route to /images/generations
    assert mod._is_images_api_model("workbuddy/hunyuan-image-alpha")
    assert mod._is_images_api_model("qwen-image")
    schematic_mod = _load_module(SCHEMATIC_AI, "schematic_ai_magpie_test")
    assert schematic_mod.ScientificSchematicGenerator._is_images_api_model("workbuddy/hunyuan-image-alpha")
    assert not schematic_mod.ScientificSchematicGenerator._is_images_api_model("google/gemini-2.5-flash-image-preview")
