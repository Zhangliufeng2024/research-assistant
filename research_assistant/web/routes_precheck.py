"""REST API sub-router for the pre-submission check (投稿前体检) workflow.

Provides a dedicated deterministic executor for ``pre_submission_check``:

- ``POST /precheck/run``: run the check on a workspace ``.docx`` path or an uploaded
  ``.docx`` (plus optional ``.bib`` / data file) and persist the structured report;
- ``GET /precheck/runs/{run_id}``: reload a saved report;
- ``GET /precheck/runs/{run_id}/annotated.docx``: download the optional issue-list copy;
- ``GET /precheck/factory-card/{paper_name}``: same-rubric factory card built from a
  paper run's ``gates_report.json`` for the task detail view.

The workflow is registered in ``workflows.registry`` with
``specialized_executor="pre_submission_check"``; this router is the executor entrypoint
(no LLM writing role involved).  Generic ``build_task_dispatcher`` execution is not used
for this workflow.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from ..core import safe_resolve
from ..gates.manuscript_adapter import (
    MAX_MANUSCRIPT_FILE_BYTES,
    ManuscriptError,
    ManuscriptFormatError,
    ManuscriptPathTraversalError,
    ManuscriptSecurityError,
    ManuscriptSizeError,
    ManuscriptZipBombError,
)
from ..gates.pre_submission_check import build_factory_card, run_pre_submission_check
from .chat_protocol import _safe_upload_name
from .routes_papers import _content_disposition, _safe_run_dir

router = APIRouter()

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PRECHECK_TIMEOUT_SECONDS = 300.0
MAX_DOCX_UPLOAD_BYTES = MAX_MANUSCRIPT_FILE_BYTES
MAX_AUX_UPLOAD_BYTES = 20 * 1024 * 1024
_UPLOAD_CHUNK_BYTES = 64 * 1024
_RUN_ID_RE = re.compile(r"^[0-9a-f]{8,32}$")
_DATA_EXTENSIONS = frozenset({".json", ".csv", ".tsv"})


def _root_of(request: Request) -> Path:
    return Path(getattr(request.app.state, "cwd", None) or Path.cwd()).resolve()


def _as_dict(value: Any) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _rel_to_root(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _fence(root: Path, raw: str, *, must_exist: bool = True) -> Path:
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = safe_resolve(candidate, root)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="路径不合法或越出工作区") from exc
    if must_exist and not resolved.exists():
        raise HTTPException(status_code=404, detail="文件不存在")
    return resolved


def _parse_bool(raw: Any, default: bool = False) -> bool:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _parse_ratio(raw: Any, *, default: float, name: str) -> float:
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"{name} 必须为 0-1 之间的小数") from exc
    if value < 0 or value > 1:
        raise HTTPException(status_code=422, detail=f"{name} 必须为 0-1 之间的小数")
    return value


def _parse_expected_sections(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    text = str(raw).strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
    parts = re.split(r"[,，\n;；、]+", text)
    return [part.strip() for part in parts if part.strip()]


async def _save_upload(upload: Any, dest: Path, *, max_bytes: int, label: str) -> int:
    total = 0
    tmp_path: Path | None = None
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=dest.parent,
            prefix=".upload.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            while True:
                chunk = await upload.read(_UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    limit_mb = max(1, max_bytes // (1024 * 1024))
                    raise HTTPException(
                        status_code=413,
                        detail=f"{label}文件过大（>{limit_mb}MB），已拒绝解析",
                    )
                await asyncio.to_thread(fh.write, chunk)
        os.replace(tmp_path, dest)
        tmp_path = None
        return total
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _collect_uploads(form: Any) -> list[tuple[str, Any]]:
    items = form.multi_items() if hasattr(form, "multi_items") else list(form.items())
    return [
        (str(key), value)
        for key, value in items
        if hasattr(value, "filename") and hasattr(value, "read")
    ]


def _form_str(form: Any, key: str) -> str:
    value = form.get(key)
    if value is None or hasattr(value, "filename"):
        return ""
    return str(value)


def _allocate_output_dir(root: Path, run_id: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = root / "writing_outputs"
    candidate = base / f"precheck_{stamp}_{run_id[:6]}"
    try:
        safe_resolve(candidate, root)
    except ValueError:
        candidate = root / f"precheck_{stamp}_{run_id[:6]}"
    candidate.mkdir(parents=True, exist_ok=True)
    return candidate


def _prepare_output_dir(root: Path, raw: Any, run_id: str) -> Path:
    text = str(raw or "").strip()
    if not text:
        return _allocate_output_dir(root, run_id)
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = safe_resolve(candidate, root)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="输出目录越出工作区") from exc
    if resolved.exists() and not resolved.is_dir():
        raise HTTPException(status_code=422, detail="输出目录不是目录")
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def _write_meta(work_dir: Path, meta: dict[str, Any]) -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _read_meta(root: Path, run_id: str) -> tuple[Path, dict[str, Any]]:
    if not _RUN_ID_RE.match(run_id or ""):
        raise HTTPException(status_code=400, detail="run_id 不合法")
    work_dir = root / ".ra" / "precheck" / run_id
    meta_path = work_dir / "meta.json"
    if not meta_path.is_file():
        raise HTTPException(status_code=404, detail="体检记录不存在")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail="体检记录损坏") from exc
    if not isinstance(meta, dict):
        raise HTTPException(status_code=422, detail="体检记录损坏")
    return work_dir, meta


async def _run_and_respond(
    *,
    request: Request,
    root: Path,
    docx_path: Path,
    bib_path: Path | None,
    data_path: Path | None,
    output_dir: Path,
    expected_sections: list[str],
    export_annotated: bool,
    min_pass_rate: float,
    max_exemption_ratio: float,
    max_non_doi_carrier_ratio: float,
    run_id: str,
    docx_name: str,
) -> dict[str, Any]:
    try:
        report = await asyncio.wait_for(
            run_pre_submission_check(
                docx_path,
                bib_path=bib_path,
                data_path=data_path,
                expected_sections=expected_sections,
                source_store=getattr(request.app.state, "source_store", None),
                output_dir=output_dir,
                sandbox=root,
                min_pass_rate=min_pass_rate,
                max_exemption_ratio=max_exemption_ratio,
                max_non_doi_carrier_ratio=max_non_doi_carrier_ratio,
                export_annotated=export_annotated,
            ),
            timeout=PRECHECK_TIMEOUT_SECONDS,
        )
    except ManuscriptZipBombError as exc:
        raise HTTPException(status_code=413, detail=f"稿件疑似压缩包炸弹，已拒绝解析：{exc}") from exc
    except ManuscriptSizeError as exc:
        raise HTTPException(status_code=413, detail=f"稿件超过大小上限：{exc}") from exc
    except ManuscriptPathTraversalError as exc:
        raise HTTPException(status_code=403, detail=f"稿件容器包含非法路径：{exc}") from exc
    except ManuscriptSecurityError as exc:
        raise HTTPException(status_code=403, detail=f"稿件安全校验失败：{exc}") from exc
    except ManuscriptFormatError as exc:
        raise HTTPException(status_code=422, detail=f"稿件格式无法解析：{exc}") from exc
    except ManuscriptError as exc:
        raise HTTPException(status_code=422, detail=f"稿件处理失败：{exc}") from exc
    except (TimeoutError, asyncio.TimeoutError) as exc:
        raise HTTPException(status_code=504, detail="投稿前体检执行超时") from exc

    outputs = report.get("outputs") or {}
    files = {
        "report_json": _rel_to_root(Path(outputs["report_json"]), root)
        if outputs.get("report_json")
        else None,
        "report_md": _rel_to_root(Path(outputs["report_md"]), root)
        if outputs.get("report_md")
        else None,
        "annotated_docx": _rel_to_root(Path(outputs["annotated_docx"]), root)
        if outputs.get("annotated_docx")
        else None,
    }
    meta = {
        "run_id": run_id,
        "workflow_id": "pre_submission_check",
        "created_at": report.get("generated_at"),
        "docx_name": docx_name,
        "output_dir": _rel_to_root(output_dir, root),
        "files": files,
    }
    work_dir = root / ".ra" / "precheck" / run_id
    await asyncio.to_thread(_write_meta, work_dir, meta)
    return {
        "ok": True,
        "run_id": run_id,
        "workflow_id": "pre_submission_check",
        "output_dir": meta["output_dir"],
        "report": report,
        "files": files,
    }


@router.post("/precheck/run")
async def run_precheck(request: Request):
    """Trigger the deterministic pre-submission check on an external .docx manuscript."""
    root = _root_of(request)
    content_type = request.headers.get("content-type", "")
    run_id = uuid.uuid4().hex[:12]

    if "multipart/form-data" in content_type:
        form = await request.form()
        uploads = _collect_uploads(form)
        if not uploads:
            raise HTTPException(status_code=422, detail="未上传 .docx 稿件（字段名 file）")
        by_key = dict(uploads)
        docx_upload = (
            by_key.get("file")
            or by_key.get("docx")
            or by_key.get("manuscript")
            or uploads[0][1]
        )
        raw_name = str(getattr(docx_upload, "filename", "") or "")
        if Path(raw_name).suffix.lower() != ".docx":
            raise HTTPException(status_code=415, detail="稿件必须是 .docx 文件")
        work_dir = root / ".ra" / "precheck" / run_id
        upload_dir = work_dir / "uploads"
        safe_docx = _safe_upload_name(raw_name or "manuscript.docx")
        docx_path = upload_dir / safe_docx
        await _save_upload(
            docx_upload, docx_path, max_bytes=MAX_DOCX_UPLOAD_BYTES, label="稿件"
        )
        bib_path: Path | None = None
        bib_upload = by_key.get("bib") or by_key.get("bib_file")
        if bib_upload is not None:
            bib_name = str(getattr(bib_upload, "filename", "") or "")
            if Path(bib_name).suffix.lower() != ".bib":
                raise HTTPException(status_code=415, detail="参考文献文件必须是 .bib")
            bib_path = upload_dir / _safe_upload_name(bib_name or "references.bib")
            await _save_upload(
                bib_upload, bib_path, max_bytes=MAX_AUX_UPLOAD_BYTES, label=".bib "
            )
        data_path: Path | None = None
        data_upload = by_key.get("data") or by_key.get("data_file")
        if data_upload is not None:
            data_name = str(getattr(data_upload, "filename", "") or "")
            if Path(data_name).suffix.lower() not in _DATA_EXTENSIONS:
                raise HTTPException(
                    status_code=415, detail="数据文件仅支持 .json / .csv / .tsv"
                )
            data_path = upload_dir / _safe_upload_name(data_name or "data.json")
            await _save_upload(
                data_upload, data_path, max_bytes=MAX_AUX_UPLOAD_BYTES, label="数据"
            )
        expected_sections = _parse_expected_sections(_form_str(form, "expected_sections"))
        export_annotated = _parse_bool(_form_str(form, "export_annotated"))
        min_pass_rate = _parse_ratio(
            _form_str(form, "min_pass_rate"), default=0.90, name="min_pass_rate"
        )
        max_exemption_ratio = _parse_ratio(
            _form_str(form, "max_exemption_ratio"), default=0.75, name="max_exemption_ratio"
        )
        max_non_doi_carrier_ratio = _parse_ratio(
            _form_str(form, "max_non_doi_carrier_ratio"),
            default=0.25,
            name="max_non_doi_carrier_ratio",
        )
        output_dir = _prepare_output_dir(root, _form_str(form, "output_dir"), run_id)
        return await _run_and_respond(
            request=request,
            root=root,
            docx_path=docx_path,
            bib_path=bib_path,
            data_path=data_path,
            output_dir=output_dir,
            expected_sections=expected_sections,
            export_annotated=export_annotated,
            min_pass_rate=min_pass_rate,
            max_exemption_ratio=max_exemption_ratio,
            max_non_doi_carrier_ratio=max_non_doi_carrier_ratio,
            run_id=run_id,
            docx_name=safe_docx,
        )

    try:
        body = await request.json()
    except Exception as exc:  # noqa: BLE001 — 畸形 JSON 统一 422
        raise HTTPException(status_code=422, detail="请求体必须为 JSON 或 multipart/form-data") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="请求体必须为 JSON 对象")
    raw_docx = str(body.get("docx_path") or "").strip()
    if not raw_docx:
        raise HTTPException(status_code=422, detail="docx_path 不能为空（外部 .docx 稿件必选）")
    json_docx_path = _fence(root, raw_docx)
    if json_docx_path.suffix.lower() != ".docx":
        raise HTTPException(status_code=415, detail="稿件必须是 .docx 文件")
    if not json_docx_path.is_file():
        raise HTTPException(status_code=404, detail="稿件文件不存在")

    json_bib_path: Path | None = None
    raw_bib = str(body.get("bib_path") or "").strip()
    if raw_bib:
        json_bib_path = _fence(root, raw_bib)
        if json_bib_path.suffix.lower() != ".bib":
            raise HTTPException(status_code=415, detail="参考文献文件必须是 .bib")
        if not json_bib_path.is_file():
            raise HTTPException(status_code=404, detail="参考文献文件不存在")

    json_data_path: Path | None = None
    raw_data = str(body.get("data_path") or "").strip()
    if raw_data:
        json_data_path = _fence(root, raw_data)
        if json_data_path.suffix.lower() not in _DATA_EXTENSIONS:
            raise HTTPException(status_code=415, detail="数据文件仅支持 .json / .csv / .tsv")
        if not json_data_path.is_file():
            raise HTTPException(status_code=404, detail="数据文件不存在")

    expected_sections = _parse_expected_sections(body.get("expected_sections"))
    export_annotated = _parse_bool(body.get("export_annotated"))
    min_pass_rate = _parse_ratio(
        body.get("min_pass_rate"), default=0.90, name="min_pass_rate"
    )
    max_exemption_ratio = _parse_ratio(
        body.get("max_exemption_ratio"), default=0.75, name="max_exemption_ratio"
    )
    max_non_doi_carrier_ratio = _parse_ratio(
        body.get("max_non_doi_carrier_ratio"),
        default=0.25,
        name="max_non_doi_carrier_ratio",
    )
    output_dir = _prepare_output_dir(root, body.get("output_dir"), run_id)
    return await _run_and_respond(
        request=request,
        root=root,
        docx_path=json_docx_path,
        bib_path=json_bib_path,
        data_path=json_data_path,
        output_dir=output_dir,
        expected_sections=expected_sections,
        export_annotated=export_annotated,
        min_pass_rate=min_pass_rate,
        max_exemption_ratio=max_exemption_ratio,
        max_non_doi_carrier_ratio=max_non_doi_carrier_ratio,
        run_id=run_id,
        docx_name=json_docx_path.name,
    )


@router.get("/precheck/runs/{run_id}")
async def get_precheck_run(run_id: str, request: Request):
    root = _root_of(request)
    _work_dir, meta = await asyncio.to_thread(_read_meta, root, run_id)
    files = _as_dict(meta.get("files"))
    report_rel = files.get("report_json")
    report: dict[str, Any] | None = None
    if isinstance(report_rel, str) and report_rel:
        try:
            report_path = safe_resolve(root / report_rel, root)
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (ValueError, OSError, json.JSONDecodeError):
            report = None
    return {"ok": True, "meta": meta, "report": report}


@router.get("/precheck/runs/{run_id}/annotated.docx")
async def download_precheck_annotated(run_id: str, request: Request):
    root = _root_of(request)
    _work_dir, meta = await asyncio.to_thread(_read_meta, root, run_id)
    files = _as_dict(meta.get("files"))
    rel = files.get("annotated_docx")
    if not isinstance(rel, str) or not rel:
        raise HTTPException(status_code=404, detail="本次体检未生成问题清单版 .docx")
    try:
        target = safe_resolve(root / rel, root)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="路径不合法") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="问题清单版 .docx 不存在")
    stem = Path(str(meta.get("docx_name") or target.name)).stem or "manuscript"
    return FileResponse(
        path=str(target),
        media_type=DOCX_MEDIA_TYPE,
        headers={
            "Content-Disposition": _content_disposition(
                "attachment", f"{stem}_问题清单版.docx"
            )
        },
    )


@router.get("/precheck/factory-card/{paper_name}")
async def get_factory_card(paper_name: str, request: Request):
    """Return the same-rubric factory check card for a completed paper run."""
    root = _root_of(request)
    output_folder = getattr(request.app.state, "output_folder", None)
    if output_folder:
        output_path = Path(output_folder)
    else:
        output_path = root / "writing_outputs"
    try:
        paper_dir = _safe_run_dir(output_path, paper_name)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="路径不合法") from exc
    if not paper_dir.is_dir():
        raise HTTPException(status_code=404, detail="文档不存在")
    gates_path = paper_dir / "gates_report.json"
    if not gates_path.is_file():
        raise HTTPException(status_code=404, detail="尚未生成质量门控结果（gates_report.json）")
    try:
        gates_data = await asyncio.to_thread(
            lambda: json.loads(gates_path.read_text(encoding="utf-8"))
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail="质量门控结果损坏") from exc
    if not isinstance(gates_data, dict):
        raise HTTPException(status_code=422, detail="质量门控结果格式不合法")
    card = build_factory_card(gates_data)
    card["paper_name"] = paper_name
    precheck_report = paper_dir / "precheck_report.json"
    if precheck_report.is_file():
        card["precheck_report_path"] = _rel_to_root(precheck_report, root)
    return card


__all__ = ["router"]
