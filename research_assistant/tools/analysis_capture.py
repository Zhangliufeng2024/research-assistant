"""分析运行留存：把 ``run_python`` 的代码与执行结果变成可复现记录。

诊断报告遗留项 ②：``analysis_runs`` 表此前只有 REST 端点会写入，模型经
``run_python`` 产生的分析**从不落账**——``AnalysisRunsView`` 因此永远是
「尚无分析运行记录」空态。

关键取舍：**不碰执行热路径**。``python_exec`` 把代码写进 cwd 下的临时脚本，
执行完在 ``finally`` 里立即删除（Docker provider 同类逻辑），那是刻意的清理
语义，改动风险高。本模块改在 ``ToolRegistry`` 派发的外层做事：

1. 执行前把代码按内容寻址留存到 ``<cwd>/scripts/analysis_<sha8>.py``；
2. 执行成功后再写一条 ``analysis_runs``（``script_path`` 指向留存副本，
   复现端点因此拿得到真实存在的脚本）。

留存与落账**都是旁路**：任何失败只记 warning，绝不让工具调用本身报错。
"""

from __future__ import annotations

import ast
import hashlib
import importlib.metadata as importlib_metadata
import inspect
import logging
import platform
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ..core import atomic_write_text

_LOG = logging.getLogger(__name__)

#: 留存脚本目录名（相对执行 cwd）。
SCRIPTS_DIRNAME = "scripts"

_EXIT_CODE_RE = re.compile(r"^Exit code:\s*(-?\d+)", re.MULTILINE)
_EXECUTOR_ERROR_RE = re.compile(
    r"^(?:Error(?::|\s+writing\s+temp\s+file:|\s+executing\s+)|\[错误\])",
    re.MULTILINE,
)
_FAILURE_MARKERS: tuple[str, ...] = (
    "[执行器] 子进程异常退出",
    "[错误]",
    "timed out after",
    "interpreter not found",
    "working directory does not exist",
    "Docker executable not found",
    "Docker execution timed out",
)
_FILE_LITERAL_RE = re.compile(
    r"""['"]([^'"\n\r]+\.(?:csv|tsv|xlsx|xls|json|parquet|feather|npy|npz|bib|txt|md))['"]""",
    re.IGNORECASE,
)
_CORE_PACKAGES = ("numpy", "pandas", "scipy", "matplotlib", "scikit-learn", "statsmodels", "python-docx")


