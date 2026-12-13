"""FastAPI application factory."""

import ipaddress
import json
import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send

from ..artifacts import ArtifactVersionStore
from ..config import (
    app_config_env_path,
    ensure_global_config,
    load_project_env,
    resolve_model,
)
from ..context import SourceStore
from ..core import ensure_output_folder, setup_claude_skills
from ..runtime import BackgroundTaskHub, DurableScheduler, PlatformStore, build_scheduler_dispatcher
from ..tools.academic_search import close_shared_clients as close_academic_clients
from ..tools.citation_verify import close_shared_clients

LOG = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 同源守卫（安全加固）：单点收口，覆盖 /api、/ws 与静态挂载
# ---------------------------------------------------------------------------

#: 允许的 Origin 主机白名单：桌面壳与真实浏览器 E2E 都走回环地址。
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_ALLOWED_LOCAL_HOSTS = _LOOPBACK_HOSTS | {"testserver"}
#: RA_EXTRA_ORIGINS：额外放行的 Origin 主机或完整 Origin（逗号分隔），供 Docker /
#: 局域网 / TLS 反向代理部署使用。不设置（默认）→ 白名单与修复前完全一致（仅回环）；
#: 支持裸主机名（如 ``192.0.2.10,research.example.com``）或完整 Origin
#: （如 ``https://research.example.com``）。命中显式白名单的完整 Origin，或经
#: TLS 终止反代（Origin 为 https、后端收到 http/ws）的扩展主机名，直接放行，不再因
#: ``origin_port(443) != request_port(80)`` 误拒 403。


def _parse_extra_origins() -> tuple[frozenset[str], frozenset[tuple[str, str, int]]]:
    """解析 RA_EXTRA_ORIGINS，拆分为裸主机名集合与完整 (scheme, host, port) 集合。"""
    extra = os.getenv("RA_EXTRA_ORIGINS", "")
    if not extra.strip():
        return frozenset(), frozenset()
    hosts: set[str] = set()
    origins: set[tuple[str, str, int]] = set()
    for raw in extra.split(","):
        item = raw.strip()
        if not item:
            continue
        if "://" in item:
            try:
                parts = urlsplit(item)
                scheme = parts.scheme.lower()
                port = parts.port or _DEFAULT_PORTS.get(scheme)
            except ValueError:
                continue
            host = parts.hostname
            if scheme in ("http", "https") and host and port is not None:
                origins.add((scheme, host.lower(), port))
        else:
            hosts.add(item.lower().strip("[]"))
    return frozenset(hosts), frozenset(origins)


def _allowed_origin_hosts() -> frozenset[str]:
    """回环白名单 + RA_EXTRA_ORIGINS 环境变量扩展（每次请求时读取，便于测试）。"""
    extra_hosts, _ = _parse_extra_origins()
    if not extra_hosts:
        return _LOOPBACK_HOSTS
    return _LOOPBACK_HOSTS | extra_hosts
#: scheme → 默认端口（Origin 或 Host 缺省端口时按此兜底）。
_DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}

# ---------------------------------------------------------------------------
# P1-3 本地 API 启动 token
#
# Origin 守卫只能挡住**浏览器**：任何本机进程都能自己伪造 Origin 头（它只是
# 一个请求头，不是凭证）。于是「无 Origin 即放行」这条规则等于给同机任意
# 脚本开了后门——可以改工作区根、读任意文件、唤起任意程序。
#
# 对策：进程启动时生成一个一次性随机 token，所有 /api 与 /ws 请求必须携带。
# token 只通过入口 HTML 下发给本应用自己的页面（见 ``TokenInjectingStatic``），
# 不写文件、不进 .env、不落日志。
#
# **未配置 token 时中间件完全不生效**：裸 ``FastAPI()`` 的测试与开发态
# uvicorn 都不受影响，这是刻意的兼容设计（生产入口 lifespan 一定会生成）。
# ---------------------------------------------------------------------------

