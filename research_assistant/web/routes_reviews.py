"""REST API sub-router for artifact reviews, preview/diff, and revision dispatch.

从 ``research_assistant/web/routes.py`` 拆分（Phase 5 模块化）。

API 冻结标记（V2 阶段 4-2）：
本模块全部 7 个端点（审阅列表/详情/来源/provenance/预览/差异、``request-changes``
与创建审阅）当前前端无消费者，按非破坏性冻结方案保留为内部接口：OpenAPI summary
标注 ``[internal]``，成功响应统一附带 ``X-RA-API-Status: internal`` 头。
后续决策（接线或删除）见 ``PROJECT_STATUS.md``「已知问题 / 边界」。
"""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.routing import APIRoute

from ..config import resolve_model
from ..core import safe_resolve
from .routes_export import _project_root
from .routes_papers import _routes_override
from .workspace import _docx_preview

if TYPE_CHECKING:
    from ..runtime.platform_store import PlatformStore

API_STATUS_HEADER = "X-RA-API-Status"
API_STATUS_INTERNAL = "internal"


class _InternalAPIRoute(APIRoute):
    """为冻结的内部接口成功响应附加 ``X-RA-API-Status: internal``（不改变行为）。"""

    def get_route_handler(self):
        original_handler = super().get_route_handler()

        async def _handler(request: Request) -> Response:
            response = await original_handler(request)
            response.headers[API_STATUS_HEADER] = API_STATUS_INTERNAL
            return response

        return _handler


router = APIRouter(route_class=_InternalAPIRoute)
LOG = logging.getLogger(__name__)

_ORIG_SAFE_RESOLVE = safe_resolve

_ARTIFACT_TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".rst", ".py", ".js", ".ts", ".tsx", ".json",
    ".csv", ".tsv", ".bib", ".log", ".yaml", ".yml", ".tex", ".html", ".htm",
    ".css", ".scss", ".xml", ".toml", ".ini", ".cfg", ".conf", ".sh", ".bat",
    ".ps1", ".sql",
}

#: RA-PROD-9：产物修订任务的步骤 id / 单次修订的最大回合数。
_ARTIFACT_REVISION_STEP_ID = "revise"
_ARTIFACT_REVISION_MAX_TURNS = 40

_ARTIFACT_REVISION_SYSTEM_PROMPT = """你是科研产物修订 Agent。

任务边界（必须遵守）：
1. 只允许修改 {artifact_path} 这一个文件，不得新建、删除或改写其他任何文件。
2. 先用 read_file 通读该文件，再依据审阅意见逐条修改；需要局部替换时优先用 edit_file。
3. 保留原文结构、引用编号与既有有效内容，不要整篇重写。
4. 审阅意见存在歧义时，按「最小必要改动」处理，并在最终回复中说明你的取舍。
5. 完成后用一两句话总结改了哪些地方。"""

_ARTIFACT_REVISION_DOCX_SYSTEM_PROMPT = """你是科研产物修订 Agent。

任务边界（必须遵守）：
1. 只允许修改 {artifact_path} 这一个文件，不得新建、删除或改写其他任何文件。
2. 这是 .docx 文档，禁止用 read_file 或 edit_file 直接读写二进制内容；请先用 read_document 通读该文件，再用 run_python（通过 python-docx 或 PaperBuilder）依据审阅意见原地修订该文件。
3. 保留原文结构、引用编号与既有有效内容，不要整篇重写。
4. 审阅意见存在歧义时，按「最小必要改动」处理，并在最终回复中说明你的取舍。
5. 完成后用一两句话总结改了哪些地方。"""


async def _json_dict(request: Request) -> dict[str, Any]:
    """Parse a JSON request body and ensure it is a JSON object (dict)."""
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="请求体必须是合法的 JSON 对象") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="请求体必须是合法的 JSON 对象")
    return body


