"""G-2：MCP（Model Context Protocol）客户端 — stdio 子进程接入。

实现 MCP 规范 2024-11-05 基础子集：JSON-RPC 2.0 over stdio。
- ``McpServerConnection``：管理单个 stdio 子进程，握手（initialize →
  notifications/initialized）后可 tools/list / tools/call。
- ``connect_mcp_servers``：批量连接并把远端工具包装成 ``ToolExtension``
  注册进 ``ToolRegistry``（工具名加 ``mcp_<server>_<tool>`` 前缀防冲突）。
- ``parse_servers_config``：解析 RA_MCP_SERVERS 环境变量（容错）。

已知限制：仅支持 stdio 传输（不做 SSE/HTTP）；支持文本与图像块返回，捕获有限长度 stderr 尾部用于诊断。
"""

import asyncio
import hashlib
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

from . import __version__
from .agent import MultimodalToolResult
from .tools.registry import ToolExtension, ToolRegistry

logger = logging.getLogger(__name__)

#: 本客户端支持并协商的 MCP 协议版本
MCP_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_MCP_PROTOCOL_VERSIONS = frozenset({"2024-11-05", "2025-03-26"})

_DEFAULT_STARTUP_TIMEOUT_S = 15.0
_DEFAULT_REQUEST_TIMEOUT_S = 30.0
_CLOSE_GRACE_TIMEOUT_S = 3.0
_STDIO_READER_LIMIT = 10 * 1024 * 1024  # 10 MiB（打破 asyncio 默认 64 KiB 行上限）


class McpServerError(RuntimeError):
    """MCP 服务器连接或调用失败（启动失败/协议错误/进程退出/超时）。"""


class McpProtocolError(McpServerError):
    """协议层失败：版本不匹配、响应格式非法等。"""


