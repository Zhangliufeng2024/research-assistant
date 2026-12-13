"""REST API sub-router for analysis runs, comparison, evidence linking, and reproduction."""

from __future__ import annotations

import asyncio
import contextvars
import csv
import json
import logging
import math
import shutil
import subprocess
import sys
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any, NamedTuple

from fastapi import APIRouter, HTTPException, Request

from ..core import safe_resolve
from ..runtime.analysis import runtime_environment, schema_changes, snapshot_input_files
from .routes_papers import _routes_override

router = APIRouter()

LOG = logging.getLogger(__name__)


def _get_analysis_run(store: Any, project_id: str, run_id: str) -> dict[str, Any] | None:
    """Point-lookup a single analysis run by id without scanning 1000 rows."""
    getter = getattr(store, "get_analysis_run", None)
    if callable(getter):
        run = getter(run_id)
        if run is None or str(run.get("project_id") or "") == project_id:
            return run
        return None
    connect_fn = getattr(store, "_connect", None)
    decode_fn = getattr(store, "_decode_research_row", None)
    lock = getattr(store, "_lock", None)
    if callable(connect_fn) and callable(decode_fn):
        def _query() -> dict[str, Any] | None:
            with connect_fn() as conn:
                row = conn.execute(
                    "SELECT * FROM analysis_runs WHERE id = ? AND project_id = ?",
                    (run_id, project_id),
                ).fetchone()
            return decode_fn(row)

        if lock is not None:
            with lock:
                return _query()
        return _query()
    runs = store.list_analysis_runs(project_id, limit=100) or []
    return next((item for item in runs if str(item.get("id")) == run_id), None)


@router.get("/analysis/runs")
async def list_analysis_runs(request: Request, limit: int = 100):
    from . import routes as _routes

    store, project_id = _routes._research_store(request)
    return await asyncio.to_thread(store.list_analysis_runs, project_id, limit=limit)


_MATRIX_INTERNAL_OUTPUT_KEYS = frozenset({
    "artifact_dir",
    "input_schema_changes",
    "input_file_changes",
    "environment_changes",
    "versioned_artifacts",
    "figures",
    "files",
    "metrics",
})


@router.get("/analysis/runs/matrix")
async def analysis_runs_matrix(request: Request, limit: int = 100):
    """Return runs plus discovered parameter_keys and metric_keys for comparison matrix."""
    from . import routes as _routes

    store, project_id = _routes._research_store(request)
    runs = await asyncio.to_thread(store.list_analysis_runs, project_id, limit=limit) or []
    param_keys: set[str] = set()
    metric_keys: set[str] = set()
    for run in runs:
        if not isinstance(run, dict):
            continue
        params = run.get("parameters")
        if isinstance(params, dict):
            for k in params:
                if not str(k).startswith("__"):
                    param_keys.add(str(k))
        outputs = run.get("outputs")
        if isinstance(outputs, dict):
            metrics = outputs.get("metrics")
            if isinstance(metrics, dict):
                for k in metrics:
                    metric_keys.add(str(k))
            for k, v in outputs.items():
                ks = str(k)
                if ks in _MATRIX_INTERNAL_OUTPUT_KEYS or ks.startswith("__"):
                    continue
                if isinstance(v, (int, float, str, bool)) and v is not None:
                    metric_keys.add(ks)
    return {
        "runs": runs,
        "parameter_keys": sorted(param_keys),
        "metric_keys": sorted(metric_keys),
    }


