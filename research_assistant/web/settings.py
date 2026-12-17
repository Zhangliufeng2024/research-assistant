"""模型与运行配置 API（R6 图形化配置入口；A2 扩展为全量设置页后端）。

R8 起读写**全局配置** ``%APPDATA%/ResearchAssistant/.env``（跨工作区
共享——切换工作目录不丢配置），工作区 ``.env`` 降级为可选的按项目
覆盖层（``config.load_project_env`` 全局先行、工作区覆盖）。

托管键分两组（A2）：
- ``MANAGED_KEYS``：LLM 接入四键 + PARALLEL_API_KEY / IMAGE_API_KEY。
  凡 ``*_API_KEY`` 一律掩码展示，表单留空 = 沿用已配置值；
- ``EXTENDED_KEYS``：带类型/取值约束的运行键（图像端点、预算上限、
  请求节奏、审批与权限模式）。数值键在保存时做范围校验，非法值返回
  400 + 中文错误，且**先整体校验、后落盘**——一个非法值不会让其它
  合法键先写进 .env。

约定：
- GET 返回的密钥一律掩码（D2），其余键原样/解析后返回供表单预填；
- POST/PUT 行式改写全局 ``.env``：已知键原地更新，用户手工添加的其它
  行/注释原样保留（D3），并同步 ``os.environ`` 使运行中的服务即刻生效
  （免重启）；扩展键 payload 未携带 = 本次不动——老客户端只发 LLM 四
  键不会意外清掉扩展配置；显式空串 = 清除该键；
- 读写前先跑 ``config.ensure_global_config``：老版本把配置存在工作区
  ``.env`` 的，首次访问自动上移到全局（一次性、单向）；
- ``/test`` 用表单当前值临时建 client 发一次最小请求，**不落盘**（D4）。

路由不带 ``/api`` 前缀，由 app.py 以 ``prefix="/api"`` 挂载（与
workspace.py 同一惯例）。测试通过覆写 ``app.state.env_file`` 指向临时
文件来隔离；缺省回退 ``app.state.cwd/.env``。
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import os
import re
import socket
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..config import (
    ensure_global_config,
    resolve_model,
)
from ..llm.factory import (
    MAGPIE_DEFAULT_API_KEY,
    MAGPIE_DEFAULT_BASE_URL,
    is_loopback_base_url,
)

router = APIRouter()

#: 本模块托管的 .env 键：LLM 接入 + 联网检索 / 图像生成的密钥（顺序即写入顺序）。
MANAGED_KEYS = (
    "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL", "LLM_PROVIDER",
    "PARALLEL_API_KEY", "IMAGE_API_KEY",
)

# A2 扩展键：类型与约束。number 键按 min / min_exclusive 校验（int=True 还要求
# 整数）；choice 键枚举合法值——取值与代码里的实际判断逻辑对齐：
#   RA_APPROVAL_MODE   向后兼容旧 .env（新逻辑统一由 RA_PERMISSION_MODE 控制）
#   RA_PERMISSION_MODE 3 档：supervised | auto | unattended（兼容 deny_dangerous | off）
EXTENDED_KEYS: dict[str, dict] = {
    "RA_FAST_MODEL": {"type": "str"},
    "RA_WRITING_MODEL": {"type": "str"},
    "RA_ENABLED_MODELS": {"type": "str"},
    "RA_CONTEXT_WINDOW": {
        "type": "number", "min": 1000, "int": True,
        "error": "上下文窗口必须是不小于 1000 的整数",
    },
    "IMAGE_BASE_URL": {"type": "str"},
    "IMAGE_MODEL": {"type": "str"},
    "RA_MAX_COST_USD": {
        "type": "number", "min_exclusive": 0,
        "error": "成本预算上限必须大于 0（单位：美元）",
    },
    "RA_MAX_TOKENS": {
        "type": "number", "min": 1, "int": True,
        "error": "Token 总量上限必须是不小于 1 的整数",
    },
    "RA_MAX_TURNS": {
        "type": "number", "min": 1, "int": True,
        "error": "轮次上限必须是不小于 1 的整数",
    },
    # 方案 5：RA_MAX_* 预算族最后一个缺口——墙钟时长上限（budget.py 从 env
    # 读取但此前设置页无处可配）。<=0/留空 = 不限，与 BudgetLimits 语义一致。
    "RA_MAX_WALL_SECONDS": {
        "type": "number", "min_exclusive": 0,
        "error": "墙钟时长上限必须大于 0（单位：秒；留空 = 不限制）",
    },
    "RA_CUSTOM_MODEL_PRICES": {
        "type": "custom_model_prices",
        "field": "custom_model_prices",
        "error": "自定义模型单价必须是模型名到 {input, output} 非负数字的映射",
    },
    "LLM_REQUEST_INTERVAL": {
        "type": "number", "min": 0,
        "error": "请求间隔不能为负数（单位：秒）",
    },
    "RA_LLM_FIRST_BYTE_TIMEOUT": {
        "type": "number", "min": 5,
        "error": "首字节超时不能小于 5 秒",
    },
    "RA_APPROVAL_MODE": {"type": "choice", "choices": ("off", "interactive")},
    "RA_PERMISSION_MODE": {
        "type": "choice",
        "choices": ("supervised", "auto", "unattended", "deny_dangerous", "off"),
    },
    # 学术文献检索与防 429 增强配置（可选，均不硬编码进安装包）
    "OPENALEX_EMAIL": {
        "type": "email",
        "error": "学术联系邮箱格式不正确（须包含 @ 且不含空白字符）",
    },
    "ELSEVIER_API_KEY": {"type": "secret"},
    "ELSEVIER_INSTTOKEN": {"type": "secret"},
    "SPRINGER_API_KEY": {"type": "secret"},
    "SEMANTIC_SCHOLAR_API_KEY": {"type": "secret"},
    "TAVILY_API_KEY": {"type": "secret"},
}

#: 显式清除已保存可选密钥的哨兵值（空串仍按既定契约沿用原值）。
CLEAR_SECRET_SENTINEL = "__CLEAR__"

#: 托管 + 扩展的全集（读取/落盘/环境变量同步都以此为准）。
ALL_KEYS: tuple[str, ...] = MANAGED_KEYS + tuple(EXTENDED_KEYS)

#: /test 连接试探的超时秒数。
TEST_TIMEOUT_S = 30

#: /settings* 禁止指向链路本地、CGNAT 或云元数据网段（保留 localhost/私网以兼容本地 Ollama/vLLM）。
_BLOCKED_METADATA_NETS = (
    ipaddress.ip_network("169.254.0.0/16"),     # AWS/GCP/Azure link-local IMDS
    ipaddress.ip_network("100.64.0.0/10"),      # RFC 6598 CGNAT / Alibaba Cloud IMDS (100.100.100.200)
    ipaddress.ip_network("0.0.0.0/8"),          # Unspecified / "this network"
    ipaddress.ip_network("fe80::/10"),          # IPv6 link-local
    ipaddress.ip_network("fd00:ec2::254/128"),  # AWS IPv6 IMDS
    ipaddress.ip_network("::/128"),             # IPv6 unspecified
)

_BLOCKED_METADATA_HOSTS = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "instance-data",
})


def _base_url_host(base_url: str) -> str:
    """Extract normalized lowercase hostname from *base_url* (empty string if blank)."""
    text = (base_url or "").strip()
    if not text:
        return ""
    try:
        parsed = urlparse(text)
    except ValueError:
        return text.lower()
    return (parsed.hostname or "").split("%", 1)[0].rstrip(".").lower()


def _is_blocked_metadata_ip(addr: str) -> bool:
    clean = addr.split("%", 1)[0]
    ip = ipaddress.ip_address(clean)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        if any(ip.ipv4_mapped in net for net in _BLOCKED_METADATA_NETS):
            return True
    return any(ip in net for net in _BLOCKED_METADATA_NETS)


def _validate_test_base_url(base_url: str, *, label: str = "LLM Base URL") -> str:
    """Validate provider Base URL (scheme, no credentials, no metadata/link-local/CGNAT IPs)."""
    parsed = urlparse(base_url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"{label} 必须是 http 或 https 地址")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError(f"{label} 不能包含内嵌凭据（@）")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError(f"{label} 端口无效") from None
    host = parsed.hostname.split("%", 1)[0].rstrip(".").lower()
    if not host:
        raise ValueError(f"{label} 主机名无效")
    if host in _BLOCKED_METADATA_HOSTS:
        raise ValueError(f"{label} 禁止指向链路本地或云元数据地址")
    addresses: set[str] = set()
    try:
        ipaddress.ip_address(host)
        addresses.add(host)
    except ValueError:
        try:
            addresses.add(socket.inet_ntoa(socket.inet_aton(host)))
        except OSError:
            default_port = 443 if parsed.scheme.lower() == "https" else 80
            try:
                addresses = {
                    str(item[4][0]).split("%", 1)[0]
                    for item in socket.getaddrinfo(host, port or default_port)
                }
            except OSError:
                addresses = set()
    for addr in addresses:
        try:
            blocked = _is_blocked_metadata_ip(addr)
        except ValueError:
            continue
        if blocked:
            raise ValueError(f"{label} 禁止指向链路本地或云元数据地址")
    return base_url



def _is_secret(key: str) -> bool:
    """掩码规则作用于 *_API_KEY 及显式声明为 secret 的扩展键；其余键明文返回供表单预填。"""
    return key.endswith("_API_KEY") or EXTENDED_KEYS.get(key, {}).get("type") == "secret"


class SettingsPayload(BaseModel):
    llm_api_key: str = ""
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_provider: str | None = None
    target: str | None = None
    # —— A2 扩展键：全部可选。None（payload 未携带）= 本次不动该键；
    # 显式空串 = 清除。两个 API Key 字段例外：空串同样表示「沿用已配置
    # 值」，与 LLM_API_KEY 的既有契约一致（GET 不回明文，无法回填空值语义）。
    parallel_api_key: str | None = None
    image_api_key: str | None = None
    ra_fast_model: str | None = None
    ra_writing_model: str | None = None
    ra_enabled_models: str | list[str] | None = None
    ra_context_window: float | str | None = None
    image_base_url: str | None = None
    image_model: str | None = None
    # 数值字段声明为 float | str：JSON 数字与字符串都收（宽松对接各类客户端）
    ra_max_cost_usd: float | str | None = None
    ra_max_tokens: float | str | None = None
    ra_max_turns: float | str | None = None
    ra_max_wall_seconds: float | str | None = None
    custom_model_prices: dict[str, Any] | str | None = None
    llm_request_interval: float | str | None = None
    ra_llm_first_byte_timeout: float | str | None = None
    ra_approval_mode: str | None = None
    ra_permission_mode: str | None = None
    # —— 学术文献检索与防 429 增强（可选） ——
    openalex_email: str | None = None
    elsevier_api_key: str | None = None
    elsevier_insttoken: str | None = None
    springer_api_key: str | None = None
    semantic_scholar_api_key: str | None = None
    tavily_api_key: str | None = None


def _env_path(request: Request) -> Path:
    """全局配置 .env（R8）；lifespan 赋值，测试可覆写，缺省回退工作区。"""
    override = getattr(request.app.state, "env_file", None)
    if override:
        return Path(override)
    return Path(getattr(request.app.state, "cwd", None) or Path.cwd()) / ".env"


def _read_managed(path: Path) -> dict[str, str]:
    """从 .env 行式解析全部托管/扩展键；缺失的键返回空串占位。"""
    values = {k: "" for k in ALL_KEYS}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, val = stripped.partition("=")
        key = key.strip()
        if key in values:
            values[key] = val.strip().strip('"').strip("'")
    return values


def _mask(key: str) -> str:
    """掩码展示：保留首尾各 4 位，过短或为空则整体打码（D2）。"""
    if not key:
        return ""
    if len(key) <= 8:
        return "***"
    return f"{key[:4]}***{key[-4:]}"


def _validate_env_value(key: str, raw: object) -> str:
    """校验待写入 .env 的单行值：禁止换行符与 NUL 字符（防止 .env 注入）。"""
    text = "" if raw is None else str(raw)
    if "\r" in text or "\n" in text or "\x00" in text:
        raise ValueError(f"{key} 不能包含换行符或空字符")
    return text.strip()


def _parse_custom_model_prices_for_ui(raw: str) -> dict[str, dict[str, float]]:
    """宽容解析 .env 中的 RA_CUSTOM_MODEL_PRICES，供 GET /api/settings 回显。"""
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict[str, float]] = {}
    for raw_key, raw_entry in data.items():
        if not isinstance(raw_key, str) or not isinstance(raw_entry, dict):
            continue
        name = raw_key.strip()
        if not name:
            continue
        raw_in = raw_entry.get("input")
        raw_out = raw_entry.get("output")
        if isinstance(raw_in, bool) or isinstance(raw_out, bool) or raw_in is None or raw_out is None:
            continue
        try:
            inp = float(raw_in)
            outp = float(raw_out)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(inp) and math.isfinite(outp)) or inp < 0 or outp < 0:
            continue
        out[name] = {"input": inp, "output": outp}
    return out


def _normalize_custom_model_prices(key: str, raw: object) -> str:
    """严格校验 custom_model_prices 并序列化为单行 JSON 写入 .env。"""
    if isinstance(raw, str):
        text = _validate_env_value(key, raw)
        if not text:
            return ""
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            raise ValueError("自定义模型单价必须是合法的 JSON 对象") from None
    elif isinstance(raw, dict):
        data = raw
    else:
        raise ValueError("自定义模型单价必须是模型名到 {input, output} 的映射对象")

    if not isinstance(data, dict):
        raise ValueError("自定义模型单价必须是模型名到 {input, output} 的映射对象")
    if not data:
        return ""
    if len(data) > 200:
        raise ValueError("自定义模型单价条目数量不能超过 200 条")

    cleaned: dict[str, dict[str, float]] = {}
    for raw_name, raw_entry in data.items():
        if not isinstance(raw_name, str):
            raise ValueError("自定义模型单价中的模型名称必须是字符串")
        model_name = _validate_env_value(key, raw_name)
        if not model_name:
            raise ValueError("自定义模型单价中的模型名称不能为空")
        if len(model_name) > 200:
            raise ValueError(f"模型名称过长：{model_name[:40]}")
        if not isinstance(raw_entry, dict):
            raise ValueError(f"模型 {model_name} 的单价必须是包含 input 与 output 的对象")

        parsed_pair: dict[str, float] = {}
        for price_field, label in (("input", "输入"), ("output", "输出")):
            if price_field not in raw_entry or raw_entry[price_field] is None:
                raise ValueError(f"模型 {model_name} 缺少{label}单价（{price_field}）")
            val = raw_entry[price_field]
            if isinstance(val, bool):
                raise ValueError(f"模型 {model_name} 的{label}单价必须是非负数字（美元/百万 tokens）")
            try:
                num = float(val)
            except (TypeError, ValueError):
                raise ValueError(
                    f"模型 {model_name} 的{label}单价必须是非负数字（美元/百万 tokens）"
                ) from None
            if not math.isfinite(num) or num < 0:
                raise ValueError(f"模型 {model_name} 的{label}单价必须是非负数字（美元/百万 tokens）")
            parsed_pair[price_field] = num
        cleaned[model_name] = parsed_pair

    return json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))


def _normalize_extended(key: str, raw) -> str:
    """校验扩展键新值并归一化为 .env 存储串；非法值抛 ValueError（中文）。"""
    spec = EXTENDED_KEYS[key]
    if spec["type"] == "custom_model_prices":
        return _normalize_custom_model_prices(key, raw)
    if spec["type"] == "bool":
        if isinstance(raw, bool):
            return "true" if raw else "false"
        val = _validate_env_value(key, raw).lower()
        if not val:
            return ""
        if val in ("true", "1", "yes", "on"):
            return "true"
        if val in ("false", "0", "no", "off"):
            return "false"
        raise ValueError(f"{key} 必须是布尔值（true / false）")
    if key == "RA_ENABLED_MODELS":
        items = raw if isinstance(raw, list) else str(raw or "").split(",")
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in items:
            part = _validate_env_value(key, item).strip()
            if not part or part in seen:
                continue
            seen.add(part)
            cleaned.append(part)
            if len(cleaned) >= 100:
                break
        return ",".join(cleaned)
    text = _validate_env_value(key, raw)
    if not text:  # 显式空串 = 清除该键（在 choice/number 校验之前短路）
        return ""
    if spec["type"] == "choice":
        val = text.lower()
        if val not in spec["choices"]:
            raise ValueError(f"{key} 仅支持 {' / '.join(spec['choices'])}")
        return val
    if spec["type"] == "number":
        try:
            num = float(text)
        except ValueError:
            raise ValueError(f"{key} 必须是数字") from None
        if not math.isfinite(num):
            raise ValueError(f"{key} 必须是有限数字")
        if spec.get("int"):
            if not float(num).is_integer():
                raise ValueError(spec["error"])
            num = int(num)
        lo_min, lo_excl = spec.get("min"), spec.get("min_exclusive")
        if (lo_min is not None and num < lo_min) or (
            lo_excl is not None and num <= lo_excl
        ):
            raise ValueError(spec["error"])
        return str(num)
    if spec["type"] == "email":
        if any(ch.isspace() for ch in text) or "@" not in text:
            raise ValueError(spec["error"])
        local, _, domain = text.partition("@")
        if not local or not domain or "." not in domain or domain.startswith(".") or domain.endswith("."):
            raise ValueError(spec["error"])
        return text
    return text  # str 型：原样（已 strip）


def _rewrite_env(path: Path, values: dict[str, str]) -> None:
    """行式改写：托管键原地更新（重复键只留第一处），其余行原样保留。"""
    for key, val in values.items():
        if "\r" in val or "\n" in val or "\x00" in val:
            raise ValueError(f"{key} 不能包含换行符或空字符")

    lines: list[str] = []
    if path.exists():
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()

    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        candidate = None
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in values:
                candidate = key
        if candidate and candidate not in seen:
            out.append(f"{candidate}={values[candidate]}")  # 首次出现：原地更新
            seen.add(candidate)
        elif candidate:
            pass  # 重复出现的托管键：丢弃（只留首处）
        else:
            out.append(line)  # 注释 / 无关键：原样保留

    for key in MANAGED_KEYS:  # 缺失的托管键按声明顺序补到末尾
        if key not in seen:
            out.append(f"{key}={values[key]}")

    # 缺失的扩展键只在「确有非空值」时追加：避免一次保存给 .env 塞进
    # 一屏 `KEY=` 空行（未配置的运行键保持缺省即走 constants 默认值）。
    for key in EXTENDED_KEYS:
        if key not in seen and values[key]:
            out.append(f"{key}={values[key]}")

    path.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(out) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(content)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _apply_environ(values: dict[str, str]) -> None:
    """保存后即刻生效：非空键写入 os.environ，空键移除（免重启）。"""
    for key in ALL_KEYS:
        if values[key]:
            os.environ[key] = values[key]
        else:
            os.environ.pop(key, None)


@router.get("/settings")
async def get_settings(request: Request):
    # 老配置一次性上移（幂等）：服务未重启也会在首次打开设置页时完成
    cwd = getattr(request.app.state, "cwd", None)
    if cwd:
        ensure_global_config(Path(cwd))
    values = _read_managed(_env_path(request))

    def _field(key: str):
        raw = values[key]
        if _is_secret(key):
            return _mask(raw)
        spec = EXTENDED_KEYS.get(key)
        if spec and spec["type"] == "custom_model_prices":
            return _parse_custom_model_prices_for_ui(raw)
        if spec and spec["type"] == "bool":
            if not raw:
                return bool(spec.get("default", False))
            return raw.strip().lower() in ("true", "1", "yes", "on")
        if spec and spec["type"] == "number" and raw:
            try:
                num = float(raw)
            except ValueError:
                return None  # 手工改坏 .env 时前端显示留空，不让页面炸掉
            return int(num) if num.is_integer() else num
        return raw

    from ..tools.permissions import effective_ui_permission_mode

    body = {
        "configured": bool(values["LLM_API_KEY"]),
        "effective_permission_mode": effective_ui_permission_mode(env=values),
    }
    body.update({_snake(k): _field(k) for k in ALL_KEYS})
    return body


def _snake(env_key: str) -> str:
    """ENV_KEY → 响应字段名；掩码键追加 _masked 后缀（沿用 D2 命名惯例）。"""
    spec = EXTENDED_KEYS.get(env_key)
    if spec and spec.get("field"):
        return str(spec["field"])
    name = env_key.lower()
    return f"{name}_masked" if _is_secret(env_key) else name


@router.api_route("/settings", methods=["POST", "PUT"])
async def save_settings(payload: SettingsPayload, request: Request):
    path = _env_path(request)
    current = _read_managed(path)

    def _secret_or_keep(new: str | None, env_key: str, *, allow_clear: bool = False) -> str:
        # 空 Key = 沿用已配置值（出于安全 GET 只回掩码，不逼用户重输）；
        # 可选密钥收到 CLEAR_SECRET_SENTINEL 时显式清空。
        cleaned = _validate_env_value(env_key, new) if new is not None else ""
        if allow_clear and cleaned == CLEAR_SECRET_SENTINEL:
            return ""
        return cleaned or current[env_key]

    try:
        raw_llm_key = _validate_env_value("LLM_API_KEY", payload.llm_api_key)
        raw_image_key = (
            _validate_env_value("IMAGE_API_KEY", payload.image_api_key)
            if payload.image_api_key is not None
            else ""
        )
        managed_updates: dict[str, str] = {
            "PARALLEL_API_KEY": _secret_or_keep(
                payload.parallel_api_key, "PARALLEL_API_KEY", allow_clear=True
            ),
        }
        for field_name, env_key in (
            ("llm_base_url", "LLM_BASE_URL"),
            ("llm_model", "LLM_MODEL"),
            ("llm_provider", "LLM_PROVIDER"),
        ):
            raw_val = getattr(payload, field_name)
            if raw_val is not None:
                managed_updates[env_key] = _validate_env_value(env_key, raw_val)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    next_base = managed_updates.get("LLM_BASE_URL", current["LLM_BASE_URL"]).strip()
    next_prov = managed_updates.get("LLM_PROVIDER", current["LLM_PROVIDER"]).strip().lower()
    if next_prov == "magpie" and not next_base:
        next_base = MAGPIE_DEFAULT_BASE_URL
        managed_updates["LLM_BASE_URL"] = next_base
    if next_base:
        try:
            _validate_test_base_url(next_base, label="LLM Base URL")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    old_llm_host = _base_url_host(current["LLM_BASE_URL"])
    new_llm_host = _base_url_host(next_base)
    llm_host_changed = bool(new_llm_host and new_llm_host != old_llm_host)
    explicit_llm_clear = raw_llm_key == CLEAR_SECRET_SENTINEL
    explicit_llm_key = "" if explicit_llm_clear else raw_llm_key

    if explicit_llm_key:
        api_key = explicit_llm_key
    elif explicit_llm_clear:
        api_key = (
            MAGPIE_DEFAULT_API_KEY
            if (next_prov == "magpie" or is_loopback_base_url(next_base))
            else ""
        )
    elif llm_host_changed and current["LLM_API_KEY"]:
        if next_prov == "magpie" or is_loopback_base_url(next_base):
            api_key = MAGPIE_DEFAULT_API_KEY
        else:
            raise HTTPException(
                status_code=400,
                detail="修改 LLM Base URL 时必须重新输入 API Key，不能沿用已保存的旧密钥",
            )
    else:
        api_key = current["LLM_API_KEY"]
        if not api_key and (next_prov == "magpie" or is_loopback_base_url(next_base)):
            api_key = MAGPIE_DEFAULT_API_KEY
    managed_updates["LLM_API_KEY"] = api_key

    if not api_key:
        raise HTTPException(status_code=422, detail="API Key 不能为空")

    # 先整体校验扩展键、全部通过后才动文件：一个非法值不应让前面已
    # 合法的键先落盘（半写状态比拒绝更难排查）。
    updates: dict[str, str] = {}
    for env_key, spec in EXTENDED_KEYS.items():
        field_name = str(spec.get("field") or env_key.lower())
        raw = getattr(payload, field_name)
        if raw is None:  # 未携带 = 本次不动
            continue
        try:
            if spec["type"] == "secret":
                updates[env_key] = _secret_or_keep(raw, env_key, allow_clear=True)
            else:
                updates[env_key] = _normalize_extended(env_key, raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    next_image_base = (
        updates["IMAGE_BASE_URL"] if "IMAGE_BASE_URL" in updates else current["IMAGE_BASE_URL"]
    ).strip()
    if next_image_base:
        try:
            _validate_test_base_url(next_image_base, label="Image Base URL")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    old_image_host = _base_url_host(current["IMAGE_BASE_URL"])
    new_image_host = _base_url_host(next_image_base)
    image_host_changed = bool(new_image_host and new_image_host != old_image_host)
    explicit_image_clear = raw_image_key == CLEAR_SECRET_SENTINEL
    explicit_image_key = "" if explicit_image_clear else raw_image_key

    if explicit_image_key:
        managed_updates["IMAGE_API_KEY"] = explicit_image_key
    elif explicit_image_clear:
        managed_updates["IMAGE_API_KEY"] = ""
    elif image_host_changed and current["IMAGE_API_KEY"]:
        if is_loopback_base_url(next_image_base):
            managed_updates["IMAGE_API_KEY"] = MAGPIE_DEFAULT_API_KEY
        else:
            raise HTTPException(
                status_code=400,
                detail="修改 Image Base URL 时必须重新输入 IMAGE_API_KEY 或显式清空（__CLEAR__），不能沿用已保存的旧密钥",
            )
    else:
        managed_updates["IMAGE_API_KEY"] = current["IMAGE_API_KEY"]
        if is_loopback_base_url(next_image_base) and not managed_updates["IMAGE_API_KEY"]:
            managed_updates["IMAGE_API_KEY"] = MAGPIE_DEFAULT_API_KEY

    values = {k: current[k] for k in ALL_KEYS}
    values.update(managed_updates)
    values.update(updates)

    try:
        _rewrite_env(path, values)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    _apply_environ(values)
    # 刷新 lifespan 快照，保证任何仍读 app.state.model 的消费方同步（R7 反馈 #2）
    request.app.state.model = resolve_model(None)
    return {
        "ok": True,
        "env_file": path.name,
        "llm_api_key_masked": _mask(api_key),
        "parallel_api_key_masked": _mask(values["PARALLEL_API_KEY"]),
        "image_api_key_masked": _mask(values["IMAGE_API_KEY"]),
        "elsevier_api_key_masked": _mask(values["ELSEVIER_API_KEY"]),
        "elsevier_insttoken_masked": _mask(values["ELSEVIER_INSTTOKEN"]),
        "springer_api_key_masked": _mask(values["SPRINGER_API_KEY"]),
        "semantic_scholar_api_key_masked": _mask(values["SEMANTIC_SCHOLAR_API_KEY"]),
        "tavily_api_key_masked": _mask(values["TAVILY_API_KEY"]),
    }


def _resolve_llm_credentials(
    payload: SettingsPayload,
    current: dict[str, str],
) -> tuple[str, str]:
    """解析 /settings/test 与 /settings/models 共用的 ``(api_key, base_url)``。

    安全不变量：持久化的 ``LLM_API_KEY`` 只允许发往保存它时的同一端点。

    - 表单 ``base_url`` 为空、provider 未变更且持久化 ``LLM_BASE_URL`` 非空时，
      以持久化 Base URL 作为有效地址，绝不回落到官方默认端点；
    - provider 变更或持久化 Base URL 为空时，必须显式提供 API Key；
    - 显式 Base URL 与持久化地址不同且未显式提供 Key 时，拒绝沿用旧 Key；
    - 本地 Magpie / 回环网关保持免密默认 Key 的既有兜底。
    """
    requested_provider = (payload.llm_provider or "").strip().lower()
    persisted_provider = current["LLM_PROVIDER"].strip().lower()
    persisted_base_url = current["LLM_BASE_URL"].strip()
    base_url = (payload.llm_base_url or "").strip()
    if requested_provider == "magpie" and not base_url:
        base_url = MAGPIE_DEFAULT_BASE_URL

    # 未携带 provider 视为“未变更”；显式提供且与持久化不同才算更换。
    provider_unchanged = (
        not requested_provider or requested_provider == persisted_provider
    )
    effective_base_url = base_url
    if not effective_base_url and persisted_base_url and provider_unchanged:
        effective_base_url = persisted_base_url

    if effective_base_url:
        try:
            _validate_test_base_url(effective_base_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    explicit_api_key = (payload.llm_api_key or "").strip()
    persisted_api_key = current["LLM_API_KEY"]
    if explicit_api_key:
        api_key = explicit_api_key
    elif requested_provider == "magpie" or is_loopback_base_url(effective_base_url):
        api_key = (
            persisted_api_key
            if (
                provider_unchanged
                and persisted_api_key
                and effective_base_url.rstrip("/") == persisted_base_url.rstrip("/")
            )
            else MAGPIE_DEFAULT_API_KEY
        )
    elif not persisted_api_key:
        api_key = ""
    else:
        if not provider_unchanged:
            raise HTTPException(
                status_code=400,
                detail="更换 Provider 时必须显式提供 API Key，不能沿用已保存的密钥",
            )
        if not persisted_base_url:
            raise HTTPException(status_code=422, detail="请先填写 API Key")
        if effective_base_url.rstrip("/") != persisted_base_url.rstrip("/"):
            raise HTTPException(
                status_code=400,
                detail="更换 Base URL 时必须显式提供 API Key，不能沿用已保存的密钥",
            )
        api_key = persisted_api_key

    if not api_key:
        raise HTTPException(status_code=422, detail="请先填写 API Key")
    return api_key, effective_base_url


@router.post("/settings/test")
async def test_settings(payload: SettingsPayload, request: Request):
    """用表单当前值试连一次，不落盘（D4）；Key 留空则用已配置的（本地 Magpie 自动兜底）。"""
    current = _read_managed(_env_path(request))
    api_key, base_url = _resolve_llm_credentials(payload, current)
    provider = (payload.llm_provider or "").strip().lower()

    model = (payload.llm_model or "").strip()
    if not model:
        raise HTTPException(status_code=422, detail="请先填写模型名称")

    from ..llm.factory import create_llm_client

    client = create_llm_client(
        api_key=api_key,
        base_url=base_url,
        model=model,
        provider=provider,
        use_env_fallback=False,
    )
    # R9：带 on_chunk 探测 → 走 stream:true 分支，与会话真实路径对称。
    # 旧实现测的是非流式——不少网关对流式表现不同（缓冲不出/挂起），
    # 出现过「测试连接通过、会话却永久思考中」的错位。
    chunks: list[str] = []

    def _probe_chunk(delta: str) -> None:
        if delta:
            chunks.append(delta)

    started = time.monotonic()
    try:
        resp = await asyncio.wait_for(
            client.chat([{"role": "user", "content": "请只回复两个字：正常"}],
                        max_tokens=32, on_chunk=_probe_chunk),
            timeout=TEST_TIMEOUT_S,
        )
    except asyncio.TimeoutError:
        latency_ms = max(0, int(round((time.monotonic() - started) * 1000)))
        return {
            "ok": False,
            "error": f"连接超时（{TEST_TIMEOUT_S}s）——端点不可达或流式无响应；"
                    "请核对 Base URL 与网络连通性",
            "latency_ms": latency_ms,
        }
    except Exception as exc:  # 网络/鉴权/模型名错误等，原文透传给前端
        latency_ms = max(0, int(round((time.monotonic() - started) * 1000)))
        return {"ok": False, "error": str(exc)[:300], "latency_ms": latency_ms}
    finally:
        await client.close()

    latency_ms = max(0, int(round((time.monotonic() - started) * 1000)))
    reply = (resp.content or "") or "".join(chunks)
    return {"ok": True, "model": model, "reply": reply[:60], "latency_ms": latency_ms}


def _extract_models_with_meta(
    data: object,
) -> tuple[list[str], list[str], set[str]]:
    """从 /models 响应体提取 `(all_ids, image_tagged_ids, video_tagged_ids)`。"""
    raw_items: list[object] = []
    if isinstance(data, dict):
        if isinstance(data.get("data"), list):
            raw_items = data["data"]
        elif isinstance(data.get("models"), list):
            raw_items = data["models"]
    elif isinstance(data, list):
        raw_items = data

    seen: set[str] = set()
    ids: list[str] = []
    image_tagged: list[str] = []
    video_tagged: set[str] = set()

    for item in raw_items:
        mid = ""
        kind = ""
        output_mods: set[str] = set()
        if isinstance(item, str):
            mid = item.strip()
        elif isinstance(item, dict):
            mid = str(item.get("id") or item.get("name") or "").strip()
            kind = str(item.get("kind") or item.get("type") or "").strip().lower()
            raw_mods = item.get("modalities")
            if isinstance(raw_mods, dict):
                raw_out = raw_mods.get("output")
                if isinstance(raw_out, list):
                    output_mods.update(str(m).strip().lower() for m in raw_out if m)
            elif isinstance(raw_mods, list):
                output_mods.update(str(m).strip().lower() for m in raw_mods if m)
            raw_out_mods = item.get("output_modalities")
            if isinstance(raw_out_mods, list):
                output_mods.update(str(m).strip().lower() for m in raw_out_mods if m)
        if not mid or mid in seen:
            continue
        seen.add(mid)
        ids.append(mid)

        low_id = mid.lower()
        is_video = (
            kind in ("video", "video_generation")
            or "video" in output_mods
            or any(tok in low_id for tok in ("-video", "_video", "/video"))
        )
        if is_video:
            video_tagged.add(mid)
            continue
        is_image = (
            kind in ("image", "image_generation", "drawer")
            or "image" in output_mods
        )
        if is_image:
            image_tagged.append(mid)

    ids.sort()
    image_tagged.sort()
    return ids[:500], image_tagged[:500], video_tagged


_MODELS_VERSIONED_PATH_RE = re.compile(r"/(?:v\d+(?:alpha|beta\d*)?|beta)(?:/|$)")


def _candidate_models_urls(base_url: str, provider: str) -> list[str]:
    """根据 provider 与 base_url 推导 /models 候选端点（兼容有/无 /v1 后缀及完整端点粘贴）。"""
    if provider == "anthropic":
        root = (base_url or "https://api.anthropic.com").strip().rstrip("/")
        if root.lower().endswith("/messages"):
            root = root[:-len("/messages")].rstrip("/")
        if root.lower().endswith("/models"):
            return [root]
        path = urlparse(root).path.rstrip("/").lower()
        if _MODELS_VERSIONED_PATH_RE.search(path):
            return [f"{root}/models"]
        return [f"{root}/v1/models", f"{root}/models"]

    root = (base_url or "https://api.openai.com/v1").strip().rstrip("/")
    if root.lower().endswith("/chat/completions"):
        root = root[:-len("/chat/completions")].rstrip("/")
    if root.lower().endswith("/models"):
        return [root]
    path = urlparse(root).path.rstrip("/").lower()
    if _MODELS_VERSIONED_PATH_RE.search(path):
        return [f"{root}/models"]
    return [f"{root}/v1/models", f"{root}/models"]


_IMAGE_MODEL_TOKENS = (
    "gpt-image",
    "dall-e",
    "dalle",
    "hunyuan-image",
    "qwen-image",
    "imagen",
    "flux",
    "sdxl",
    "stable-diffusion",
    "midjourney",
    "ideogram",
    "recraft",
    "kolors",
    "cogview",
    "wanx",
    "seedream",
    "banana",
    "agnes-image",
    "-image",
    "_image",
    "/image",
)


def _filter_image_models(models: list[str]) -> list[str]:
    """筛选适合作为生图端点的模型 ID（保留原排序）。"""
    return [
        mid
        for mid in models
        if any(tok in mid.lower() for tok in _IMAGE_MODEL_TOKENS)
    ]


async def _fetch_magpie_image_models(
    client,
    models_url: str,
    headers: dict[str, str],
    plain_ids: list[str],
    plain_image_tagged: list[str] | None = None,
    plain_video_tagged: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    """探测本机 Magpie 网关隐藏的图像模型（X-Magpie-Drawers / ?kind=image）。"""
    plain_set = set(plain_ids)
    drawer_all: set[str] = set(plain_ids)
    video_all: set[str] = set(plain_video_tagged or ())
    image_set: set[str] = set(_filter_image_models(plain_ids)) | set(plain_image_tagged or ())

    sep = "&" if "?" in models_url else "?"
    magpie_headers = {**headers, "X-Magpie-Drawers": "1"}
    probes = (
        (models_url, magpie_headers, False),
        (f"{models_url}{sep}kind=image", magpie_headers, True),
    )

    for probe_url, probe_headers, is_kind_image in probes:
        try:
            resp = await client.get(probe_url, headers=probe_headers)
            if resp.status_code != 200:
                continue
            data = resp.json()
        except Exception:
            continue

        ids, img_tagged, vid_tagged = _extract_models_with_meta(data)
        if not ids:
            continue
        id_set = set(ids)
        video_all.update(vid_tagged)
        drawer_all.update(id_set)
        image_set.update(img_tagged)
        image_set.update(_filter_image_models(ids))
        image_set.update(id_set - plain_set)
        if is_kind_image and id_set < plain_set:
            image_set.update(id_set)

    image_set -= video_all
    return sorted(drawer_all)[:500], sorted(image_set)[:500]


@router.post("/settings/models")
async def list_provider_models(payload: SettingsPayload, request: Request):
    """使用表单当前 Base URL 与 API Key 拉取站点可用模型列表（不落盘；支持 llm / image）。"""
    import httpx

    target = (payload.target or "llm").strip().lower()
    current = _read_managed(_env_path(request))

    if target == "image":
        base_url = (payload.image_base_url or "").strip()
        if not base_url:
            raise HTTPException(
                status_code=422,
                detail="请先填写生图 Base URL，或点击「使用 Magpie 本地网关」",
            )
        try:
            _validate_test_base_url(base_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

        raw_img_key = (payload.image_api_key or "").strip()
        explicit_api_key = "" if raw_img_key == CLEAR_SECRET_SENTINEL else raw_img_key
        persisted_img_base = current["IMAGE_BASE_URL"].strip()
        if explicit_api_key:
            api_key = explicit_api_key
        elif is_loopback_base_url(base_url):
            api_key = (
                current["IMAGE_API_KEY"]
                if (current["IMAGE_API_KEY"] and base_url.rstrip("/") == persisted_img_base.rstrip("/"))
                else MAGPIE_DEFAULT_API_KEY
            )
        elif not current["IMAGE_API_KEY"]:
            raise HTTPException(status_code=422, detail="请先填写 IMAGE_API_KEY")
        else:
            if base_url.rstrip("/") != persisted_img_base.rstrip("/"):
                raise HTTPException(
                    status_code=400,
                    detail="更换 Base URL 时必须显式提供 API Key，不能沿用已保存的密钥",
                )
            api_key = current["IMAGE_API_KEY"]
        provider = "openai"
    else:
        raw_provider = (payload.llm_provider or "").strip().lower()
        api_key, base_url = _resolve_llm_credentials(payload, current)

        if raw_provider == "anthropic":
            provider = "anthropic"
        elif raw_provider in ("openai", "magpie"):
            provider = "openai"
        elif "anthropic" in base_url.lower() or (api_key.startswith("sk-ant-") and not base_url):
            provider = "anthropic"
        else:
            provider = "openai"

    headers = (
        {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
        if provider == "anthropic"
        else {"Authorization": f"Bearer {api_key}"}
    )
    urls = _candidate_models_urls(base_url, provider)

    last_err = ""
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            for idx, url in enumerate(urls):
                resp = await client.get(url, headers=headers)
                if resp.status_code in (404, 405) and idx + 1 < len(urls):
                    last_err = f"HTTP {resp.status_code}"
                    continue
                if resp.status_code != 200:
                    detail = resp.text[:200].strip()
                    return {
                        "ok": False,
                        "models": [],
                        "error": f"拉取模型失败（HTTP {resp.status_code}）{f'：{detail}' if detail else ''}",
                    }
                try:
                    data = resp.json()
                except ValueError:
                    return {
                        "ok": False,
                        "models": [],
                        "error": "站点返回了非 JSON 响应，无法解析模型列表",
                    }
                ids, img_meta, vid_meta = _extract_models_with_meta(data)
                if target == "image" and is_loopback_base_url(base_url):
                    merged_all, merged_images = await _fetch_magpie_image_models(
                        client,
                        url,
                        headers,
                        ids,
                        plain_image_tagged=img_meta,
                        plain_video_tagged=vid_meta,
                    )
                    return {
                        "ok": True,
                        "models": merged_all,
                        "image_models": merged_images,
                        "count": len(merged_all),
                        "endpoint": url,
                    }
                image_models = sorted((set(img_meta) | set(_filter_image_models(ids))) - vid_meta)
                return {
                    "ok": True,
                    "models": ids,
                    "image_models": image_models,
                    "count": len(ids),
                    "endpoint": url,
                }
    except httpx.TimeoutException:
        return {
            "ok": False,
            "models": [],
            "error": "拉取模型超时（15s），请检查 Base URL 与网络连通性",
        }
    except Exception as exc:
        return {
            "ok": False,
            "models": [],
            "error": f"拉取模型失败：{str(exc)[:240]}",
        }

    return {
        "ok": False,
        "models": [],
        "error": f"该站点未提供 /models 接口（{last_err or '404'}），请手动填写模型名",
    }


@router.get("/settings/magpie/probe")
async def probe_magpie(request: Request, base_url: str = MAGPIE_DEFAULT_BASE_URL):
    """快速探测本机 Magpie 网关是否在线并返回可用模型列表（仅允许回环地址）。"""
    import httpx

    cleaned_base = (base_url or "").strip() or MAGPIE_DEFAULT_BASE_URL
    try:
        _validate_test_base_url(cleaned_base)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if not is_loopback_base_url(cleaned_base):
        raise HTTPException(
            status_code=400,
            detail="Magpie 探活仅允许连接本机回环地址（127.0.0.1 / localhost）",
        )

    current = _read_managed(_env_path(request))
    api_key = (
        current["LLM_API_KEY"]
        if (current["LLM_API_KEY"] and cleaned_base == current["LLM_BASE_URL"].strip())
        else MAGPIE_DEFAULT_API_KEY
    )
    headers = {"Authorization": f"Bearer {api_key}"}
    urls = _candidate_models_urls(cleaned_base, "openai")

    last_err = ""
    try:
        async with httpx.AsyncClient(timeout=3.0, follow_redirects=False) as client:
            for idx, url in enumerate(urls):
                resp = await client.get(url, headers=headers)
                if resp.status_code in (404, 405) and idx + 1 < len(urls):
                    last_err = f"HTTP {resp.status_code}"
                    continue
                if resp.status_code != 200:
                    detail = resp.text[:200].strip()
                    return {
                        "ok": False,
                        "reachable": False,
                        "base_url": cleaned_base,
                        "models": [],
                        "image_models": [],
                        "count": 0,
                        "error": f"Magpie 返回 HTTP {resp.status_code}{f'：{detail}' if detail else ''}",
                    }
                try:
                    data = resp.json()
                except ValueError:
                    return {
                        "ok": False,
                        "reachable": False,
                        "base_url": cleaned_base,
                        "models": [],
                        "image_models": [],
                        "count": 0,
                        "error": "Magpie 返回了非 JSON 响应",
                    }
                ids, img_meta, vid_meta = _extract_models_with_meta(data)
                _, merged_images = await _fetch_magpie_image_models(
                    client,
                    url,
                    headers,
                    ids,
                    plain_image_tagged=img_meta,
                    plain_video_tagged=vid_meta,
                )
                return {
                    "ok": True,
                    "reachable": True,
                    "base_url": cleaned_base,
                    "endpoint": url,
                    "models": ids,
                    "image_models": merged_images,
                    "count": len(ids),
                }
    except httpx.TimeoutException:
        return {
            "ok": False,
            "reachable": False,
            "base_url": cleaned_base,
            "models": [],
            "image_models": [],
            "count": 0,
            "error": "未检测到本地 Magpie 网关（连接超时）",
        }
    except Exception as exc:
        return {
            "ok": False,
            "reachable": False,
            "base_url": cleaned_base,
            "models": [],
            "image_models": [],
            "count": 0,
            "error": f"未检测到本地 Magpie 网关：{str(exc)[:200]}",
        }

    return {
        "ok": False,
        "reachable": False,
        "base_url": cleaned_base,
        "models": [],
        "image_models": [],
        "count": 0,
        "error": f"Magpie 端点未提供 /models 接口（{last_err or '404'}）",
    }
