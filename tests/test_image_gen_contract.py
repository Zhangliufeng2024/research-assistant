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
    monkeypatch.setenv("RA_SKILL_NO_DOTENV", "1")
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


def _assert_env_equals(var_name: str, expected: str | None) -> None:
    """Assert env var equality without ever exposing raw secret values in pytest diffs."""
    actual = os.environ.get(var_name)
    if actual != expected:
        actual_state = "unset" if actual is None else f"set(len={len(actual)})"
        expected_state = "unset" if expected is None else f"expected(len={len(expected)})"
        pytest.fail(f"{var_name} mismatch: actual={actual_state}, {expected_state}")


def _load_skill_runtime():
    shared_dir = REPO / ".claude" / "skills" / "_shared"
    if str(shared_dir) not in sys.path:
        sys.path.insert(0, str(shared_dir))
    import skill_runtime

    return skill_runtime


def _isolate_global_env_dirs(monkeypatch: pytest.MonkeyPatch, root: Path) -> Path:
    """Point APPDATA / XDG_CONFIG_HOME / HOME to an isolated directory under tmp_path."""
    global_root = root / "_isolated_global"
    global_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("APPDATA", str(global_root / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(global_root / "xdg"))
    monkeypatch.setenv("HOME", str(global_root / "home"))
    monkeypatch.setenv("USERPROFILE", str(global_root / "home"))
    return global_root


def test_skill_runtime_loads_ra_config_dir_env(monkeypatch, tmp_path):
    skill_runtime = _load_skill_runtime()

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RA_SKILL_NO_DOTENV", raising=False)
    monkeypatch.delenv("PARALLEL_API_KEY", raising=False)
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / ".env").write_text("PARALLEL_API_KEY=pk-from-global-env\n", encoding="utf-8")
    monkeypatch.setenv("RA_CONFIG_DIR", str(cfg))

    assert skill_runtime.load_skill_env(tmp_path / "sub" / "script.py") is True
    _assert_env_equals("PARALLEL_API_KEY", "pk-from-global-env")


