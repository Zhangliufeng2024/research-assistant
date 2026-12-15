"""PlatformStore 科研对象域：线程/回合/主张/证据/决策/provenance、
分析运行、产物审阅与项目导出。

工程债拆分（2026-08-31）：从 platform_store.py 抽出。
"""
from __future__ import annotations

import json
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

