#!/usr/bin/env python3
"""Research Assistant CLI Tool — command-line interface for research and writing."""

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        _reconfigure = getattr(_stream, "reconfigure", None)
        if callable(_reconfigure):
            _reconfigure(encoding="utf-8", errors="replace")

from .agent import RunConfig, run_agent
from .api import generate_paper
from .config import (
    build_llm_client,
    generate_session_dir_name,
    resolve_model,
)
from .core import (
    create_data_context_message,
    ensure_dotenv_loaded,
    ensure_output_folder,
    execution_contract_addendum,
    get_api_key,
    get_data_files,
    load_system_instructions,
    process_data_files,
    setup_claude_skills,
)
from .display import format_status_line, format_tool_result_tag, format_tool_start
from .mcp_client import McpServerConnection
from .models import TokenUsage
from .retry import (
    ContextLimitError,
    HeartbeatTimeoutError,
    ModelConfigError,
    get_max_retries,
)
from .session.store import SessionStore
from .steer import SteerReader
from .tools.factory import build_tool_registry_async
from .utils import detect_paper_reference, find_existing_papers


def _list_runs(output_folder: Path) -> list[tuple[str, str]]:
    """List paper directories with their run.json status (newest first)."""
    runs: list[tuple[str, str]] = []
    if not output_folder.exists():
        return runs
    for d in sorted(output_folder.iterdir(), key=lambda p: p.stat().st_mtime,
                     reverse=True):
        if not d.is_dir():
            continue
        status = "?"
        rf = d / "run.json"
        if rf.exists():
            try:
                status = json.loads(rf.read_text(encoding="utf-8")).get("status", "?")
            except Exception:  # noqa: BLE001 — 尽力而为：run.json 损坏按「?」展示，不影响目录列表
                pass
        runs.append((d.name, status))
    return runs


