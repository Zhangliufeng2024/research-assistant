"""跨会话记忆（A+ 阶段 5 / G-1）。

设计取向：
- **确认后写入**：模型仍可经 ``save_memory`` / ``recall_memory`` 显式存取；
  每轮结束另做零额外 LLM 调用的保守候选提取，只有用户确认后才真正写入。
- **两级存储**：``<workspace>/.ra/memory.json`` 保存工作区记忆，应用数据目录
  的 ``memory.json`` 保存用户级跨工作区记忆，均原子写入。
- **检索**：配置 ``RA_EMBEDDING_MODEL`` 时调用 OpenAI-compatible embeddings
  并对旧条目批量回填真实向量；未配置或服务不可用时保留关键词兼容回退。
- **注入**：会话系统提示尾部追加 render_prompt() 的记忆摘要（按
  updated_at 倒序、截断到 max_chars），让新会话"开场即知道"。
- **淘汰**：满 ``max_entries`` 时丢弃 hits 最低且最旧的一条（先试
  最少使用，平局取最旧）——不做 LLM 参与的摘要合并，保持零额外调用。
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
import uuid
import weakref
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

from ..config import app_data_dir
from ..core import atomic_write_text
from .embeddings import EmbeddingProvider, embedding_provider_from_env

logger = logging.getLogger(__name__)

MEMORY_FILENAME = "memory.json"
#: 记忆条目的默认条数上限（防止无限膨胀；超限按 LRU+LFU 淘汰）
DEFAULT_MAX_ENTRIES = 200
#: 注入系统提示的记忆摘要字符上限
PROMPT_CHARS_LIMIT = 4_000

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: weakref.WeakValueDictionary[str, threading.RLock] = weakref.WeakValueDictionary()


def _canonical_lock_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _lock_for_key(key: str) -> threading.RLock:
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


class MemoryStore:
    """工作区级持久记忆（单文件 JSON，原子写，进程内即改即落盘）。"""

    def __init__(
        self, workspace: str | Path, *, max_entries: int = DEFAULT_MAX_ENTRIES,
        include_user: bool = False, embedder: EmbeddingProvider | None = None,
        user_path: str | Path | None = None,
    ) -> None:
        self.workspace = Path(workspace)
        self.path = self.workspace / ".ra" / MEMORY_FILENAME
        self.max_entries = max_entries
        configured_user_path = os.getenv("RA_USER_MEMORY_PATH", "").strip()
        self.user_path = Path(user_path or configured_user_path or (app_data_dir() / MEMORY_FILENAME))
        self.include_user = include_user
        self.embedder = embedder
        self._ws_lock = _lock_for_key(_canonical_lock_key(self.path))
        self._user_lock = _lock_for_key(_canonical_lock_key(self.user_path))
        with self._locked():
            self._entries: list[dict[str, Any]] = self._load()
            self._user_entries: list[dict[str, Any]] = self._load_path(self.user_path) if include_user else []

    @contextmanager
    def _locked(self) -> Iterator[None]:
        keys = [_canonical_lock_key(self.path)]
        if self.include_user:
            keys.append(_canonical_lock_key(self.user_path))
        with ExitStack() as stack:
            for key in sorted(set(keys)):
                stack.enter_context(_lock_for_key(key))
            yield

    # ------------------------------------------------------------------
    # 持久化
    # ------------------------------------------------------------------

    def _load(self) -> list[dict[str, Any]]:
        return self._load_path(self.path)

    @staticmethod
    def _load_path(path: Path) -> list[dict[str, Any]]:
        try:
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            return []  # 首次使用 / 文件损坏 → 空表起步（损坏不致命）
        if not isinstance(data, list):
            return []
        return [e for e in data if isinstance(e, dict) and e.get("text")]

    def _reload(self) -> None:
        self._entries = self._load()
        if self.include_user:
            self._user_entries = self._load_path(self.user_path)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.path, json.dumps(
            self._entries, ensure_ascii=False, indent=1,
        ))

    def _save_user(self) -> None:
        self.user_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.user_path, json.dumps(
            self._user_entries, ensure_ascii=False, indent=1,
        ))

    # ------------------------------------------------------------------
    # 增删查
    # ------------------------------------------------------------------

    def add(self, text: str, *, tag: str = "fact", scope: str = "workspace") -> dict[str, Any]:
        """新增一条记忆。与现有条目**完全相同**（去空格比对）时不重复写。"""
        cleaned = " ".join(str(text).split())
        if not cleaned:
            raise ValueError("记忆内容不能为空")

        with self._locked():
            self._reload()
            target = self._user_entries if scope == "user" and self.include_user else self._entries
            actual_scope = "user" if target is self._user_entries else "workspace"
            for e in target:
                if e["text"] == cleaned:
                    e["hits"] = int(e.get("hits", 0)) + 1
                    e["updated_at"] = time.time()
                    self._save_user() if actual_scope == "user" else self._save()
                    return e

        embedding: list[float] | None = None
        embedding_model: str | None = None
        if self.embedder is not None:
            try:
                embedding = self.embedder.embed(cleaned)
                embedding_model = getattr(self.embedder, "model", "configured")
            except Exception as exc:
                logger.warning("记忆向量生成失败，已保留关键词检索: %s", exc)

        with self._locked():
            self._reload()
            target = self._user_entries if scope == "user" and self.include_user else self._entries
            actual_scope = "user" if target is self._user_entries else "workspace"
            for e in target:
                if e["text"] == cleaned:
                    e["hits"] = int(e.get("hits", 0)) + 1
                    e["updated_at"] = time.time()
                    self._save_user() if actual_scope == "user" else self._save()
                    return e
            entry: dict[str, Any] = {
                "id": f"m{int(time.time() * 1000):x}_{uuid.uuid4().hex[:6]}",
                "text": cleaned,
                "tag": str(tag or "fact"),
                "created_at": time.time(),
                "updated_at": time.time(),
                "hits": 0,
                "scope": actual_scope,
            }
            if embedding is not None:
                entry["embedding"] = embedding
                entry["embedding_model"] = embedding_model or "configured"
            target.append(entry)
            while len(target) > self.max_entries:
                self._evict_one(target)
            self._save_user() if actual_scope == "user" else self._save()
            return entry

    def _evict_one(self, entries: list[dict[str, Any]] | None = None) -> None:
        """淘汰一条：hits 最低者优先，平局取 created_at 最旧。"""
        entries = self._entries if entries is None else entries
        victim = min(entries, key=lambda e: (int(e.get("hits", 0)), e.get("created_at", 0)))
        entries.remove(victim)

    def recall(self, query: str, *, limit: int = 8) -> list[dict[str, Any]]:
        """按关键词检索：命中词数多的在前，同分按更新时间倒序。空查询返回最新。"""
        terms = [t for t in str(query).lower().split() if t]
        missing_pairs: list[tuple[str, str]] = []
        if terms and self.embedder is not None:
            with self._locked():
                self._reload()
                missing_pairs = [
                    (str(entry.get("id", "")), str(entry["text"]))
                    for entry in self._entries + self._user_entries
                    if not isinstance(entry.get("embedding"), list) and entry.get("id")
                ]

        query_vector: list[float] | None = None
        backfilled: dict[str, list[float]] = {}
        embed_model = getattr(self.embedder, "model", "configured") if self.embedder is not None else "configured"
        if terms and self.embedder is not None:
            try:
                if missing_pairs:
                    embed_many = getattr(self.embedder, "embed_many", None)
                    texts = [text for _, text in missing_pairs]
                    vectors = (
                        embed_many(texts)
                        if callable(embed_many)
                        else [self.embedder.embed(text) for text in texts]
                    )
                    for (entry_id, _), vector in zip(missing_pairs, vectors, strict=False):
                        backfilled[entry_id] = vector
                query_vector = self.embedder.embed(str(query))
            except Exception as exc:
                logger.warning("记忆语义检索失败，回退关键词检索: %s", exc)

        with self._locked():
            self._reload()
            if backfilled:
                changed_ws = False
                changed_user = False
                for entry in self._entries:
                    eid = str(entry.get("id", ""))
                    if eid in backfilled and not isinstance(entry.get("embedding"), list):
                        entry["embedding"] = backfilled[eid]
                        entry["embedding_model"] = embed_model
                        changed_ws = True
                for entry in self._user_entries:
                    eid = str(entry.get("id", ""))
                    if eid in backfilled and not isinstance(entry.get("embedding"), list):
                        entry["embedding"] = backfilled[eid]
                        entry["embedding_model"] = embed_model
                        changed_user = True
                if changed_ws:
                    self._save()
                if changed_user:
                    self._save_user()

            scored: list[tuple[float, float, dict[str, Any]]] = []
            entries = self._entries + self._user_entries
            for e in entries:
                hay = e["text"].lower()
                lexical = sum(1 for t in terms if t in hay) if terms else 0
                semantic = 0.0
                vector = e.get("embedding")
                if query_vector and isinstance(vector, list) and len(vector) == len(query_vector):
                    denom = math.sqrt(sum(x * x for x in query_vector)) * math.sqrt(sum(float(x) ** 2 for x in vector))
                    if denom:
                        semantic = sum(
                            a * float(b) for a, b in zip(query_vector, vector, strict=True)
                        ) / denom
                if terms:
                    score = float(lexical) + max(0.0, semantic) * 2.0
                    if score <= 0.15:
                        continue
                else:
                    score = 0
                scored.append((score, float(e.get("updated_at", 0)), e))
            scored.sort(key=lambda t: (-t[0], -t[1]))
            out = []
            for score, _ts, e in scored[:limit]:
                hit = dict(e)
                e["hits"] = int(e.get("hits", 0)) + 1  # 命中计数（随下次落盘持久化）
                hit["score"] = round(score, 4)
                out.append(hit)
            if out:
                self._save()
                if self._user_entries:
                    self._save_user()
            return out

    def delete(self, entry_id: str) -> bool:
        """按 id 删除；返回是否真的删了。"""
        with self._locked():
            self._reload()
            before = len(self._entries)
            self._entries = [e for e in self._entries if e.get("id") != entry_id]
            user_before = len(self._user_entries)
            self._user_entries = [e for e in self._user_entries if e.get("id") != entry_id]
            changed = len(self._entries) != before or len(self._user_entries) != user_before
            if changed:
                self._save()
                if user_before != len(self._user_entries):
                    self._save_user()
            return changed

    def all_entries(self) -> list[dict[str, Any]]:
        """按更新时间倒序的全量快照（管理端点用）。"""
        with self._locked():
            self._reload()
            return sorted(self._entries + self._user_entries, key=lambda e: -float(e.get("updated_at", 0)))

    # ------------------------------------------------------------------
    # 系统提示注入
    # ------------------------------------------------------------------

    def render_prompt(self, *, max_chars: int = PROMPT_CHARS_LIMIT) -> str:
        """渲染注入系统提示的记忆摘要；无记忆时返回空串（不加空节）。"""
        with self._locked():
            self._reload()
            if not (self._entries or self._user_entries):
                return ""
            entries = self.all_entries()  # updated_at 倒序
            lines: list[str] = []
            used = 0
            for e in entries:
                line = f"- [{e.get('tag', 'fact')}] {e['text']}"
                if used + len(line) > max_chars:
                    break
                lines.append(line)
                used += len(line) + 1
            if not lines:
                return ""
            header = (
                f"## 跨会话记忆（{len(lines)}/{len(self._entries) + len(self._user_entries)} 条，"
                "由此前会话经 save_memory 沉淀）"
            )
            return f"{header}\n" + "\n".join(lines)


def build_memory_store(workspace: str | Path) -> MemoryStore:
    """便捷工厂：供 chat 装配与工具注册使用（缺 .ra 目录时惰性创建）。"""
    ws = Path(workspace)
    (ws / ".ra").mkdir(parents=True, exist_ok=True)
    return MemoryStore(ws, include_user=True, embedder=embedding_provider_from_env())


def extract_memory_candidates(user_text: str, assistant_text: str = "") -> list[dict[str, str]]:
    """Cheap, conservative end-of-turn candidate extraction (no extra LLM call)."""
    text = " ".join(str(user_text).split())
    patterns = (
        ("preference", r"(?:(?:我|用户)(?:更?喜欢|偏好|希望|习惯|不喜欢)|请始终|以后请)([^。！？\n]{2,120})"),
        ("decision", r"(?:决定|确定|采用|选择)([^。！？\n]{2,120})"),
        ("fact", r"(?:我的|用户的)(?:研究方向|单位|项目|目标|身份|姓名)是?([^。！？\n]{2,120})"),
    )
    out: list[dict[str, str]] = []
    for tag, pattern in patterns:
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            candidate = match.group(0).strip(" ，,。.!！")
            if 4 <= len(candidate) <= 160 and all(item["text"] != candidate for item in out):
                out.append({"id": f"c{abs(hash((tag, candidate))) & 0xffffffff:x}", "text": candidate, "tag": tag})
            if len(out) >= 3:
                return out
    return out