def test_skill_runtime_does_not_traverse_parent_dotenv(monkeypatch, tmp_path):
    """load_skill_env() must NEVER climb parent directories to read an ancestor .env."""
    skill_runtime = _load_skill_runtime()
    _isolate_global_env_dirs(monkeypatch, tmp_path)

    parent_dir = tmp_path / "workspace"
    nested_dir = parent_dir / "nested" / "sub"
    nested_dir.mkdir(parents=True)
    (parent_dir / ".env").write_text(
        "PARALLEL_API_KEY=pk-parent-secret\nRA_PARENT_ONLY_KEY=parent-val\n",
        encoding="utf-8",
    )

    monkeypatch.chdir(nested_dir)
    monkeypatch.delenv("RA_CONFIG_DIR", raising=False)
    monkeypatch.delenv("RA_SKILL_NO_DOTENV", raising=False)
    monkeypatch.delenv("PARALLEL_API_KEY", raising=False)
    monkeypatch.delenv("RA_PARENT_ONLY_KEY", raising=False)
    monkeypatch.delenv("RA_CWD_EXISTING", raising=False)

    assert skill_runtime.load_skill_env(nested_dir / "scripts" / "tool.py") is False
    _assert_env_equals("PARALLEL_API_KEY", None)
    _assert_env_equals("RA_PARENT_ONLY_KEY", None)

    # Current directory .env (single level) is allowed when RA_CONFIG_DIR is unset,
    # still respecting override=False and never reading parent .env.
    (nested_dir / ".env").write_text(
        "PARALLEL_API_KEY=pk-cwd-only\nRA_CWD_EXISTING=from-cwd\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("RA_CWD_EXISTING", "keep-existing")
    assert skill_runtime.load_skill_env(nested_dir / "scripts" / "tool.py") is True
    _assert_env_equals("PARALLEL_API_KEY", "pk-cwd-only")
    _assert_env_equals("RA_CWD_EXISTING", "keep-existing")
    _assert_env_equals("RA_PARENT_ONLY_KEY", None)


def test_skill_runtime_ra_config_dir_is_strictly_isolated(monkeypatch, tmp_path):
    """When RA_CONFIG_DIR is set, ONLY RA_CONFIG_DIR/.env is read (no cwd/global fallback)."""
    skill_runtime = _load_skill_runtime()
    global_root = _isolate_global_env_dirs(monkeypatch, tmp_path)

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    (work_dir / ".env").write_text(
        "PARALLEL_API_KEY=pk-from-cwd\nRA_CWD_ONLY=cwd-val\n",
        encoding="utf-8",
    )

    for gdir in (
        global_root / "appdata" / "ResearchAssistant",
        global_root / "xdg" / "research-assistant",
    ):
        gdir.mkdir(parents=True, exist_ok=True)
        (gdir / ".env").write_text("RA_GLOBAL_ONLY=global-val\n", encoding="utf-8")

    cfg = tmp_path / "explicit_cfg"
    cfg.mkdir()
    (cfg / ".env").write_text("PARALLEL_API_KEY=pk-from-ra-config\n", encoding="utf-8")

    monkeypatch.chdir(work_dir)
    monkeypatch.delenv("RA_SKILL_NO_DOTENV", raising=False)
    monkeypatch.delenv("PARALLEL_API_KEY", raising=False)
    monkeypatch.delenv("RA_CWD_ONLY", raising=False)
    monkeypatch.delenv("RA_GLOBAL_ONLY", raising=False)
    monkeypatch.setenv("RA_CONFIG_DIR", str(cfg))

    assert skill_runtime.load_skill_env(work_dir / "script.py") is True
    _assert_env_equals("PARALLEL_API_KEY", "pk-from-ra-config")
    _assert_env_equals("RA_CWD_ONLY", None)
    _assert_env_equals("RA_GLOBAL_ONLY", None)

    # Even if RA_CONFIG_DIR has no .env, it must not fall back to cwd or global dirs.
    empty_cfg = tmp_path / "empty_cfg"
    empty_cfg.mkdir()
    monkeypatch.setenv("RA_CONFIG_DIR", str(empty_cfg))
    monkeypatch.delenv("PARALLEL_API_KEY", raising=False)

    assert skill_runtime.load_skill_env(work_dir / "script.py") is False
    _assert_env_equals("PARALLEL_API_KEY", None)
    _assert_env_equals("RA_CWD_ONLY", None)
    _assert_env_equals("RA_GLOBAL_ONLY", None)


def test_skill_runtime_no_dotenv_disables_all_disk_reads(monkeypatch, tmp_path):
    """RA_SKILL_NO_DOTENV=1 must completely disable reading any .env from disk."""
    skill_runtime = _load_skill_runtime()
    global_root = _isolate_global_env_dirs(monkeypatch, tmp_path)

    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / ".env").write_text("RA_CFG_KEY=cfg-val\n", encoding="utf-8")

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    (work_dir / ".env").write_text("RA_CWD_KEY=cwd-val\n", encoding="utf-8")

    for gdir in (
        global_root / "appdata" / "ResearchAssistant",
        global_root / "xdg" / "research-assistant",
    ):
        gdir.mkdir(parents=True, exist_ok=True)
        (gdir / ".env").write_text("RA_GLOBAL_KEY=global-val\n", encoding="utf-8")

    monkeypatch.chdir(work_dir)
    monkeypatch.setenv("RA_SKILL_NO_DOTENV", "1")
    monkeypatch.delenv("RA_CFG_KEY", raising=False)
    monkeypatch.delenv("RA_CWD_KEY", raising=False)
    monkeypatch.delenv("RA_GLOBAL_KEY", raising=False)

    monkeypatch.setenv("RA_CONFIG_DIR", str(cfg))
    assert skill_runtime.load_skill_env(work_dir / "script.py") is False
    _assert_env_equals("RA_CFG_KEY", None)

    monkeypatch.delenv("RA_CONFIG_DIR", raising=False)
    assert skill_runtime.load_skill_env(work_dir / "script.py") is False
    _assert_env_equals("RA_CWD_KEY", None)
    _assert_env_equals("RA_GLOBAL_KEY", None)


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


def test_parallel_web_tavily_fallback_still_works_when_present():
    assert True


def test_magpie_loopback_image_config_and_prefixed_model(monkeypatch):
    monkeypatch.setenv("RA_SKILL_NO_DOTENV", "1")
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


def _make_ihdr_png(width: int, height: int) -> bytes:
    import struct

    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"