class McpServerConnection:
    """一个 MCP stdio 子进程的连接。

    请求-响应按自增 id 匹配（asyncio.Future 表）；通知分发给回调；
    子进程意外退出时挂起请求立即报错（不挂死）。
    """

    def __init__(
        self,
        name: str,
        command: str,
        args: list[str] | None = None,
        *,
        env: dict[str, str] | None = None,
        startup_timeout: float = _DEFAULT_STARTUP_TIMEOUT_S,
        request_timeout: float = _DEFAULT_REQUEST_TIMEOUT_S,
    ):
        self.name = name
        self.command = command
        self.args = list(args or [])
        self.env = env
        self.startup_timeout = startup_timeout
        self.request_timeout = request_timeout
        self._proc: asyncio.subprocess.Process | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._next_id = 1
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail: deque[str] = deque(maxlen=40)
        #: 读循环读到 EOF（子进程退出）后置 True，之后的请求直接报错
        self._eof = False
        self._notification_handlers: dict[str, list[Callable[[dict], None]]] = {}
        self._send_lock = asyncio.Lock()
        self.server_info: dict[str, Any] = {}
        self.protocol_version: str | None = None

    # ---- 连接 / 握手 ---------------------------------------------------

    def _child_env(self) -> dict[str, str]:
        """子进程环境：净化过的基底 + 用户显式声明的键。

        P1-2：此前 ``env=self.env`` 在未配置时传 None，``create_subprocess_exec``
        收到 None 即**继承完整 os.environ**——含 ``LLM_API_KEY`` 在内的一切。
        模型生成的代码跑在 bash/run_python 里时早已走
        ``sanitized_exec_env()`` 净化过（exec_provider.py），MCP 这条路径是
        唯一的漏网之地，等于把密钥净化整体绕过。

        语义：基底取净化后的环境（PATH / HOME 等照常保留），用户为**该服务器
        显式声明**的键覆盖基底——显式配置优先，但默认不继承任何密钥。
        """
        from .tools.exec_provider import sanitized_exec_env

        child = sanitized_exec_env()
        # JSON-RPC stdio is UTF-8 by specification. Windows GUI/Chinese locale
        # children otherwise inherit a legacy code page and emit GBK bytes,
        # which the client correctly decodes as UTF-8 and therefore corrupts.
        child.setdefault("PYTHONUTF8", "1")
        child.setdefault("PYTHONIOENCODING", "utf-8")
        if self.env:
            child.update(self.env)
        return child

    async def connect(self) -> "McpServerConnection":
        """启动子进程并完成 initialize 握手。

        子进程启动失败或握手失败时清理资源后抛出 ``McpServerError``。
        """
        exec_kwargs: dict[str, Any] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "env": self._child_env(),
            "limit": _STDIO_READER_LIMIT,
        }
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            if creationflags:
                exec_kwargs["creationflags"] = creationflags
        resolved_command = shutil.which(self.command) or self.command
        self._loop = asyncio.get_running_loop()
        try:
            self._proc = await asyncio.create_subprocess_exec(
                resolved_command,
                *self.args,
                **exec_kwargs,
            )
        except (OSError, ValueError) as e:
            raise McpServerError(
                f"MCP 服务器 {self.name!r} 启动失败（command={self.command!r}）: {e}"
            ) from e
        self._reader_task = asyncio.create_task(self._read_loop())
        self._stderr_task = asyncio.create_task(self._read_stderr_loop())
        try:
            await self._initialize()
        except BaseException as exc:
            try:
                if not isinstance(exc, asyncio.CancelledError):
                    if self._stderr_task is not None and not self._stderr_task.done():
                        try:
                            await asyncio.wait_for(asyncio.shield(self._stderr_task), timeout=0.1)
                        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                            pass
            finally:
                await self.close()
            if isinstance(exc, asyncio.TimeoutError):
                raise McpServerError(
                    f"MCP 服务器 {self.name!r} 启动超时（{self.startup_timeout}s）{self._stderr_suffix()}"
                ) from None
            if (
                isinstance(exc, McpServerError)
                and self._stderr_tail
                and " | stderr: " not in str(exc)
            ):
                raise type(exc)(f"{exc}{self._stderr_suffix()}") from exc
            raise
        return self

    async def _initialize(self) -> None:
        """initialize（版本协商 + capability 交换）→ notifications/initialized。"""
        result = await asyncio.wait_for(
            self._request(
                "initialize",
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    # 随包版本动态走（曾因硬编码 3.5.0 在 3.6.0 发布时漏改）
                    "clientInfo": {"name": "research-assistant", "version": __version__},
                },
            ),
            timeout=self.startup_timeout,
        )
        if not isinstance(result, dict):
            raise McpProtocolError(f"MCP 服务器 {self.name!r} initialize 响应非法")
        server_version = result.get("protocolVersion")
        if not isinstance(server_version, str) or server_version not in SUPPORTED_MCP_PROTOCOL_VERSIONS:
            raise McpProtocolError(
                f"MCP 服务器 {self.name!r} 协议版本不匹配: "
                f"server={server_version!r}, supported={sorted(SUPPORTED_MCP_PROTOCOL_VERSIONS)!r}"
            )
        if server_version != MCP_PROTOCOL_VERSION:
            logger.warning(
                "MCP 服务器 %s 使用较新协议版本 %s（客户端首选 %s），继续兼容",
                self.name, server_version, MCP_PROTOCOL_VERSION,
            )
        self.protocol_version = server_version
        self.server_info = result.get("serverInfo") or {}
        # 通知（无 id）：客户端已完成初始化
        await self._notify("notifications/initialized")

    # ---- 请求 / 通知 ---------------------------------------------------

    def _stderr_suffix(self) -> str:
        """Format bounded recent stderr lines for error diagnostics."""
        if not self._stderr_tail:
            return ""
        tail = "\n".join(self._stderr_tail)
        if len(tail) > 2000:
            tail = tail[-2000:]
        return f" | stderr: {tail}"

    async def _read_stderr_loop(self) -> None:
        """Capture bounded trailing stderr lines without blocking the child."""
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip("\r\n")
                if text:
                    self._stderr_tail.append(text[:500])
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — stderr reader must not crash connection
            pass

    async def _request(self, method: str, params: dict[str, Any]) -> Any:
        """发送一条 JSON-RPC 请求并等待按 id 匹配的响应。"""
        proc = self._proc
        if proc is None or self._eof or proc.returncode is not None:
            raise McpServerError(
                f"MCP 服务器 {self.name!r} 已退出，无法发送 {method!r}{self._stderr_suffix()}"
            )
        rid = self._next_id
        self._next_id += 1
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[rid] = future
        try:
            await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            return await asyncio.wait_for(future, timeout=self.request_timeout)
        except asyncio.TimeoutError:
            raise McpServerError(
                f"MCP 服务器 {self.name!r} 请求 {method!r} 超时（{self.request_timeout}s）{self._stderr_suffix()}"
            ) from None
        finally:
            self._pending.pop(rid, None)

    async def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        """发送一条 JSON-RPC 通知（无 id，服务器不回包）。"""
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        await self._send(message)

    async def _send(self, message: dict[str, Any]) -> None:
        line = json.dumps(message, ensure_ascii=False) + "\n"
        payload = line.encode("utf-8")
        async with self._send_lock:
            proc = self._proc
            if proc is None or proc.stdin is None:
                raise McpServerError(f"MCP 服务器 {self.name!r} stdin 不可用")
            try:
                proc.stdin.write(payload)
                await proc.stdin.drain()
            except (OSError, ValueError) as e:
                raise McpServerError(f"MCP 服务器 {self.name!r} 写入失败: {e}") from e

    async def _read_loop(self) -> None:
        """逐行读取 stdout 并分发：按 id 唤醒 Future，通知走回调。"""
        assert self._proc is not None and self._proc.stdout is not None
        try:
            while True:
                line = await self._proc.stdout.readline()
                if not line:
                    break  # EOF：子进程退出
                self._dispatch(line.decode("utf-8", errors="replace"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — 读管道异常等价于连接不可用
            logger.warning("MCP 服务器 %s stdout 读取异常: %s", self.name, exc)
        finally:
            self._eof = True
            if self._stderr_task is not None and not self._stderr_task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(self._stderr_task), timeout=0.1)
                except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                    pass
            # 子进程退出：所有挂起请求立即失败，调用方感知而非挂死
            err_msg = f"MCP 服务器 {self.name!r} 意外退出，请求未完成{self._stderr_suffix()}"
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(McpServerError(err_msg))

    def _dispatch(self, line: str) -> None:
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            return
        if not isinstance(message, dict):
            return
        if "id" not in message:
            # 通知：分发给已注册的回调
            method = message.get("method")
            if isinstance(method, str):
                for handler in self._notification_handlers.get(method, []):
                    try:
                        handler(message)
                    except Exception:  # noqa: BLE001 — 通知回调失败不影响主循环
                        logger.debug("MCP 通知回调失败 method=%s", method, exc_info=True)
            return
        req_id = message.get("id")
        future = self._pending.get(req_id) if isinstance(req_id, int) else None
        if future is None or future.done():
            return
        if "error" in message:
            error = message["error"] or {}
            future.set_exception(McpServerError(
                f"MCP 服务器 {self.name!r} 返回错误: "
                f"{error.get('code')} {error.get('message')}{self._stderr_suffix()}"
            ))
        else:
            future.set_result(message.get("result"))

    def on_notification(self, method: str, handler: Callable[[dict], None]) -> None:
        """注册通知回调（如 notifications/tools/list_changed）。"""
        self._notification_handlers.setdefault(method, []).append(handler)

    # ---- MCP 方法 ------------------------------------------------------

    async def list_tools(self) -> list[dict[str, Any]]:
        """tools/list：返回远端工具描述列表（name/description/inputSchema）。"""
        if (
            self._loop is not None
            and self._loop.is_running()
            and asyncio.get_running_loop() is not self._loop
        ):
            return await asyncio.wrap_future(
                asyncio.run_coroutine_threadsafe(self.list_tools(), self._loop)
            )
        result = await self._request("tools/list", {})
        tools = result.get("tools") if isinstance(result, dict) else None
        if not isinstance(tools, list):
            raise McpProtocolError(f"MCP 服务器 {self.name!r} tools/list 响应非法")
        return [tool for tool in tools if isinstance(tool, dict)]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> str | MultimodalToolResult:
        """tools/call：调用远端工具，返回文本或包含图像块的 MultimodalToolResult。"""
        if (
            self._loop is not None
            and self._loop.is_running()
            and asyncio.get_running_loop() is not self._loop
        ):
            return await asyncio.wrap_future(
                asyncio.run_coroutine_threadsafe(self.call_tool(name, arguments), self._loop)
            )
        result = await self._request(
            "tools/call", {"name": name, "arguments": dict(arguments or {})},
        )
        if not isinstance(result, dict):
            raise McpProtocolError(f"MCP 服务器 {self.name!r} tools/call 响应非法")
        if result.get("isError"):
            raise McpServerError(
                f"MCP 工具 {name!r} 调用失败: {result.get('content')}{self._stderr_suffix()}"
            )
        parts: list[str] = []
        images: list[dict[str, str]] = []
        for item in result.get("content") or []:
            if not isinstance(item, dict):
                continue
            item_type = item.get("type")
            if item_type == "text":
                parts.append(str(item.get("text", "")))
            elif item_type == "image":
                data = str(item.get("data") or "")
                if data:
                    media_type = str(
                        item.get("mimeType")
                        or item.get("media_type")
                        or item.get("mime_type")
                        or "image/png"
                    )
                    images.append({"media_type": media_type, "data": data})
        text = "\n".join(parts)
        if images:
            return MultimodalToolResult(text=text, images=images)
        return text

    # ---- 关闭 ----------------------------------------------------------

    async def close(self) -> None:
        """终止子进程并回收资源（异常路径也可安全调用，幂等）。

        关闭顺序：EOF 唤醒挂起请求 → 关 stdin（礼貌退出）→ 等待 →
        terminate → 等待 → kill 兜底（Windows 下 terminate 即强杀，
        kill 兜底覆盖其余平台上的悬挂情况）。
        """
        if (
            self._loop is not None
            and self._loop.is_running()
            and asyncio.get_running_loop() is not self._loop
        ):
            await asyncio.wrap_future(
                asyncio.run_coroutine_threadsafe(self.close(), self._loop)
            )
            return
        self._eof = True
        for future in self._pending.values():
            if not future.done():
                future.set_exception(McpServerError(f"MCP 服务器 {self.name!r} 已关闭"))
        self._pending.clear()
        reader_task = self._reader_task
        self._reader_task = None
        stderr_task = self._stderr_task
        self._stderr_task = None
        proc = self._proc
        self._proc = None

        if reader_task is not None:
            reader_task.cancel()
        if stderr_task is not None:
            stderr_task.cancel()
        if proc is not None and proc.stdin is not None:
            try:
                proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass

        pending_cancel: asyncio.CancelledError | None = None
        for task in (reader_task, stderr_task):
            if task is not None:
                try:
                    await task
                except asyncio.CancelledError as exc:
                    if not task.done():
                        pending_cancel = exc
                except Exception:  # noqa: BLE001 — 回收路径尽力而为
                    pass
        if proc is not None:
            if proc.returncode is None and pending_cancel is None:
                try:
                    await asyncio.wait_for(proc.wait(), timeout=_CLOSE_GRACE_TIMEOUT_S)
                except asyncio.TimeoutError:
                    pass
                except asyncio.CancelledError as exc:
                    pending_cancel = exc
            if proc.returncode is None:
                try:
                    proc.terminate()
                except (ProcessLookupError, OSError):
                    pass
                if pending_cancel is None:
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=_CLOSE_GRACE_TIMEOUT_S)
                    except asyncio.TimeoutError:
                        pass
                    except asyncio.CancelledError as exc:
                        pending_cancel = exc
            if proc.returncode is None:
                try:
                    proc.kill()
                except (ProcessLookupError, OSError):
                    pass
                try:
                    await proc.wait()
                except asyncio.CancelledError as exc:
                    pending_cancel = exc
                except Exception:  # noqa: BLE001
                    pass
        if pending_cancel is not None:
            raise pending_cancel