def _code_sha256(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _extract_imported_modules(code: str) -> set[str]:
    modules: set[str] = set()
    if not code.strip():
        return modules
    try:
        tree = ast.parse(code)
    except SyntaxError:
        for line in code.splitlines():
            stripped = line.strip()
            if stripped.startswith("import "):
                for part in stripped[7:].split(","):
                    mod = part.strip().split()[0].split(".")[0]
                    if mod:
                        modules.add(mod)
            elif stripped.startswith("from "):
                mod = stripped[5:].split()[0].split(".")[0]
                if mod:
                    modules.add(mod)
        return modules

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    return modules


def capture_environment(
    code: str = "",
    packages: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Capture Python runtime and real installed package versions via importlib.metadata."""
    pkg_versions: dict[str, str] = {}
    candidates: list[str] = []
    if packages is not None:
        candidates.extend(str(p).strip() for p in packages if str(p).strip())
    else:
        pkg_map = importlib_metadata.packages_distributions()
        for mod in sorted(_extract_imported_modules(code)):
            dist_names = pkg_map.get(mod)
            if dist_names:
                candidates.extend(dist_names)
            else:
                candidates.append(mod)
        candidates.extend(_CORE_PACKAGES)

    seen: set[str] = set()
    for name in candidates:
        if name in seen:
            continue
        seen.add(name)
        try:
            pkg_versions[name] = importlib_metadata.version(name)
        except importlib_metadata.PackageNotFoundError:
            continue

    return {
        "python_version": platform.python_version(),
        "platform": sys.platform,
        "packages": pkg_versions,
    }


def hash_input_files(
    cwd: str | Path,
    input_files: Iterable[str | Path] | None = None,
    *,
    code: str = "",
) -> dict[str, str]:
    """Compute SHA-256 hex digests for existing input files under *cwd*."""
    base = Path(cwd)
    candidates: list[Path] = []
    if input_files is not None:
        for item in input_files:
            p = Path(item)
            candidates.append(p if p.is_absolute() else base / p)
    elif code:
        for match in _FILE_LITERAL_RE.findall(code):
            p = Path(match)
            candidates.append(p if p.is_absolute() else base / p)

    hashes: dict[str, str] = {}
    for path in candidates:
        try:
            if not path.is_file():
                continue
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            try:
                key = path.resolve().relative_to(base.resolve()).as_posix()
            except ValueError:
                key = str(path)
            hashes[key] = digest
        except OSError:
            continue
    return hashes


def persist_analysis_script(code: str, cwd: str | Path) -> Path:
    """把待执行代码按内容寻址留存到 ``<cwd>/scripts/analysis_<sha8>.py``。

    内容寻址即天然去重：同一段代码反复执行只对应一个文件，不会堆副本。
    哈希前 8 位相同但内容不同（理论碰撞）时退避到 ``_1``、``_2`` …，绝不
    覆盖既有脚本——覆盖会让旧运行的复现指向错误代码。

    Raises:
        OSError: 目录创建或写入失败（由调用方吞掉并降级）。
    """
    digest = _code_sha256(code)
    scripts_dir = Path(cwd) / SCRIPTS_DIRNAME
    scripts_dir.mkdir(parents=True, exist_ok=True)
    candidate = scripts_dir / f"analysis_{digest[:8]}.py"
    suffix = 1
    while candidate.exists():
        try:
            existing = candidate.read_text(encoding="utf-8")
        except OSError:
            existing = None
        if existing == code:
            return candidate  # 内容寻址命中：同一份代码，不重写
        candidate = scripts_dir / f"analysis_{digest[:8]}_{suffix}.py"
        suffix += 1
    atomic_write_text(candidate, code)
    return candidate


def record_analysis_run(
    *,
    store: Any | None,
    project_id: str | None,
    script_path: Path,
    code: str,
    task_id: str | None = None,
    succeeded: bool,
    outputs: dict[str, Any] | None = None,
    exit_code: int | None = None,
    input_files: Iterable[str | Path] | None = None,
    environment: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """登记一次 ``analysis_run``（成功与失败均落账）；store 缺失或无效时静默跳过。

    返回 ``None`` 的情形：

    - ``store is None`` / ``project_id`` 为空：CLI 与单代理路径不注入平台存储；
    - ``store`` 没有 ``create_analysis_run``（测试桩 / 极简装配）。

    落账失败同样返回 ``None`` 并记 warning——留存是旁路，不能反过来让
    执行工具报错。
    """
    if store is None or not project_id:
        return None
    create = getattr(store, "create_analysis_run", None)
    if not callable(create):
        return None
    try:
        exec_cwd = script_path.parent.parent
        file_hashes = hash_input_files(exec_cwd, input_files, code=code)
        env_info = environment if environment is not None else capture_environment(code)
        inputs_payload: dict[str, Any] = {
            "code_sha256": _code_sha256(code),
            "cwd": str(exec_cwd),
            "file_hashes": file_hashes,
        }
        create_kwargs: dict[str, Any] = {
            "project_id": project_id,
            "script_path": str(script_path),
            "inputs": inputs_payload,
            "parameters": {},
            "task_id": task_id,
        }
        try:
            sig = inspect.signature(create)
            if "environment" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                create_kwargs["environment"] = env_info
        except (TypeError, ValueError):
            pass

        run = create(**create_kwargs)
        finish = getattr(store, "finish_analysis_run", None)
        run_id = run.get("id") if isinstance(run, dict) else None
        if callable(finish) and run_id:
            resolved_exit = (0 if succeeded else 1) if exit_code is None else int(exit_code)
            finished = finish(
                run_id,
                status="complete" if succeeded else "failed",
                outputs=dict(outputs) if isinstance(outputs, dict) else {},
                exit_code=resolved_exit,
            )
            if isinstance(finished, dict):
                return finished
        return run
    except Exception:  # noqa: BLE001 — 旁路可观测性，失败不阻断工具调用
        _LOG.warning(
            "分析运行登记失败 project_id=%s script=%s", project_id, script_path,
            exc_info=True,
        )
        return None


def execution_succeeded(
    result: str,
    *,
    exit_code: int | None = None,
    raised: bool = False,
) -> bool:
    """判定执行是否成功：优先依据显式 exit_code / raised 标志，其次解析结构化退出码。"""
    if raised:
        return False
    if exit_code is not None:
        return exit_code == 0
    text = str(result)
    if any(marker in text for marker in _FAILURE_MARKERS):
        return False
    if _EXECUTOR_ERROR_RE.search(text):
        return False
    for match in _EXIT_CODE_RE.finditer(text):
        if int(match.group(1)) != 0:
            return False
    return True