def _research_store(request: Request) -> tuple[Any, str]:
    store = getattr(request.app.state, "platform_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="科研对象库不可用")
    return store, request.app.state.project["id"]


@router.get("/artifacts/reviews", summary="[internal] 列出产物审阅记录")
async def list_artifact_reviews(request: Request, status: str | None = None, limit: int = 200):
    """[internal] 冻结接口：前端暂无消费者；响应头 ``X-RA-API-Status: internal``。"""
    store, project_id = _research_store(request)
    return await asyncio.to_thread(store.list_artifact_reviews, project_id, status=status, limit=limit)


async def _artifact_review_or_404(review_id: str, request: Request) -> tuple[PlatformStore, dict[str, Any], Path]:
    safe_resolve_fn = _routes_override("safe_resolve", safe_resolve, _ORIG_SAFE_RESOLVE)
    store, project_id = _research_store(request)
    review = await asyncio.to_thread(store.get_artifact_review, review_id, project_id)
    if review is None:
        raise HTTPException(status_code=404, detail="产物审阅记录不存在")
    root = _project_root(request)
    try:
        target = safe_resolve_fn(root / str(review.get("artifact_path") or ""), root)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="产物路径越界，拒绝访问") from exc
    return store, review, target


@router.get("/artifacts/reviews/{review_id}", summary="[internal] 获取产物审阅详情")
async def get_artifact_review(review_id: str, request: Request):
    """[internal] 冻结接口：前端暂无消费者；响应头 ``X-RA-API-Status: internal``。"""
    store, review, _ = await _artifact_review_or_404(review_id, request)
    project_id = request.app.state.project["id"]
    return {
        "review": review,
        "provenance": [],
        "quality_items": await asyncio.to_thread(store.list_quality_items, project_id, object_type="artifact", object_id=review_id, limit=100),
    }


@router.get("/artifacts/reviews/{review_id}/provenance", summary="[internal] 获取审阅来源记录")
async def get_artifact_review_provenance(review_id: str, request: Request):
    """[internal] 冻结接口：前端暂无消费者；响应头 ``X-RA-API-Status: internal``。"""
    await _artifact_review_or_404(review_id, request)
    return []


@router.get("/artifacts/reviews/{review_id}/preview", summary="[internal] 预览审阅产物文件")
async def preview_artifact_review(review_id: str, request: Request):
    """[internal] 冻结接口：前端暂无消费者；响应头 ``X-RA-API-Status: internal``。"""
    _, review, target = await _artifact_review_or_404(review_id, request)

    def _read_preview() -> dict:
        if not target.is_file():
            raise HTTPException(status_code=404, detail="产物文件不存在")
        size = target.stat().st_size
        suffix = target.suffix.lower()
        if suffix in _ARTIFACT_TEXT_EXTENSIONS or suffix == "":
            with target.open("rb") as fh:
                data = fh.read(256 * 1024)
            return {
                "kind": "text", "path": review["artifact_path"],
                "content": data.decode("utf-8", errors="replace"),
                "truncated": size > len(data), "size": size,
            }
        if suffix == ".docx":
            docx_res = _docx_preview(target, size)
            if isinstance(docx_res, dict):
                return {**docx_res, "path": review["artifact_path"]}
            encoded_path = quote(str(review["artifact_path"]), safe="")
            return {
                "kind": "binary",
                "path": review["artifact_path"],
                "size": size,
                "mime": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "url": f"/api/workspace/file?path={encoded_path}&download=1",
            }
        mime, _ = mimetypes.guess_type(str(target))
        inline_preview = mime is not None and (
            (mime.startswith("image/") and mime != "image/svg+xml")
            or mime == "application/pdf"
        )
        encoded_path = quote(str(review["artifact_path"]), safe="")
        url = (
            f"/api/workspace/file?path={encoded_path}"
            if inline_preview
            else f"/api/workspace/file?path={encoded_path}&download=1"
        )
        return {
            "kind": "binary", "path": review["artifact_path"], "size": size,
            "mime": mime or "application/octet-stream",
            "url": url,
        }

    return await asyncio.to_thread(_read_preview)


@router.get("/artifacts/reviews/{review_id}/diff", summary="[internal] 获取审阅产物版本差异")
async def diff_artifact_review(review_id: str, request: Request):
    """[internal] 冻结接口：前端暂无消费者；响应头 ``X-RA-API-Status: internal``。"""
    _, review, _ = await _artifact_review_or_404(review_id, request)
    root = _project_root(request)
    artifact_path = review.get("artifact_path")

    def _load_diffs() -> list[dict]:
        from ..artifacts import ArtifactVersionStore
        vstore = ArtifactVersionStore(root)
        versions = vstore.list(limit=1000)
        changes = [item for item in versions if item.get("path") == artifact_path]
        result = []
        for item in changes[:20]:
            try:
                result.append(vstore.diff(str(item["id"])))
            except (KeyError, OSError):
                continue
        return result

    result = await asyncio.to_thread(_load_diffs)
    return {"artifact_path": artifact_path, "version": review.get("version"), "changes": result}