def _json_safe_scalar(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return None
        return val
    item_fn = getattr(val, "item", None)
    if callable(item_fn):
        try:
            return _json_safe_scalar(item_fn())
        except Exception:
            pass
    if str(val) in {"NaT", "nan", "NaN", "<NA>"}:
        return None
    if isinstance(val, str):
        return val
    return str(val)


def _preview_dataset_sync(path: Path, limit: int) -> dict[str, Any]:
    suffix = path.suffix.lower()
    supported = {".csv", ".tsv", ".xlsx", ".xls", ".parquet", ".json", ".jsonl"}
    if suffix not in supported:
        raise ValueError(f"不支持的数据集格式: {suffix}")

    try:
        import pandas as pd
    except ImportError:
        pd = None

    if pd is not None:
        if suffix == ".csv":
            df = pd.read_csv(path)
        elif suffix == ".tsv":
            df = pd.read_csv(path, sep="\t")
        elif suffix in {".xlsx", ".xls"}:
            df = pd.read_excel(path)
        elif suffix == ".parquet":
            df = pd.read_parquet(path)
        elif suffix == ".jsonl":
            df = pd.read_json(path, lines=True)
        else:
            df = pd.read_json(path)

        columns = [str(c) for c in df.columns]
        total_rows = int(len(df))
        head_df = df.head(limit)
        rows: list[dict[str, Any]] = []
        for rec in head_df.to_dict(orient="records"):
            rows.append({str(k): _json_safe_scalar(v) for k, v in rec.items()})

        stats: dict[str, dict[str, Any]] = {}
        for col in df.columns:
            col_name = str(col)
            series = df[col]
            non_null = int(series.notna().sum())
            col_stat: dict[str, Any] = {
                "dtype": str(series.dtype),
                "non_null": non_null,
                "nulls": int(total_rows - non_null),
            }
            if pd.api.types.is_numeric_dtype(series) and non_null > 0:
                col_stat["min"] = _json_safe_scalar(series.min())
                col_stat["max"] = _json_safe_scalar(series.max())
                col_stat["mean"] = _json_safe_scalar(series.mean())
            stats[col_name] = col_stat
        return {
            "columns": columns,
            "rows": rows,
            "total_rows": total_rows,
            "stats": stats,
        }

    # Pure-Python fallback for CSV/TSV when pandas is unavailable.
    if suffix not in {".csv", ".tsv"}:
        raise RuntimeError(f"缺少 pandas 依赖，无法读取 {suffix} 文件")
    delimiter = "\t" if suffix == ".tsv" else ","
    with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.DictReader(fh, delimiter=delimiter)
        columns = [str(c) for c in (reader.fieldnames or [])]
        rows = []
        total_rows = 0
        non_null_counts = {c: 0 for c in columns}
        for row in reader:
            total_rows += 1
            for c in columns:
                val = row.get(c)
                if val is not None and val != "":
                    non_null_counts[c] += 1
            if len(rows) < limit:
                rows.append({c: row.get(c) for c in columns})
    stats = {
        c: {
            "dtype": "string",
            "non_null": non_null_counts[c],
            "nulls": total_rows - non_null_counts[c],
        }
        for c in columns
    }
    return {
        "columns": columns,
        "rows": rows,
        "total_rows": total_rows,
        "stats": stats,
    }


@router.post("/analysis/datasets/preview")
async def preview_analysis_dataset(request: Request):
    """Preview rows and column statistics for a workspace dataset (CSV/Excel/Parquet)."""
    from . import routes as _routes

    body = await _routes._json_dict(request)
    raw_path = str(body.get("path") or "").strip()
    if not raw_path:
        raise HTTPException(status_code=422, detail="缺少数据集路径")
    raw_limit = body.get("limit", 50)
    try:
        limit = max(1, min(500, int(raw_limit)))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="limit 必须是整数") from exc

    root = _routes._project_root(request)
    cand = Path(raw_path)
    try:
        resolved = safe_resolve(cand if cand.is_absolute() else (root / cand), root)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="数据集路径越界") from exc
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="数据集文件不存在")
    try:
        return await asyncio.to_thread(_preview_dataset_sync, resolved, limit)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"数据集解析失败: {exc}") from exc


@router.get("/analysis/environment")
async def analysis_environment(request: Request):
    """Return the project runtime/dependency lock used by reproducible runs."""
    from . import routes as _routes

    return {"environment": await asyncio.to_thread(runtime_environment, _routes._project_root(request))}


@router.get("/analysis/runs/compare")
async def compare_analysis_runs(request: Request, left_id: str, right_id: str):
    from . import routes as _routes

    store, project_id = _routes._research_store(request)
    left = await asyncio.to_thread(_get_analysis_run, store, project_id, left_id)
    right = await asyncio.to_thread(_get_analysis_run, store, project_id, right_id)
    if left is None or right is None:
        raise HTTPException(status_code=404, detail="分析运行不存在")

    def changes(a: dict, b: dict) -> dict[str, Any]:
        keys = ("script_sha256", "inputs", "parameters", "environment", "outputs", "status", "exit_code")
        return {key: {"left": a.get(key), "right": b.get(key)} for key in keys if a.get(key) != b.get(key)}

    return {"left": left, "right": right, "changes": changes(left, right)}


