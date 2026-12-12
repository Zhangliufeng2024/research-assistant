"""Golden-task regression runner.

Usage::

    python -m research_assistant.eval.runner eval/golden_tasks/fem_short_paper.yaml \
        [--model deepseek-chat] [--workdir /tmp/ra-eval]

Executes the task through the pipeline or declarative workflow (headless),
computes metrics from the run artifacts, and writes
``eval_results/<timestamp>_<task_id>.json``.
Exit code 0 when all thresholds pass, 1 otherwise — suitable for CI.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import yaml

from ..config import generate_session_dir_name, load_project_env
from ..constants import DEFAULT_ANTHROPIC_MODEL
from ..kernel.budget import BudgetLimits
from ..workflows import get_workflow_registry
from .metrics import check_thresholds, compute_metrics

SUPPORTED_WORKFLOW_IDS: tuple[str, ...] = (
    "paper",
    "rebuttal",
    "data_analysis",
    "research_sprint",
)


def load_task(path: str | Path) -> dict[str, Any]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"task file {path} must deserialize to a mapping")
    for field in ("id", "query"):
        if not data.get(field):
            raise ValueError(f"task file {path} missing required field: {field}")
    if data.get("workflow_id") is not None:
        data["workflow_id"] = str(data["workflow_id"]).strip()
    return data


def _normalize_data_files(raw: Any) -> list[str] | None:
    if not raw:
        return None
    if isinstance(raw, (str, Path)):
        text = str(raw).strip()
        return [text] if text else None
    if isinstance(raw, list):
        items = [str(item).strip() for item in raw if str(item).strip()]
        return items or None
    raise ValueError("task field 'data_files' must be a list of paths")


async def run_task(task: dict[str, Any], model: str, base_workdir: Path) -> dict[str, Any]:
    """Run one golden task end-to-end and return its report dict."""
    from ..api import generate_paper
    from ..workflows import runner as workflow_runner

    workflow_id = str(task.get("workflow_id") or "paper").strip() or "paper"
    data_files = _normalize_data_files(task.get("data_files"))
    budget_limits = BudgetLimits(
        max_cost_usd=task.get("budget_usd"),
        max_wall_seconds=task.get("max_wall_seconds", 3600),
    )

    started = time.time()
    run_dir: Path | None = None
    workflow_status: str | None = None
    last_budget: dict[str, Any] | None = None

    if workflow_id == "paper":
        gen_kwargs: dict[str, Any] = {
            "query": task["query"],
            "cwd": str(base_workdir),
            "model": model,
            "multi_agent": True,
            "budget_limits": budget_limits,
            "track_token_usage": True,
        }
        if data_files is not None:
            gen_kwargs["data_files"] = data_files

        async for update in generate_paper(**gen_kwargs):
            if update.get("type") == "usage" and isinstance(update.get("budget"), dict):
                last_budget = update["budget"]
            elif update.get("type") == "result":
                raw_dir = str(
                    update.get("paper_directory") or update.get("output_dir") or ""
                ).strip()
                run_dir = Path(raw_dir) if raw_dir else None
                if update.get("status"):
                    workflow_status = str(update["status"])
    else:
        registry = get_workflow_registry()
        try:
            workflow = registry.get_workflow(workflow_id)
        except KeyError as exc:
            raise ValueError(
                f"unknown workflow_id {workflow_id!r}; supported workflows: "
                f"{', '.join(sorted(registry.workflows))}"
            ) from exc

        output_dir = base_workdir / "writing_outputs" / generate_session_dir_name(
            str(task["query"])
        )
        wf_kwargs: dict[str, Any] = {
            "workflow": workflow,
            "query": task["query"],
            "model": model,
            "work_dir": base_workdir,
            "output_dir": output_dir,
            "budget_limits": budget_limits,
        }
        if data_files is not None:
            wf_kwargs["data_files"] = data_files

        async for update in workflow_runner.run_registered_workflow(**wf_kwargs):
            if update.get("type") == "usage" and isinstance(update.get("budget"), dict):
                last_budget = update["budget"]
            elif update.get("type") == "result":
                raw_dir = str(
                    update.get("output_dir") or update.get("paper_directory") or ""
                ).strip()
                run_dir = Path(raw_dir) if raw_dir else None
                if update.get("status"):
                    workflow_status = str(update["status"])

    duration = round(time.time() - started, 1)
    report: dict[str, Any] = {
        "task_id": task["id"],
        "workflow_id": workflow_id,
        "model": model,
        "duration_seconds": duration,
        "run_dir": str(run_dir) if run_dir else "",
    }
    if run_dir and run_dir.exists():
        computed = compute_metrics(run_dir)
        if computed.get("duration_seconds") is None:
            computed.pop("duration_seconds", None)
        if last_budget:
            if computed.get("cost_usd") is None and last_budget.get("cost_usd") is not None:
                computed["cost_usd"] = last_budget.get("cost_usd")
            if computed.get("total_tokens") is None and last_budget.get("total_tokens") is not None:
                computed["total_tokens"] = last_budget.get("total_tokens")
            if computed.get("turns") is None and last_budget.get("turns") is not None:
                computed["turns"] = last_budget.get("turns")
        if computed.get("status") == "unknown" and workflow_status:
            computed["status"] = workflow_status
        report.update(computed)
        report["threshold_failures"] = check_thresholds(report, task)
        report.pop("_gates_raw", None)
        report.pop("_docx_text", None)
        report.pop("_docx_headings", None)
    else:
        report["threshold_failures"] = ["run produced no output directory"]
    report["passed"] = not report["threshold_failures"]
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Run one golden eval task")
    parser.add_argument("task", help="Path to task YAML")
    parser.add_argument("--model", default=None)
    parser.add_argument("--workdir", default=None, help="Base working directory")
    parser.add_argument("--results-dir", default="eval_results")
    args = parser.parse_args()

    load_project_env(Path.cwd())
    if not os.getenv("LLM_API_KEY"):
        print("Error: LLM_API_KEY not set", file=sys.stderr)
        return 2

    task = load_task(args.task)
    # 兜底默认与 constants 保持同源（避免再出现两处硬编码漂移）
    model = args.model or os.getenv("LLM_MODEL") or DEFAULT_ANTHROPIC_MODEL
    workdir = Path(args.workdir or Path.cwd())
    workdir.mkdir(parents=True, exist_ok=True)

    wf = task.get("workflow_id") or "paper"
    print(f"[eval] running {task['id']} (workflow={wf}) with {model} ...")
    report = asyncio.run(run_task(task, model, workdir))

    results_dir = Path(args.results_dir)
    results_dir.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    json_path = results_dir / f"{stamp}_{task['id']}.json"
    json_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    failures = report.get("threshold_failures", [])
    print(f"[eval] {'PASS' if report['passed'] else 'FAIL'} -> {json_path}")
    for f in failures:
        print(f"  - {f}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