def _build_revision_tools(
    *,
    root: Path,
    target_parent: Path,
    store: Any,
    session_id: str,
) -> Any:
    """Build a scoped ToolRegistry for artifact revision (via tools.factory when available)."""
    try:
        from ..tools.factory import build_tool_registry

        tools = build_tool_registry(
            root,
            output_dir=target_parent,
            artifact_store=store,
            enable_mcp=False,
            enable_research_os=False,
            enable_memory_tools=False,
        )
        if hasattr(tools, "_artifact_session"):
            tools._artifact_session = session_id
        return tools
    except ImportError:
        from ..tools.registry import ToolRegistry

        return ToolRegistry(
            work_dir=str(root),
            write_anchor=str(target_parent),
            exec_cwd=str(target_parent),
            artifact_store=store,
            artifact_session=session_id,
        )


def _artifact_revision_runner(
    *,
    artifact_path: str,
    target: Path,
    root: Path,
    comment: str,
    store: Any,
    session_id: str,
    model: str | None,
    provider: str | None,
) -> Callable[[Any], AsyncIterator[dict[str, Any]]]:
    """RA-PROD-9：把「要求修改」落成真实的单代理修订任务。"""
    prompt_tpl = (
        _ARTIFACT_REVISION_DOCX_SYSTEM_PROMPT
        if target.suffix.lower() == ".docx"
        else _ARTIFACT_REVISION_SYSTEM_PROMPT
    )
    system_prompt = prompt_tpl.format(artifact_path=artifact_path)

    async def _runner(handle: Any) -> AsyncIterator[dict[str, Any]]:
        from ..agent import RunConfig, run_agent
        from ..config import build_llm_client

        yield {
            "type": "status", "stage": _ARTIFACT_REVISION_STEP_ID,
            "details": {"step_id": _ARTIFACT_REVISION_STEP_ID},
            "message": f"开始按审阅意见修订 {artifact_path}",
        }

        tools = _build_revision_tools(
            root=root, target_parent=target.parent, store=store, session_id=session_id,
        )
        chunks: list[str] = []
        tool_names: list[str] = []
        llm_client = None
        try:
            llm_client = build_llm_client(model=model, provider=provider)
            result = await run_agent(
                prompt=comment,
                system_prompt=system_prompt,
                llm_client=llm_client,
                tools=tools,
                config=RunConfig(
                    max_turns=_ARTIFACT_REVISION_MAX_TURNS,
                    auto_continue=False,
                    cancel_event=handle.cancel_event,
                ),
                on_text=chunks.append,
                on_tool_use=lambda name, args, out: tool_names.append(name),
            )
        except Exception as exc:  # noqa: BLE001
            LOG.warning("产物修订任务执行失败 review_path=%s: %s", artifact_path, exc)
            yield {
                "type": "result", "status": "failed",
                "details": {"step_id": _ARTIFACT_REVISION_STEP_ID, "status": "failed"},
                "error": f"修订执行失败：{exc}",
            }
            return
        finally:
            if llm_client is not None:
                try:
                    await llm_client.close()
                except Exception:  # noqa: BLE001
                    pass
            try:
                await tools.close()
            except Exception:  # noqa: BLE001
                pass

        text = "".join(chunks).strip()
        if text:
            yield {"type": "text", "content": text, "agent_id": handle.task_id}
        if result.success:
            yield {
                "type": "result", "status": "success",
                "details": {"step_id": _ARTIFACT_REVISION_STEP_ID, "status": "done"},
                "text": text,
                "files_written": list(result.files_written),
                "tool_calls": tool_names,
            }
        else:
            yield {
                "type": "result", "status": "failed",
                "details": {"step_id": _ARTIFACT_REVISION_STEP_ID, "status": "failed"},
                "error": result.error or result.stop_reason or "修订任务未成功",
            }

    return _runner


