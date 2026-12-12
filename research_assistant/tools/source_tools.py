"""资料库检索工具：把 SourceStore 暴露成流水线各阶段可主动调用的只读工具。

以 ToolExtension 声明式扩展接入（见 ``tools.registry.ToolExtension``），不改内置
handler 表。语义与 ``web/chat.py`` 里的同名工具保持一致（返回格式与错误文案），
但不 import chat 模块——web 层依赖本模块所在包，反向依赖会形成循环引用。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .registry import ToolExtension

if TYPE_CHECKING:  # pragma: no cover - 仅供类型检查
    from ..context.sources import SourceStore

__all__ = [
    "build_source_store_extension",
    "build_standard_lookup_extension",
    "lookup_standard_clause",
]

SOURCE_SEARCH_TOOL_NAME = "search_project_sources"
STANDARD_LOOKUP_TOOL_NAME = "lookup_standard_clause"

_SOURCE_SEARCH_DESCRIPTION = (
    "在当前项目资料库（用户上传的 PDF/文献/BibTeX）中检索，返回带"
    "文件名与页码的片段。回答涉及项目既有文献时优先使用本工具，"
    "不要凭空引用。"
)

_SOURCE_SEARCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "检索关键词或研究问题"},
        "limit": {"type": "integer", "description": "返回片段数（默认 6）"},
        "mode": {
            "type": "string",
            "enum": ["keyword", "semantic", "hybrid"],
            "description": "检索模式，默认 hybrid",
        },
    },
    "required": ["query"],
}


def build_source_store_extension(store: SourceStore) -> ToolExtension:
    """构造只读的 ``search_project_sources`` 工具扩展。

    Args:
        store: 项目资料库；调用方负责在 ``None``（未配置资料库）时不注册。
            显式传 ``None`` 抛 ``ValueError``，避免静默产出一个永远报错的工具。
    """
    if store is None:
        raise ValueError("build_source_store_extension 需要非 None 的 SourceStore")

    def search_project_sources(
        query: str = "", limit: int = 6, mode: str = "hybrid",
    ) -> str:
        """(内部) 检索资料库并返回带文件名/页码锚点的片段文本。"""
        q = " ".join(str(query or "").split())
        if not q:
            return "Error: query 不能为空"
        try:
            hits = store.search(q, limit=int(limit or 6), mode=mode)
        except Exception as exc:  # noqa: BLE001 - 工具面必须如实回报
            return f"Error: 资料库检索失败：{exc}"
        if not hits:
            return "资料库中未检到相关内容。可先让用户在「资料」页添加文献。"
        lines: list[str] = []
        for i, hit in enumerate(hits[:12], 1):
            anchor = hit.get("anchor") or {}
            page = anchor.get("page")
            where = f"{anchor.get('file') or '?'}"
            if page:
                where += f" p.{page}"
            snippet = " ".join(str(hit.get("snippet") or "").split())
            lines.append(f"[{i}] {where} :: {snippet[:400]}")
        return "以下为项目资料库命中片段（可直接引用并标注页码）：\n" + "\n".join(lines)

    return ToolExtension(
        name=SOURCE_SEARCH_TOOL_NAME,
        description=_SOURCE_SEARCH_DESCRIPTION,
        schema=_SOURCE_SEARCH_SCHEMA,
        handler=search_project_sources,
    )


_STANDARD_LOOKUP_DESCRIPTION = (
    "按条文号（如 4.2.3、第5.1.2条、Section 3.4）或关键词精准检索已入库的"
    "工程规范/标准原文，返回附页码与条文号的规范条文。"
)

_STANDARD_LOOKUP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "规范条文号（如 4.2.3）或条文关键词"},
        "source_id": {"type": "string", "description": "可选，限定检索的规范资料 ID"},
        "limit": {"type": "integer", "description": "返回条文片段数（默认 6）"},
    },
    "required": ["query"],
}


def lookup_standard_clause(
    store: SourceStore,
    query: str,
    *,
    source_id: str | None = None,
    limit: int = 6,
) -> str:
    """按条文号或关键词检索规范/标准库，返回附文件名、页码与条文号的格式化文本。"""
    if store is None:
        return "Error: 资料库不可用"
    q = " ".join(str(query or "").split())
    if not q:
        return "Error: query 不能为空"
    try:
        hits = store.lookup_standard_clause(
            q,
            source_id=(str(source_id).strip() or None) if source_id else None,
            limit=int(limit or 6),
        )
    except Exception as exc:  # noqa: BLE001 - 工具面必须如实回报
        return f"Error: 规范条文检索失败：{exc}"
    if not hits:
        return "未检到匹配的工程规范/标准条文。请确认已按 source_type='standard' 导入相关规范。"
    lines: list[str] = []
    for i, hit in enumerate(hits[:12], 1):
        anchor = hit.get("anchor") or {}
        where = f"{anchor.get('file') or '?'}"
        clause_id = str(anchor.get("clause_id") or "").strip()
        page = anchor.get("page")
        if clause_id:
            where += f" 条文 {clause_id}"
        if page:
            where += f" p.{page}"
        snippet = " ".join(str(hit.get("snippet") or "").split())
        lines.append(f"[{i}] {where} :: {snippet[:500]}")
    return "以下为工程规范/标准命中条文（可直接引用并标注条文号与页码）：\n" + "\n".join(lines)


def build_standard_lookup_extension(store: SourceStore) -> ToolExtension:
    """构造只读的 ``lookup_standard_clause`` 工具扩展。"""
    if store is None:
        raise ValueError("build_standard_lookup_extension 需要非 None 的 SourceStore")

    def _handler(query: str = "", source_id: str | None = None, limit: int = 6) -> str:
        return lookup_standard_clause(store, query, source_id=source_id, limit=limit)

    return ToolExtension(
        name=STANDARD_LOOKUP_TOOL_NAME,
        description=_STANDARD_LOOKUP_DESCRIPTION,
        schema=_STANDARD_LOOKUP_SCHEMA,
        handler=_handler,
    )