#: 需要校验 token 的路径前缀。静态资源与入口页免检——否则 UI 自身加载不了。
_TOKEN_PROTECTED_PREFIXES = ("/api", "/ws")
#: HTTP 携带方式（二选一）。
TOKEN_HEADER = "x-ra-token"
TOKEN_BEARER_PREFIX = "bearer "
#: WebSocket 无法自定义请求头（浏览器 API 限制）→ 只能走查询串。
TOKEN_QUERY_PARAM = "token"
#: 显式关闭 token（仅供开发/排障）：置为 1 时 lifespan 不生成。
_DISABLE_ENV = "RA_DISABLE_API_TOKEN"
#: 显式关闭入口 HTML 的 token 注入（默认仅对本机回环客户端开启以兼容桌面 WebView 与前端）。
_DISABLE_HTML_INJECTION_ENV = "RA_DISABLE_HTML_TOKEN_INJECTION"
#: 显式允许向非回环（局域网/反代透传）客户端自动注入入口 HTML token（默认关闭，防止远程未鉴权拿到 token）。
_ALLOW_REMOTE_TOKEN_INJECTION_ENV = "RA_ALLOW_REMOTE_TOKEN_INJECTION"


def generate_api_token() -> str:
    """生成一个一次性本地 API token（URL 安全、32 字节熵）。"""
    return secrets.token_urlsafe(32)