def _dispatch_artifact_revision(
    request: Request,
    *,
    store: Any,
    review: dict[str, Any],
    review_id: str,
    comment: str,
) -> tuple[bool, str | None, str | None]:
    """尝试把修订派发到 task_hub；任何失败都只降级为 ``dispatched=False``。"""
    safe_resolve_fn = _routes_override("safe_resolve", safe_resolve, _ORIG_SAFE_RESOLVE)
    hub = getattr(request.app.state, "task_hub", None)
    if hub is None:
        return False, None, "后台任务中心未装配（task_hub 不可用），未派发修订任务"

    artifact_path = str(review.get("artifact_path") or "")
    try:
        project = getattr(request.app.state, "project", {}) or {}
        project_id = str(project.get("id") or "")
        if not project_id:
            return False, None, "当前项目未就绪（缺少 project id），未派发修订任务"
        root = _project_root(request)
        target = safe_resolve_fn(root / artifact_path, root)
        metadata: dict[str, Any] = {
            "kind": "artifact_revision",
            "artifact_path": artifact_path,
            "comment": comment,
            "review_id": review_id,
        }
        if review.get("thread_id"):
            metadata["thread_id"] = str(review["thread_id"])
        if review.get("turn_id"):
            metadata["turn_id"] = str(review["turn_id"])
        runner_factory = _artifact_revision_runner(
            artifact_path=artifact_path,
            target=target,
            root=root,
            comment=comment,
            store=store,
            session_id=f"artifact-revision:{review_id}",
            model=getattr(request.app.state, "model", None) or resolve_model(None),
            provider=getattr(request.app.state, "provider", None),
        )
        handle = hub.start(
            project_id=project_id,
            query=comment,
            mode="single",
            runner_factory=runner_factory,
            output_dir=str(target.parent),
            metadata=metadata,
            steps=[{
                "id": _ARTIFACT_REVISION_STEP_ID,
                "title": f"修订产物 {artifact_path}",
                "role": "scientific_writer",
                "depends_on": [],
            }],
        )
        return True, handle.task_id, None
    except Exception as exc:  # noqa: BLE001
        LOG.warning(
            "产物修订任务派发失败 review=%s path=%s: %s",
            review_id, artifact_path, exc, exc_info=True,
        )
        return False, None, f"修订任务派发失败：{exc}"


@router.post("/artifacts/reviews/{review_id}/request-changes", summary="[internal] 请求修改审阅产物")
async def request_artifact_changes(review_id: str, request: Request):
    """[internal] 冻结接口：前端暂无消费者；响应头 ``X-RA-API-Status: internal``。"""
    body = await _json_dict(request)
    store, review, _ = await _artifact_review_or_404(review_id, request)
    project_id = request.app.state.project["id"]
    comment = str((body or {}).get("comment") or review.get("comment") or "请根据审阅意见修改此产物").strip()
    updated = await asyncio.to_thread(
        store.review_artifact, project_id=project_id,
        artifact_path=str(review["artifact_path"]), version=int(review.get("version") or 1),
        status="needs_changes", comment=comment,
        task_id=review.get("task_id"), run_id=review.get("run_id"), thread_id=review.get("thread_id"),
        metadata=review.get("metadata") if isinstance(review.get("metadata"), dict) else {},
    )
    note = await asyncio.to_thread(
        store.create_notification, project_id=project_id, kind="artifact_changes_requested",
        title="产物需要修改", message=f"{review['artifact_path']} v{review.get('version', 1)}：{comment}",
        object_type="artifact_review", object_id=review_id,
    )
    dispatched, task_id, reason = _dispatch_artifact_revision(
        request, store=store, review=review, review_id=review_id, comment=comment,
    )
    return {
        "review": updated,
        "notification": note,
        "agent_item": None,
        "dispatched": dispatched,
        "task_id": task_id,
        "reason": reason,
    }


@router.post("/artifacts/reviews", summary="[internal] 创建产物审阅记录")
async def review_artifact(request: Request):
    """[internal] 冻结接口：前端暂无消费者；响应头 ``X-RA-API-Status: internal``。"""
    body = await _json_dict(request)
    path = str((body or {}).get("artifact_path") or "").strip()
    if not path:
        raise HTTPException(status_code=422, detail="artifact_path 不能为空")
    store, project_id = _research_store(request)
    try:
        return await asyncio.to_thread(
            store.review_artifact,
            project_id=project_id,
            artifact_path=path,
            status=str(body.get("status") or "pending"),
            comment=str(body.get("comment") or ""),
            task_id=body.get("task_id"),
            run_id=body.get("run_id"),
            thread_id=body.get("thread_id"),
            version=int(body.get("version") or 1),
            metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