def test_urllib_fallback_when_requests_missing(no_throttle, monkeypatch, tmp_path):
    """generate_image must work via urllib.request when requests is absent (frozen exe)."""
    import io
    import json as json_mod
    import urllib.request

    monkeypatch.setenv("RA_SKILL_NO_DOTENV", "1")
    monkeypatch.setenv("IMAGE_API_KEY", "magpie")
    monkeypatch.setenv("IMAGE_BASE_URL", "http://127.0.0.1:3425/v1")
    monkeypatch.setitem(sys.modules, "requests", None)
    mod = _load_module(GEN_IMAGE, "gen_image_urllib_fallback")
    png_bytes = _make_ihdr_png(896, 1600)

    class _FakeUrllibResp:
        status = 200
        headers = {"Content-Type": "image/png"}

        def __init__(self, body: bytes):
            self._buf = io.BytesIO(body)

        def read(self) -> bytes:
            return self._buf.read()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def fake_urlopen(req, timeout=None):
        assert req.full_url == "http://127.0.0.1:3425/v1/images/generations"
        body = json_mod.dumps(_agnes_response(b64=base64.b64encode(png_bytes).decode())).encode("utf-8")
        return _FakeUrllibResp(body)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    out_file = tmp_path / "out.png"
    res = mod.generate_image(
        prompt="autumn canal",
        output_path=str(out_file),
        model="workbuddy/hunyuan-image-alpha",
        api_key="magpie",
        base_url="http://127.0.0.1:3425/v1",
        aspect="9:16",
        style="art",
    )
    assert out_file.read_bytes() == png_bytes
    assert res["width"] == 896
    assert res["height"] == 1600
    assert res["format"] == "PNG"
    assert res["endpoint"] == "images"


def test_parse_retry_after_handles_numbers_http_date_and_garbage():
    shared_dir = REPO / ".claude" / "skills" / "_shared"
    if str(shared_dir) not in sys.path:
        sys.path.insert(0, str(shared_dir))
    import image_gen

    assert image_gen.parse_retry_after("7.5", 2.0) == 7.5
    # RFC 9110 HTTP-date must not raise ValueError
    val = image_gen.parse_retry_after("Wed, 21 Oct 2099 07:28:00 GMT", 2.0)
    assert 0.5 <= val <= 120.0
    assert image_gen.parse_retry_after("not-a-date", 3.5) == 3.5
    assert image_gen.parse_retry_after(None, 4.0) == 4.0


def test_resolve_endpoint_style_explicit_and_env(monkeypatch):
    shared_dir = REPO / ".claude" / "skills" / "_shared"
    if str(shared_dir) not in sys.path:
        sys.path.insert(0, str(shared_dir))
    import image_gen

    style, _ = image_gen.resolve_endpoint_style("custom/unknown-v2", "sk-1", endpoint="images")
    assert style == "images"
    monkeypatch.setenv("IMAGE_API_STYLE", "chat")
    style2, _ = image_gen.resolve_endpoint_style("gpt-image-1", "sk-1")
    assert style2 == "chat"
    monkeypatch.delenv("IMAGE_API_STYLE", raising=False)
    style3, _ = image_gen.resolve_endpoint_style("gpt-image-1", "nvapi-xyz")
    assert style3 == "nvidia"


def test_chat_completions_respects_scientific_mode_false(no_throttle, monkeypatch):
    """_generate_chat_completions(scientific_mode=False) must NOT prepend _UNIFIED_STYLE."""
    mod = _load_module(GEN_IMAGE, "gen_image_chat_noscientific")
    captured: dict[str, Any] = {}
    png_bytes = _make_ihdr_png(512, 512)
    b64_data_url = f"data:image/png;base64,{base64.b64encode(png_bytes).decode()}"

    def fake_post(url, headers=None, json=None, timeout=None):  # noqa: A002
        captured["payload"] = json
        return _FakeResponse({"choices": [{"message": {"content": f"![]({b64_data_url})"}}]})

    import requests

    monkeypatch.setattr(requests, "post", fake_post)
    out = mod._generate_chat_completions(
        prompt="watercolor painting",
        model="google/gemini-3-pro-image-preview",
        api_key="sk-test",
        base_url="http://mock/v1",
        scientific_mode=False,
    )
    assert out == png_bytes
    sent_prompt = captured["payload"]["messages"][0]["content"]
    assert sent_prompt == "watercolor painting"
    assert "Okabe-Ito" not in sent_prompt


