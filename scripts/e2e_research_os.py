"""Real browser acceptance flow for the unified research workspace.

Run from the repository root after ``cd frontend; npm run build``:
``python scripts/e2e_research_os.py``.
It starts an isolated FastAPI project, drives the compiled UI with Edge, and
uses only project-scoped REST calls to seed deterministic non-LLM fixtures.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from research_assistant.runtime import PlatformStore

REPO = Path(__file__).resolve().parents[1]


def _find_browser_executable() -> str | None:
    edge_env = os.environ.get("EDGE_EXE")
    if edge_env and Path(edge_env).is_file():
        return edge_env
    for env_key in ("RA_E2E_BROWSER", "CHROME_EXE"):
        val = os.environ.get(env_key)
        if val and Path(val).is_file():
            return val
    for name in ("msedge", "microsoft-edge", "microsoft-edge-stable", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    if sys.platform == "win32":
        candidates = [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
    elif sys.platform == "darwin":
        candidates = [
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
    else:
        candidates = [
            "/usr/bin/microsoft-edge",
            "/usr/bin/google-chrome",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/snap/bin/chromium",
        ]
    for path in candidates:
        if Path(path).is_file():
            return path
    return None


def wait_for_server(page, url: str) -> None:
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            if page.request.get(f"{url}/healthz", timeout=2000).ok:
                return
        except Exception:
            pass
        time.sleep(0.2)
    raise RuntimeError("server did not become ready")


def _extract_api_token(page, url: str) -> str:
    try:
        resp = page.request.get(f"{url}/", timeout=5000)
        if resp.ok:
            m = re.search(r'window\.__RA_API_TOKEN__\s*=\s*("[^"]*"|\'[^\']*\')', resp.text())
            if m:
                raw = m.group(1)
                return str(json.loads(raw) if raw.startswith('"') else raw[1:-1])
    except Exception:
        pass
    return os.environ.get("RA_API_TOKEN", "")


def main() -> None:
    browser_exe = _find_browser_executable()
    root = Path(tempfile.mkdtemp(prefix="ra-browser-e2e-"))
    server = None
    try:
        (root / "writing_outputs").mkdir(parents=True)
        artifact = root / "writing_outputs" / "draft.md"
        artifact.write_text("# Browser-reviewed draft\n", encoding="utf-8")
        script = root / "analysis.py"
        script.write_text("from pathlib import Path\nPath('analysis-result.txt').write_text('ok', encoding='utf-8')\nprint('reproduced')\n", encoding="utf-8")
        data = root / "input.csv"
        data.write_text("method,score\nA,0.9\n", encoding="utf-8")
        source = root / "source.md"
        source.write_text("# Imported source\nEvidence anchor for the browser flow.", encoding="utf-8")
        store = PlatformStore(root / ".ra" / "platform.sqlite3")
        project = store.ensure_project(root, "Browser Research OS")
        store.review_artifact(
            project_id=project["id"], artifact_path="writing_outputs/draft.md", status="pending",
            metadata={"sha256": store.file_sha256(artifact), "size": artifact.stat().st_size, "artifact_type": "md", "quality_gate_status": "passed"},
        )
        env = os.environ.copy()
        env.update({"PYTHONPATH": str(REPO), "RA_SCHEDULER_CONCURRENCY": "1", "RA_PROVIDER_CONCURRENCY": "1"})
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "research_assistant.web.app:create_app", "--factory", "--host", "127.0.0.1", "--port", "18765", "--log-level", "error"],
            cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        base = "http://127.0.0.1:18765"
        with sync_playwright() as playwright:
            launch_kwargs: dict[str, object] = {"headless": True, "args": ["--no-sandbox"]}
            if browser_exe:
                launch_kwargs["executable_path"] = browser_exe
            browser = playwright.chromium.launch(**launch_kwargs)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            wait_for_server(page, base)
            api_token = _extract_api_token(page, base)
            auth_headers = {"X-RA-Token": api_token} if api_token else {}

            # Live polling/WebSocket traffic means networkidle never settles.
            page.goto(f"{base}/#/library", wait_until="domcontentloaded")
            expect(page.locator("aside nav a, aside nav button")).to_have_count(3, timeout=15000)
            start_btn = page.get_by_role("button", name="开始使用")
            if start_btn.is_visible():
                start_btn.click()
            expect(page.get_by_role("heading", name="Browser Research OS", exact=True)).to_be_visible()
            expect(page.get_by_role("heading", name="资料中心", exact=True)).to_be_visible()

            page.goto(f"{base}/#/research", wait_until="domcontentloaded")
            page.get_by_placeholder("例如：数据稀疏时方法是否仍稳健？").fill("浏览器验收研究问题")
            page.get_by_role("button", name="问题", exact=True).click()
            expect(page.get_by_text("浏览器验收研究问题", exact=True)).to_be_visible()
            page.get_by_placeholder("例如：方法 A 在三个数据集上优于基线").fill("浏览器验收主张")
            page.get_by_role("button", name="记录", exact=True).click()
            expect(page.get_by_text("浏览器验收主张", exact=True)).to_be_visible()

            page.goto(f"{base}/#/sources", wait_until="domcontentloaded")
            page.locator('input[type="file"]').set_input_files(str(source))
            page.wait_for_timeout(1000)
            expect(page.get_by_text("已导入 1 份资料", exact=False)).to_be_visible(timeout=10000)
            expect(page.get_by_text("source.md", exact=True)).to_be_visible()

            analysis = page.request.post(
                f"{base}/api/analysis/runs",
                data={"script_path": str(script), "input_files": ["input.csv"], "parameters": {"seed": 7}},
                headers=auth_headers,
            )
            assert analysis.ok, analysis.text()
            page.goto(f"{base}/#/analysis", wait_until="domcontentloaded")
            expect(page.get_by_text("analysis.py", exact=False).first).to_be_visible()
            page.get_by_role("button", name="复现运行", exact=True).click()
            expect(page.get_by_text("已创建复现运行", exact=False)).to_be_visible()

            page.goto(f"{base}/#/artifacts", wait_until="domcontentloaded")
            expect(page.get_by_text("writing_outputs/draft.md", exact=True).first).to_be_visible()
            expect(page.get_by_text("# Browser-reviewed draft", exact=False)).to_be_visible()
            page.get_by_role("button", name="要求 Agent 修改", exact=True).click()
            expect(page.get_by_text("writing_outputs/draft.md", exact=True).first).to_be_visible()

            page.goto(f"{base}/#/library", wait_until="domcontentloaded")
            with page.expect_download(timeout=10000) as download_info:
                page.get_by_role("button", name="导出研究归档包").click()
            download = download_info.value
            assert download.suggested_filename.endswith(".research.zip")
            print("[UI-E2E-RESEARCH-OS] PASS")
            browser.close()
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
