"""Build script — creates standalone Windows .exe via PyInstaller.

R7 起默认打包为**无黑框桌面应用**（--noconsole，单窗口 pywebview 壳，
诊断走 <工作区>/.ra/logs/desktop.log）。调试时可加 --debug-console 保留控制台。

Usage:
    python build.py                    # 无控制台桌面版（发布用）
    python build.py --debug-console    # 保留控制台的调试版
    python build.py --check-only       # 仅执行版本一致性与密钥安全检查

打包前置检查（任一失败即中止）：
    1. 四处版本号一致：pyproject.toml / __init__.py / installer.iss / package.json
    2. 源码树密钥泄漏扫描（文本 + 二进制，含 dist/ 旧产物）
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).parent.resolve()
DIST = ROOT / "dist"
BUILD = ROOT / "build"
PACKAGE = ROOT / "research_assistant"


# ---------------------------------------------------------------------------
# 版本一致性检查
# ---------------------------------------------------------------------------

def _read_versions() -> dict[str, str | None]:
    """提取核心、部署与用户手册版本号；解析不到的记为 None（简单正则即可，不引入新依赖）。"""
    out: dict[str, str | None] = {}

    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject)
    out["pyproject.toml"] = m.group(1) if m else None

    init_py = (PACKAGE / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'(?m)^__version__\s*=\s*"([^"]+)"', init_py)
    out["research_assistant/__init__.py"] = m.group(1) if m else None

    iss = (ROOT / "packaging" / "installer.iss").read_text(encoding="utf-8")
    m = re.search(r'#define\s+MyAppVersion\s+"([^"]+)"', iss)
    out["packaging/installer.iss"] = m.group(1) if m else None

    pkg = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    v = pkg.get("version")
    out["frontend/package.json"] = str(v) if v else None

    deploy_sh = (ROOT / ".deploy" / "deploy-tumu.sh").read_text(encoding="utf-8")
    m = re.search(r'APP_VERSION="\$\{APP_VERSION:-([^}]+)\}"', deploy_sh)
    out[".deploy/deploy-tumu.sh"] = m.group(1) if m else None

    dockerfile = (ROOT / ".deploy" / "Dockerfile.offline").read_text(encoding="utf-8")
    m = re.search(r'(?m)^ARG\s+APP_VERSION=([^\s]+)', dockerfile)
    out[".deploy/Dockerfile.offline"] = m.group(1) if m else None

    readme = (ROOT / ".deploy" / "README-部署说明.md").read_text(encoding="utf-8")
    m = re.search(r'Research Assistant v(\d+\.\d+\.\d+)', readme)
    out[".deploy/README-部署说明.md"] = m.group(1) if m else None

    manuals = sorted((ROOT / "docs").glob("Research_Assistant_使用说明与功能手册_*.docx"))
    if len(manuals) == 1:
        m = re.search(r'_(\d+\.\d+\.\d+)\.docx$', manuals[0].name)
        out["docs/manual"] = m.group(1) if m else None
    else:
        out["docs/manual"] = None

    return out


def _fail_if_inconsistent(versions: dict[str, str | None]) -> None:
    bad = {k: v for k, v in versions.items() if not v}
    if bad:
        print("ERROR: 无法解析以下文件的版本号，请人工核对：")
        for k in bad:
            print(f"  - {k}")
        sys.exit(1)

    distinct = sorted({v for v in versions.values() if v})
    print("  Version sources:")
    for k, v in versions.items():
        print(f"    - {k}: {v}")
    if len(distinct) > 1:
        print(f"\nERROR: 版本号不一致（{' vs '.join(distinct)}）—— 请先统一四处版本再打包。")
        sys.exit(1)
    print(f"[OK] 四处版本一致: {distinct[0]}\n")


def check_version_consistency():
    _fail_if_inconsistent(_read_versions())


# ---------------------------------------------------------------------------
# 泄漏扫描（文本 + 二进制）
# ---------------------------------------------------------------------------

# 文本扫描扩展名；二进制做字节级正则扫描的扩展名
TEXT_EXTS = {
    ".py", ".md", ".txt", ".cfg", ".ini", ".json",
    ".yaml", ".yml", ".toml", ".html", ".js", ".ts",
    ".sh", ".ps1", ".bat", ".env",
}
BINARY_EXTS = {".exe", ".dll", ".pyd", ".pyc", ".pyz"}

KEY_RE_TEXT = re.compile(r"\b(?:sk-|nvapi-|tvly-|pplx-)[A-Za-z0-9_-]{16,}")
KEY_RE_BYTES = (
    re.compile(rb"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(rb"\bnvapi-[A-Za-z0-9_-]{16,}"),
    re.compile(rb"\btvly-[A-Za-z0-9_-]{16,}"),
    re.compile(rb"\bpplx-[A-Za-z0-9_-]{16,}"),
)

# 目录剪枝：node_modules/.git 按规约排除（dist **不排除**，同样要扫）；
# 虚拟环境是第三方 site-packages——体积大、示例假钥匙多，纯噪声；
# tests/ 的夹具故意放假钥匙（sk- 加一串字母表序号那种），且测试代码从不入包。
SCAN_SKIP_DIRS = {"node_modules", ".git", ".venv", "venv"}

# 明显占位符样例不算泄漏（技能文档/示例里常见 your_key_here、<your-key> 之类；
# 这些文档会随 .claude/ 打入安装包，若不过滤则每次构建都会误报）。
PLACEHOLDER_MARKS = ("your", "here", "example", "placeholder", "dummy", "xxx")

_CHUNK = 1024 * 1024   # 二进制分块大小
_OVERLAP = 4096        # 块间重叠，覆盖跨块边界的匹配


def _mask(fragment: str) -> str:
    if len(fragment) <= 8:
        return "****"
    return f"{fragment[:4]}****{fragment[-4:]}"


def _is_placeholder(fragment: str) -> bool:
    low = fragment.lower()
    return any(mark in low for mark in PLACEHOLDER_MARKS)


def _scan_file_for_keys(path: Path) -> list[str]:
    """返回该文件中疑似真实密钥的片段（已去重、已滤除占位符样例）。"""
    ext = path.suffix.lower()
    name = path.name.lower()
    is_text = ext in TEXT_EXTS or name == ".env" or name.startswith(".env.")
    found: list[str] = []
    try:
        if is_text:
            found = KEY_RE_TEXT.findall(path.read_text(encoding="utf-8", errors="ignore"))
        elif ext in BINARY_EXTS:
            tail = b""
            with path.open("rb") as fh:
                while True:
                    chunk = fh.read(_CHUNK)
                    if not chunk:
                        break
                    data = tail + chunk
                    for pat in KEY_RE_BYTES:
                        found.extend(
                            m.decode("ascii", "ignore") for m in pat.findall(data)
                        )
                    tail = data[-_OVERLAP:]
        else:
            return []
    except OSError:
        return []
    return [f for f in dict.fromkeys(found) if not _is_placeholder(f)]


def _scan_leaked_keys(root: Path, skip_extra: frozenset[str] = frozenset()) -> list[tuple[Path, str]]:
    """在 root 下递归扫描疑似密钥，返回 [(文件, 片段), ...]。"""
    skip = SCAN_SKIP_DIRS | skip_extra
    problems: list[tuple[Path, str]] = []
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            entries = sorted(d.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir():
                if entry.name not in skip:
                    stack.append(entry)
            elif entry.is_file():
                for frag in _scan_file_for_keys(entry):
                    problems.append((entry, frag))
    return problems


def _display_path(p: Path) -> Path:
    try:
        return p.relative_to(ROOT)
    except ValueError:
        return p


def check_env_safety():
    """打包前安全检查：.env 提醒 + 全仓（含 dist/）密钥泄漏扫描。"""
    warned = False
    env_file = ROOT / ".env"
    if env_file.exists():
        content = env_file.read_text(encoding="utf-8")
        for line in content.splitlines():
            stripped = line.strip()
            if stripped.startswith("#") or "=" not in stripped:
                continue
            key, _, value = stripped.partition("=")
            key, value = key.strip(), value.strip()
            if key.endswith("_KEY") and value and value != "your-api-key-here" and len(value) > 10:
                print(f"WARNING: .env contains a real key for {key}!")
                print("The .env file will NOT be bundled into the exe.")
                print("User keys are configured via the GUI at runtime.")
                warned = True
                break

    # 预检扫描整个仓库（dist/ 旧产物一并扫）；tests/ 剪枝理由见 SCAN_SKIP_DIRS 上方注释；
    # 仓库根目录的 .env 本身不入包且已在上方提醒，不作为源码泄漏阻塞构建（但子目录/.env.* 仍会拦截）。
    env_resolved = env_file.resolve()
    problems = [
        (f, frag)
        for f, frag in _scan_leaked_keys(ROOT, skip_extra=frozenset({"tests"}))
        if f.resolve() != env_resolved
    ]
    if problems:
        print("\nERROR: 源码树中发现疑似真实密钥，构建中止：")
        for f, frag in problems:
            print(f"  - {_display_path(f)} -> {_mask(frag)}")
        sys.exit(1)

    if warned:
        # .env 允许存在用户自己的密钥（不会被打包），只提醒、不放行标记
        print("[NOTE] .env 密钥扫描通过（.env 本身不入包，见上方提醒）。")
    print("[OK] .env safety check passed.\n")


def _get_datas(cleanup_dirs: list[Path] | None = None):
    static_dir = PACKAGE / "web" / "static"
    claude_dir = PACKAGE / ".claude"
    root_claude_dir = ROOT / ".claude"

    if not static_dir.exists():
        print(f"ERROR: {static_dir} not found!")
        sys.exit(1)

    datas = [f"{static_dir};research_assistant/web/static"]

    if claude_dir.exists():
        datas.append(f"{claude_dir};research_assistant/.claude")

    if root_claude_dir.exists():
        # 打包副本放到系统临时目录，避免在项目内遗留旧副本；调用方负责在构建后清理。
        clean_claude_dir = Path(tempfile.mkdtemp(prefix="ra_claude_clean_"))
        if cleanup_dirs is not None:
            cleanup_dirs.append(clean_claude_dir)
        exclude = {"settings.local.json", "plans", "memory", "skills.zip"}
        shutil.copytree(
            root_claude_dir, clean_claude_dir,
            ignore=shutil.ignore_patterns(*exclude),
            dirs_exist_ok=True,
        )
        datas.append(f"{clean_claude_dir};.claude")

    return datas


def _discover_package_submodules() -> list[str]:
    """Auto-discover ``research_assistant`` and all ``research_assistant.*`` submodules."""
    import pkgutil

    modules = ["research_assistant"]
    if not PACKAGE.is_dir():
        return modules
    root_str = str(ROOT)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    for info in pkgutil.walk_packages(
        [str(PACKAGE)],
        prefix="research_assistant.",
        onerror=lambda _name: None,
    ):
        modules.append(info.name)
    return sorted(dict.fromkeys(modules))


_THIRD_PARTY_HIDDEN_IMPORTS = [
    "uvicorn", "uvicorn.lifespan", "uvicorn.lifespan.on",
    "uvicorn.protocols", "uvicorn.protocols.http", "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl", "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets", "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.wsproto_impl",
    "uvicorn.logging", "uvicorn.loops", "uvicorn.loops.auto", "uvicorn.loops.asyncio",
    "fastapi", "starlette", "starlette.routing", "starlette.responses",
    "starlette.staticfiles", "starlette.websockets",
    "httpx", "httpx._transports", "httpx._transports.default",
    "httpcore", "httpcore._async", "httpcore._backends",
    "httpcore._backends.auto", "httpcore._backends.anyio",
    "h11", "anyio", "anyio._backends", "anyio._backends._asyncio", "sniffio",
    # 9 .claude/skills/**/*.py scripts dynamically import requests at runtime
    "requests", "urllib3", "certifi", "charset_normalizer", "idna",
    "dotenv", "docx", "docx.opc", "docx.opc.constants",
    # pywebview 桌面壳：Windows 后端与 .NET 桥均为运行期动态导入，必须显式声明
    "webview", "webview.platforms.winforms", "webview.platforms.edgechromium",
    "clr_loader", "clr_loader.netfx", "pythonnet", "clr",
    "pystray", "playwright", "playwright.async_api", "playwright._impl._driver",
]

HIDDEN_IMPORTS = _THIRD_PARTY_HIDDEN_IMPORTS + _discover_package_submodules()

# R8 反馈 #4（cowork 交付物）：numpy/pandas/matplotlib/PIL 不再排除——
# 冻结版 run_python 走进程内执行器（tools/frozen_exec.py），会话里能真正
# 画图与跑数据分析。代价是体积增加约 60-90MB（压缩后）。cv2/深度
# 学习框架仍然排除（体积失控且研究助手场景极少用到）。
HIDDEN_IMPORTS += ["numpy", "pandas", "matplotlib", "PIL", "scipy", "fitz", "pymupdf"]

# R13 打包瘦身（P3 升级：重新保留 pymupdf/fitz）：
# - scipy 已保留（不再排除），供打包版统计检验与科学数据分析使用；
# - pymupdf/fitz 已重新保留，供桌面打包版高精度解析双栏学术论文与表格提取；
# - llvmlite/numba/shap 在全代码库零真实 import（此前的 grep 命中均为
#   "shape" 单词误匹配），是 PyInstaller 依赖分析误卷入的死重（约 ~102MB）。
EXCLUDES = [
    "cv2",
    "torch", "tensorflow", "pytest", "IPython", "notebook", "jupyter",
    "llvmlite", "numba", "shap",
]


def build(debug_console: bool = False, profile: str | None = None):
    check_version_consistency()
    check_env_safety()

    app_name = "ResearchAssistant"
    # R7：桌面化入口——单窗口、无黑框、不跳浏览器（D10-D12）
    entry = PACKAGE / "launcher_desktop.py"
    print(f"Building desktop version ({'console' if debug_console else 'noconsole'})...\n")

    temp_dirs: list[Path] = []
    datas = _get_datas(cleanup_dirs=temp_dirs)
    # 临时 spec 目录防止 PyInstaller 覆盖根目录 ResearchAssistant.spec（会写入本机绝对路径与临时目录）
    spec_dir = Path(tempfile.mkdtemp(prefix="ra_pyinstaller_spec_"))
    temp_dirs.append(spec_dir)

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--name", app_name,
        "--specpath", str(spec_dir),
        "--noconfirm", "--clean",
        "--console" if debug_console else "--noconsole",
        "--icon", str(ROOT / "packaging" / "app_icon.ico"),
    ]

    for d in datas:
        cmd.extend(["--add-data", d])
    for imp in HIDDEN_IMPORTS:
        cmd.extend(["--hidden-import", imp])
    for exc in EXCLUDES:
        cmd.extend(["--exclude-module", exc])

    # pywebview 的 .NET 桥携带数据/二进制（WinForms.dll、WebView2Loader 等），
    # 整体收集以免运行期缺文件
    for pkg in ("webview", "clr_loader", "pythonnet", "pystray", "playwright"):
        cmd.extend(["--collect-all", pkg])

    cmd.append(str(entry))

    print(f"  Entry: {entry.name}")
    print(f"  Output: dist/{app_name}/")
    print()

    try:
        result = subprocess.run(cmd, cwd=str(ROOT))
    finally:
        for tmp_dir in temp_dirs:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    if result.returncode != 0:
        print(f"\nBuild FAILED (exit code {result.returncode})")
        sys.exit(1)

    exe_path = DIST / app_name / f"{app_name}.exe"
    if exe_path.exists():
        print(f"\n{'='*60}")
        print("Build SUCCESS!")
        print(f"  Output: {exe_path}")
        print(f"  Size:   {exe_path.stat().st_size / 1024 / 1024:.1f} MB")
        print(f"{'='*60}")

        leaked = _check_for_leaked_keys(DIST / app_name)
        if leaked:
            print("\nERROR: 打包产物中发现疑似密钥泄漏，按发布流程应作废本产物：")
            for f, frag in leaked:
                print(f"  - {_display_path(f)} -> {_mask(frag)}")
            sys.exit(1)
        print("\n[OK] No .env or leaked keys found in output.")
    else:
        print(f"\nBuild completed but exe not found at {exe_path}")


def _check_for_leaked_keys(dist_dir: Path) -> list[tuple[Path, str]]:
    """扫描产物中是否混入 .env 或疑似密钥串（文本全量 + 二进制字节级，泛式匹配）。"""
    problems = _scan_leaked_keys(dist_dir)
    for f in dist_dir.rglob(".env"):
        if f.is_file():
            problems.append((f, "<.env file bundled>"))
    return problems


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Build ResearchAssistant desktop executable.")
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Only run version consistency and leaked-secret safety checks.",
    )
    parser.add_argument(
        "--debug-console",
        action="store_true",
        help="Keep console window visible for debugging.",
    )
    parser.add_argument(
        "--profile",
        choices=["sci_en", "cn_eng"],
        default=None,
        help="Optional default workspace profile edition to bundle/display (reserved for dual-edition packaging)",
    )
    args = parser.parse_args(argv)

    if args.profile:
        print(f"[BUILD] Target profile edition: {args.profile}")

    if args.check_only:
        check_version_consistency()
        check_env_safety()
    else:
        build(debug_console=args.debug_console, profile=args.profile)


if __name__ == "__main__":
    main()