_MAX_MCP_TOOL_NAME_LEN = 64


def _sanitize_name_part(raw: str) -> str:
    """把服务器/工具名规整为工具名安全片段（仅保留 ASCII 字母/数字/_/-）。"""
    return (
        "".join(
            ch if (ch.isascii() and (ch.isalnum() or ch in "_-")) else "_"
            for ch in raw
        ).strip("_")
        or "srv"
    )


def _build_mcp_tool_name(
    server_name: str,
    remote_name: str,
    existing: dict[str, Any] | set[str],
) -> str:
    """构造不超过 64 字符的确定性 MCP 工具名，超长或冲突时附带短哈希后缀。"""
    base = f"mcp_{_sanitize_name_part(server_name)}_{_sanitize_name_part(remote_name)}"
    if len(base) <= _MAX_MCP_TOOL_NAME_LEN and base not in existing:
        return base
    digest = hashlib.sha256(f"{server_name}\0{remote_name}".encode()).hexdigest()[:8]
    prefix_max = _MAX_MCP_TOOL_NAME_LEN - len(digest) - 1
    candidate = f"{base[:prefix_max].rstrip('_') or 'mcp'}_{digest}"
    if candidate not in existing:
        return candidate
    for idx in range(2, 100):
        suffix = f"_{digest}_{idx}"
        cand = f"{base[:_MAX_MCP_TOOL_NAME_LEN - len(suffix)].rstrip('_') or 'mcp'}{suffix}"
        if cand not in existing:
            return cand
    return candidate