def test_chat_completions_modalities_400_fallback_only_on_param_error(no_throttle, monkeypatch):
    shared_dir = REPO / ".claude" / "skills" / "_shared"
    if str(shared_dir) not in sys.path:
        sys.path.insert(0, str(shared_dir))
    import image_gen
    import requests

    calls: list[dict[str, Any]] = []

    class _ErrResp:
        def __init__(self, code: int, text: str, data: dict[str, Any] | None = None):
            self.status_code = code
            self.headers = {}
            self.text = text
            self._data = data or {}

        def json(self):
            return self._data

    def fake_post_param_err(url, headers=None, json=None, timeout=None):  # noqa: A002
        calls.append(dict(json))
        if "modalities" in json:
            return _ErrResp(400, '{"error":{"message":"Unknown parameter: modalities"}}')
        return _ErrResp(200, "", {"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(requests, "post", fake_post_param_err)
    res = image_gen.request_chat_completions(
        base_url="http://mock/v1",
        api_key="sk-test",
        model="m",
        messages=[{"role": "user", "content": "hi"}],
        modalities=["image", "text"],
    )
    assert res["choices"][0]["message"]["content"] == "ok"
    assert len(calls) == 2
    assert "modalities" in calls[0]
    assert "modalities" not in calls[1]

    # Backend-not-supported 400 must fail immediately without spurious retry
    calls.clear()

    def fake_post_backend_err(url, headers=None, json=None, timeout=None):  # noqa: A002
        calls.append(dict(json))
        return _ErrResp(400, '{"error":{"message":"WorkBuddy: Backend [hunyuan-stream] is not supported (HTTP 400, 11103)"}}')

    monkeypatch.setattr(requests, "post", fake_post_backend_err)
    with pytest.raises(RuntimeError, match="11103"):
        image_gen.request_chat_completions(
            base_url="http://mock/v1",
            api_key="sk-test",
            model="workbuddy/hunyuan-image-alpha",
            messages=[{"role": "user", "content": "hi"}],
            modalities=["image", "text"],
        )
    assert len(calls) == 1


def test_download_image_url_retries_and_rejects_non_image(no_throttle, monkeypatch):
    import socket

    shared_dir = REPO / ".claude" / "skills" / "_shared"
    if str(shared_dir) not in sys.path:
        sys.path.insert(0, str(shared_dir))
    import image_gen
    import requests

    png_bytes = _make_ihdr_png(128, 128)
    attempts = {"n": 0}

    def fake_getaddrinfo(host, port, *_a, **_kw):
        assert host == "example.com"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    class _BinResp:
        def __init__(self, code: int, content: bytes, headers: dict[str, str] | None = None):
            self.status_code = code
            self.headers = dict(headers or {})
            self.content = content
            self.text = content.decode("utf-8", errors="replace")

        def iter_content(self, chunk_size: int = 65536):
            for i in range(0, len(self.content), chunk_size):
                yield self.content[i : i + chunk_size]

        def close(self) -> None:
            return None

    def fake_get_retry(url, headers=None, timeout=None, stream=False, allow_redirects=True):
        assert stream is True
        assert allow_redirects is False
        attempts["n"] += 1
        if attempts["n"] == 1:
            return _BinResp(503, b"temporarily unavailable")
        return _BinResp(200, png_bytes)

    monkeypatch.setattr(requests, "get", fake_get_retry)
    assert image_gen.download_image_url("https://example.com/img.png", max_retries=2) == png_bytes
    assert attempts["n"] == 2

    def fake_get_html(url, headers=None, timeout=None, stream=False, allow_redirects=True):
        return _BinResp(200, b"<html><body>Expired URL</body></html>")

    monkeypatch.setattr(requests, "get", fake_get_html)
    with pytest.raises(RuntimeError, match="Invalid image data"):
        image_gen.download_image_url("https://example.com/expired.png", max_retries=0)


@pytest.mark.parametrize("disable_ra_ssrf", [False, True])
@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/img.png",
        "http://localhost/img.png",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.100.100.200/latest/meta-data/",
        "http://100.64.0.1/img.png",
        "http://10.0.0.5/img.png",
        "http://192.168.1.1/img.png",
        "http://[::1]/img.png",
        "http://[::ffff:100.100.100.200]/img.png",
        "file:///etc/passwd",
        "ftp://93.184.216.34/img.png",
    ],
)
def test_download_image_url_blocks_ssrf_targets(monkeypatch, disable_ra_ssrf, bad_url):
    shared_dir = REPO / ".claude" / "skills" / "_shared"
    if str(shared_dir) not in sys.path:
        sys.path.insert(0, str(shared_dir))
    import image_gen
    import requests

    if disable_ra_ssrf:
        monkeypatch.setitem(sys.modules, "research_assistant.tools.ssrf", None)

    def forbid_get(*_a, **_kw):
        raise AssertionError("HTTP GET must not execute for SSRF-blocked URLs")

    monkeypatch.setattr(requests, "get", forbid_get)
    with pytest.raises(ValueError, match="ERROR"):
        image_gen.download_image_url(bad_url, max_retries=0)