@router.post("/analysis/runs")
async def create_analysis_run(request: Request):
    from . import routes as _routes

    body = await _routes._json_dict(request)
    store, project_id = _routes._research_store(request)
    root = _routes._project_root(request)
    raw_inputs = body.get("inputs")
    inputs = dict(raw_inputs) if isinstance(raw_inputs, dict) else {}
    raw_input_files = body.get("input_files")
    input_files = raw_input_files if isinstance(raw_input_files, list) else []
    if input_files:
        snapshot = await asyncio.to_thread(snapshot_input_files, root, [str(item) for item in input_files[:200]])
        inputs["__input_files__"] = snapshot["files"]
        inputs["__schemas__"] = snapshot["schemas"]
    raw_env = body.get("environment")
    environment = dict(raw_env) if isinstance(raw_env, dict) else {}
    if "__runtime__" not in environment:
        environment["__runtime__"] = await asyncio.to_thread(runtime_environment, root)
    raw_script = body.get("script_path")
    script_path_val: str | None = None
    if isinstance(raw_script, str) and raw_script.strip():
        cand = Path(raw_script.strip())
        try:
            script_path_val = str(safe_resolve(cand if cand.is_absolute() else (root / cand), root))
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="脚本路径越界") from exc
    return await asyncio.to_thread(
        store.create_analysis_run,
        project_id=project_id,
        script_path=script_path_val,
        inputs=inputs,
        parameters=body.get("parameters") if isinstance(body.get("parameters"), dict) else {},
        environment=environment,
        research_run_id=body.get("research_run_id"),
        task_id=body.get("task_id"),
    )