def _token_disabled() -> bool:
    return os.getenv(_DISABLE_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _html_token_injection_disabled() -> bool:
    return os.getenv(_DISABLE_HTML_INJECTION_ENV, "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _allow_remote_token_injection() -> bool:
    return os.getenv(_ALLOW_REMOTE_TOKEN_INJECTION_ENV, "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _is_loopback_host_or_ip(raw: str) -> bool:
    """Return True iff *raw* is a loopback IP address or Starlette's ``testclient``."""
    val = (raw or "").strip().strip('"').strip("'")
    if not val:
        return False
    if val.lower() == "testclient":
        return True
    if val.startswith("["):
        val, _, _ = val[1:].partition("]")
    elif val.count(":") == 1:
        host_part, _, port_part = val.partition(":")
        if port_part.isdigit():
            val = host_part
    val = val.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(val)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_loopback
    return ip.is_loopback


def _is_loopback_client_scope(scope: Scope) -> bool:
    """Return True iff the direct peer is loopback/testclient and not proxy-forwarded from remote."""
    client = scope.get("client")
    if not client or not isinstance(client, (tuple, list)) or not client[0]:
        return False
    if not _is_loopback_host_or_ip(str(client[0])):
        return False

    for key, value in scope.get("headers") or []:
        name = key.decode("latin-1").lower()
        val = value.decode("latin-1").strip()
        if not val:
            continue
        if name == "x-forwarded-for":
            parts = [p.strip() for p in val.split(",") if p.strip()]
            if not parts or any(not _is_loopback_host_or_ip(p) for p in parts):
                return False
        elif name in ("x-real-ip", "cf-connecting-ip", "true-client-ip"):
            if not _is_loopback_host_or_ip(val):
                return False
        elif name == "forwarded":
            for_tokens: list[str] = []
            for entry in val.split(","):
                for param in entry.split(";"):
                    k, sep, v = param.strip().partition("=")
                    if sep and k.strip().lower() == "for":
                        for_tokens.append(v.strip())
            if not for_tokens or any(not _is_loopback_host_or_ip(tok) for tok in for_tokens):
                return False
    return True


def _requires_token(scope: Scope) -> bool:
    path = scope.get("path") or ""
    return any(path.startswith(prefix) for prefix in _TOKEN_PROTECTED_PREFIXES)


def _extract_token(scope: Scope) -> str:
    """按 scope 类型取出调用方提供的 token；缺失返回空串。"""
    if scope["type"] == "websocket":
        query = scope.get("query_string") or b""
        try:
            values = parse_qs(query.decode("latin-1")).get(TOKEN_QUERY_PARAM) or []
        except Exception:  # noqa: BLE001 — 畸形查询串按「未提供」处理
            return ""
        return values[0] if values else ""
    headers = scope.get("headers") or []
    bearer = ""
    for key, value in headers:
        name = key.decode("latin-1").lower()
        if name == TOKEN_HEADER:
            return value.decode("latin-1").strip()
        if name == "authorization":
            raw = value.decode("latin-1").strip()
            if raw.lower().startswith(TOKEN_BEARER_PREFIX):
                bearer = raw[len(TOKEN_BEARER_PREFIX):].strip()
            else:
                bearer = raw
    return bearer


def _split_host_port(host_header: str) -> tuple[str | None, int | None]:
    """拆 Host 头为 ``(主机, 端口)``；缺省端口返回 ``None`` 由调用方兜底。"""
    host_header = (host_header or "").strip()
    if not host_header:
        return None, None
    if host_header.startswith("["):  # IPv6 带方括号：[::1]:8000
        host, _, rest = host_header[1:].partition("]")
        if rest.startswith(":") and rest[1:].isdigit():
            return host.lower(), int(rest[1:])
        return host.lower(), None
    if host_header.count(":") > 1:  # 裸 IPv6（规范要求方括号，此处兜底）
        return host_header.strip("[]").lower(), None
    host, sep, port = host_header.rpartition(":")
    if sep and port.isdigit():
        return host.lower(), int(port)
    return host_header.lower(), None


def _allowed_http_hosts() -> frozenset[str]:
    """Return allowed HTTP Host header hostnames (loopback + testserver + RA_EXTRA_ORIGINS)."""
    extra_hosts, extra_origins = _parse_extra_origins()
    origin_hosts = {host for _, host, _ in extra_origins}
    if not extra_hosts and not origin_hosts:
        return _ALLOWED_LOCAL_HOSTS
    return _ALLOWED_LOCAL_HOSTS | extra_hosts | origin_hosts


def _is_valid_allowed_host(host_header: str) -> bool:
    """Validate that a single Host header is syntactically clean and in the allowlist."""
    raw = (host_header or "").strip()
    if (
        not raw
        or any(ch.isspace() for ch in raw)
        or any(ch in raw for ch in ("@", "/", "\\", "?", "#"))
    ):
        return False
    if raw.startswith("["):
        host_part, sep, rest = raw[1:].partition("]")
        if not sep or not host_part:
            return False
        if rest:
            if not rest.startswith(":") or not rest[1:].isdigit():
                return False
            port = int(rest[1:])
            if port < 1 or port > 65535:
                return False
        host = host_part.lower()
    elif raw.count(":") > 1:
        host = raw.lower()
    elif ":" in raw:
        host_part, _, port_str = raw.partition(":")
        if not host_part or not port_str.isdigit():
            return False
        port = int(port_str)
        if port < 1 or port > 65535:
            return False
        host = host_part.lower()
    else:
        host = raw.lower()
    return host in _allowed_http_hosts()


def _extract_guard_headers(scope: Scope) -> tuple[bool, str, str, str]:
    """Extract (has_single_host, host, origin, sec_fetch_site) from ASGI scope headers."""
    host = ""
    origin = ""
    sec_fetch_site = ""
    host_count = 0
    for key, value in scope.get("headers") or []:
        name = key.decode("latin-1").lower()
        if name == "host":
            host_count += 1
            host = value.decode("latin-1")
        elif name == "origin":
            origin = value.decode("latin-1")
        elif name == "sec-fetch-site":
            sec_fetch_site = value.decode("latin-1")
    return host_count == 1, host, origin, sec_fetch_site


def _is_cross_site_sec_fetch(sec_fetch_site: str) -> bool:
    """Return True iff Sec-Fetch-Site indicates a cross-site request."""
    val = (sec_fetch_site or "").strip().lower()
    if not val:
        return False
    return "cross-site" in [part.strip() for part in val.split(",") if part.strip()]


def _same_origin(origin: str, host_header: str, request_scheme: str) -> bool:
    """判断 *origin* 是否与本次请求同源（或命中 RA_EXTRA_ORIGINS 反代白名单）。"""
    try:
        parts = urlsplit(origin)
    except ValueError:  # 畸形 URL（如 "http://[::1"）：一律拒绝
        return False
    # hostname 已小写并去掉 IPv6 方括号；scheme 仅接受 http/https。
    if parts.scheme not in ("http", "https"):
        return False
    origin_host = parts.hostname
    if origin_host is None:
        return False
    try:  # 越界端口（如 :99999）的 .port 访问会抛 ValueError：按拒绝处理
        origin_port = parts.port or _DEFAULT_PORTS[parts.scheme]
    except ValueError:
        return False

    extra_hosts, extra_origins = _parse_extra_origins()
    if (parts.scheme, origin_host, origin_port) in extra_origins:
        return True
    if origin_host in extra_hosts:
        # TLS 终止反代兼容：浏览器通过 HTTPS 访问白名单域名，反代以 HTTP/WS 转发至后端。
        if parts.scheme == "https" and (request_scheme or "http").lower() in ("http", "ws"):
            return True
        _, request_port = _split_host_port(host_header)
        if request_port is None:
            request_port = _DEFAULT_PORTS.get(request_scheme)
        return origin_port == request_port

    if origin_host not in _LOOPBACK_HOSTS:
        return False
    _, request_port = _split_host_port(host_header)
    if request_port is None:
        request_port = _DEFAULT_PORTS.get(request_scheme)
    return origin_port == request_port


async def _reject_http(send: Any) -> None:
    """纯 ASGI 地回一个 403 文本响应。"""
    body = b"cross-origin request rejected"
    await send({
        "type": "http.response.start",
        "status": 403,
        "headers": [
            (b"content-type", b"text/plain; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
        ],
    })
    await send({"type": "http.response.body", "body": body})


async def _reject_websocket(send: Any) -> None:
    """握手前拒绝：发送 websocket.close（uvicorn 会以 HTTP 403 回绝握手）。"""
    await send({"type": "websocket.close", "code": 1008,
                "reason": "origin rejected"})


async def _reject_http_token(send: Any) -> None:
    """token 校验失败：401（区别于 Origin 的 403，便于排障定位）。"""
    body = b"missing or invalid local API token"
    await send({
        "type": "http.response.start",
        "status": 401,
        "headers": [
            (b"content-type", b"text/plain; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
        ],
    })
    await send({"type": "http.response.body", "body": body})


async def _reject_websocket_token(send: Any) -> None:
    await send({"type": "websocket.close", "code": 1008,
                "reason": "missing or invalid token"})


class OriginGuardMiddleware:
    """纯 ASGI 守卫中间件：同源校验 + 本地 API token，覆盖 http 与 websocket。

    背景：本地 agent 的全部端点若不做 Origin 校验，浏览器恶意页面可以
    - 经跨站 WebSocket 直连 /ws/* 驱动本地 agent；
    - 用 text/plain「简单请求」绕过 CORS 预检调用 POST 接口。
    因此在 create_app 单点收口（本类包住整个路由栈，含静态挂载），规则：

    - 无 Origin 头 → 放行（curl / TestClient / 桌面壳同源 GET 通常不带）；
    - 有 Origin → 解析其 host 与 port：host 必须 ∈ 回环白名单，port 必须等于
      本次请求 Host 头的端口（Host 缺省端口按 scheme 默认端口处理），
      匹配才放行；否则 http scope 回 403，websocket scope 在握手前关闭。

    P1-3 追加**本地 API token** 校验（先于 Origin 判定）：

    - 仅当 ``app.state.api_token`` 非空时生效。裸 ``FastAPI()``（测试）与未跑
      lifespan 的嵌入场景不设该属性 → 中间件完全放行，行为与修复前一致；
    - 受保护路径为 ``/api`` 与 ``/ws`` 前缀；静态资源与入口页免检；
    - HTTP 取 ``X-RA-Token`` 头或 ``Authorization: Bearer``；WebSocket 浏览器
      无法自定义头，故取查询串 ``?token=``；
    - 比对用常数时间的 ``compare_digest``，不把 token 写进日志。

    注意不能用 BaseHTTPMiddleware——它不拦截 websocket scope。
    desktop.py 随机端口绑定 127.0.0.1，页面与 WS 天然同源，不受影响。
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)  # lifespan 等：直通
            return

        has_single_host, host, origin, sec_fetch_site = _extract_guard_headers(scope)
        if (
            not has_single_host
            or not _is_valid_allowed_host(host)
            or _is_cross_site_sec_fetch(sec_fetch_site)
        ):
            if scope["type"] == "http":
                await _reject_http(send)
            else:
                await _reject_websocket(send)
            return

        expected = getattr(getattr(scope.get("app"), "state", None),
                           "api_token", "") or ""
        if expected and _requires_token(scope):
            provided = _extract_token(scope)
            if not secrets.compare_digest(provided, expected):
                if scope["type"] == "http":
                    await _reject_http_token(send)
                else:
                    await _reject_websocket_token(send)
                return

        if not origin or _same_origin(origin, host, scope.get("scheme") or "http"):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "http":
            await _reject_http(send)
        else:
            await _reject_websocket(send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    cwd = Path.cwd().resolve()
    ensure_global_config(cwd)  # 老工作区 .env 配置一次性上移到全局（R8）
    load_project_env(cwd)

    package_dir = Path(__file__).parent.parent.absolute()
    if not (package_dir / ".claude").exists():
        package_dir = package_dir.parent
    setup_claude_skills(package_dir, cwd)

    # P1-3：一次性本地 API token。仅在本进程内存中，不落盘、不进 .env。
    # 未配置时守卫中间件完全放行（测试/嵌入场景），生产入口一定生成。
    app.state.api_token = (
        "" if _token_disabled() else generate_api_token()
    )

    app.state.cwd = cwd
    app.state.output_folder = ensure_output_folder(cwd)
    # 设置页存储位置：全局配置文件（切换工作目录不丢，R8 反馈 #1 配套）。
    # 测试可覆写 app.state.env_file 指向临时目录。
    app.state.env_file = app_config_env_path()
    app.state.model = resolve_model()
    app.state.active_tasks = {}
    # Platform state is intentionally stored inside the workspace so a project
    # remains portable.  The task hub owns execution; WebSockets only observe.
    platform_store = PlatformStore(cwd / ".ra" / "platform.sqlite3")
    platform_store.mark_orphaned_running_tasks()
    try:
        reconciled_state = platform_store.reconcile_startup_state()
        if reconciled_state.get("analysis_runs") or reconciled_state.get("agent_approvals"):
            LOG.info(
                "启动状态核对：interrupted analysis_runs=%d, expired agent_approvals=%d",
                reconciled_state.get("analysis_runs", 0),
                reconciled_state.get("agent_approvals", 0),
            )
    except Exception:  # noqa: BLE001 — 启动路径绝不能因状态核对失败而中断
        LOG.warning("启动状态核对失败（不影响启动）", exc_info=True)
    app.state.platform_store = platform_store
    app.state.project = platform_store.ensure_project(cwd)
    app.state.task_hub = BackgroundTaskHub(platform_store)
    app.state.scheduler = DurableScheduler(platform_store, janitor_cwd=cwd)
    app.state.source_store = SourceStore(cwd / ".ra" / "sources.sqlite3")

    # A+ 阶段 1 / F-1 存量修复：F-1 修复前，Janitor 淘汰快照 .bin 时并不改
    # 索引，老工作区里因此可能残留一批「索引说有、磁盘没有」的悬空记录——
    # 点「恢复」会删掉用户当前的真实文件。启动时把这类记录显性标记为已清理，
    # 之后 UI 会禁用恢复入口、restore 也改为报 409 而非删文件。
    #
    # 幂等、且只在确有不一致时才回写 index.json；失败不得阻断启动。
    try:
        reconciled = ArtifactVersionStore(cwd).reconcile_snapshots()
        if reconciled:
            LOG.info("版本快照索引修复：标记 %d 条快照缺失的变更记录", reconciled)
    except Exception:  # noqa: BLE001 — 启动路径绝不能因治理逻辑失败而中断
        LOG.warning("版本快照索引修复失败（不影响启动）", exc_info=True)

    dispatchers, _dispatch = build_scheduler_dispatcher(
        store=platform_store,
        hub=app.state.task_hub,
        cwd=cwd,
        project=app.state.project,
        source_store=app.state.source_store,
        default_model=app.state.model,
    )
    app.state.scheduler_dispatch = _dispatch
    for workflow_id, dispatcher in dispatchers.items():
        app.state.scheduler.register(workflow_id, dispatcher)
    # The queue is a first-class runtime now: scheduled jobs continue even if
    # the browser WebSocket disconnects.  FastAPI lifespan guarantees cleanup.
    app.state.scheduler.start()
    try:
        yield
    finally:
        await app.state.scheduler.stop()
        await close_shared_clients()
        await close_academic_clients()


def create_app() -> FastAPI:
    app = FastAPI(title="研究助手", lifespan=lifespan)

    # 同源守卫最先注册：包住全部路由（含下方静态挂载），见类注释。
    app.add_middleware(OriginGuardMiddleware)

    from .chat import rest_router as chat_rest_router
    from .chat import ws_router as chat_ws_router
    from .prompt import router as prompt_router
    from .routes import router as api_router
    from .settings import router as settings_router
    from .workspace import router as workspace_router
    from .ws import router as ws_router

    app.include_router(api_router, prefix="/api")
    app.include_router(workspace_router, prefix="/api")
    app.include_router(settings_router, prefix="/api")
    app.include_router(prompt_router, prefix="/api")
    # chat REST 仅走 /api 前缀（受本地 API token 保护）；/ws/chat 裸挂（同源+query token 保护）
    app.include_router(chat_rest_router, prefix="/api")
    app.include_router(chat_ws_router)
    app.include_router(ws_router)

    @app.get("/healthz")
    async def healthz():
        """Liveness probe outside /api and /ws (exempt from local API token)."""
        return {"ok": True}

    static_dir = Path(__file__).parent / "static"
    app.mount(
        "/",
        TokenInjectingStatic(
            StaticFiles(directory=str(static_dir), html=True),
            static_dir / "index.html",
        ),
        name="static",
    )

    return app


class TokenInjectingStatic:
    """静态挂载包装：给入口 HTML 注入一次性本地 API token。

    静态资源本身免检（否则 UI 加载不了），但入口页必须把 token 交给前端——
    浏览器**无法**给 WebSocket 设置自定义请求头，token 只能这样下发到页面，
    再由前端自行附加到 REST 头与 WS 查询串上。

    token 只在**响应入口 HTML 时**注入一次：

    - 不写磁盘、不进 .env、不进构建产物（前端 bundle 里搜不到）；
    - 响应带 ``Cache-Control: no-store``，不落浏览器缓存；
    - 读取入口文件失败时原样退回静态挂载，绝不因此让 UI 打不开。
    """

    #: 需要注入的路径（Vite 产物的入口就是 / 与 /index.html）
    _ENTRY_PATHS = ("/", "/index.html")

    def __init__(self, static: Any, index_path: Path) -> None:
        self._static = static
        self._index_path = index_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or scope.get("path") not in self._ENTRY_PATHS:
            await self._static(scope, receive, send)
            return
        token = getattr(getattr(scope.get("app"), "state", None),
                        "api_token", "") or ""
        try:
            html = self._index_path.read_text(encoding="utf-8")
        except OSError:
            await self._static(scope, receive, send)
            return
        has_single_host, host, _origin, sec_fetch_site = _extract_guard_headers(scope)
        should_inject = (
            not _html_token_injection_disabled()
            and has_single_host
            and _is_valid_allowed_host(host)
            and not _is_cross_site_sec_fetch(sec_fetch_site)
            and (_is_loopback_client_scope(scope) or _allow_remote_token_injection())
        )
        if not should_inject:
            body = html.encode("utf-8")
        else:
            body = self._inject(html, token).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [
                (b"content-type", b"text/html; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
                (b"x-frame-options", b"DENY"),
                (b"content-security-policy", b"frame-ancestors 'none'"),
                (b"referrer-policy", b"no-referrer"),
            ],
        })
        await send({"type": "http.response.body", "body": body})

    @staticmethod
    def _inject(html: str, token: str) -> str:
        snippet = f"<script>window.__RA_API_TOKEN__={json.dumps(token)};</script>"
        if "</head>" in html:
            return html.replace("</head>", snippet + "</head>", 1)
        return snippet + html
