"""会话协议纯函数层（工程债拆分，2026-08-31）。

从 ``web/chat.py`` 抽出：附件校验/落盘、产物路径提取、slash 命令解析、
Plan 门指令、系统指令拼接与出站信箱背压。全部为无 FastAPI
依赖的纯逻辑；聊天运行时与 REST CRUD 仍在 chat.py，经本模块共享函数。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from ..core import (
    execution_contract_addendum,
    load_system_instructions,
    safe_resolve,
)
from ..kernel.budget import BudgetGuard
from ..profiles import (
    WorkspaceProfile,
    load_workspace_profile,
    render_workspace_profile_block,
)
from ..prompts import (
    RESEARCH_RIGOR_BLOCK,
    TOOL_DECISION_TREE_BLOCK,
    render_available_skills_block,
)
from ..tools.file_ops import _reject_windows_hazard
from .chat_state import _guess_image_mime, _outputs_root

logger = logging.getLogger(__name__)

MAX_USER_LENGTH = 8_000
MAX_STEER_LENGTH = 2_000
PREVIEW_LIMIT = 400
ARTIFACT_PATH_LIMIT = 8
ATTACHMENTS_MAX = 8
UPLOAD_TOTAL_LIMIT = 50 * 1024 * 1024
_UPLOAD_NAME_RE = re.compile(r"[^A-Za-z0-9\u4e00-\u9fff._ ()\[\]-]+")
VISION_IMAGE_MAX_BYTES = 5 * 1024 * 1024
VISION_MAX_IMAGES = 5
_IMAGE_MIME_ALLOW = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_ARTIFACT_RE = re.compile(
    r"[^\s\"'`<>()\[\]{};,]+\.(?:png|jpe?g|gif|svg|webp|pdf|docx|doc|csv|xlsx?"
    r"|md|bib|tex|json|html?)",
    re.IGNORECASE,
)
COMMAND_HELP_TEXT = """可用命令：
  /budget  设置本会话预算上限（覆盖 RA_MAX_* 环境配置）
    用法：/budget cost=<美元> tokens=<N> turns=<N> wall_seconds=<秒>
  /model   临时切换本会话后续回合使用的模型
    用法：/model <模型名>
  /role    为下一回合指定角色设定（注入系统上下文）
    用法：/role <角色名>
  /skill   为下一回合注入一个技能指南作为上下文
    用法：/skill <技能名>
  /plan    执行规划：先把需求拆成可执行步骤，等你确认后再执行
    用法：/plan <请求内容>
  /rerun   从指定阶段重跑本会话最新派生的论文任务
    用法：/rerun <阶段> [修改指令]
  /help    显示本帮助"""
_BUDGET_FIELD_MAP: dict[str, tuple[str, type]] = {
    "cost": ("max_cost_usd", float),
    "tokens": ("max_total_tokens", int),
    "turns": ("max_turns", int),
    "wall_seconds": ("max_wall_seconds", float),
}


def _vision_enabled() -> bool:
    """视觉开关：RA_VISION_DISABLED=1 时会话层拒绝一切图片输入。"""
    return os.getenv("RA_VISION_DISABLED", "0") != "1"


def bounded_put(queue: asyncio.Queue, frame: dict) -> bool:
    """入队一帧；队列满时**丢最旧**再入，返回是否发生过丢弃。

    A+ 阶段 1 / C-7 的背压策略核心，独立成模块级函数以便直接测试
    （内联在 ws_chat 的闭包里只能靠构造慢客户端来覆盖，不可靠）。

    为什么丢最旧而不是丢最新：帧流是**有序增量**，丢最新会截断尾部（丢掉
    result/usage 终态帧）、丢中间会造成空洞；丢最旧只是让本连接的直播流
    暂时落后，完整序列仍在回合句柄的环形缓冲里，重连 ``attach{after}``
    可以精确补回。

    刻意**不修改 frame**：入队对象可能与环形缓冲里的帧共享引用（attach
    回放的整段无 await 快照），就地改写会污染回放源。

    Args:
        queue: 目标队列。``maxsize<=0``（无界）时退化为 ``put_nowait``。
        frame: 待入队帧，原样放入。

    Returns:
        True 表示发生了丢弃（调用方据此记数/告警）。
    """
    try:
        queue.put_nowait(frame)
        return False
    except asyncio.QueueFull:
        pass  # 控制流：队列满即丢弃最旧帧腾位，返回值由调用方记数
    try:
        queue.get_nowait()
    except asyncio.QueueEmpty:  # pragma: no cover — 竞态窗口极窄
        return False
    try:
        queue.put_nowait(frame)
    except asyncio.QueueFull:  # pragma: no cover — 上一步刚腾出位
        return False
    return True


def _outbox_maxsize() -> int:
    raw = os.getenv("RA_CHAT_OUTBOX_MAXSIZE")
    try:
        value = int(raw) if raw is not None else 4096
    except (TypeError, ValueError):
        value = 4096  # 与 chat_state.FRAME_RING_CAP=4000 匹配，避免回放帧被驱逐
    return value if value > 0 else 0


def extract_artifact_paths(
    tool_name: str,
    arguments: dict | None,
    result_text: str,
    limit: int = ARTIFACT_PATH_LIMIT,
) -> list[dict]:
    """从一次工具调用中提取产物文件路径（纯函数，C4 files[] 规则）。

    规则：
    - write_file/edit_file：直接取 arguments.file_path（写入即产物）；
    - bash/run_python：对结果文本做扩展名启发式扫描（figures/*.png 等）；
    - 被拒绝或报错的调用不提取（没有可信产物）；
    - 去重保序，最多 *limit* 条；帧格式为 ``[{"path": "..."}]``。
    """
    paths: list[str] = []
    text = result_text if isinstance(result_text, str) else str(result_text)
    if not text.startswith(("Error", "[DENIED")):
        args = arguments if isinstance(arguments, dict) else {}
        file_path = str(args.get("file_path") or "")
        if tool_name in ("write_file", "edit_file") and file_path:
            paths.append(file_path)
        if tool_name in ("bash", "run_python"):
            paths.extend(m.group(0) for m in _ARTIFACT_RE.finditer(text))
    seen: set[str] = set()
    out: list[dict] = []
    for p in paths:
        if p in seen:
            continue
        seen.add(p)
        out.append({"path": p})
        if len(out) >= limit:
            break
    return out


def _jsonable_arguments(args: dict | None) -> dict:
    """工具卡 arguments 保证可 JSON 序列化（不可序列化时降级为 repr 文本）。"""
    if not isinstance(args, dict):
        return {}
    try:
        json.dumps(args)
        return args
    except (TypeError, ValueError):
        return {"repr": repr(args)[:400]}


def _is_network_error(exc: BaseException) -> bool:
    """连接失败/超时类错误的宽松识别（用于追加用户指引，不影响重试逻辑）。"""
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    name_keys = ("connect", "timeout", "ssl", "socket", "network")
    text_keys = (
        "connect",
        "timed out",
        "timeout",
        "ssl",
        "socket",
        "network",
        "unreachable",
        "refused",
        "reset by peer",
    )
    return any(k in name for k in name_keys) or any(k in text for k in text_keys)


def _split_slash(text: str) -> tuple[str, str]:
    """/name rest... → (name, rest)；"/plan 做X" → ("plan", "做X")。"""
    head = text[1:].split(None, 1)
    name = head[0].lower() if head else ""
    rest = head[1].strip() if len(head) > 1 else ""
    return name, rest


def _apply_budget_override(budget: BudgetGuard, rest: str) -> str:
    """把 ``/budget key=value …`` 覆盖写进会话级 BudgetGuard。

    返回空串表示成功；否则返回中文错误串（调用方转 error 帧）。覆盖是
    会话级持久的——写进共享 guard 的 limits，后续每一回合都生效，直到
    下次 /budget 再次覆盖（不给「回滚」语义：重连/重启即回环境默认）。
    """
    pairs: dict[str, float] = {}
    for token in rest.split():
        key, eq, raw = token.partition("=")
        if not eq:
            return f"预算参数必须写成 key=value：{token}"
        if key not in _BUDGET_FIELD_MAP:
            return f"未知预算键: {key}（可用：cost / tokens / turns / wall_seconds）"
        try:
            num = float(raw)
        except ValueError:
            return f"budget {key}= 必须是正数"
        if num <= 0:
            return f"budget {key}= 必须是正数"
        pairs[key] = num
    if not pairs:
        return ("用法：/budget cost=<美元> tokens=<N> turns=<N> wall_seconds=<秒>"
                "（至少一项）")
    for key, num in pairs.items():
        field, typ = _BUDGET_FIELD_MAP[key]
        setattr(budget.limits, field, int(num) if typ is int else float(num))
    return ""


def _budget_limits_summary(budget: BudgetGuard) -> str:
    """/budget 成功后的确认文案：回显当前全部生效上限。"""
    lim = budget.limits
    parts: list[str] = []
    if lim.max_cost_usd:
        parts.append(f"cost=${lim.max_cost_usd:g}")
    if lim.max_total_tokens:
        parts.append(f"tokens={lim.max_total_tokens}")
    if lim.max_turns:
        parts.append(f"turns={lim.max_turns}")
    if lim.max_wall_seconds:
        parts.append(f"wall_seconds={lim.max_wall_seconds:g}")
    return "本会话预算上限已更新：" + (
        "；".join(parts) if parts else "当前无生效上限（不限制）"
    )


def _planner_instructions(base: str) -> str:
    """Plan 门 planner 回合的系统提示：只做执行规划，不执行、不用工具。"""
    return base + """

## 执行规划（计划模式——Plan Gate，只读规划阶段）

用户要求先看到执行规划、确认后再执行。当前你处于只读规划阶段：
- 本阶段只做执行规划：把需求拆成可执行步骤并等待确认，不做研究价值或创新性评价；不能调用任何工具，也不会真正执行任务，不要假装已经执行。
- 输出一份简明、可执行的中文计划：
  1. 目标一句话确认（如有歧义，列出你的理解与假设）；
  2. 步骤清单：每步一句话，说明做什么、产出什么文件或结论；
  3. 需要的数据 / 文件 / 关键参数（未知处注明假设）；
  4. 风险与替代方案（如有）。
- 结尾固定加一行：「——请确认：同意后我将按此计划执行；也可直接提出修改意见。」
"""


class _PlannerTools:
    """Plan 门 planner 回合的空工具面：不向模型暴露任何工具。

    内核只触达 ``get_schemas()`` 与 ``execute()``；schemas 为空时模型无
    工具可调，execute 兜底拒绝（防御性——正常不会触达）。
    """

    def get_schemas(self) -> list[dict]:
        return []

    async def execute(self, name: str, arguments: dict) -> str:
        return "Error: 计划阶段不可用工具（只读规划）"


def _safe_upload_name(raw: str) -> str:
    """把客户端文件名消毒成可直接落盘的安全名。

    取 basename（剥掉目录成分与盘符）、剔除非法字符（冒号随之消失，ADS
    形态无从构造）、Windows 保留设备名加下划线前缀降级、限长保扩展名。
    """
    name = Path(str(raw).replace("\\", "/")).name
    name = _UPLOAD_NAME_RE.sub("_", name).strip(" ._") or "file.bin"
    if _reject_windows_hazard(name):
        name = "_" + name  # CON/NUL 等：降级而非拒绝，用户视角更顺
    dot = name.rfind(".")
    if len(name) > 120:
        if dot > 0:
            name = name[: 120 - (len(name) - dot)] + name[dot:]
        else:
            name = name[:120]
    return name or "file.bin"


def _image_parts_from_entry(
    entry: dict, fence_root: Path | None = None
) -> list[dict]:
    """从历史条目的 attachments 提取图片 → 统一内部表示的 image 部件。

    纯函数口径（可不经 WS 直接测）：读 attachments 里 mime 为图片的文件、
    base64 编码；文件缺失 / 超过单图上限 / 非白名单 mime / 超过单消息数量上限 /
    禁用视觉的条目静默跳过（留档的路径清单文本仍在，模型至少知道附件存在）。

    ``fence_root`` 给定时（生产调用方传本会话 uploads 目录），每个路径先经
    ``safe_resolve`` 围栏，越界条目与缺失文件同样降级跳过——留档的
    attachments 是持久化数据，不能当作可信输入去读任意文件。
    """
    if not _vision_enabled():
        return []
    parts: list[dict] = []
    atts = entry.get("attachments")
    if not isinstance(atts, list):
        return parts
    for a in atts:
        if len(parts) >= VISION_MAX_IMAGES:
            break
        if not isinstance(a, dict):
            continue
        path = str(a.get("path") or "")
        if not path:
            continue
        mime = str(a.get("mime_type") or "") or _guess_image_mime(path)
        if not mime or mime not in _IMAGE_MIME_ALLOW:
            continue
        target = Path(path)
        if fence_root is not None:
            try:
                target = safe_resolve(target, fence_root)
            except ValueError:
                continue  # 越界路径不进模型上下文（与 _validate_attachment_refs 同口径）
        try:
            if not target.is_file() or target.stat().st_size > VISION_IMAGE_MAX_BYTES:
                continue
            data = target.read_bytes()
        except OSError:
            continue  # 文件已清理/不可读：降级为无图片，不阻塞回合
        if len(data) > VISION_IMAGE_MAX_BYTES:
            continue
        parts.append({
            "type": "image",
            "media_type": mime,
            "data": base64.b64encode(data).decode("ascii"),
        })
    return parts


def _prepare_attachments(cwd: Path, sid: str, raw: Any) -> tuple[list[dict], str]:
    """WS user 消息附件总入口：路径引用 + 内联 base64 图片统一校验。

    返回 (规范化的附件元数据列表, 错误串)；出错时元数据为空列表、错误串
    非空（调用方转成 error 帧，不开轮）。错误串口径与
    _validate_attachment_refs 保持一致的中文风格。
    """
    if raw is None:
        return [], ""
    if not isinstance(raw, list):
        return [], "attachments 必须是数组"
    if len(raw) > ATTACHMENTS_MAX:
        return [], f"附件数量超过上限（{ATTACHMENTS_MAX} 个）"

    inline: list[dict] = []
    refs: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            return [], "attachments 元素必须是对象"
        if item.get("data_base64"):
            inline.append(item)
        elif item.get("path"):
            refs.append(item)
        else:
            return [], "附件缺少 path 或 data_base64"

    meta: list[dict] = []
    if refs:
        checked = _validate_attachment_refs(cwd, sid, refs)
        if isinstance(checked, str):
            return [], checked
        # 图片类路径引用补 mime_type：与内联图片同一套视觉注入口径
        meta.extend(
            {**a, "mime_type": mime} if (mime := _guess_image_mime(a["name"] or a["path"])) else a
            for a in checked
        )

    if inline:
        if not _vision_enabled():
            return [], "当前配置已禁用视觉输入（RA_VISION_DISABLED=1），无法接收图片附件"
        # 图片总数（路径引用中的图片 + 内联图片）单条消息 ≤ VISION_MAX_IMAGES
        ref_images = [a for a in meta if _guess_image_mime(str(a.get("name", "")))]
        if len(inline) + len(ref_images) > VISION_MAX_IMAGES:
            return [], f"图片数量超过上限（每条消息最多 {VISION_MAX_IMAGES} 张）"
        for item in inline:
            mime = str(item.get("mime_type") or "") or _guess_image_mime(
                str(item.get("name") or "")
            ) or ""
            if mime not in _IMAGE_MIME_ALLOW:
                return [], (
                    f"不支持的图片类型：{mime or '未知'}"
                    f"（仅支持 {', '.join(sorted(_IMAGE_MIME_ALLOW))}）"
                )
            try:
                data = base64.b64decode(str(item["data_base64"]), validate=True)
            except (ValueError, TypeError):
                return [], f"附件 {item.get('name', '')} 的 base64 数据无法解码"
            if len(data) > VISION_IMAGE_MAX_BYTES:
                limit_mb = VISION_IMAGE_MAX_BYTES // (1024 * 1024)
                return [], f"图片 {item.get('name', '')} 超过大小上限（{limit_mb}MB）"
            meta.append(_save_inline_image(
                cwd, sid, str(item.get("name") or ""), mime, data,
            ))
    return meta, ""


def _validate_attachment_refs(cwd: Path, sid: str, raw: Any) -> list[dict] | str:
    """校验 user 动作携带的 attachments 引用：必须指向本会话 uploads 目录。

    返回规范化的 [{"name","path"}]；不合法时返回中文错误串（调用方转成
    error 帧）。围栏用 safe_resolve——即便是绝对路径也必须落在
    outputs/<sid>/uploads 内，杜绝跨会话/跨目录引用。
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        return "attachments 必须是数组"
    if len(raw) > ATTACHMENTS_MAX:
        return f"附件数量超过上限（{ATTACHMENTS_MAX} 个）"
    uploads_root = _outputs_root(cwd) / sid / "uploads"
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            return "attachments 元素必须是对象"
        path = str(item.get("path") or "").strip()
        if not path:
            return "附件缺少 path"
        try:
            resolved = safe_resolve(Path(path), uploads_root)
        except ValueError:
            return f"附件路径越界（仅允许本会话 uploads 目录内的文件）：{path}"
        if not resolved.is_file():
            return f"附件不存在或不是文件：{path}"
        out.append({
            "name": str(item.get("name") or resolved.name)[:120],
            "path": str(resolved),
        })
    return out


def _fence_data_files(
    cwd: Path,
    data_files: Any,
    *,
    sid: str | None = None,
    limit: int = 20,
) -> list[str]:
    """把 data_files 收敛到工作区围栏内，返回已解析的绝对路径列表。

    调度器会把这些文件复制进工作区并作为上下文喂给模型——未围栏的绝对
    路径等于任意文件读取（如 ``~/.ssh/id_rsa``）。围栏口径：

    - 给出 *sid* 时只允许本会话 ``outputs/<sid>/uploads``（promote/附件）；
    - 否则只允许工作区根 *cwd*（通用调度 payload，与 ws.py 同口径）。

    越界、不存在、重复或非字符串条目一律跳过并记 warning；调用方据返回
    列表是否为空决定是否拒绝整个请求。
    """
    if not isinstance(data_files, list):
        return []
    root = _outputs_root(cwd) / sid / "uploads" if sid else cwd
    checked: list[str] = []
    seen: set[str] = set()
    for item in data_files[:limit]:
        if not isinstance(item, str):
            continue
        raw_path = item.strip()
        if not raw_path:
            continue
        candidate = Path(raw_path)
        # ``anchor`` 而非 ``is_absolute``：Windows 上 "/etc/passwd" 无盘符，
        # ``is_absolute()`` 为 False，但它指向当前盘根，不能当相对路径拼接。
        if not candidate.anchor:
            candidate = root / candidate
        try:
            resolved = safe_resolve(candidate, root)
        except ValueError:
            logger.warning("拒绝越界 data_file: %s（围栏 %s）", raw_path, root)
            continue
        if not resolved.is_file():
            logger.warning("拒绝不存在的 data_file: %s", raw_path)
            continue
        key = os.path.normcase(str(resolved))
        if key in seen:
            continue
        seen.add(key)
        checked.append(str(resolved))
    return checked


def _save_inline_image(cwd: Path, sid: str, name: str, mime: str, data: bytes) -> dict:
    """内联图片落盘 outputs/<sid>/uploads/ 留档，返回历史附件元数据。"""
    stamp = datetime.now().strftime("%H%M%S_%f")
    safe_name = _safe_upload_name(name or f"image.{mime.split('/', 1)[-1]}")
    dest = _outputs_root(cwd) / sid / "uploads"
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / f"{stamp}_{safe_name}"
    target.write_bytes(data)
    return {"name": safe_name, "path": str(target), "mime_type": mime}


def _chat_system_instructions(work_dir: Path, outputs_dir: Path | None = None) -> str:
    """WRITER.md 基座 + 会话模式附录（R8 反馈 #4：cowork 化）。

    R12 P2 双轨制口径：*work_dir* 是工作区共享根（读共享数据），*outputs_dir*
    是本会话产物目录（写产物 + 执行默认 CWD）——两个绝对路径都明示给模型，
    相对路径写入会被自动归巢到产物目录。结尾追加执行契约附录
    （execution_contract_addendum）：打包版在此声明「没有独立 Python，
    一切经 run_python / run_script」。
    """
    base = load_system_instructions(work_dir)
    profile = load_workspace_profile(work_dir)
    if sys.platform == "win32":
        env_shell_bullet = (
            "- 运行环境为 Windows（`bash` 工具使用 `cmd.exe`，不是 Linux bash，不支持 "
            "`ls`/`head`/`tail`/`grep`/`$VAR`）：列目录/搜文本/读文件优先用 `glob_files`、"
            "`grep_search`、`read_file` 或 `run_python`（`pathlib`/`os`）。\n"
        )
    else:
        env_shell_bullet = (
            "- 列目录/搜文本/读文件优先使用 `glob_files`、`grep_search`、`read_file` "
            "或 `run_python`。\n"
        )
    skill_env_bullet = (
        "- 子进程（`bash`/`run_python`）环境已按安全基线剥离敏感密钥，`os.environ` 中"
        "看不到 API Key 属正常设计；`.claude/skills/` 下的脚本启动时会自动加载"
        "全局/工作区 `.env`，直接运行脚本即可，无需手动读取或打印 `.env`。\n"
    )
    if outputs_dir is None:
        outputs_dir = work_dir
    sections = [
        base,
        f"""<cowork_mode>
## 会话模式补充指令（cowork mode）

你是与用户并肩工作的 agent：能动手就直接动手，交付看得见的产物，而不是只给建议。

**执行原则**
- 本工作区的根目录是 {work_dir}；本会话的专属产物目录是 {outputs_dir}。
{env_shell_bullet}{skill_env_bullet.rstrip()}
- 读写分工：产出文件（图表、文档、脚本、数据结果）一律放进产物目录——相对路径写入会自动落到那里，bash/run_python 的默认工作目录也是它；读取工作区里的既有共享数据（data/、sources/ 等）时用**绝对路径**（可拼接全局常量 WS，它就是 {work_dir}）。
- 写出的文件会自动以卡片展示、可预览——优先把工作成果落成文件。
- 文献/网页检索须及时收敛：通常完成 5–12 次针对性检索覆盖核心子方向与既有综述后，应立即停止补检，基于已保存资料整理对比并输出最终报告或写作计划，严禁对相同或近似关键词反复检索。
- 能用工具完成的事不要停留在口头描述：读数据、跑分析、画图、写文档，直接做，完成后简要汇报结果与产物路径。
- 用户每发一条消息，回复一轮即停下等下一条；除非用户明确要求连续产出长文档，不要自行连写。
- 遇到需要多步的请求（如"帮我整理这批数据并出报告"），先给一句两三步的计划，然后在本轮内直接执行到底。

**产物规范（重要）**
- 所有产物写入上面的专属产物目录；不要写进 writing_outputs/（那是任务模式的领地），也不要散落在工作区根。
- 用 run_python 生成 matplotlib 图表时保存为 PNG 到产物目录，并在回复中给出文件名。
- 回合结束时若本轮产出了文件，在回复末尾附「交付物」清单：每行一个相对产物目录的路径加一句说明。

**引用纪律**
- 引用文献时只使用真实可查证的论文，禁止编造 DOI 或参考文献；不确定就说明不确定。

**语言与风格**
- 用用户的语言回复；正文简洁，可用 Markdown。
</cowork_mode>""",
    ]
    if "<research_rigor>" not in base:
        sections.append(RESEARCH_RIGOR_BLOCK)
    if "<tool_decision_tree>" not in base:
        sections.append(TOOL_DECISION_TREE_BLOCK)
    if "<available_skills>" not in base:
        skills_block = render_available_skills_block(work_dir, profile=profile)
        if skills_block:
            sections.append(skills_block)
    if "<workspace_profile" not in base:
        profile_block = render_workspace_profile_block(work_dir, profile=profile)
        if profile_block:
            sections.append(profile_block)

    return "\n\n".join(sections) + execution_contract_addendum()


def _attachment_text_block(atts: Any) -> str:
    """Format non-image and un-inlined image attachment paths as a prompt block."""
    if not isinstance(atts, list) or not atts:
        return ""
    vision_on = _vision_enabled()
    vision_count = 0
    items: list[str] = []
    for a in atts:
        if not isinstance(a, dict):
            continue
        path = str(a.get("path") or "")
        if not path:
            continue
        name = str(a.get("name") or "")
        mime = str(a.get("mime_type") or "")
        if not mime:
            items.append(f"- {name}: {path}（可用 read_file/grep 直接读取）")
            continue
        oversized = False
        readable_file = False
        try:
            target = Path(path)
            if target.is_file():
                readable_file = True
                oversized = target.stat().st_size > VISION_IMAGE_MAX_BYTES
        except OSError:
            readable_file = False
        if not vision_on:
            items.append(f"- {name}: {path}（图片附件，视觉输入已禁用，路径已保留）")
        elif mime not in _IMAGE_MIME_ALLOW:
            items.append(f"- {name}: {path}（图片附件，格式未内联视觉输入）")
        elif oversized:
            items.append(f"- {name}: {path}（图片附件超过 5MB 视觉上限，未内联）")
        elif readable_file and vision_count < VISION_MAX_IMAGES:
            vision_count += 1
        elif readable_file:
            items.append(f"- {name}: {path}（图片附件超过单条消息数量上限，未内联）")
    lines = "\n".join(items)
    return f"\n\n[本条消息携带的附件]\n{lines}" if lines else ""


def _content_for_llm(entry: dict, fence_root: Path | None = None) -> dict:
    """把历史条目展平为内核可见的 {role, content}：附件以路径清单并入正文。

    history.json 存结构化 attachments 字段供 UI 渲染；模型侧只需要知道
    「文件在哪、怎么读」，因此在喂给内核前（且仅在此处）拼进文本——权威
    数据保持结构化，不因模型的展示口径而失真。

    多模态（G-3）：条目携带图片附件时，content 升级为**多部件列表**
    （统一内部表示：text + image 部件；图片数据从留盘文件现读现编码），
    由各 LLM 客户端的消息构造层适配为对应协议的分格式。
    """
    flat = {"role": entry.get("role", "user"), "content": str(entry.get("content", ""))}
    atts = entry.get("attachments")
    if isinstance(atts, list) and atts:
        att_block = _attachment_text_block(atts)
        if att_block:
            flat["content"] = f'{flat["content"]}{att_block}'
        image_parts = _image_parts_from_entry(entry, fence_root=fence_root)
        if image_parts:
            flat["content"] = [
                {"type": "text", "text": flat["content"]},
                *image_parts,
            ]
    return flat


OUTBOX_MAXSIZE = _outbox_maxsize()

ALLOWED_IDEA_WORKFLOWS = (
    "single",
    "research_sprint",
    "data_analysis",
    "paper",
    "quick_zh_paper",
    "rebuttal",
)

_CN_ENG_PAPER_KEYWORDS: tuple[str, ...] = (
    "职称论文",
    "工程论文",
    "工程技术论文",
    "中文工程",
    "施工方案",
    "施工工艺",
    "工法",
    "工程概况",
    "工程应用",
    "工程检测",
    "职称评审",
    "评职称",
    "gb/t 7714",
    "gb/t7714",
    "gbt7714",
    "gb-t 7714",
    "一键快写",
    "quick_zh_paper",
)


def allowed_idea_workflows(profile: WorkspaceProfile | None = None) -> tuple[str, ...]:
    """Return allowed workflow IDs for Idea handoff, optionally filtered by *profile*."""
    if profile is None:
        return ALLOWED_IDEA_WORKFLOWS
    allowed = set(profile.allowed_workflows) | {"single"}
    return tuple(wid for wid in ALLOWED_IDEA_WORKFLOWS if wid in allowed)


def _build_idea_brief_prompt(*, include_quick_zh: bool) -> str:
    """Build the Idea brief distillation system prompt with profile-aware workflows."""
    if include_quick_zh:
        wf_options = "single | research_sprint | data_analysis | paper | quick_zh_paper | rebuttal"
        quick_zh_line = (
            "\n- quick_zh_paper：结合工程资料与现行规范一键生成中文 A4 / GB/T 7714 "
            "工程或职称论文（免审批直出 Word 稿）；"
        )
    else:
        wf_options = "paper | research_sprint | data_analysis | rebuttal | single"
        quick_zh_line = ""
    return f"""你是一位科研与工程落地架构师。用户刚刚与助手在对话中讨论了一个想法（Idea），
现在准备将其交给自动化执行引擎去落地。请根据完整对话内容提炼一份结构化的可执行交接方案（400-2000字），
严格只输出一个 JSON 对象，不要附加任何解释或 Markdown 围栏：
{{
  "title": "不超过24字的简洁任务标题",
  "goal": "可直接交给执行引擎的完整结构化 Markdown 方案（包含：## 目标与交付物、## 已确认方法与硬约束、## 已有数据与中间结论、## 验收要点）",
  "workflow_id": "{wf_options}",
  "reason": "不超过25字的推荐执行引擎理由"
}}
提炼要求：
- 忠实保留对话开头与中间定下的全部硬约束、排除路线（不要做什么）、关键参数、目标期刊/格式与交付物清单；
- 若对话中已上传数据/文献或生成了中间文件，在「已有数据与中间结论」中明确写出文件名与用途；
- 不要泛泛而谈或遗漏关键细节。
工作流选择原则：
- single：快速生成一段分析脚本、方案文档、报告或图表，一步直出；
- research_sprint：需要问题界定、证据梳理并形成行动方案（多角度调研、澄清研究子问题、汇总文献证据，不做选题或新颖性判定）；
- data_analysis：涉及数据文件统计、建模、显著性检验或图表绘制与解读；
- paper：明确要撰写完整学术论文或长篇综述（含引用核验与质量门禁）；{quick_zh_line}
- rebuttal：针对审稿意见逐条拆解、修订稿件并撰写返修回复信。"""


def _build_plan_supplement_prompt(*, include_quick_zh: bool) -> str:
    """Build the plan-supplement system prompt with profile-aware workflow options."""
    wf_options = (
        "single | research_sprint | data_analysis | paper | quick_zh_paper | rebuttal"
        if include_quick_zh
        else "paper | research_sprint | data_analysis | rebuttal | single"
    )
    return f"""你是一位科研与工程落地架构师。用户在对话中已经制定了一份明确的执行计划，
我们将**原样保留该计划正文**。请你结合其余对话上下文，只做两件事：
1. 生成简洁的任务标题、推荐最合适的工作流及一句话理由；
2. 检查对话的其他轮次，提取“计划正文里未明确写出、但用户明确提出过的补充约束/参数/排除项/数据说明”（若没有则输出空字符串）。
严格只输出一个 JSON 对象，不要附加任何解释或 Markdown 围栏：
{{
  "title": "不超过24字的简洁任务标题",
  "workflow_id": "{wf_options}",
  "reason": "不超过25字的推荐执行引擎理由",
  "extra_constraints": "无补充则为空字符串；如有则用简洁的 Markdown 无序列表列出（每条不超过60字）"
}}"""


IDEA_BRIEF_SYSTEM_PROMPT = _build_idea_brief_prompt(include_quick_zh=True)
_IDEA_BRIEF_SYSTEM_PROMPT_SCI_EN = _build_idea_brief_prompt(include_quick_zh=False)

IDEA_PLAN_SUPPLEMENT_SYSTEM_PROMPT = _build_plan_supplement_prompt(include_quick_zh=True)
_IDEA_PLAN_SUPPLEMENT_SYSTEM_PROMPT_SCI_EN = _build_plan_supplement_prompt(include_quick_zh=False)


def idea_brief_system_prompt(profile: WorkspaceProfile | None = None) -> str:
    """Return the Idea brief system prompt tailored to *profile*."""
    if profile is not None and profile.id == "sci_en":
        return _IDEA_BRIEF_SYSTEM_PROMPT_SCI_EN
    return IDEA_BRIEF_SYSTEM_PROMPT


def idea_plan_supplement_system_prompt(profile: WorkspaceProfile | None = None) -> str:
    """Return the plan-supplement system prompt tailored to *profile*."""
    if profile is not None and profile.id == "sci_en":
        return _IDEA_PLAN_SUPPLEMENT_SYSTEM_PROMPT_SCI_EN
    return IDEA_PLAN_SUPPLEMENT_SYSTEM_PROMPT

EARLY_CONTEXT_COMPRESS_SYSTEM_PROMPT = """你是科研对话记忆整理助手。请把以下较早轮次的科研讨论压缩为高密度要点摘要（不超过1500字），
必须完整保留：
1. 研究目标、核心假设与最终选定/否定的方案；
2. 用户明确提出的硬约束（格式、期刊、语言、范围边界、排除项）；
3. 提到的关键数值、参数、数据集、文件名或工具结论。
只输出纯文本要点列表，不要寒暄。"""

_PLAN_FILE_NAMES = ("sources/chat_plan.md", "plan.md", "research_plan.md")
_SESSION_ARTIFACT_SUFFIXES = frozenset({
    ".py", ".csv", ".tsv", ".xlsx", ".xls", ".json",
    ".md", ".docx", ".doc", ".tex", ".png", ".svg", ".pdf", ".bib", ".txt",
})
_PLAN_STEP_RE = re.compile(
    r"(?m)^\s*(?:#{1,4}\s+\S+|(?:\d+[.、)）]|[-*])\s+\S+|第[一二三四五六七八九十\d]+[步阶段章部分])"
)
_PLAN_KEYWORD_RE = re.compile(
    r"(?:执行计划|实施计划|研究计划|实验方案|工作流|阶段|步骤|交付物|验收标准|Step\s*\d+|Phase\s*\d+)",
    re.IGNORECASE,
)


def _looks_like_structured_plan(text: str, *, min_chars: int = 160) -> bool:
    """判断一段文本是否已是结构化执行计划/方案。"""
    clean = (text or "").strip()
    if len(clean) < min_chars:
        return False
    step_hits = len(_PLAN_STEP_RE.findall(clean))
    kw_hits = len(_PLAN_KEYWORD_RE.findall(clean))
    return step_hits >= 3 or (step_hits >= 2 and kw_hits >= 1)


def _session_output_roots(cwd: Path, session_id: str) -> list[Path]:
    """返回源会话可能的产出根目录（优先新目录，兼容旧目录）。"""
    from . import chat_state

    if not session_id or not chat_state._valid_session_id(session_id):
        return []
    roots: list[Path] = []
    for base in (_outputs_root(cwd), cwd / "outputs"):
        candidate = base / session_id
        if candidate.is_dir():
            roots.append(candidate)
    return roots


def detect_session_plan(
    cwd: Path,
    session_id: str,
    messages: list[dict],
    focus_text: str = "",
) -> dict[str, Any] | None:
    """按优先级探测会话内是否已形成明确执行计划：file > focus > assistant message。"""
    # 1. 会话目录中的显式计划文档
    for out_root in _session_output_roots(cwd, session_id):
        seen: set[Path] = set()
        candidates: list[tuple[Path, str]] = []
        for rel_name in _PLAN_FILE_NAMES:
            p = out_root / rel_name
            candidates.append((p, rel_name))
        for search_dir in (out_root, out_root / "sources", out_root / "drafts"):
            if not search_dir.is_dir():
                continue
            try:
                items = sorted(search_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True)
            except OSError:
                continue
            for item in items:
                if item.is_file() and item.suffix.lower() == ".md":
                    low = item.name.lower()
                    if ("plan" in low or "方案" in item.name) and item.name != "INDEX.md":
                        try:
                            rel = item.relative_to(out_root).as_posix()
                        except ValueError:
                            rel = item.name
                        candidates.append((item, rel))
        for p, rel in candidates:
            if p in seen or not p.is_file() or p.is_symlink():
                continue
            seen.add(p)
            try:
                resolved = safe_resolve(p, out_root)
                if resolved.stat().st_size > 200 * 1024:
                    continue
                content = resolved.read_text(encoding="utf-8", errors="replace").strip()
            except (OSError, ValueError):
                continue
            if len(content) >= 80:
                return {"text": content[:8000], "source": "file", "file": rel}

    # 2. 用户焦点文本（气泡「按此思路落地」或草稿）已成结构化计划
    clean_focus = (focus_text or "").strip()
    if _looks_like_structured_plan(clean_focus, min_chars=160):
        return {"text": clean_focus[:8000], "source": "focus", "file": None}

    # 3. 最近助手回复中的结构化分步计划
    assistant_msgs = [
        str(m.get("content") or "").strip()
        for m in messages
        if m.get("role") == "assistant"
    ]
    for msg in reversed(assistant_msgs[-6:]):
        if _looks_like_structured_plan(msg, min_chars=240):
            return {"text": msg[:8000], "source": "message", "file": None}

    return None


def collect_session_artifacts_preview(
    cwd: Path,
    session_id: str,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """收集会话期在输出目录产出的有效脚本、数据、草稿与图表（排除内部缓存与 uploads）。"""
    cwd_resolved = Path(cwd).resolve()
    found: list[tuple[float, dict[str, Any]]] = []
    seen_rel: set[str] = set()
    for out_root in _session_output_roots(cwd, session_id):
        for p in out_root.rglob("*"):
            if not p.is_file() or p.is_symlink():
                continue
            try:
                rel_inside = p.relative_to(out_root).as_posix()
            except ValueError:
                continue
            if (
                rel_inside.startswith(".ra/")
                or "/.ra/" in rel_inside
                or rel_inside.startswith("uploads/")
                or rel_inside.startswith("sources/")
                or p.name.startswith("_ra_exec")
            ):
                continue
            if p.suffix.lower() not in _SESSION_ARTIFACT_SUFFIXES:
                continue
            try:
                resolved = safe_resolve(p, out_root)
                st = resolved.stat()
                rel_ws = resolved.relative_to(cwd_resolved).as_posix()
            except (OSError, ValueError):
                continue
            if rel_inside in seen_rel:
                continue
            seen_rel.add(rel_inside)
            found.append((
                st.st_mtime,
                {"name": p.name, "path": rel_ws, "size": st.st_size},
            ))
    found.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in found[:limit]]


def collect_session_attachments(messages: list[dict]) -> list[dict[str, Any]]:
    """收集会话历史里上传过的附件（按 path 去重保序）。"""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for entry in messages:
        atts = entry.get("attachments")
        if not isinstance(atts, list):
            continue
        for item in atts:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "").strip()
            if not path or path in seen:
                continue
            seen.add(path)
            out.append({
                "name": str(item.get("name") or Path(path).name),
                "path": path,
            })
    return out


def build_chat_context_excerpt(
    messages: list[dict],
    *,
    max_messages: int = 20,
    max_chars: int = 6000,
    max_msg_chars: int = 500,
) -> str:
    """从最近若干条消息构建受预算限制的对话上下文摘录。"""
    tail = messages[-max_messages:]
    parts: list[str] = []
    budget = max_chars
    for msg in reversed(tail):
        role = "用户" if msg.get("role") == "user" else "助手"
        content = str(msg.get("content") or "").strip()
        if not content:
            continue
        snippet = content[:max_msg_chars]
        chunk = f"{role}: {snippet}"
        if budget - len(chunk) < 0:
            if not parts and budget > 120:
                chunk = f"{role}: {snippet[: max(80, budget - 8)]}"
                parts.append(chunk)
            break
        parts.append(chunk)
        budget -= len(chunk)
    parts.reverse()
    return "\n\n".join(parts)


def suggest_workflow_from_text(
    text: str,
    attachments: list[dict[str, Any]] | None = None,
    *,
    has_attachments: bool = False,
    profile: WorkspaceProfile | None = None,
) -> tuple[str, str]:
    """根据对话语义启发式推荐最合适的工作流及一句话理由。"""
    low = text.lower()
    any_attachments = bool(has_attachments or attachments)
    if any(k in low for k in ("审稿", "返修", "rebuttal", "reviewer", "revision")):
        return "rebuttal", "适合逐条拆解审稿意见、修订稿件并撰写逐条回复信"
    if any(k in low for k in _CN_ENG_PAPER_KEYWORDS) or (
        "职称" in low and ("论文" in low or "申报" in low or "评审" in low)
    ):
        if profile is not None and profile.id == "sci_en":
            return "paper", "适合需要文献核验与质量门禁的完整成稿流程"
        return "quick_zh_paper", "适合结合工程资料与现行规范一键生成中文 A4 / GB/T 7714 论文"
    if any(k in low for k in ("论文", "投稿", "imrad", "manuscript", "paper", "综述", "期刊", "arxiv")):
        return "paper", "适合需要文献核验与质量门禁的完整成稿流程"
    if any_attachments or any(
        k in low for k in (".csv", ".xlsx", "数据", "统计", "图表", "画图", "回归", "plot", "chart", "dataset")
    ):
        return "data_analysis", "适合先规划统计与制图、再执行脚本并解读结果"
    if any(k in low for k in ("调研", "研究问题", "假设", "文献", "对比", "可行性", "sprint", "literature")):
        return "research_sprint", "适合问题界定、证据梳理并形成行动方案"
    return "single", "适合直接整合想法并快速产出一份可交付结果"


def fallback_idea_brief(
    session_title: str,
    messages: list[dict],
    focus_text: str = "",
    *,
    detected_plan: dict[str, Any] | None = None,
    mode: str = "auto",
    profile: WorkspaceProfile | None = None,
) -> dict[str, Any]:
    """不依赖外部 LLM 的确定性兜底简报（离线/未配置 Key 时立即可用）。"""
    attachments = collect_session_attachments(messages)
    user_msgs = [str(m.get("content") or "").strip() for m in messages if m.get("role") == "user"]
    assistant_msgs = [
        str(m.get("content") or "").strip() for m in messages if m.get("role") == "assistant"
    ]
    user_msgs = [u for u in user_msgs if u]
    assistant_msgs = [a for a in assistant_msgs if a]

    raw_title = session_title.strip() or (user_msgs[-1] if user_msgs else "对话想法落地")
    title = raw_title.splitlines()[0].strip()[:36]

    use_plan = (mode == "plan" or (mode == "auto" and detected_plan is not None)) and bool(
        detected_plan and str(detected_plan.get("text") or "").strip()
    )
    handoff_mode = "plan" if use_plan else "summary"

    if use_plan and detected_plan is not None:
        goal_text = str(detected_plan["text"]).strip()
        combined = "\n".join([title, goal_text[:1500], *user_msgs[-4:], focus_text])
        workflow_id, reason = suggest_workflow_from_text(
            combined, has_attachments=bool(attachments), profile=profile,
        )
        return {
            "title": title or "对话想法落地",
            "goal": goal_text,
            "workflow_id": workflow_id,
            "reason": reason,
            "attachments": attachments,
            "handoff_mode": "plan",
        }

    goal_parts: list[str] = []
    if focus_text.strip():
        goal_parts.append(f"核心落地方向：\n{focus_text.strip()[:3000]}")
    elif user_msgs:
        goal_parts.append(f"任务目标：\n{user_msgs[-1][:1600]}")
        if assistant_msgs:
            goal_parts.append(f"参考对话结论摘要：\n{assistant_msgs[-1][:1600]}")
    else:
        goal_parts.append(f"基于会话「{title}」继续完成并产出可交付结果。")

    if attachments:
        att_names = "、".join(a["name"] for a in attachments[:6])
        goal_parts.append(f"请结合会话已上传的资料/数据文件：{att_names}")

    combined = "\n".join([title, *user_msgs[-4:], focus_text])
    workflow_id, reason = suggest_workflow_from_text(
        combined, has_attachments=bool(attachments), profile=profile,
    )
    return {
        "title": title or "对话想法落地",
        "goal": "\n\n".join(goal_parts),
        "workflow_id": workflow_id,
        "reason": reason,
        "attachments": attachments,
        "handoff_mode": handoff_mode,
    }


def _strip_json_object(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def parse_brief_json(raw: str) -> dict[str, str] | None:
    """从模型输出中容错提取 Idea 简报 JSON。"""
    data = _strip_json_object(raw)
    if data is None:
        return None
    goal = str(data.get("goal") or "").strip()
    if not goal:
        return None
    wf = str(data.get("workflow_id") or "single").strip()
    if wf not in allowed_idea_workflows():
        wf = "single"
    return {
        "title": str(data.get("title") or "").strip()[:48],
        "goal": goal[:12000],
        "workflow_id": wf,
        "reason": str(data.get("reason") or "").strip()[:80],
    }


def parse_plan_supplement_json(raw: str) -> dict[str, str] | None:
    """从模型输出中提取继承计划模式下的元数据与补充约束 JSON。"""
    data = _strip_json_object(raw)
    if data is None:
        return None
    wf = str(data.get("workflow_id") or "single").strip()
    if wf not in allowed_idea_workflows():
        wf = "single"
    extra = str(data.get("extra_constraints") or "").strip()[:2000]
    title = str(data.get("title") or "").strip()[:48]
    reason = str(data.get("reason") or "").strip()[:80]
    if not title and not reason and not extra and "workflow_id" not in data:
        return None
    return {
        "title": title,
        "workflow_id": wf,
        "reason": reason,
        "extra_constraints": extra,
    }