def _make_tool_handler(
    conn: McpServerConnection, remote_name: str,
) -> Callable[..., Awaitable[Any]]:
    """生成 ToolExtension 的 handler：转发 arguments → 文本或 MultimodalToolResult。"""

    async def handler(**kwargs: Any) -> str | MultimodalToolResult:
        return await conn.call_tool(remote_name, kwargs)

    handler.__name__ = f"mcp_tool_{_sanitize_name_part(remote_name)}"
    return handler


async def connect_mcp_servers(
    registry: ToolRegistry, servers: list[dict[str, Any]],
) -> list[McpServerConnection]:
    """批量连接 MCP 服务器并把其工具注册进 registry。

    每项形如 ``{"name": str, "command": str, "args": [...]}``。
    部分可用优于全或无：单个服务器失败（启动/握手/列工具）只记录告警并
    继续下一个；名称冲突的服务器跳过并告警。返回成功连接的连接清单
    （调用方负责在会话结束时 close）。
    """
    connections: list[McpServerConnection] = []
    used_names: set[str] = set()
    for spec in servers:
        if not isinstance(spec, dict):
            logger.warning("MCP 配置项非法（非对象），已跳过: %r", spec)
            continue
        name = str(spec.get("name") or "").strip()
        command = str(spec.get("command") or "").strip()
        if not name or not command:
            logger.warning("MCP 配置项缺少 name/command，已跳过: %r", spec)
            continue
        if name in used_names:
            logger.warning("MCP 服务器名称冲突（%s），后者已跳过", name)
            continue
        used_names.add(name)
        raw_args = spec.get("args") or []
        if isinstance(raw_args, str):
            try:
                args: list[Any] = shlex.split(raw_args)
            except ValueError:
                args = raw_args.split()
        elif isinstance(raw_args, list):
            args = raw_args
        else:
            args = [str(arg) for arg in raw_args if arg is not None]
        # env 字段此前被解析却从未传入（配置项静默失效）。只接受扁平的
        # 字符串映射，其余形态丢弃并告警——避免把 dict 塞进子进程环境。
        raw_env = spec.get("env")
        env: dict[str, str] | None = None
        if isinstance(raw_env, dict) and raw_env:
            env = {
                str(k): str(v)
                for k, v in raw_env.items()
                if isinstance(v, (str, int, float))
            }
            dropped = len(raw_env) - len(env)
            if dropped:
                logger.warning(
                    "MCP 服务器 %s 的 env 中有 %d 项不是标量，已忽略", name, dropped,
                )
        elif raw_env:
            logger.warning("MCP 服务器 %s 的 env 不是对象，已忽略", name)
        conn = McpServerConnection(
            name, command, [str(arg) for arg in args], env=env,
        )
        try:
            await conn.connect()
            tools = await conn.list_tools()
        except Exception as e:  # noqa: BLE001 — 单个服务器失败不中断其它
            logger.warning("MCP 服务器 %s 接入失败，已跳过: %s", name, e)
            await conn.close()
            continue
        except BaseException:
            for c in (conn, *connections):
                try:
                    await c.close()
                except BaseException:  # noqa: BLE001
                    pass
            raise
        registered = 0
        for tool in tools:
            remote_name = str(tool.get("name") or "").strip()
            if not remote_name:
                continue
            ext_name = _build_mcp_tool_name(name, remote_name, registry.extensions)
            if ext_name in registry.extensions:
                logger.warning("MCP 工具 %s 与已有工具冲突，已跳过", ext_name)
                continue
            schema = tool.get("inputSchema")
            if not isinstance(schema, dict):
                schema = {"type": "object", "properties": {}}
            extension = ToolExtension(
                name=ext_name,
                description=str(tool.get("description") or f"MCP 工具 {remote_name}"),
                schema=schema,
                handler=_make_tool_handler(conn, remote_name),
            )
            try:
                registry.register_extension(extension)
            except ValueError as e:
                logger.warning("MCP 工具 %s 注册失败，已跳过: %s", ext_name, e)
                continue
            registered += 1
        logger.info("MCP 服务器 %s 接入完成，注册 %d 个工具", name, registered)
        connections.append(conn)
    return connections


