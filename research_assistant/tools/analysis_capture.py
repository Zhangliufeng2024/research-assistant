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

import hashlib
import logging
from pathlib import Path
from typing import Any

from ..core import atomic_write_text

_LOG = logging.getLogger(__name__)

#: 留存脚本目录名（相对执行 cwd）。
SCRIPTS_DIRNAME = "scripts"

#: 与 ``display._is_error`` 同口径的成功判定前缀（含 frozen_exec 异常退出标记）。
_ERROR_PREFIXES = ("Error", "Exit code: ", "[执行器] 子进程异常退出")


def _code_sha256(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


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
) -> dict[str, Any] | None:
    """执行成功后登记一条可复现的 ``analysis_run``；任何不满足即静默跳过。

    返回 ``None`` 的四种情形都是**有意为之**：

    - ``store is None`` / ``project_id`` 为空：CLI 与单代理路径不注入平台
      存储，行为必须与改动前完全一致；
    - ``not succeeded``：失败的执行不是可复现运行，记进去只会让用户在
      「分析运行」页点开一条必然失败的记录；
    - ``store`` 没有 ``create_analysis_run``（测试桩 / 极简装配）。

    落账失败同样返回 ``None`` 并记 warning——留存是旁路，不能反过来让
    执行工具报错。
    """
    if store is None or not project_id or not succeeded:
        return None
    create = getattr(store, "create_analysis_run", None)
    if not callable(create):
        return None
    try:
        run = create(
            project_id=project_id,
            script_path=str(script_path),
            # cwd 由留存路径反推：scripts/ 恒直接挂在执行 cwd 之下。
            inputs={
                "code_sha256": _code_sha256(code),
                "cwd": str(script_path.parent.parent),
            },
            parameters={},
            task_id=task_id,
        )
        finish = getattr(store, "finish_analysis_run", None)
        run_id = run.get("id") if isinstance(run, dict) else None
        if succeeded and callable(finish) and run_id:
            finished = finish(
                run_id,
                status="complete",
                outputs=dict(outputs) if isinstance(outputs, dict) else {},
                exit_code=0,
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


def execution_succeeded(result: str) -> bool:
    """与 ``display._is_error`` 同口径：``Error…`` / ``Exit code: …`` / 异常退出即失败。"""
    text = str(result)
    if text.startswith(_ERROR_PREFIXES):
        return False
    return "[执行器] 子进程异常退出" not in text