@router.patch("/analysis/runs/{run_id}")
async def finish_analysis_run(run_id: str, request: Request):
    from . import routes as _routes

    body = await _routes._json_dict(request)
    store, project_id = _routes._research_store(request)
    existing = await asyncio.to_thread(_get_analysis_run, store, project_id, run_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="分析运行不存在")
    try:
        return await asyncio.to_thread(
            store.finish_analysis_run,
            run_id,
            status=str(body.get("status") or "complete"),
            outputs=body.get("outputs") if isinstance(body.get("outputs"), dict) else {},
            stdout=str(body.get("stdout") or ""),
            stderr=str(body.get("stderr") or ""),
            exit_code=body.get("exit_code"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/analysis/runs/{run_id}/evidence")
async def attach_analysis_run_evidence(run_id: str, request: Request):
    from . import routes as _routes

    body = await _routes._json_dict(request)
    claim_id = str((body or {}).get("claim_id") or "").strip()
    if not claim_id:
        raise HTTPException(status_code=422, detail="claim_id 不能为空")
    store, project_id = _routes._research_store(request)
    run = await asyncio.to_thread(_get_analysis_run, store, project_id, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="分析运行不存在")
    try:
        evidence = await asyncio.to_thread(
            store.create_evidence,
            project_id=project_id,
            kind="analysis_run",
            source_anchor=f"analysis_run:{run_id}",
            excerpt=str(body.get("excerpt") or "分析运行输出"),
            artifact_path=(run.get("outputs") or {}).get("artifact_path") if isinstance(run.get("outputs"), dict) else None,
            metadata={"analysis_run_id": run_id, "script_sha256": run.get("script_sha256"), "outputs": run.get("outputs") or {}},
        )
        link = await asyncio.to_thread(
            store.link_evidence,
            project_id=project_id,
            claim_id=claim_id,
            evidence_id=evidence["id"],
            relation=str(body.get("relation") or "supports"),
            strength=body.get("strength"),
        )
        await asyncio.to_thread(
            store.add_provenance_edge,
            project_id=project_id,
            from_type="analysis_run",
            from_id=run_id,
            to_type="evidence",
            to_id=evidence["id"],
            relation="produced",
        )
        return {"evidence": evidence, "link": link}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _is_frozen() -> bool:
    """PyInstaller 冻结态判定（独立小函数，便于测试打桩）。"""
    return bool(getattr(sys, "frozen", False))


_ORIG_IS_FROZEN = _is_frozen


class _ScriptResult(NamedTuple):
    """跨冻结/开发两种执行路径的统一脚本执行结果。"""

    returncode: int
    stdout: str
    stderr: str


def _frozen_reproduce_bootstrap(script: Path, env_updates: dict[str, str], marker: Path) -> str:
    """生成冻结态引导代码：注入运行环境变量 → runpy 就地执行 → 回传退出码。

    frozen_exec 执行器只回传合并后的输出文本，拿不到退出码；这里用标记文件把
    SystemExit 的整型退出码带回父进程，语义对齐开发态 CompletedProcess。
    """
    lines = ["import os, runpy, sys", f"_ra_marker = {str(marker)!r}"]
    for key, value in env_updates.items():
        lines.append(f"os.environ[{key!r}] = {value!r}")
    lines += [
        f"sys.argv = [{str(script)!r}]",
        "_ra_code = 0",
        "try:",
        f"    runpy.run_path({str(script)!r}, run_name='__main__')",
        "except SystemExit as _exc:",
        "    _ra_code = _exc.code if isinstance(_exc.code, int) else (0 if _exc.code is None else 1)",
        "except BaseException:",
        "    import traceback",
        "    traceback.print_exc()",
        "    _ra_code = 1",
        "try:",
        "    from pathlib import Path as _Path",
        "    _Path(_ra_marker).write_text(str(_ra_code), encoding='ascii')",
        "except OSError:",
        "    pass",
    ]
    return "\n".join(lines)


async def _run_reproduce_script_frozen(
    *,
    script: Path,
    cwd: Path,
    env: dict[str, str],
    timeout: int,
) -> _ScriptResult:
    """冻结态薄适配：经 tools.frozen_exec 的 spawn 子进程执行器跑分析脚本。

    冻结版 sys.executable 是应用自身 exe，subprocess 它等于二次启动整个桌面
    应用并弹原生错误框——必须改走进程内执行器（与 tools.python_exec 同一套
    分流模式）。执行器只提供合并输出流，stdout/stderr 统一并入 stdout 返回；
    cwd 即脚本工作目录（同时注入为子进程内 WS 常量）。
    """
    from ..tools.frozen_exec import run_python_inprocess

    marker = Path(cwd) / f"_ra_repro_exit_{uuid.uuid4().hex[:8]}.txt"
    output = await run_python_inprocess(
        _frozen_reproduce_bootstrap(script, env, marker),
        timeout=timeout,
        cwd=str(cwd),
        workspace_root=str(cwd),
    )
    exit_code = -1  # 标记未落盘：引导代码被杀（如超时），按失败口径
    try:
        exit_code = int(marker.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        pass  # 合理降级：标记未落盘即维持上方 -1 失败口径
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        pass  # 尽力而为：标记清理失败不影响脚本结果返回
    return _ScriptResult(exit_code, output, "")


_ORIG_RUN_REPRODUCE_SCRIPT_FROZEN = _run_reproduce_script_frozen
_ORIG_SUBPROCESS_RUN = subprocess.run
_ANALYSIS_RUN_CTX: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "_ANALYSIS_RUN_CTX", default=None,
)


async def _run_reproduce_script(
    *,
    script: Path,
    cwd: Path,
    env: dict[str, str],
    timeout: int,
) -> _ScriptResult:
    """复现脚本统一执行入口：开发态子进程 / 冻结态 frozen_exec 适配层。"""
    if _routes_override("_is_frozen", _is_frozen, _ORIG_IS_FROZEN)():
        frozen_runner = _routes_override(
            "_run_reproduce_script_frozen",
            _run_reproduce_script_frozen,
            _ORIG_RUN_REPRODUCE_SCRIPT_FROZEN,
        )
        return await frozen_runner(script=script, cwd=cwd, env=env, timeout=timeout)
    ctx = _ANALYSIS_RUN_CTX.get(None)
    cancel_event = ctx.get("cancel_event") if isinstance(ctx, dict) else None
    if isinstance(cancel_event, asyncio.Event) and subprocess.run is _ORIG_SUBPROCESS_RUN:
        proc = subprocess.Popen(
            [sys.executable, str(script)],
            cwd=str(cwd),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert ctx is not None
        ctx["proc"] = proc
        comm_task = asyncio.ensure_future(asyncio.to_thread(proc.communicate, timeout=timeout))
        cancel_task = asyncio.ensure_future(cancel_event.wait())
        try:
            done, _ = await asyncio.wait(
                {comm_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_task in done and comm_task not in done:
                raise asyncio.CancelledError()
            try:
                stdout_str, stderr_str = await comm_task
            except subprocess.TimeoutExpired:
                if proc.poll() is None:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                try:
                    await asyncio.to_thread(proc.communicate, timeout=2.0)
                except Exception:
                    pass
                raise
            return _ScriptResult(proc.returncode or 0, stdout_str or "", stderr_str or "")
        finally:
            cancel_task.cancel()
            try:
                if proc.poll() is None:
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                    try:
                        await asyncio.wait_for(asyncio.shield(comm_task), timeout=0.5)
                    except (asyncio.TimeoutError, Exception):
                        pass
                    if proc.poll() is None:
                        try:
                            proc.kill()
                        except OSError:
                            pass
                        try:
                            await asyncio.to_thread(proc.wait, timeout=1.0)
                        except Exception:
                            pass
            except asyncio.CancelledError:
                if proc.poll() is None:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=1.0)
                    except Exception:
                        pass
                raise
            finally:
                if not comm_task.done():
                    comm_task.cancel()
                    comm_task.add_done_callback(
                        lambda t: t.exception() if not t.cancelled() else None,
                    )
                else:
                    with suppress(BaseException):
                        comm_task.exception()
                for pipe in (proc.stdout, proc.stderr):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except Exception:
                            pass
                ctx["proc"] = None
    completed = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, str(script)],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        # CREATE_NO_WINDOW：Windows 下防子进程弹终端窗口（其它平台为 0）
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return _ScriptResult(completed.returncode, completed.stdout or "", completed.stderr or "")


_ORIG_RUN_REPRODUCE_SCRIPT = _run_reproduce_script


_CAPTURE_IGNORE_PARTS = frozenset({".ra", ".git", "__pycache__", "node_modules"})


def _snapshot_dir_mtimes(base: Path) -> dict[Path, tuple[int, int]]:
    """Record (size, mtime_ns) of non-internal files under *base* for post-run output capture."""
    snap: dict[Path, tuple[int, int]] = {}
    if not base.is_dir():
        return snap
    for item in base.rglob("*"):
        try:
            rel = item.relative_to(base)
        except ValueError:
            continue
        if any(part in _CAPTURE_IGNORE_PARTS for part in rel.parts):
            continue
        if item.is_file():
            try:
                st = item.stat()
                snap[rel] = (st.st_size, st.st_mtime_ns)
            except OSError:
                continue
    return snap


def _capture_cwd_outputs(exec_cwd: Path, output_dir: Path, before: dict[Path, tuple[int, int]]) -> None:
    """Copy files newly created or modified inside *exec_cwd* into isolated *output_dir*."""
    after = _snapshot_dir_mtimes(exec_cwd)
    for rel, stat_sig in after.items():
        if before.get(rel) == stat_sig:
            continue
        dest = output_dir / rel
        if dest.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(exec_cwd / rel, dest)


async def _reproduce_analysis(
    *,
    store,
    run_id: str,
    project_id: str,
    script: Path,
    root: Path,
    inputs: dict,
    parameters: dict,
    environment: dict,
) -> None:
    """Run a recorded script off the request path using a stable env contract."""
    from ..tools.exec_provider import sanitized_exec_env

    # 复现产物落到 .ra/analysis_runs/<run_id>，避免 GET /api/runs 扫描 writing_outputs/
    # 时把分析复现目录误当成无 run.json 的「legacy」论文运行。
    output_dir = root / ".ra" / "analysis_runs" / run_id
    output_dir.mkdir(parents=True, exist_ok=True)
    env = sanitized_exec_env()
    env.update({
        "RA_ANALYSIS_RUN_ID": run_id,
        "RA_ANALYSIS_OUTPUT_DIR": str(output_dir),
        "RA_ANALYSIS_INPUTS_JSON": json.dumps(inputs, ensure_ascii=False),
        "RA_ANALYSIS_PARAMETERS_JSON": json.dumps(parameters, ensure_ascii=False),
    })
    try:
        raw_cwd = str(inputs.get("cwd") or "").strip() if isinstance(inputs, dict) else ""
        exec_cwd = root
        if raw_cwd:
            cand_cwd = Path(raw_cwd)
            if not cand_cwd.is_absolute():
                cand_cwd = root / cand_cwd
            try:
                fenced_cwd = safe_resolve(cand_cwd, root)
            except (ValueError, OSError) as exc:
                raise ValueError(f"记录的工作目录越界：{raw_cwd}") from exc
            if not fenced_cwd.is_dir():
                raise ValueError(f"记录的工作目录不存在：{raw_cwd}")
            exec_cwd = fenced_cwd

        before_snap = await asyncio.to_thread(_snapshot_dir_mtimes, exec_cwd)
        runner = _routes_override(
            "_run_reproduce_script",
            _run_reproduce_script,
            _ORIG_RUN_REPRODUCE_SCRIPT,
        )
        completed = await runner(script=script, cwd=exec_cwd, env=env, timeout=3600)
        await asyncio.to_thread(_capture_cwd_outputs, exec_cwd, output_dir, before_snap)
        raw_input_files = inputs.get("__input_files__")
        input_files: list[Any] = raw_input_files if isinstance(raw_input_files, list) else []
        current_snapshot = await asyncio.to_thread(
            snapshot_input_files,
            root,
            [str(item.get("path")) for item in input_files if isinstance(item, dict)],
        )
        raw_prev_schemas = inputs.get("__schemas__")
        previous_schemas: dict[str, Any] = raw_prev_schemas if isinstance(raw_prev_schemas, dict) else {}
        raw_curr_schemas = current_snapshot.get("schemas")
        current_schemas: dict[str, Any] = raw_curr_schemas if isinstance(raw_curr_schemas, dict) else {}
        changes = schema_changes(previous_schemas, current_schemas)
        previous_files = {
            str(item.get("path")): item.get("sha256")
            for item in input_files
            if isinstance(item, dict)
        }
        raw_curr_files = current_snapshot.get("files")
        curr_file_list: list[Any] = raw_curr_files if isinstance(raw_curr_files, list) else []
        current_files = {
            str(item.get("path")): item.get("sha256")
            for item in curr_file_list
            if isinstance(item, dict)
        }
        file_changes = [
            {"path": path, "before": previous_files.get(path), "after": current_files.get(path)}
            for path in sorted(set(previous_files) | set(current_files))
            if previous_files.get(path) != current_files.get(path)
        ]
        raw_recorded_rt = environment.get("__runtime__")
        recorded_runtime: dict[str, Any] = raw_recorded_rt if isinstance(raw_recorded_rt, dict) else {}
        current_runtime = runtime_environment(root)
        environment_changes = schema_changes(recorded_runtime, current_runtime)
        figure_exts = {".png", ".jpg", ".jpeg", ".svg", ".webp"}
        generated_figures: list[str] = []
        generated_files: list[str] = []
        if output_dir.is_dir():
            for fp in sorted(output_dir.rglob("*")):
                if not fp.is_file():
                    continue
                try:
                    rel_ws = str(fp.relative_to(root)).replace("\\", "/")
                except ValueError:
                    continue
                generated_files.append(rel_ws)
                if fp.suffix.lower() in figure_exts:
                    generated_figures.append(rel_ws)
        outputs: dict[str, Any] = {
            "artifact_dir": str(output_dir.relative_to(root)).replace("\\", "/"),
            "figures": generated_figures,
            "files": generated_files,
            "input_schema_changes": changes,
            "input_file_changes": file_changes,
            "environment_changes": environment_changes,
        }

        # A+ 阶段 2 / F-3：把复现产物纳入版本历史。
        #
        # 复现脚本经 subprocess 在请求循环之外写文件，**完全绕开 ToolRegistry**
        # ——产物此前只出现在 outputs_json 里，出错后无法 diff 也无法恢复。
        # 这里走显式 opt-in 的 record_tree（不采用 atomic_write_text 全局钩子：
        # 版本存储自身用它写 index.json，会造成「写索引→记变更→又写索引」的
        # 递归）。缺口如实上报，不留静默。
        try:
            from ..artifacts.versioning import ArtifactVersionStore

            def _record_outputs() -> dict[str, Any]:
                vs = ArtifactVersionStore(root)
                scan = vs.record_tree(output_dir, tool=f"analysis:{run_id}")
                if not scan.get("recorded"):
                    recorded = 0
                    for fp in sorted(output_dir.rglob("*")):
                        if fp.is_file() and not fp.is_symlink() and fp.stat().st_size <= 32 * 1024 * 1024:
                            if vs.record(fp, None, fp.read_bytes(), tool=f"analysis:{run_id}") is not None:
                                recorded += 1
                    scan["recorded"] = recorded
                return scan

            scan = await asyncio.to_thread(_record_outputs)
            if scan.get("skipped_oversized") or scan.get("truncated"):
                LOG.warning(
                    "复现产物版本登记存在缺口 run=%s %s",
                    run_id[:8],
                    scan,
                )
            outputs["versioned_artifacts"] = scan
        except Exception:  # noqa: BLE001 —— 版本登记失败不能影响复现结果本身
            LOG.warning("复现产物版本登记失败 run=%s", run_id[:8], exc_info=True)

        await asyncio.to_thread(
            store.finish_analysis_run,
            run_id,
            status="complete" if completed.returncode == 0 else "failed",
            outputs=outputs,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
            exit_code=completed.returncode,
        )
        if completed.returncode != 0:
            await asyncio.to_thread(
                store.create_quality_item,
                project_id=project_id,
                object_type="analysis_run",
                object_id=run_id,
                gate="reproducibility",
                severity="error",
                message="复现脚本退出码非零",
                details={"exit_code": completed.returncode},
            )
        if changes or file_changes or environment_changes:
            await asyncio.to_thread(
                store.create_quality_item,
                project_id=project_id,
                object_type="analysis_run",
                object_id=run_id,
                gate="input_schema",
                severity="warning",
                message="复现时输入、schema 或运行环境已变化",
                details={
                    "schema_changes": changes,
                    "file_changes": file_changes,
                    "environment_changes": environment_changes,
                },
            )
        await asyncio.to_thread(
            store.create_notification,
            project_id=project_id,
            kind="analysis_complete" if completed.returncode == 0 else "analysis_failed",
            title="分析复现已完成" if completed.returncode == 0 else "分析复现失败",
            message=f"运行 {run_id[:8]} · exit={completed.returncode}",
            object_type="analysis_run",
            object_id=run_id,
        )
    except asyncio.CancelledError:
        try:
            await asyncio.shield(
                asyncio.to_thread(
                    store.finish_analysis_run,
                    run_id,
                    status="cancelled",
                    outputs={},
                    stderr="分析运行已停止",
                    exit_code=-1,
                )
            )
        except Exception:  # noqa: BLE001
            pass
        raise
    except Exception as exc:
        await asyncio.to_thread(
            store.finish_analysis_run,
            run_id,
            status="failed",
            outputs={},
            stderr=str(exc),
            exit_code=-1,
        )
        await asyncio.to_thread(
            store.create_quality_item,
            project_id=project_id,
            object_type="analysis_run",
            object_id=run_id,
            gate="reproducibility",
            severity="error",
            message=f"复现执行失败：{exc}",
        )


_ORIG_REPRODUCE_ANALYSIS = _reproduce_analysis

_ANALYSIS_CONFIRM_DETAIL = (
    "执行分析脚本需要显式确认：请在请求体传入 confirm=true 或设置请求头 X-RA-Confirmed: 1"
)


def _is_analysis_confirmed(request: Request, body: dict[str, Any] | None) -> bool:
    """Require explicit user confirmation before launching local Python scripts."""
    header = (request.headers.get("x-ra-confirmed") or "").strip().lower()
    if header in {"1", "true"}:
        return True
    return isinstance(body, dict) and body.get("confirm") is True


def _spawn_analysis_task(
    request: Request,
    *,
    repro_fn: Any,
    store: Any,
    run: dict[str, Any],
    project_id: str,
    script: Path,
    root: Path,
) -> asyncio.Task[Any]:
    """Launch an analysis reproduction task and register its stop handle on app.state."""
    run_id = str(run["id"])
    cancel_event = asyncio.Event()
    handle: dict[str, Any] = {
        "run_id": run_id,
        "project_id": project_id,
        "cancel_event": cancel_event,
        "proc": None,
        "task": None,
    }
    handles = getattr(request.app.state, "analysis_run_handles", None)
    if not isinstance(handles, dict):
        handles = {}
        request.app.state.analysis_run_handles = handles
    handles[run_id] = handle

    async def _runner_wrapper() -> None:
        tok = _ANALYSIS_RUN_CTX.set(handle)
        try:
            await repro_fn(
                store=store,
                run_id=run_id,
                project_id=project_id,
                script=script,
                root=root,
                inputs=run.get("inputs") or {},
                parameters=run.get("parameters") or {},
                environment=run.get("environment") or {},
            )
        finally:
            _ANALYSIS_RUN_CTX.reset(tok)
            if handles.get(run_id) is handle:
                handles.pop(run_id, None)

    task = asyncio.create_task(_runner_wrapper())
    handle["task"] = task
    request.app.state.analysis_tasks = getattr(request.app.state, "analysis_tasks", set())
    request.app.state.analysis_tasks.add(task)
    task.add_done_callback(request.app.state.analysis_tasks.discard)
    return task


@router.post("/analysis/runs/{run_id}/rerun")
async def rerun_analysis_run(run_id: str, request: Request):
    from . import routes as _routes

    body: dict[str, Any] = {}
    raw_body = await request.body()
    if raw_body.strip():
        try:
            parsed = json.loads(raw_body)
        except (ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail="请求体必须是合法的 JSON 对象") from exc
        if not isinstance(parsed, dict):
            raise HTTPException(status_code=400, detail="请求体必须是合法的 JSON 对象")
        body = parsed
    if not _is_analysis_confirmed(request, body):
        raise HTTPException(status_code=400, detail=_ANALYSIS_CONFIRM_DETAIL)

    store, project_id = _routes._research_store(request)
    original = await asyncio.to_thread(_get_analysis_run, store, project_id, run_id)
    if original is None:
        raise HTTPException(status_code=404, detail="分析运行不存在")
    script_raw = str(original.get("script_path") or "")
    if not script_raw:
        raise HTTPException(status_code=422, detail="该运行没有可复现脚本")
    root = _routes._project_root(request)
    try:
        candidate = Path(script_raw)
        script = safe_resolve(candidate if candidate.is_absolute() else (root / candidate), root)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="脚本路径越界，拒绝执行") from exc
    if not script.is_file() or script.suffix.lower() != ".py":
        raise HTTPException(status_code=422, detail="复现脚本不存在或不是 Python 文件")
    fresh = await asyncio.to_thread(
        store.create_analysis_run,
        project_id=project_id,
        script_path=str(script),
        inputs=original.get("inputs") if isinstance(original.get("inputs"), dict) else {},
        parameters=original.get("parameters") if isinstance(original.get("parameters"), dict) else {},
        environment=original.get("environment") if isinstance(original.get("environment"), dict) else {},
    )
    await asyncio.to_thread(
        store.add_provenance_edge,
        project_id=project_id,
        from_type="analysis_run",
        from_id=run_id,
        to_type="analysis_run",
        to_id=fresh["id"],
        relation="reproduced_from",
    )
    repro_fn = _routes_override(
        "_reproduce_analysis",
        _reproduce_analysis,
        _ORIG_REPRODUCE_ANALYSIS,
    )
    _spawn_analysis_task(
        request,
        repro_fn=repro_fn,
        store=store,
        run=fresh,
        project_id=project_id,
        script=script,
        root=root,
    )
    return {"run": fresh, "source_run_id": run_id, "status": "queued"}


@router.post("/analysis/runs/{run_id}/stop")
async def stop_analysis_run(run_id: str, request: Request):
    """Cooperatively stop a running analysis run and terminate its subprocess."""
    from . import routes as _routes

    store, project_id = _routes._research_store(request)
    run = await asyncio.to_thread(_get_analysis_run, store, project_id, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="分析运行不存在")

    handles = getattr(request.app.state, "analysis_run_handles", None) or {}
    handle = handles.get(run_id)
    if handle is not None:
        cancel_ev = handle.get("cancel_event")
        if isinstance(cancel_ev, asyncio.Event):
            cancel_ev.set()
        proc = handle.get("proc")
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        task = handle.get("task")
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=2.0)
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass

    latest = await asyncio.to_thread(_get_analysis_run, store, project_id, run_id)
    if latest is not None and latest.get("status") in {"running", "queued", "stopping"}:
        latest = await asyncio.to_thread(
            store.finish_analysis_run,
            run_id,
            status="cancelled",
            outputs=latest.get("outputs") if isinstance(latest.get("outputs"), dict) else {},
            stdout=str(latest.get("stdout_preview") or ""),
            stderr=str(latest.get("stderr_preview") or "") or "分析运行已停止",
            exit_code=-1,
        )
    elif handle is None and run.get("status") not in {"running", "queued", "stopping"}:
        raise HTTPException(status_code=409, detail="该分析运行已结束，无法停止")
    return {"ok": True, "run": latest, "status": (latest or {}).get("status", "cancelled")}


@router.post("/analysis/runs/start")
async def start_analysis_run(request: Request):
    """Launch a new reproducible analysis run for a workspace Python script."""
    from . import routes as _routes

    body = await _routes._json_dict(request)
    if not _is_analysis_confirmed(request, body):
        raise HTTPException(status_code=400, detail=_ANALYSIS_CONFIRM_DETAIL)
    raw_script = str(body.get("script_path") or "").strip()
    if not raw_script:
        raise HTTPException(status_code=422, detail="缺少脚本路径")
    root = _routes._project_root(request)
    cand = Path(raw_script)
    try:
        script = safe_resolve(cand if cand.is_absolute() else (root / cand), root)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="脚本路径越界，拒绝执行") from exc
    if not script.is_file() or script.suffix.lower() != ".py":
        raise HTTPException(status_code=422, detail="分析脚本不存在或不是 Python 文件")

    store, project_id = _routes._research_store(request)
    raw_inputs = body.get("inputs")
    inputs = dict(raw_inputs) if isinstance(raw_inputs, dict) else {}
    raw_params = body.get("parameters")
    parameters = dict(raw_params) if isinstance(raw_params, dict) else {}
    raw_env = body.get("environment")
    environment = dict(raw_env) if isinstance(raw_env, dict) else {}
    if "__runtime__" not in environment:
        environment["__runtime__"] = await asyncio.to_thread(runtime_environment, root)

    run = await asyncio.to_thread(
        store.create_analysis_run,
        project_id=project_id,
        script_path=str(script),
        inputs=inputs,
        parameters=parameters,
        environment=environment,
        research_run_id=body.get("research_run_id"),
        task_id=body.get("task_id"),
    )
    repro_fn = _routes_override(
        "_reproduce_analysis",
        _reproduce_analysis,
        _ORIG_REPRODUCE_ANALYSIS,
    )
    _spawn_analysis_task(
        request,
        repro_fn=repro_fn,
        store=store,
        run=run,
        project_id=project_id,
        script=script,
        root=root,
    )
    return {"run": run, "status": "queued"}