def parse_servers_config(raw: str) -> list[dict[str, Any]]:
    """解析 RA_MCP_SERVERS 环境变量（JSON 数组）。

    容错：空串/空白/非法 JSON/非数组 → 空列表；数组内缺少 name 或
    command 的条目丢弃并告警。
    """
    if not raw or not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        logger.warning("RA_MCP_SERVERS 非法 JSON，按空配置处理: %s", e)
        return []
    if not isinstance(data, list):
        logger.warning("RA_MCP_SERVERS 不是 JSON 数组，按空配置处理")
        return []
    servers: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict) or not str(item.get("name") or "").strip() \
                or not str(item.get("command") or "").strip():
            logger.warning("RA_MCP_SERVERS 条目缺少 name/command，已跳过: %r", item)
            continue
        servers.append(item)
    return servers


def get_env_servers() -> list[dict[str, Any]]:
    """读取 RA_MCP_SERVERS 环境变量并解析为服务器配置列表。"""
    return parse_servers_config(os.getenv("RA_MCP_SERVERS", ""))


async def attach_configured_mcp(registry: ToolRegistry) -> list[McpServerConnection]:
    """Connect configured RA_MCP_SERVERS onto *registry* and track for close()."""
    servers = get_env_servers()
    if not servers:
        return []
    try:
        connections = await connect_mcp_servers(registry, servers)
    except Exception as exc:  # noqa: BLE001 — optional external capability must not abort run
        logger.warning("MCP 服务器接入失败，已忽略: %s", exc)
        return []
    if connections:
        existing = getattr(registry, "_mcp_connections", None)
        if isinstance(existing, list):
            existing.extend(connections)
        else:
            registry._mcp_connections = list(connections)
    return connections