async def main(track_token_usage: bool = False) -> TokenUsage | None:
    """Main CLI loop for the research assistant."""
    cwd = Path.cwd().resolve()
    ensure_dotenv_loaded()

    try:
        get_api_key()
    except ValueError as e:
        print(f"Error: {e}")
        sys.exit(1)

    package_dir = Path(__file__).parent.absolute()
    if not (package_dir / ".claude").exists():
        package_dir = package_dir.parent
    setup_claude_skills(package_dir, cwd)
    output_folder = ensure_output_folder(cwd)

    system_instructions = load_system_instructions(cwd)
    system_instructions += "\n\n" + f"""
IMPORTANT - WORKING DIRECTORY:
- Your working directory is: {cwd}
- ALWAYS create writing_outputs folder in this directory: {cwd}/writing_outputs/
- NEVER write to /tmp/ or any other temporary directory
- All paper outputs MUST go to: {cwd}/writing_outputs/<timestamp>_<description>/

IMPORTANT - CONVERSATION CONTINUITY:
- If the prompt includes [CONTEXT: You are currently working on a paper in: ...], continue editing that paper
- If no such context is provided, this is a NEW paper request
- Each new chat session should start with a new paper unless context says otherwise

IMPORTANT - BUILT-IN TOOLS & SKILLS:
- Literature discovery:   use the built-in `academic_search` tool (Crossref + OpenAlex) to find real papers with DOIs; save research notes to `sources/`.
- Citation verification:  use the built-in `verify_citations` tool on `references/references.bib` (MANDATORY before completion).
- Python / charts / docx: use the built-in `run_python` tool (numpy/pandas/matplotlib/python-docx preloaded). NEVER invoke `python` via `bash`.
- Skill scripts (schematics, image gen, infographics, PDF->images): execute via `run_script(f"{cwd}/.claude/skills/<skill>/scripts/<script>.py", argv=[...])` inside `run_python`.
NOTE: Image generation auto-detects provider from IMAGE_API_KEY (nvapi- = NVIDIA, else OpenAI-compatible).

MID-EXECUTION STEERING:
- You may receive messages prefixed with [USER STEER]: during your work.
- These are real-time corrections or guidance from the user typed while you are working.
- When you see a steer message, acknowledge it briefly and adjust your approach immediately.
- Prioritize steer instructions over your current plan.
""" + execution_contract_addendum()

    auto_continue = os.environ.get("RA_AUTO_CONTINUE", "true").lower() in ("true", "1", "yes")
    multi_agent = os.environ.get("RA_MULTI_AGENT", "false").lower() in ("true", "1", "yes")

    model = resolve_model()

    total_input_tokens = 0
    total_output_tokens = 0
    total_cache_creation_tokens = 0
    total_cache_read_tokens = 0

    current_paper_path: str | None = None
    mcp_connections: list[McpServerConnection] | None = None
    mcp_extensions: list[Any] = []
    conversation_history: list[dict[str, Any]] = []

    async def _run_query(
        prompt: str,
        *,
        paper_output_dir: Path,
        silent: bool = False,
    ) -> None:
        nonlocal total_input_tokens, total_output_tokens
        nonlocal total_cache_creation_tokens, total_cache_read_tokens
        nonlocal mcp_connections, mcp_extensions

        while True:
            llm_client = build_llm_client(model=model)
            if mcp_connections is None:
                tool_registry = await build_tool_registry_async(
                    cwd,
                    output_dir=paper_output_dir,
                    enable_mcp=True,
                )
                mcp_connections = list(
                    getattr(tool_registry, "_mcp_connections", ())
                )
                mcp_extensions = [
                    ext
                    for name, ext in getattr(tool_registry, "extensions", {}).items()
                    if name.startswith("mcp_")
                ]
                if mcp_connections:
                    print(f"MCP: 已接入 {len(mcp_connections)} 个服务器", flush=True)
            else:
                tool_registry = await build_tool_registry_async(
                    cwd,
                    output_dir=paper_output_dir,
                    enable_mcp=False,
                    extra_extensions=mcp_extensions,
                )
            # Detach _mcp_connections so per-turn tool_registry.close() does not
            # tear down the session-level MCP connection pool.
            tool_registry._mcp_connections = []

            single_session = SessionStore.create(
                paper_output_dir,
                query=prompt,
                model=model,
                mode="single",
            )
            single_session.log_event("run_start", {"query_chars": len(prompt)})

            collected_text: list[str] = []

            async def _on_text(text: str, _buf: list[str] = collected_text) -> None:
                _buf.append(text)
                if not silent:
                    print(text, end="", flush=True)

            async def _on_tool_start(name: str, args: dict) -> None:
                if not silent:
                    line = format_tool_start(name, args)
                    print(f"\n  {line}", end="", flush=True)

            async def _on_tool_use(name: str, args: dict, result: str) -> None:
                if not silent:
                    tag = format_tool_result_tag(result)
                    print(tag, flush=True)

            async def _on_turn_start(turn: int, elapsed: float, usage: TokenUsage) -> None:
                if not silent:
                    status = format_status_line(turn, elapsed, usage)
                    print(f"\n{status}", flush=True)

            async def _on_steer_injected(msg: str) -> None:
                print(f'\n  >> Steer: "{msg}"', flush=True)

            steer_queue: asyncio.Queue = asyncio.Queue()
            steer_reader = SteerReader()
            if not silent and sys.stdin.isatty():
                steer_reader.start(steer_queue, asyncio.get_event_loop())

            # Interactive approvals ride the same stdin channel as steering:
            # a PRE_TOOL_USE ask prints the request; the next typed line
            # (y/yes = allow, anything else = deny) answers it.
            approver = None
            if (os.environ.get("RA_APPROVAL_MODE", "off").strip().lower()
                    == "interactive"):
                from .kernel.approval import QueueApprover

                def _print_approval(text: str) -> None:
                    print(f"\n  ⚠ {text}\n    允许执行? 输入 y 允许，其他任意内容拒绝",
                          flush=True)

                approver = QueueApprover(steer_queue, timeout=120.0,
                                         printer=_print_approval)

            retry = False
            try:
                result = await run_agent(
                    prompt=prompt,
                    system_prompt=system_instructions,
                    llm_client=llm_client,
                    tools=tool_registry,
                    config=RunConfig(
                        auto_continue=auto_continue,
                        approver=approver,
                        session_log=single_session,
                        initial_messages=list(conversation_history),
                    ),
                    on_text=_on_text,
                    on_tool_start=_on_tool_start,
                    on_tool_use=_on_tool_use,
                    on_turn_start=_on_turn_start,
                    steer_queue=steer_queue,
                    on_steer_injected=_on_steer_injected,
                )
                if result.success and result.stop_reason == "completed":
                    terminal_status = "complete"
                elif result.stop_reason == "cancelled":
                    terminal_status = "interrupted"
                else:
                    terminal_status = "error"
                single_session.finish(
                    terminal_status,
                    budget_snapshot=result.budget_snapshot or None,
                )
                if result.success and result.stop_reason == "completed":
                    assistant_text = (
                        "".join(collected_text).strip()
                        or (result.text_output or "").strip()
                    )
                    conversation_history.append({"role": "user", "content": prompt})
                    conversation_history.append({
                        "role": "assistant",
                        "content": assistant_text or "[Completed]",
                    })

                if track_token_usage:
                    total_input_tokens += result.token_usage.input_tokens
                    total_output_tokens += result.token_usage.output_tokens
                    total_cache_creation_tokens += result.token_usage.cache_creation_input_tokens
                    total_cache_read_tokens += result.token_usage.cache_read_input_tokens

            except HeartbeatTimeoutError as exc:
                steer_reader.stop()
                single_session.finish("failed")
                print(
                    f"\n\nAgent appears stuck: no output for {exc.timeout:.0f}s "
                    f"(after {get_max_retries()} auto-retries).",
                    flush=True,
                )
                print("Options:")
                print("  [r] Retry the query from scratch")
                print("  [c] Continue with a new prompt")
                print("  [q] Quit")
                try:
                    choice = input("Choice [r/c/q]: ").strip().lower()
                except EOFError:
                    choice = "q"
                if choice == "r":
                    print("\nRetrying...\n")
                    retry = True
                elif choice == "c":
                    conversation_history.append({"role": "user", "content": prompt})
                    partial = "".join(collected_text).strip()
                    conversation_history.append({
                        "role": "assistant",
                        "content": partial or "[Interrupted by heartbeat timeout before completion]",
                    })
                    print("\nContinuing with preserved conversation history.\n", flush=True)
                elif choice == "q":
                    raise SystemExit(0) from None

            except ContextLimitError:
                single_session.finish("failed")
                print(
                    "\n\nThe conversation has exceeded the model's context limit.\n"
                    "Start a new session or reduce input size.\n",
                    flush=True,
                )

            except ModelConfigError as exc:
                single_session.finish("failed")
                print(f"\n\nModel configuration error: {exc}\n", flush=True)

            finally:
                steer_reader.stop()
                await llm_client.close()
                await tool_registry.close()

            if not retry:
                break

    async def _run_multi_agent_query(prompt: str) -> None:
        nonlocal current_paper_path

        if not current_paper_path:
            target_dir = generate_session_dir_name(prompt)
            paper_output_dir = output_folder / target_dir
        else:
            paper_output_dir = Path(current_paper_path)

        async for update in generate_paper(
            query=prompt,
            output_dir=str(paper_output_dir),
            model=model,
            cwd=str(cwd),
            auto_continue=auto_continue,
            multi_agent=True,
        ):
            if isinstance(update, dict):
                if update.get("type") == "text":
                    print(update.get("content", ""), end="", flush=True)
                elif update.get("type") == "progress":
                    stage = update.get("stage", "")
                    msg = update.get("message", "")
                    if msg:
                        print(f"\n[{stage}] {msg}", flush=True)
                elif update.get("type") == "result":
                    paper_dir = update.get("paper_directory", "")
                    if paper_dir:
                        current_paper_path = paper_dir

        if not current_paper_path:
            current_paper_path = str(paper_output_dir)

    # Welcome message
    print("=" * 70)
    print("Research Assistant CLI")
    print("=" * 70)
    print("\nWelcome! I'm your scientific writing assistant.")
    print(f"\n  Working directory: {cwd}")
    print(f"  Output folder: {output_folder}")
    print(f"  Model: {model}")
    print(f"  Multi-agent: {'ENABLED' if multi_agent else 'DISABLED'}")
    print("\nType 'exit' to quit, 'help' for usage tips.")
    print("=" * 70)
    print()

    try:
        while True:
            try:
                user_input = input("\n> ").strip()

                if user_input.lower() in ("exit", "quit"):
                    print("\nGoodbye!")
                    if track_token_usage:
                        return TokenUsage(
                            input_tokens=total_input_tokens,
                            output_tokens=total_output_tokens,
                            cache_creation_input_tokens=total_cache_creation_tokens,
                            cache_read_input_tokens=total_cache_read_tokens,
                        )
                    return None

                if user_input.lower() == "help":
                    _print_help()
                    continue

                if user_input.lower().startswith("multi-agent"):
                    parts = user_input.lower().split()
                    if len(parts) > 1 and parts[1] in ("on", "off", "true", "false", "1", "0"):
                        multi_agent = parts[1] in ("on", "true", "1")
                        print(f"\nMulti-agent mode: {'ENABLED' if multi_agent else 'DISABLED'}")
                    else:
                        print(f"\nMulti-agent mode: {'ENABLED' if multi_agent else 'DISABLED'}")
                    continue

                if user_input.lower().startswith("resume"):
                    parts = user_input.split()
                    runs = _list_runs(output_folder)
                    if len(parts) == 1:
                        if not runs:
                            print("\nNo previous runs found.")
                        else:
                            print("\nRuns (newest first):")
                            for name, status in runs[:15]:
                                print(f"  {name}  [{status}]")
                            print("\nUse: resume <name-prefix>")
                        continue
                    prefix = parts[1]
                    match = next(
                        (name for name, _ in runs if name.startswith(prefix)), None,
                    )
                    if match:
                        current_paper_path = str(output_folder / match)
                        conversation_history.clear()
                        status = dict(runs).get(match, "?")
                        print(f"\nResuming: {match} [{status}]")
                    else:
                        print(f"\nNo run matching '{prefix}'. Try 'resume' to list.")
                    continue

                if not user_input:
                    continue

                existing_papers = find_existing_papers(output_folder)

                new_paper_keywords = [
                    "new paper", "start fresh", "create new", "different paper", "another paper",
                    "new presentation", "new poster",
                ]
                is_new_paper_request = any(kw in user_input.lower() for kw in new_paper_keywords)

                if is_new_paper_request:
                    current_paper_path = None
                    conversation_history.clear()
                    print("Starting a new paper...\n")
                else:
                    detected_paper_path = detect_paper_reference(user_input, existing_papers)
                    if detected_paper_path and str(detected_paper_path) != current_paper_path:
                        current_paper_path = str(detected_paper_path)
                        conversation_history.clear()
                        print(f"\nDetected reference to: {detected_paper_path.name}")
                    elif detected_paper_path and str(detected_paper_path) == current_paper_path:
                        print(f"Continuing with: {Path(current_paper_path).name}\n")

                if not current_paper_path:
                    paper_output_dir = output_folder / generate_session_dir_name(user_input)
                    paper_output_dir.mkdir(parents=True, exist_ok=True)
                    current_paper_path = str(paper_output_dir)
                else:
                    paper_output_dir = Path(current_paper_path)

                data_context = ""
                data_files = get_data_files(cwd)
                if data_files:
                    processed_info = process_data_files(
                        cwd, data_files, current_paper_path, delete_originals=False,
                    )
                    if processed_info:
                        data_context = create_data_context_message(processed_info)

                if data_context:
                    contextual_prompt = (
                        f"[CONTEXT: You are currently working on a paper in: {current_paper_path}]\n"
                        f"{data_context}\n"
                        f"User request: {user_input}"
                    )
                else:
                    contextual_prompt = (
                        f"[CONTEXT: You are currently working on a paper in: {current_paper_path}]\n"
                        f"User request: {user_input}"
                    )

                print()
                if multi_agent:
                    await _run_multi_agent_query(contextual_prompt)
                else:
                    await _run_query(contextual_prompt, paper_output_dir=paper_output_dir)
                print()

            except KeyboardInterrupt:
                print("\n\nInterrupted. Type 'exit' to quit or continue with a new prompt.")
                continue
            except Exception as e:
                print(f"\nError: {e}")
                print("Please try again or type 'exit' to quit.")
    except Exception as e:  # noqa: BLE001 — 真实错误上报：内层逐轮兜底之外逃逸的异常须可见
        print(f"\nSession terminated due to an unexpected error: {e}")
    finally:
        for conn in mcp_connections or ():
            try:
                await conn.close()
            except Exception:
                pass

    if track_token_usage:
        return TokenUsage(
            input_tokens=total_input_tokens,
            output_tokens=total_output_tokens,
            cache_creation_input_tokens=total_cache_creation_tokens,
            cache_read_input_tokens=total_cache_read_tokens,
        )
    return None


def _print_help():
    print("\n" + "=" * 70)
    print("HELP - Research Assistant CLI")
    print("=" * 70)
    print("\nI can help you with:")
    print("  - Scientific papers (Word .docx, IMRaD)")
    print("  - Literature reviews")
    print("  - Peer review feedback")
    print("  - Research lookup")
    print("  - Document manipulation")
    print("\nCommands:")
    print("  multi-agent on|off  Toggle parallel agent execution")
    print("  resume [prefix]     List/resume a previous run (run.json state)")
    print("  new paper           Start a fresh paper")
    print("  exit/quit           End session")
    print("\nData Files:")
    print("  Place files in data/ folder to include in your paper")
    print("  .docx/.tex -> drafts/, images -> figures/, data -> data/")
    print("=" * 70)


def cli_main():
    """Entry point for the CLI script."""
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n\nExiting...")
        sys.exit(0)


if __name__ == "__main__":
    cli_main()
