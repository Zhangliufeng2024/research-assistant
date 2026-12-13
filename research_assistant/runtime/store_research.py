"""PlatformStore 科研对象域：线程/回合/主张/证据/决策/provenance、
分析运行、产物审阅与项目导出。

工程债拆分（2026-08-31）：从 platform_store.py 抽出。
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from typing import Any

from .platform_schema import PROJECT_OS_VERSION, SCHEMA_VERSION
from .store_research_manifest import ResearchManifestMixin
from .store_research_rebuttal import ResearchRebuttalMixin
from .store_tasks import _escape_like

__all__ = [
    "PROJECT_OS_VERSION",
    "SCHEMA_VERSION",
    "ResearchManifestMixin",
    "ResearchMixin",
    "ResearchRebuttalMixin",
    "_escape_like",
]


class ResearchMixin(ResearchManifestMixin, ResearchRebuttalMixin):
    def resource_usage(self, project_id: str) -> dict[str, Any]:
        """Aggregate durable usage without exposing provider credentials."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, task_id, workflow_id, status, outputs_json, started_at, finished_at "
                "FROM research_runs WHERE project_id = ? ORDER BY started_at DESC LIMIT 1000",
                (project_id,),
            ).fetchall()
            agent_rows = conn.execute(
                "SELECT role, budget_json, started_at, finished_at FROM agent_runs WHERE project_id=? ORDER BY updated_at DESC LIMIT 2000",
                (project_id,),
            ).fetchall()
            chat_rows = conn.execute(
                "SELECT usage_json FROM session_meta WHERE project_id = ? AND usage_json != '{}'",
                (project_id,),
            ).fetchall()
        total = {"cost_usd": 0.0, "total_tokens": 0, "turns": 0, "runs": 0, "failed_runs": 0, "seconds": 0.0}
        by_workflow: dict[str, dict[str, Any]] = {}
        by_role: dict[str, dict[str, Any]] = {}
        for row in rows:
            outputs = self._json_value(row["outputs_json"])
            usage = outputs.get("usage") if isinstance(outputs, dict) else {}
            usage = usage if isinstance(usage, dict) else {}
            cost = float(usage.get("cost_usd") or 0.0)
            tokens = int(usage.get("total_tokens") or 0)
            turns = int(usage.get("turns") or 0)
            seconds = float(usage.get("elapsed_seconds") or 0.0)
            total["cost_usd"] += cost
            total["total_tokens"] += tokens
            total["turns"] += turns
            total["seconds"] += seconds
            total["runs"] += 1
            if row["status"] in {"failed", "interrupted"}:
                total["failed_runs"] += 1
            key = str(row["workflow_id"] or "unknown")
            bucket = by_workflow.setdefault(key, {"workflow_id": key, "runs": 0, "cost_usd": 0.0, "total_tokens": 0, "seconds": 0.0})
            bucket["runs"] += 1
            bucket["cost_usd"] += cost
            bucket["total_tokens"] += tokens
            bucket["seconds"] += seconds
        for row in agent_rows:
            role = str(row["role"] or "unknown")
            usage = self._json_value(row["budget_json"])
            bucket = by_role.setdefault(role, {"role": role, "runs": 0, "cost_usd": 0.0, "total_tokens": 0, "seconds": 0.0})
            bucket["runs"] += 1
            bucket["cost_usd"] += float(usage.get("cost_usd") or 0.0)
            bucket["total_tokens"] += int(usage.get("total_tokens") or 0)
            if row["started_at"] is not None:
                bucket["seconds"] += max(0.0, float(row["finished_at"] or time.time()) - float(row["started_at"]))
        chat_turns = 0
        for row in chat_rows:
            usage = self._json_value(row["usage_json"])
            if not isinstance(usage, dict) or not usage:
                continue
            bucket = by_role.setdefault("chat", {"role": "chat", "runs": 0, "cost_usd": 0.0, "total_tokens": 0, "seconds": 0.0})
            bucket["runs"] += 1
            bucket["cost_usd"] += float(usage.get("cost_usd") or 0.0)
            bucket["total_tokens"] += int(usage.get("total_tokens") or 0)
            bucket["seconds"] += float(usage.get("seconds") or 0.0)
            chat_turns += int(usage.get("turns") or 0)
        if total["runs"] == 0 and by_role:
            # 主执行链路目前不写 research_runs，导致项目总览费用恒为 $0.000；
            # 无 research_runs 记录时回退聚合 agent_runs + chat session_meta。
            total["cost_usd"] = sum(float(b["cost_usd"]) for b in by_role.values())
            total["total_tokens"] = sum(int(b["total_tokens"]) for b in by_role.values())
            total["seconds"] = sum(float(b["seconds"]) for b in by_role.values())
            total["runs"] = sum(int(b["runs"]) for b in by_role.values())
            total["turns"] += chat_turns
        elif "chat" in by_role:
            chat_b = by_role["chat"]
            total["cost_usd"] += float(chat_b["cost_usd"])
            total["total_tokens"] += int(chat_b["total_tokens"])
            total["seconds"] += float(chat_b["seconds"])
            total["turns"] += chat_turns
        total["cost_usd"] = round(total["cost_usd"], 4)
        total["seconds"] = round(total["seconds"], 3)
        for bucket in by_workflow.values():
            bucket["cost_usd"] = round(bucket["cost_usd"], 4)
            bucket["seconds"] = round(bucket["seconds"], 3)
        for bucket in by_role.values():
            bucket["cost_usd"] = round(bucket["cost_usd"], 4)
            bucket["seconds"] = round(bucket["seconds"], 3)
        return {"summary": total, "by_workflow": sorted(by_workflow.values(), key=lambda item: item["cost_usd"], reverse=True), "by_role": sorted(by_role.values(), key=lambda item: item["cost_usd"], reverse=True)}

    def create_thread(self, *, project_id: str, title: str = "", kind: str = "agent",
                      parent_thread_id: str | None = None, source_task_id: str | None = None,
                      context_summary: str = "", metadata: dict[str, Any] | None = None,
                      thread_id: str | None = None) -> dict[str, Any]:
        now, thread_id = time.time(), thread_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            if parent_thread_id:
                parent = conn.execute("SELECT project_id FROM threads WHERE id = ?", (parent_thread_id,)).fetchone()
                if parent is None or parent["project_id"] != project_id:
                    raise ValueError("父线程不属于当前项目")
            conn.execute(
                "INSERT INTO threads(id, project_id, title, kind, parent_thread_id, source_task_id, context_summary, metadata_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (thread_id, project_id, title.strip(), kind, parent_thread_id, source_task_id, context_summary, json.dumps(metadata or {}, ensure_ascii=False), now, now),
            )
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        item = self._decode_research_row(row) or {}
        return item

    def get_thread(self, thread_id: str, project_id: str | None = None) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            query = "SELECT * FROM threads WHERE id = ?"
            args: list[Any] = [thread_id]
            if project_id:
                query += " AND project_id = ?"
                args.append(project_id)
            row = conn.execute(query, args).fetchone()
        return self._decode_research_row(row)

    def list_threads(self, project_id: str, *, limit: int = 100, include_archived: bool = False) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        query = "SELECT * FROM threads WHERE project_id = ?"
        args: list[Any] = [project_id]
        if not include_archived:
            query += " AND archived_at IS NULL"
        query += " ORDER BY updated_at DESC LIMIT ?"
        args.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(query, args).fetchall()
        return [self._decode_research_row(row) or {} for row in rows]

    def fork_thread(self, thread_id: str, *, project_id: str, title: str = "") -> dict[str, Any]:
        source = self.get_thread(thread_id, project_id)
        if source is None:
            raise ValueError("线程不存在")
        summary = str(source.get("context_summary") or source.get("title") or "")
        return self.create_thread(
            project_id=project_id, title=title or f"{source.get('title') or '研究线程'} · 分支",
            kind=str(source.get("kind") or "agent"), parent_thread_id=thread_id,
            context_summary=summary, metadata={"forked_from": thread_id},
        )

    def archive_thread(self, thread_id: str, *, project_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute("UPDATE threads SET archived_at = ?, updated_at = ?, status = 'archived' WHERE id = ? AND project_id = ?", (time.time(), time.time(), thread_id, project_id))
            return cursor.rowcount > 0

    def create_turn(self, *, thread_id: str, project_id: str, user_input: str = "",
                    metadata: dict[str, Any] | None = None, turn_id: str | None = None) -> dict[str, Any]:
        thread = self.get_thread(thread_id, project_id)
        if thread is None:
            raise ValueError("线程不存在")
        now, turn_id = time.time(), turn_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            conn.execute("INSERT INTO turns(id, thread_id, user_input, metadata_json, created_at) VALUES(?, ?, ?, ?, ?)", (turn_id, thread_id, user_input, json.dumps(metadata or {}, ensure_ascii=False), now))
            conn.execute("UPDATE threads SET status='running', updated_at=? WHERE id = ?", (now, thread_id))
            row = conn.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
        return self._decode_research_row(row) or {}

    def finish_turn(self, turn_id: str, *, status: str, error: str = "") -> dict[str, Any] | None:
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT thread_id FROM turns WHERE id = ?", (turn_id,)).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE turns SET status=?, error=?, started_at=COALESCE(started_at, ?), finished_at=? WHERE id = ?", (status, error, now, now, turn_id))
            conn.execute("UPDATE threads SET status=?, updated_at=? WHERE id = ?", ("idle" if status == "complete" else status, now, row["thread_id"]))
            result = conn.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
        return self._decode_research_row(result)

    def append_agent_item(self, *, thread_id: str, project_id: str, item_type: str,
                          content: dict[str, Any] | None = None, turn_id: str | None = None,
                          role: str | None = None, title: str = "", status: str = "complete",
                          item_id: str | None = None) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            resolved_id = self._append_agent_item_conn(
                conn, thread_id=thread_id, project_id=project_id,
                item_type=item_type, content=content, turn_id=turn_id,
                role=role, title=title, status=status, item_id=item_id,
            )
            result = conn.execute(
                "SELECT * FROM agent_items WHERE id = ?",
                (resolved_id,),
            ).fetchone()
        item = self._decode_research_row(result) or {}
        if "content_json" in item:
            item["content"] = self._json_value(item.pop("content_json"))
        return item

    def _append_agent_item_conn(
        self, conn: sqlite3.Connection, *, thread_id: str, project_id: str,
        item_type: str, content: dict[str, Any] | None = None,
        turn_id: str | None = None, role: str | None = None, title: str = "",
        status: str = "complete", item_id: str | None = None,
    ) -> str:
        """连接级 append_agent_item：事务归属调用方（task_hub 帧级合并用）。

        Returns:
            新 item_id。
        """
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        if conn.execute(
            "SELECT 1 FROM threads WHERE id = ? AND project_id = ?",
            (thread_id, project_id),
        ).fetchone() is None:
            raise ValueError("线程不存在")
        now, item_id = time.time(), item_id or uuid.uuid4().hex
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM agent_items WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
        seq = int(row[0])
        conn.execute(
            "INSERT INTO agent_items(id, thread_id, turn_id, seq, type, status, role, title, content_json, created_at, updated_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item_id, thread_id, turn_id, seq, item_type, status, role, title,
                json.dumps(content or {}, ensure_ascii=False), now, now,
            ),
        )
        conn.execute("UPDATE threads SET updated_at=? WHERE id = ?", (now, thread_id))
        return item_id

    def list_thread_items(self, thread_id: str, *, after: int = 0, limit: int = 1000) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 5000))
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM agent_items WHERE thread_id = ? AND seq > ? ORDER BY seq LIMIT ?", (thread_id, max(0, int(after)), limit)).fetchall()
        result = []
        for row in rows:
            item = self._decode_research_row(row) or {}
            item["content"] = self._json_value(item.pop("content_json", "{}"))
            result.append(item)
        return result

    def create_quality_item(self, *, project_id: str, object_type: str, object_id: str,
                            gate: str, message: str, severity: str = "info",
                            status: str = "open", details: dict[str, Any] | None = None,
                            quality_id: str | None = None) -> dict[str, Any]:
        now, quality_id = time.time(), quality_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            conn.execute("INSERT INTO quality_items(id, project_id, object_type, object_id, gate, severity, status, message, details_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (quality_id, project_id, object_type, object_id, gate, severity, status, message, json.dumps(details or {}, ensure_ascii=False), now, now))
            row = conn.execute("SELECT * FROM quality_items WHERE id = ?", (quality_id,)).fetchone()
        return self._decode_research_row(row) or {}

    def list_quality_items(self, project_id: str, *, status: str | None = None,
                           object_type: str | None = None, object_id: str | None = None,
                           limit: int = 200) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        query = "SELECT * FROM quality_items WHERE project_id = ?"
        args: list[Any] = [project_id]
        if status:
            query += " AND status = ?"
            args.append(status)
        if object_type:
            query += " AND object_type = ?"
            args.append(object_type)
        if object_id:
            query += " AND object_id = ?"
            args.append(object_id)
        query += " ORDER BY updated_at DESC LIMIT ?"
        args.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(query, args).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["details"] = self._json_value(item.pop("details_json"))
            result.append(item)
        return result

    def review_artifact(self, *, project_id: str, artifact_path: str, status: str,
                        comment: str = "", task_id: str | None = None, run_id: str | None = None,
                        thread_id: str | None = None, version: int = 1,
                        metadata: dict[str, Any] | None = None,
                        review_id: str | None = None) -> dict[str, Any]:
        if status not in {"pending", "accepted", "rejected", "needs_changes", "restored"}:
            raise ValueError("无效的产物审阅状态")
        now, review_id = time.time(), review_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            previous = conn.execute(
                "SELECT metadata_json FROM artifact_reviews WHERE project_id = ? AND artifact_path = ? AND version = ?",
                (project_id, artifact_path, int(version)),
            ).fetchone()
            prior_metadata = self._json_value(previous[0]) if previous is not None else {}
            merged_metadata = {**prior_metadata, **(metadata or {})}
            gates = merged_metadata.get("quality_gates")
            gate_failed = merged_metadata.get("quality_gate_status") == "failed" or (
                isinstance(gates, list) and any(isinstance(g, dict) and g.get("passed") is False for g in gates)
            )
            if status == "accepted" and gate_failed:
                raise ValueError("Citation/Doc/复现门禁未通过，产物不能标记为 accepted")
            conn.execute("INSERT INTO artifact_reviews(id, project_id, artifact_path, task_id, run_id, thread_id, status, version, comment, metadata_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(project_id, artifact_path, version) DO UPDATE SET status=excluded.status, comment=excluded.comment, metadata_json=excluded.metadata_json, updated_at=excluded.updated_at", (review_id, project_id, artifact_path, task_id, run_id, thread_id, status, int(version), comment, json.dumps(merged_metadata, ensure_ascii=False), now, now))
            row = conn.execute("SELECT * FROM artifact_reviews WHERE project_id = ? AND artifact_path = ? AND version = ?", (project_id, artifact_path, int(version))).fetchone()
        return self._decode_research_row(row) or {}

    def list_artifact_reviews(self, project_id: str, *, status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        query = "SELECT * FROM artifact_reviews WHERE project_id = ?"
        args: list[Any] = [project_id]
        if status:
            query += " AND status = ?"
            args.append(status)
        query += " ORDER BY updated_at DESC LIMIT ?"
        args.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(query, args).fetchall()
        return [self._decode_research_row(row) or {} for row in rows]

    def get_artifact_review(self, review_id: str, project_id: str) -> dict[str, Any] | None:
        """Return one review while enforcing project isolation at the query boundary."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM artifact_reviews WHERE id = ? AND project_id = ?",
                (str(review_id), str(project_id)),
            ).fetchone()
        return self._decode_research_row(row)

    def create_research_item(
        self, *, project_id: str, kind: str, title: str, body: str = "",
        status: str = "open", metadata: dict[str, Any] | None = None,
        item_id: str | None = None,
    ) -> dict[str, Any]:
        if kind not in {"question", "hypothesis", "objective", "note"}:
            raise ValueError("kind must be question, hypothesis, objective, or note")
        now, item_id = time.time(), item_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO research_items(id, project_id, kind, title, body, status, metadata_json, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (item_id, project_id, kind, title.strip(), body, status,
                 json.dumps(metadata or {}, ensure_ascii=False), now, now),
            )
            row = conn.execute("SELECT * FROM research_items WHERE id = ?", (item_id,)).fetchone()
        return self._decode_research_row(row) or {}

    def list_research_items(self, project_id: str, *, kind: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        query = "SELECT * FROM research_items WHERE project_id = ?"
        args: list[Any] = [project_id]
        if kind:
            query += " AND kind = ?"
            args.append(kind)
        query += " ORDER BY updated_at DESC LIMIT ?"
        args.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(query, args).fetchall()
        return [self._decode_research_row(row) or {} for row in rows]

    def update_research_item(
        self,
        item_id: str,
        *,
        project_id: str | None = None,
        title: str | None = None,
        body: str | None = None,
        status: str | None = None,
        kind: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if kind is not None and kind not in {"question", "hypothesis", "objective", "note"}:
            raise ValueError("kind must be question, hypothesis, objective, or note")
        if title is not None and not str(title).strip():
            raise ValueError("title 不能为空")
        fields = ["updated_at = ?", "version = version + 1"]
        values: list[Any] = [time.time()]
        if title is not None:
            fields.append("title = ?")
            values.append(str(title).strip())
        for field, value in (("body", body), ("status", status), ("kind", kind)):
            if value is not None:
                fields.append(f"{field} = ?")
                values.append(value)
        if metadata is not None:
            fields.append("metadata_json = ?")
            values.append(json.dumps(metadata, ensure_ascii=False))
        where = "id = ?"
        values.append(item_id)
        if project_id is not None:
            where += " AND project_id = ?"
            values.append(project_id)
        with self._lock, self._connect() as conn:
            cursor = conn.execute(f"UPDATE research_items SET {', '.join(fields)} WHERE {where}", values)
            if cursor.rowcount == 0:
                return None
            row = conn.execute(f"SELECT * FROM research_items WHERE {where}", values[-2:] if project_id is not None else [item_id]).fetchone()
        return self._decode_research_row(row)

    def delete_research_item(self, item_id: str, *, project_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM research_items WHERE id = ? AND project_id = ?",
                (item_id, project_id),
            )
            return cursor.rowcount > 0

    def create_claim(self, *, project_id: str, text: str, status: str = "proposed",
                     confidence: float | None = None, metadata: dict[str, Any] | None = None,
                     claim_id: str | None = None) -> dict[str, Any]:
        now, claim_id = time.time(), claim_id or uuid.uuid4().hex
        if confidence is not None and not 0 <= float(confidence) <= 1:
            raise ValueError("confidence must be between 0 and 1")
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO claims(id, project_id, text, status, confidence, metadata_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (claim_id, project_id, text.strip(), status, confidence, json.dumps(metadata or {}, ensure_ascii=False), now, now),
            )
            row = conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
        return self._decode_research_row(row) or {}

    def _list_claims_conn(
        self,
        conn: sqlite3.Connection,
        project_id: str,
        *,
        limit: int,
        offset: int = 0,
        task_id: str | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM claims WHERE project_id = ?"
        args: list[Any] = [project_id]
        if task_id is not None:
            query += " AND json_extract(metadata_json, '$.task_id') = ?"
            args.append(task_id)
        query += " ORDER BY updated_at DESC, id ASC LIMIT ? OFFSET ?"
        args.extend([limit, offset])
        rows = conn.execute(query, args).fetchall()
        if not rows:
            return []
        claim_ids = [str(row["id"]) for row in rows]
        placeholders = ",".join("?" for _ in claim_ids)
        links = conn.execute(
            f"SELECT claim_id, evidence_id, relation, strength FROM evidence_links "
            f"WHERE claim_id IN ({placeholders}) ORDER BY created_at",
            claim_ids,
        ).fetchall()
        grouped: dict[str, list[dict[str, Any]]] = {}
        for link in links:
            grouped.setdefault(str(link["claim_id"]), []).append(
                {
                    "evidence_id": link["evidence_id"],
                    "relation": link["relation"],
                    "strength": link["strength"],
                }
            )
        result = []
        for row in rows:
            item = self._decode_research_row(row) or {}
            item["evidence_links"] = grouped.get(str(item.get("id") or ""), [])
            result.append(item)
        return result

    def list_claims(
        self,
        project_id: str,
        *,
        limit: int = 200,
        offset: int = 0,
        task_id: str | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        offset = max(0, int(offset))
        with self._lock, self._connect() as conn:
            return self._list_claims_conn(
                conn, project_id, limit=limit, offset=offset, task_id=task_id,
            )

    def list_all_claims(
        self,
        project_id: str,
        *,
        task_id: str | None = None,
        batch_size: int = 500,
    ) -> list[dict[str, Any]]:
        """Return all claims for *project_id* by paginating internally."""
        step = max(1, min(int(batch_size), 1000))
        out: list[dict[str, Any]] = []
        offset = 0
        with self._lock, self._connect() as conn:
            while True:
                batch = self._list_claims_conn(
                    conn, project_id, limit=step, offset=offset, task_id=task_id,
                )
                out.extend(batch)
                if len(batch) < step:
                    break
                offset += len(batch)
        return out

    def create_evidence(self, *, project_id: str, source_id: str | None = None,
                        source_anchor: str = "", excerpt: str = "", artifact_path: str | None = None,
                        kind: str = "source", metadata: dict[str, Any] | None = None,
                        evidence_id: str | None = None) -> dict[str, Any]:
        now, evidence_id = time.time(), evidence_id or uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO evidence(id, project_id, source_id, source_anchor, excerpt, artifact_path, kind, metadata_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (evidence_id, project_id, source_id, source_anchor, excerpt, artifact_path, kind, json.dumps(metadata or {}, ensure_ascii=False), now, now),
            )
            row = conn.execute("SELECT * FROM evidence WHERE id = ?", (evidence_id,)).fetchone()
        return self._decode_research_row(row) or {}

    def _list_evidence_conn(
        self,
        conn: sqlite3.Connection,
        project_id: str,
        *,
        claim_id: str | None = None,
        limit: int,
        offset: int = 0,
        task_id: str | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT e.* FROM evidence e WHERE e.project_id = ?"
        args: list[Any] = [project_id]
        if claim_id:
            query += " AND EXISTS (SELECT 1 FROM evidence_links l WHERE l.evidence_id = e.id AND l.claim_id = ?)"
            args.append(claim_id)
        if task_id is not None:
            query += " AND json_extract(e.metadata_json, '$.task_id') = ?"
            args.append(task_id)
        query += " ORDER BY e.updated_at DESC, e.id ASC LIMIT ? OFFSET ?"
        args.extend([limit, offset])
        rows = conn.execute(query, args).fetchall()
        return [self._decode_research_row(row) or {} for row in rows]

    def list_evidence(
        self,
        project_id: str,
        *,
        claim_id: str | None = None,
        limit: int = 300,
        offset: int = 0,
        task_id: str | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        offset = max(0, int(offset))
        with self._lock, self._connect() as conn:
            return self._list_evidence_conn(
                conn,
                project_id,
                claim_id=claim_id,
                limit=limit,
                offset=offset,
                task_id=task_id,
            )

    def list_all_evidence(
        self,
        project_id: str,
        *,
        claim_id: str | None = None,
        task_id: str | None = None,
        batch_size: int = 500,
    ) -> list[dict[str, Any]]:
        """Return all evidence rows for *project_id* by paginating internally."""
        step = max(1, min(int(batch_size), 1000))
        out: list[dict[str, Any]] = []
        offset = 0
        with self._lock, self._connect() as conn:
            while True:
                batch = self._list_evidence_conn(
                    conn,
                    project_id,
                    claim_id=claim_id,
                    limit=step,
                    offset=offset,
                    task_id=task_id,
                )
                out.extend(batch)
                if len(batch) < step:
                    break
                offset += len(batch)
        return out

    def update_evidence(
        self,
        evidence_id: str,
        *,
        project_id: str,
        source_id: str | None = None,
        source_anchor: str | None = None,
        excerpt: str | None = None,
        artifact_path: str | None = None,
        kind: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        fields = ["updated_at = ?"]
        values: list[Any] = [time.time()]
        for field, value in (
            ("source_id", source_id),
            ("source_anchor", source_anchor),
            ("excerpt", excerpt),
            ("artifact_path", artifact_path),
            ("kind", kind),
        ):
            if value is not None:
                fields.append(f"{field} = ?")
                values.append(value)
        if metadata is not None:
            fields.append("metadata_json = ?")
            values.append(json.dumps(metadata, ensure_ascii=False))
        values.extend([evidence_id, project_id])
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                f"UPDATE evidence SET {', '.join(fields)} WHERE id = ? AND project_id = ?",
                values,
            )
            if cursor.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM evidence WHERE id = ? AND project_id = ?",
                (evidence_id, project_id),
            ).fetchone()
        return self._decode_research_row(row)

    def delete_evidence(self, evidence_id: str, *, project_id: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM evidence WHERE id = ? AND project_id = ?",
                (evidence_id, project_id),
            ).fetchone()
            if row is None:
                return False
            conn.execute("DELETE FROM evidence_links WHERE evidence_id = ?", (evidence_id,))
            cursor = conn.execute(
                "DELETE FROM evidence WHERE id = ? AND project_id = ?",
                (evidence_id, project_id),
            )
            return cursor.rowcount > 0

    def mark_source_stale(
        self,
        *,
        project_id: str,
        source_id: str,
        reason: str = "资料已删除或发生变化",
    ) -> dict[str, int]:
        """Invalidate claims backed by a changed source and leave an auditable quality trail."""
        now = time.time()
        details_json = json.dumps({"source_id": source_id}, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            ev_cursor = conn.execute(
                "UPDATE evidence SET "
                "metadata_json = json_set("
                "CASE WHEN json_valid(COALESCE(NULLIF(metadata_json, ''), '{}')) "
                "THEN COALESCE(NULLIF(metadata_json, ''), '{}') ELSE '{}' END, "
                "'$.stale', json('true'), '$.stale_reason', ?), "
                "updated_at = ? "
                "WHERE project_id = ? AND source_id = ?",
                (reason, now, project_id, source_id),
            )
            evidence_count = int(ev_cursor.rowcount)
            claim_rows = conn.execute(
                "SELECT DISTINCT c.id FROM claims c "
                "JOIN evidence_links l ON l.claim_id = c.id "
                "JOIN evidence e ON e.id = l.evidence_id "
                "WHERE c.project_id = ? AND e.project_id = ? AND e.source_id = ?",
                (project_id, project_id, source_id),
            ).fetchall()
            claim_ids = [str(row[0]) for row in claim_rows]
            if claim_ids:
                placeholders = ",".join("?" for _ in claim_ids)
                conn.execute(
                    f"UPDATE claims SET status = 'needs_review', "
                    "metadata_json = json_set("
                    "CASE WHEN json_valid(COALESCE(NULLIF(metadata_json, ''), '{}')) "
                    "THEN COALESCE(NULLIF(metadata_json, ''), '{}') ELSE '{}' END, "
                    "'$.stale', json('true'), '$.stale_reason', ?), "
                    "updated_at = ? "
                    f"WHERE project_id = ? AND id IN ({placeholders})",
                    (reason, now, project_id, *claim_ids),
                )
            for claim_id in claim_ids:
                existing = conn.execute(
                    "SELECT id FROM quality_items "
                    "WHERE project_id = ? AND object_type = 'claim' AND object_id = ? "
                    "AND gate = 'source_integrity' AND status = 'open' LIMIT 1",
                    (project_id, claim_id),
                ).fetchone()
                if existing is not None:
                    conn.execute(
                        "UPDATE quality_items SET severity = 'warning', message = ?, "
                        "details_json = ?, updated_at = ? WHERE id = ?",
                        (reason, details_json, now, str(existing[0])),
                    )
                else:
                    conn.execute(
                        "INSERT INTO quality_items("
                        "id, project_id, object_type, object_id, gate, severity, status, "
                        "message, details_json, created_at, updated_at"
                        ") VALUES(?, ?, 'claim', ?, 'source_integrity', 'warning', 'open', ?, ?, ?, ?)",
                        (uuid.uuid4().hex, project_id, claim_id, reason, details_json, now, now),
                    )
        return {"claims": len(claim_ids), "evidence": evidence_count}

    def link_evidence(self, *, project_id: str, claim_id: str, evidence_id: str,
                      relation: str = "supports", strength: float | None = None) -> dict[str, Any]:
        now = time.time()
        with self._lock, self._connect() as conn:
            valid = conn.execute(
                "SELECT (SELECT project_id FROM claims WHERE id = ?) AS claim_project, (SELECT project_id FROM evidence WHERE id = ?) AS evidence_project",
                (claim_id, evidence_id),
            ).fetchone()
            if valid is None or valid["claim_project"] != project_id or valid["evidence_project"] != project_id:
                raise ValueError("claim/evidence 不属于当前项目")
            conn.execute(
                "INSERT OR REPLACE INTO evidence_links(claim_id, evidence_id, relation, strength, created_at) VALUES(?, ?, ?, ?, ?)",
                (claim_id, evidence_id, relation, strength, now),
            )
        return {"claim_id": claim_id, "evidence_id": evidence_id, "relation": relation, "strength": strength, "created_at": now}

    def unlink_evidence(
        self,
        *,
        project_id: str,
        claim_id: str,
        evidence_id: str,
        relation: str | None = None,
    ) -> bool:
        with self._lock, self._connect() as conn:
            valid = conn.execute(
                "SELECT (SELECT project_id FROM claims WHERE id = ?) AS claim_project, "
                "(SELECT project_id FROM evidence WHERE id = ?) AS evidence_project",
                (claim_id, evidence_id),
            ).fetchone()
            if valid is None or valid["claim_project"] != project_id or valid["evidence_project"] != project_id:
                return False
            if relation is not None:
                cursor = conn.execute(
                    "DELETE FROM evidence_links WHERE claim_id = ? AND evidence_id = ? AND relation = ?",
                    (claim_id, evidence_id, relation),
                )
            else:
                cursor = conn.execute(
                    "DELETE FROM evidence_links WHERE claim_id = ? AND evidence_id = ?",
                    (claim_id, evidence_id),
                )
            return cursor.rowcount > 0

    def research_overview(self, project_id: str) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            counts = {}
            for table in ("research_items", "claims", "evidence", "decisions", "research_runs", "provenance_edges"):
                counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE project_id = ?", (project_id,)).fetchone()[0])
            uncovered = int(conn.execute(
                "SELECT COUNT(*) FROM claims c WHERE c.project_id = ? AND NOT EXISTS (SELECT 1 FROM evidence_links l WHERE l.claim_id = c.id AND l.relation = 'supports')",
                (project_id,),
            ).fetchone()[0])
        return {"counts": counts, "uncovered_claims": uncovered}

    def research_quality_report(self, project_id: str) -> dict[str, Any]:
        """Cheap, deterministic quality gate for incremental research work."""
        with self._lock, self._connect() as conn:
            claims = int(conn.execute("SELECT COUNT(*) FROM claims WHERE project_id = ?", (project_id,)).fetchone()[0])
            supported = int(conn.execute("SELECT COUNT(DISTINCT c.id) FROM claims c JOIN evidence_links l ON l.claim_id = c.id AND l.relation = 'supports' WHERE c.project_id = ?", (project_id,)).fetchone()[0])
            contradicted = int(conn.execute("SELECT COUNT(DISTINCT c.id) FROM claims c JOIN evidence_links l ON l.claim_id = c.id AND l.relation = 'contradicts' WHERE c.project_id = ?", (project_id,)).fetchone()[0])
            conflicted = int(conn.execute(
                "SELECT COUNT(*) FROM (SELECT c.id FROM claims c JOIN evidence_links l ON l.claim_id=c.id "
                "WHERE c.project_id=? GROUP BY c.id HAVING SUM(CASE WHEN l.relation='supports' THEN 1 ELSE 0 END)>0 "
                "AND SUM(CASE WHEN l.relation='contradicts' THEN 1 ELSE 0 END)>0)", (project_id,),
            ).fetchone()[0])
            orphan_evidence = int(conn.execute("SELECT COUNT(*) FROM evidence e WHERE e.project_id = ? AND NOT EXISTS (SELECT 1 FROM evidence_links l WHERE l.evidence_id = e.id)", (project_id,)).fetchone()[0])
            # 只统计「最近一次成功运行之后」的失败：历史任意一次网络抖动/用户取消
            # 不应让综合写作门禁永久为 False（RA-CORE-14 毒化缺陷）。
            # 主执行链路目前不写 research_runs；无 research_runs 记录时回退聚合
            # tasks / agent_runs 真实状态，避免 failed_runs 与 ready_for_synthesis 失真。
            failed_runs = 0
            for table_name, time_expr in (
                ("research_runs", "started_at"),
                ("tasks", "COALESCE(started_at, created_at)"),
                ("agent_runs", "COALESCE(started_at, created_at)"),
            ):
                row_count = int(conn.execute(
                    f"SELECT COUNT(*) FROM {table_name} WHERE project_id = ?",
                    (project_id,),
                ).fetchone()[0])
                if row_count == 0:
                    continue
                last_ok = conn.execute(
                    f"SELECT MAX({time_expr}) FROM {table_name} "
                    "WHERE project_id = ? AND status = 'complete'",
                    (project_id,),
                ).fetchone()[0]
                if last_ok is None:
                    failed_runs = int(conn.execute(
                        f"SELECT COUNT(*) FROM {table_name} WHERE project_id = ? "
                        "AND status IN ('failed', 'interrupted')",
                        (project_id,),
                    ).fetchone()[0])
                else:
                    failed_runs = int(conn.execute(
                        f"SELECT COUNT(*) FROM {table_name} WHERE project_id = ? "
                        f"AND status IN ('failed', 'interrupted') AND {time_expr} > ?",
                        (project_id, float(last_ok)),
                    ).fetchone()[0])
                break
            stale_evidence = int(conn.execute(
                "SELECT COUNT(*) FROM evidence e WHERE e.project_id=? AND (json_extract(e.metadata_json, '$.stale') = 1 "
                "OR EXISTS (SELECT 1 FROM quality_items q WHERE q.project_id=? AND q.object_type='claim' "
                "AND q.gate='source_integrity' AND q.status='open' AND EXISTS (SELECT 1 FROM evidence_links l WHERE l.claim_id=q.object_id AND l.evidence_id=e.id)))",
                (project_id, project_id),
            ).fetchone()[0])
        uncovered = max(0, claims - supported)
        return {
            "claims": {"total": claims, "supported": supported, "contradicted": contradicted, "conflicted": conflicted, "uncovered": uncovered},
            "orphan_evidence": orphan_evidence,
            "stale_evidence": stale_evidence,
            "failed_runs": failed_runs,
            "ready_for_synthesis": claims > 0 and uncovered == 0 and conflicted == 0 and stale_evidence == 0 and failed_runs == 0,
        }

    def evidence_matrix(self, project_id: str, *, limit: int = 300) -> dict[str, Any]:
        """Return claims and evidence as a UI-friendly auditable matrix."""
        claims = self.list_claims(project_id, limit=limit)
        evidence = self.list_evidence(project_id, limit=limit)
        evidence_by_id = {item["id"]: item for item in evidence}
        rows: list[dict[str, Any]] = []
        for claim in claims:
            cells: list[dict[str, Any]] = []
            for link in claim.get("evidence_links", []):
                source = evidence_by_id.get(link["evidence_id"])
                if source is not None:
                    cells.append({**link, "evidence": source})
            rows.append({"claim": {k: v for k, v in claim.items() if k != "evidence_links"}, "cells": cells})
        return {
            "rows": rows,
            "unlinked_evidence": [item for item in evidence if not any(item["id"] == cell["evidence_id"] for row in rows for cell in row["cells"])],
            "summary": self.research_quality_report(project_id),
        }

    def update_claim(
        self,
        claim_id: str,
        *,
        project_id: str,
        status: str | None = None,
        confidence: float | None = None,
        text: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        fields = ["updated_at = ?"]
        values: list[Any] = [time.time()]
        if status is not None:
            fields.append("status = ?")
            values.append(status)
        if confidence is not None:
            if not 0 <= float(confidence) <= 1:
                raise ValueError("confidence must be between 0 and 1")
            fields.append("confidence = ?")
            values.append(float(confidence))
        if text is not None:
            if not str(text).strip():
                raise ValueError("text 不能为空")
            fields.append("text = ?")
            values.append(str(text).strip())
        if metadata is not None:
            fields.append("metadata_json = ?")
            values.append(json.dumps(metadata, ensure_ascii=False))
        values.extend([claim_id, project_id])
        with self._lock, self._connect() as conn:
            cursor = conn.execute(f"UPDATE claims SET {', '.join(fields)} WHERE id = ? AND project_id = ?", values)
            if cursor.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM claims WHERE id = ? AND project_id = ?", (claim_id, project_id)).fetchone()
        return self._decode_research_row(row)

    def delete_claim(self, claim_id: str, *, project_id: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM claims WHERE id = ? AND project_id = ?",
                (claim_id, project_id),
            ).fetchone()
            if row is None:
                return False
            conn.execute("DELETE FROM evidence_links WHERE claim_id = ?", (claim_id,))
            cursor = conn.execute(
                "DELETE FROM claims WHERE id = ? AND project_id = ?",
                (claim_id, project_id),
            )
            return cursor.rowcount > 0
