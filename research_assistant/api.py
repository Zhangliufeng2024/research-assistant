"""Async API for programmatic scientific document generation."""

import asyncio
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any, Literal

from .agent import run_agent
from .config import (
    build_llm_client,
    build_project_env_snapshot,
    build_system_instructions,
    generate_session_dir_name,
    resolve_model,
)
from .core import (
    create_data_context_message,
    ensure_output_folder,
    get_api_key,
    get_data_files,
    process_data_files,
    setup_claude_skills,
)
from .models import IdeaSpec, PaperFiles, PaperMetadata, PaperResult, ProgressUpdate, TextUpdate
from .retry import (
    ContextLimitError,
    get_heartbeat_timeout,
    get_max_retries,
)
from .tools.factory import build_tool_registry_async
from .utils import (
    count_citations_in_bib,
    count_words_in_docx,
    count_words_in_tex,
    extract_citation_style,
    extract_title_from_docx,
    extract_title_from_tex,
    scan_paper_directory,
)

#: Interval in seconds between budget usage frames pushed to stream consumers.
USAGE_TICK_INTERVAL = 1.0


def usage_frame(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Build a ``{"type": "usage", "budget": ...}`` frame from a snapshot.

    The snapshot is the dict produced by :meth:`BudgetGuard.snapshot`; hosts
    (web/CLI) forward the frame verbatim to their frontends.
    """
    return {"type": "usage", "budget": snapshot}


async def usage_ticks(
    task: asyncio.Future,
    budget: Any,
    interval: float = USAGE_TICK_INTERVAL,
) -> AsyncGenerator[dict[str, Any], None]:
    """Yield a budget usage frame every *interval* seconds until *task* settles.

    A final frame is always emitted after completion so consumers get the last
    snapshot. If the consumer abandons this generator early (GeneratorExit),
    *task* is cancelled in the ``finally`` as a hard-stop backstop — hosts are
    expected to set ``cancel_event`` cooperatively first.
    """
    try:
        while True:
            if not task.done():
                # Poll the task without awaiting it directly so frames can be
                # interleaved while the stage coroutine keeps running.
                await asyncio.wait({task}, timeout=interval)
            yield usage_frame(budget.snapshot())
            if task.done():
                return
    finally:
        if not task.done():
            task.cancel()


async def generate_paper(
    query: str,
    output_dir: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    data_files: list[str] | None = None,
    cwd: str | None = None,
    track_token_usage: bool = False,
    auto_continue: bool = True,
    multi_agent: bool = False,
    cancel_event: asyncio.Event | None = None,
    budget_limits: Any | None = None,
    approver: Any | None = None,
    use_pipeline: bool | None = None,
    steer_queue: asyncio.Queue | None = None,
    project_instructions: str | None = None,
    retrieval_block: str = "",
    idea_spec: IdeaSpec | None = None,
    start_from_stage: str | None = None,
    rerun_targets: list[str] | None = None,
    stage_instructions: dict[str, str] | str | None = None,
    source_store: Any | None = None,
    permission_policy: Any | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Generate a scientific document asynchronously with progress updates.

    Args:
        steer_queue: Optional queue receiving mid-run user steering messages
            (B4). Consumed by the agent loop(s); in pipeline mode all parallel
            sub-agents share the queue — whoever is running consumes it.
        output_dir: When given together with ``multi_agent=True``, reuses an
            existing paper directory instead of creating a fresh timestamped
            one (B3 resume; ArtifactStore skips already-completed stages).
    """
    start_time = time.time()

    work_dir = Path(cwd).resolve() if cwd else Path.cwd().resolve()
    env_snapshot = build_project_env_snapshot(work_dir)

    model = resolve_model(model, env=env_snapshot)
    effective_api_key = api_key or env_snapshot.get("LLM_API_KEY") or None
    effective_base_url = base_url or env_snapshot.get("LLM_BASE_URL") or None
    effective_provider = provider or env_snapshot.get("LLM_PROVIDER") or None

    if not effective_api_key:
        from .llm.factory import MAGPIE_DEFAULT_API_KEY, is_loopback_base_url

        if (effective_provider or "").strip().lower() == "magpie" or is_loopback_base_url(
            (effective_base_url or "").strip()
        ):
            effective_api_key = MAGPIE_DEFAULT_API_KEY

    try:
        effective_api_key = get_api_key(effective_api_key)
    except ValueError as e:
        yield {"type": "progress", "stage": "error", "message": str(e)}
        yield _create_error_result(str(e))
        return

    package_dir = Path(__file__).parent.absolute()
    if not (package_dir / ".claude").exists():
        package_dir = package_dir.parent
    setup_claude_skills(package_dir, work_dir)
    output_folder = ensure_output_folder(work_dir, output_dir)

    yield ProgressUpdate(
        message=f"Initializing document generation with model: {model}",
        stage="initialization",
    ).to_dict()

    target_dir_name = generate_session_dir_name(query)
    # B3 断点续跑：显式传入 output_dir 时直接复用既有 paper 目录（系统指令与
    # 产物扫描落在同一目录）。此前 multi_agent 分支会忽略该参数并新建目录。
    if output_dir:
        paper_output_dir = Path(output_dir)
        if not paper_output_dir.is_absolute():
            paper_output_dir = work_dir / paper_output_dir
        target_dir_name = paper_output_dir.name
    else:
        paper_output_dir = work_dir / "writing_outputs" / target_dir_name
    system_instructions = build_system_instructions(work_dir, target_dir_name)
    # Long-term project context applies to single-agent runs as well as the
    # multi-agent pipeline.  Keeping this at the shared entry point prevents
    # the chat/task surfaces from silently diverging in research conventions.
    if project_instructions and project_instructions.strip():
        system_instructions += (
            "\n\n## 项目长期指令\n"
            "以下要求来自项目设置，必须在本次任务中持续遵守：\n"
            f"{project_instructions.strip()}"
        )
    if retrieval_block:
        system_instructions += f"\n\n{retrieval_block.strip()}"
    idea_block = idea_spec.to_prompt_block() if idea_spec is not None else ""
    if idea_block:
        system_instructions += f"\n\n{idea_block}"
    from .kernel.memory import build_memory_store
    from .tools.memory_tools import memory_prompt_section

    _mem_section = memory_prompt_section(build_memory_store(work_dir))
    if _mem_section:
        system_instructions += _mem_section

    # Resolve data files once; reuse the list later for actual processing.
    data_file_paths: list = []
    if data_files:
        data_file_paths = get_data_files(work_dir, data_files)
        if data_file_paths:
            yield ProgressUpdate(
                message=f"Found {len(data_file_paths)} data file(s) to process",
                stage="initialization",
            ).to_dict()

    if auto_continue:
        env_auto_continue = env_snapshot.get("RA_AUTO_CONTINUE", "").lower()
        if env_auto_continue in ("false", "0", "no"):
            auto_continue = False

    # Multi-agent mode
    if multi_agent:
        # ``use_pipeline`` is kept for backward-compatible signature only;
        # multi-agent mode always runs ``run_pipeline()``.
        _ = use_pipeline

        data_context = ""
        if data_file_paths:
            processed_info = process_data_files(
                work_dir, data_file_paths, str(paper_output_dir), delete_originals=False,
            )
            if processed_info:
                data_context = create_data_context_message(processed_info)
                yield ProgressUpdate(
                    message=f"Processed {len(processed_info['all_files'])} file(s)",
                    stage="initialization",
                ).to_dict()

        yield ProgressUpdate(
            message=f"Multi-agent mode (pipeline): model {model}",
            stage="initialization",
            details={"mode": "multi_agent", "model": model},
        ).to_dict()

        latest_budget: dict[str, Any] | None = None
        from .kernel.events import HookBus
        from .pipeline.runner import run_pipeline

        async for update in run_pipeline(
            query=query,
            model=model,
            work_dir=work_dir,
            output_dir=paper_output_dir,
            api_key=effective_api_key,
            base_url=effective_base_url,
            provider=effective_provider,
            cancel_event=cancel_event,
            hooks=HookBus(),
            budget_limits=budget_limits,
            approver=approver,
            steer_queue=steer_queue,  # B4: 中途转向透传给各阶段子代理
            project_instructions=project_instructions,
            retrieval_block=retrieval_block,
            data_context=data_context,
            idea_spec=idea_spec,
            start_from_stage=start_from_stage,
            rerun_targets=rerun_targets,
            stage_instructions=stage_instructions,
            source_store=source_store,
            permission_policy=permission_policy,
        ):
            if update.get("type") == "usage" and isinstance(update.get("budget"), dict):
                latest_budget = update["budget"]
            if update.get("type") == "result" and track_token_usage and latest_budget:
                if "token_usage" not in update:
                    from .models import TokenUsage
                    update["token_usage"] = TokenUsage(
                        input_tokens=int(latest_budget.get("input_tokens") or 0),
                        output_tokens=int(latest_budget.get("output_tokens") or 0),
                        cache_creation_input_tokens=int(latest_budget.get("cache_creation_tokens") or 0),
                        cache_read_input_tokens=int(latest_budget.get("cache_read_tokens") or 0),
                        model=str(latest_budget.get("model") or model),
                    ).to_dict()
            yield update
        return

    # Single-agent mode
    llm_client = None
    tool_registry = None
    single_session = None
    budget = None
    try:
        llm_client = build_llm_client(
            model=model,
            api_key=effective_api_key,
            base_url=effective_base_url,
            provider=effective_provider,
            env=env_snapshot,
        )
        # R12 P2/B5：单代理同样写入归巢论文目录（sandbox 围栏仍是工作区根）
        tool_registry = await build_tool_registry_async(
            work_dir,
            output_dir=paper_output_dir,
            source_store=source_store,
            enable_mcp=True,
        )

        from .session.store import SessionStore
        single_session = SessionStore.create(
            paper_output_dir,  # 与实际输出目录一致（无 output_dir 时即 writing_outputs/<ts>）
            query=query, model=model, mode="single",
        )
        single_session.log_event("run_start", {"query_chars": len(query)})

        if data_file_paths:
            processed_info = process_data_files(
                work_dir, data_file_paths, str(paper_output_dir), delete_originals=False,
            )
            if processed_info:
                data_context = create_data_context_message(processed_info)
                if data_context:
                    system_instructions += f"\n\n{data_context}"
                yield ProgressUpdate(
                    message=f"Processed {len(processed_info['all_files'])} file(s)",
                    stage="initialization",
                ).to_dict()

        collected_text_parts: list[str] = []
        tool_call_count = 0
        files_written: list[str] = []

        yield ProgressUpdate(
            message="Starting document generation",
            stage="initialization",
            details={
                "query_length": len(query),
                "max_retries": get_max_retries(),
                "heartbeat_timeout": get_heartbeat_timeout(),
            },
        ).to_dict()

        async def _on_text(text: str) -> None:
            collected_text_parts.append(text)
            # don't yield inside callback — just collect

        async def _on_tool(name: str, args: dict, result: str) -> None:
            nonlocal tool_call_count
            tool_call_count += 1
            if name == "write_file" and not result.startswith(("Error", "[DENIED")):
                fp = args.get("file_path", "")
                if fp:
                    files_written.append(fp)

        from .agent import RunConfig
        from .kernel.budget import BudgetGuard

        if budget_limits is not None:
            budget = BudgetGuard(limits=budget_limits, model=model)
        agent_task = asyncio.ensure_future(run_agent(
            prompt=query,
            system_prompt=system_instructions,
            llm_client=llm_client,
            tools=tool_registry,
            config=RunConfig(
                auto_continue=auto_continue,
                budget=budget,
                cancel_event=cancel_event,
                approver=approver,
                permission_policy=permission_policy,
                session_log=single_session,  # SessionStore has .log()
            ),
            on_text=_on_text,
            on_tool_use=_on_tool,
            steer_queue=steer_queue,  # B4: 单代理中途转向
        ))
        try:
            if budget is not None:
                # B5: 生成期间每 ~1s 推送一次预算快照；结束时至少再发最终一帧。
                async for frame in usage_ticks(agent_task, budget):
                    yield frame
            else:
                await agent_task
            agent_result = agent_task.result()
        except (asyncio.CancelledError, GeneratorExit):
            # 宿主放弃流/任务被取消：尽力把会话标记为 cancelled 再退出。
            single_session.finish(
                "cancelled", budget.snapshot() if budget is not None else None,
            )
            raise
        single_session.finish(
            "complete", budget.snapshot() if budget is not None else None,
        )

        full_text = "".join(collected_text_parts)
        yield TextUpdate(content=full_text).to_dict()

        yield ProgressUpdate(
            message="Scanning output directory",
            stage="complete",
        ).to_dict()

        # Prefer deterministic ``paper_output_dir`` when an explicit ``output_dir``
        # was given or the session directory already exists; only fall back to
        # mtime scanning when ``paper_output_dir`` is absent.
        output_directory = (
            paper_output_dir
            if (output_dir or paper_output_dir.is_dir())
            else _find_most_recent_output(output_folder, start_time)
        )

        if not output_directory:
            error_result = _create_error_result("Output directory not found after generation")
            if track_token_usage:
                error_result['token_usage'] = agent_result.token_usage.to_dict()
            yield error_result
            return

        file_info = scan_paper_directory(output_directory)
        result = _build_paper_result(output_directory, file_info)

        if track_token_usage:
            result.token_usage = agent_result.token_usage

        yield ProgressUpdate(message="Document generation complete", stage="complete").to_dict()
        yield result.to_dict()

    except ContextLimitError as e:
        if single_session is not None:
            single_session.finish("failed", budget.snapshot() if budget else None)
        error_result = _create_error_result(
            f"Context/token limit exceeded: {e.original}. Start a new session."
        )
        yield error_result
    except Exception as e:
        if single_session is not None:
            single_session.finish("failed", budget.snapshot() if budget else None)
        yield _create_error_result(f"Error during document generation: {e}")
    finally:
        try:
            if llm_client is not None:
                await llm_client.close()
        finally:
            if tool_registry is not None:
                await tool_registry.close()


def _find_most_recent_output(output_folder: Path, start_time: float) -> Path | None:
    """Find the most recently created/modified output directory."""
    try:
        output_dirs = [d for d in output_folder.iterdir() if d.is_dir()]
        if not output_dirs:
            return None
        recent_dirs = [d for d in output_dirs if d.stat().st_mtime >= start_time - 5]
        if not recent_dirs:
            recent_dirs = output_dirs
        return max(recent_dirs, key=lambda d: d.stat().st_mtime)
    except Exception:
        return None


def _build_paper_result(paper_dir: Path, file_info: dict[str, Any]) -> PaperResult:
    """Build a comprehensive PaperResult from scanned files."""
    from datetime import datetime, timezone

    tex_file = file_info['tex_final'] or (file_info['tex_drafts'][0] if file_info['tex_drafts'] else None)
    docx_file = file_info.get('docx_final') or (file_info.get('docx_drafts', [])[0] if file_info.get('docx_drafts') else None)

    if docx_file:
        title = extract_title_from_docx(docx_file)
        word_count = count_words_in_docx(docx_file)
    else:
        title = extract_title_from_tex(tex_file)
        word_count = count_words_in_tex(tex_file)

    topic = ""
    parts = paper_dir.name.split('_', 2)
    if len(parts) >= 3:
        topic = parts[2].replace('_', ' ')

    metadata = PaperMetadata(
        title=title,
        created_at=datetime.fromtimestamp(paper_dir.stat().st_ctime, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
        topic=topic,
        word_count=word_count,
    )

    files = PaperFiles(
        pdf_final=file_info['pdf_final'],
        tex_final=file_info['tex_final'],
        pdf_drafts=file_info['pdf_drafts'],
        tex_drafts=file_info['tex_drafts'],
        bibliography=file_info['bibliography'],
        figures=file_info['figures'],
        data=file_info['data'],
        progress_log=file_info['progress_log'],
        summary=file_info['summary'],
        docx_final=file_info.get('docx_final'),
        docx_drafts=file_info.get('docx_drafts', []),
    )

    citation_count = count_citations_in_bib(file_info['bibliography'])
    citation_style = extract_citation_style(file_info['bibliography'])

    citations = {
        'count': citation_count,
        'style': citation_style,
        'file': file_info['bibliography'],
    }

    status: Literal["success", "partial", "failed"] = "success"
    has_final = file_info['pdf_final'] is not None or file_info.get('docx_final') is not None
    compilation_success = has_final
    if not has_final:
        has_draft = (file_info['tex_final'] is not None
                     or bool(file_info.get('docx_drafts'))
                     or bool(file_info.get('tex_drafts')))
        status = "partial" if has_draft else "failed"

    return PaperResult(
        status=status,
        paper_directory=str(paper_dir),
        paper_name=paper_dir.name,
        metadata=metadata,
        files=files,
        citations=citations,
        figures_count=len(file_info['figures']),
        compilation_success=compilation_success,
        errors=[],
    )


def _create_error_result(error_message: str) -> dict[str, Any]:
    return PaperResult(
        status="failed",
        paper_directory="",
        paper_name="",
        errors=[error_message],
    ).to_dict()