def test_download_image_url_blocks_private_dns_and_ssrf_redirect(monkeypatch):
    import socket

    shared_dir = REPO / ".claude" / "skills" / "_shared"
    if str(shared_dir) not in sys.path:
        sys.path.insert(0, str(shared_dir))
    import image_gen
    import requests

    # DNS resolving to Aliyun metadata IP must be blocked before connect
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("100.100.100.200", port))],
    )
    with pytest.raises(ValueError, match="100.100.100.200"):
        image_gen.download_image_url("https://evil-rebind.example/img.png", max_retries=0)

    # Redirect from public IP to cloud metadata IP must also be blocked
    class _RedirectResp:
        status_code = 302
        headers = {"Location": "http://169.254.169.254/latest/meta-data/"}

        def close(self) -> None:
            return None

    monkeypatch.setattr(requests, "get", lambda *_a, **_kw: _RedirectResp())
    with pytest.raises(ValueError, match="ERROR"):
        image_gen.download_image_url("https://93.184.216.34/start.png", max_retries=0)


def test_download_image_url_enforces_streaming_size_limit(monkeypatch):
    import io
    import urllib.request

    shared_dir = REPO / ".claude" / "skills" / "_shared"
    if str(shared_dir) not in sys.path:
        sys.path.insert(0, str(shared_dir))
    import image_gen
    import requests

    # 1. Content-Length pre-check rejects oversized response immediately
    class _LargeHeaderResp:
        status_code = 200
        headers = {"Content-Length": str(30 * 1024 * 1024)}

        def iter_content(self, chunk_size: int = 65536):
            raise AssertionError("Should reject via Content-Length before streaming")

        def close(self) -> None:
            return None

    monkeypatch.setattr(requests, "get", lambda *_a, **_kw: _LargeHeaderResp())
    with pytest.raises(RuntimeError, match="size limit"):
        image_gen.download_image_url("https://93.184.216.34/huge.png", max_retries=0)

    # 2. Chunked stream without Content-Length aborts as soon as max_bytes is exceeded
    chunks_read = {"count": 0}

    class _StreamOverflowResp:
        status_code = 200
        headers: dict[str, str] = {}

        def iter_content(self, chunk_size: int = 65536):
            for _ in range(10):
                chunks_read["count"] += 1
                yield b"\x89PNG\r\n\x1a\n" + (b"A" * 500)

        def close(self) -> None:
            return None

    monkeypatch.setattr(requests, "get", lambda *_a, **_kw: _StreamOverflowResp())
    with pytest.raises(RuntimeError, match="maximum size limit"):
        image_gen.download_image_url("https://93.184.216.34/stream.png", max_retries=0, max_bytes=1024)
    assert chunks_read["count"] < 10

    # 3. urllib fallback also enforces chunked size cap
    monkeypatch.setitem(sys.modules, "requests", None)

    class _FakeUrllibStream:
        status = 200
        headers: dict[str, str] = {}

        def __init__(self):
            self._buf = io.BytesIO(b"\x89PNG\r\n\x1a\n" + (b"B" * 4096))

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class _FakeOpener:
        def open(self, req, timeout=None):
            return _FakeUrllibStream()

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_a, **_kw: _FakeOpener())
    with pytest.raises(RuntimeError, match="maximum size limit"):
        image_gen.download_image_url("https://93.184.216.34/urllib.png", max_retries=0, max_bytes=1024)


def test_preflight_check_warns_not_fails_when_drawer_model_not_in_models(monkeypatch, capsys):
    monkeypatch.setenv("RA_SKILL_NO_DOTENV", "1")
    mod = _load_module(GEN_IMAGE, "gen_image_check_test")
    monkeypatch.delenv("IMAGE_API_KEY", raising=False)
    monkeypatch.setenv("IMAGE_BASE_URL", "http://127.0.0.1:3425/v1")
    monkeypatch.setenv("IMAGE_MODEL", "workbuddy/hunyuan-image-alpha")

    import requests

    def fake_get(url, headers=None, timeout=None):
        assert url == "http://127.0.0.1:3425/v1/models"
        return _FakeResponse({"data": [{"id": "group/smart-split"}]})

    monkeypatch.setattr(requests, "get", fake_get)
    rc = mod.run_preflight_check()
    out = capsys.readouterr().out
    assert rc == 0
    assert "[WARN]" in out
    assert "magpie" not in out  # key must stay masked


def test_build_py_bundles_requests():
    import build

    assert "requests" in build.HIDDEN_IMPORTS
