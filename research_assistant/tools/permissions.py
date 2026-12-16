"""Permission policy — a built-in PRE_TOOL_USE hook that denies dangerous ops.

Modes (env ``RA_PERMISSION_MODE``):
    off              no checking
    deny_dangerous   block catastrophic commands only (default); normal work
                     (writing files, running python in the workspace) is
                     unaffected.

The policy targets irreversible / system-wide damage — not sandboxing.
True isolation is a separate concern (see docs/plans §8 deferred items).

检查面（P1-1 修订）
------------------
黑名单只对**可执行面**生效，不对所有工具一律套用：

* ``bash`` / ``run_python`` —— 匹配 ``command`` / ``code``，这是策略的主战场；
* **未知工具名**（即 MCP 等声明式扩展）—— 拼接全部字符串参数后匹配。扩展是
  外部能力，名字不在本模块已知清单里，默认按「可执行」对待（此前它们被
  ``_EXEC_TOOLS`` 白名单直接跳过，等于完全没有检查）；
* **已知的非执行工具**（``write_file`` / ``edit_file`` / ``apply_patch`` /
  ``verify_citations`` / ``record_research_*`` / 三个只读工具）—— 不匹配。
  对文件内容跑 shell 黑名单会误伤：一篇讲 shell 的论文正文里出现
  ``rm -rf /`` 不该被拦；记台账写库更与命令无关。这些工具的路径安全由
  工作区围栏（``core.safe_resolve``）负责，那是正确的归属层。

注：钩子本身对**每个**工具调用都会触发（agent.py:918 的 PRE_TOOL_USE），
扩展从未被"绕过钩子"——是旧实现的白名单让策略主动跳过了它们。
"""

from __future__ import annotations

import ast
import base64
import fnmatch
import os
import posixpath
import re
import shlex
from collections.abc import Iterator, Mapping
from pathlib import Path
from urllib.parse import urlsplit

from ..kernel.events import AgentEvent, HookVerdict

# Patterns matched against the *executable* surface of a tool call.
# Deliberately narrow: they must never fire on legitimate research/writing
# workloads.
#
# 编写约束（P1-1 修订，逐条都是实测过的绕过点）：
# 1. **不要在盘符/目录后锚结尾**（``$``）。旧的 ``[a-zA-Z]:\\\s*$`` 只挡得住
#    ``del /s /q C:\``，跟任何子目录即失配——``del /s /q C:\Users\Alice``
#    因此全放行。
# 2. **系统目录只拦顶层本身**，不拦其下的深路径。``rm -rf /var`` 是灾难，
#    但 macOS 上 ``rm -rf /var/folders/...`` 是日常清理，误伤代价同样高。
# 3. Windows 的用户/系统目录``任意深度``都拦：``del /s /q`` 递归强删用户
#    数据本身就是策略要挡的那类不可逆操作。
_DANGEROUS_PATTERNS: tuple[str, ...] = (
    # ---- *nix 文件系统毁灭 --------------------------------------------
    # rm -rf 裸根 / 根目录通配（--no-preserve-root 等变体一并覆盖）
    r"rm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)(?:\s+--[a-z-]+)*\s+/(?:\s|$|\*)",
    # rm -rf 家目录（~ 与 $HOME 的多种写法）
    r"rm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)(?:\s+--[a-z-]+)*\s+"
    r"(?:~|\$HOME|\$\{HOME\}|\$\{?HOME\}?)(?:\s|/|$)",
    # rm -rf 系统目录（任意深度）：这些路径归系统所有，删其下任何东西都
    # 是破坏。用 `/` 续接，故 `rm -rf /etc/nginx` 一并拦下。
    r"rm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)(?:\s+--[a-z-]+)*\s+"
    r"/(?:etc|usr|bin|sbin|lib|lib64|boot|dev|proc|sys|root|run|media|mnt"
    r"|opt|srv)(?:\s|/|$)",
    # /home 与 /var **只拦顶层及下一层**：工作区常位于 /home/<user>/...，
    # macOS 的 /var/folders/... 更是日常清理目标——更深路径必须放行。
    #   rm -rf /home            → 拦（顶层）
    #   rm -rf /home/alice      → 拦（用户主目录）
    #   rm -rf /home/a/p/build  → 放行（用户自己的构建产物）
    # 量词必须是 ?（最多一层），不能是 *：否则深路径会被一并拦下。
    r"rm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)(?:\s+--[a-z-]+)*\s+"
    r"/(?:home|var)(?:/[^/\s]+/?)?(?:\s|$)",
    r"mkfs(\.\w+)?\s",
    r"dd\s+if=\S*\s+of=/dev/(sd|nvme|hd|disk|mmcblk|vd)",
    r">\s*/dev/(sd|nvme|hd|disk|mmcblk|vd)",
    r"chmod\s+(-R|--recursive)\s+[0-7]*777\s+/(?:\s|$)",
    r"chown\s+(-R|--recursive)\s+\S+\s+/(?:\s|$)",
    # fork bomb
    r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",
    # ---- Windows 破坏性命令 -------------------------------------------
    # 开关与路径的**先后顺序不固定**（`del /s /q C:\` 与 `del C:\ /s /q`
    # 等价），因此用前瞻断言判定开关、再向后扫路径——早先按「开关在前」
    # 写死的顺序假设漏掉了 `Remove-Item -Path X -Recurse -Force` 这类写法。
    # 裸盘符：del /s /q C:\  （旧规则在此处锚了 $，跟子目录即失效）
    r"\b(?:del|erase|rd|rmdir)\s+(?=[^\n]*/[sq]\b)[^\n]*[a-zA-Z]:[\\/]?(?:\s|$|['\"])",
    # 递归强删系统/用户目录，任意深度（裸盘符规则管不到的一律在此拦下）
    r"\b(?:del|erase|rd|rmdir)\s+(?=[^\n]*/[sq]\b)[^\n]*[a-zA-Z]:[\\/]"
    r"(?:Windows|Users|Program Files|ProgramData|Documents and Settings)"
    r"(?:[\\/\'\"\s]|$)",
    r"\bformat\s+[a-zA-Z]:",
    r"\bcipher\s+/w:",
    r"\bvssadmin\s+delete\s+shadows",
    r"\bbcdedit\s+/set\s+.*recoveryenabled\s+no",
    r"\btakeown\s+/f\s+\S*\s+/r",
    r"\bicacls\s+.*/grant\s+.*Everyone\s*:\s*F",
    r"\brobocopy\s+.*/MIR",
    r"\bdiskpart\b",
    r"\breg\s+delete\s+HK(LM|CR|CU|U|UY)\b",
    r"\bshutdown\s+(/r|/s|-r|-s)\b",
    # 同样用前瞻解耦顺序：只要出现 -Recurse，路径在前后任一位置都算
    r"\b(?:Remove-Item|ri|del|erase|rd|rmdir)\s+(?=[^\n]*-Recurse\b)[^\n]*[A-Za-z]:[\\/]?(?:\s|$|['\"])",
    r"\b(?:Remove-Item|ri|del|erase|rd|rmdir)\s+(?=[^\n]*-Recurse\b)[^\n]*[A-Za-z]:[\\/]"
    r"(?:Windows|Users|Program Files|ProgramData|Documents and Settings)(?:[\\/\'\"\s]|$)",
    # ---- 远程代码执行 --------------------------------------------------
    r"curl\s+[^\|]*\|\s*(sudo\s+)?(ba|z|da|k)?sh\b",
    r"wget\s+[^\|]*\|\s*(sudo\s+)?(ba|z|da|k)?sh\b",
    r"curl\s+[^\|]*\|\s*(sudo\s+)?python[0-9.]*",
    r"wget\s+[^\|]*\|\s*(sudo\s+)?python[0-9.]*",
)

_DANGEROUS_RES: tuple[re.Pattern, ...] = tuple(
    re.compile(p, re.IGNORECASE) for p in _DANGEROUS_PATTERNS
)

CANONICAL_PERMISSION_MODES: tuple[str, ...] = ("supervised", "auto", "unattended")
VALID_PERMISSION_MODES: tuple[str, ...] = (
    "supervised",
    "auto",
    "unattended",
    "deny_dangerous",
    "off",
)

#: L0 只读工具：在审慎审批（supervised）模式下也直接放行，无需人工确认。
_L0_READ_ONLY_TOOLS = frozenset({
    "read_file",
    "read_document",
    "glob_files",
    "grep_search",
    "academic_search",
    "verify_citations",
    "recall_memory",
    "search_project_sources",
    "lookup_standard_clause",
})


def normalize_permission_mode(
    mode: str | None,
    *,
    approval_mode: str | None = None,
) -> str:
    """将权限模式字符串归一化为 ``supervised | auto | unattended | off``。"""
    raw = (mode or "").strip().lower()
    if raw in {"supervised", "auto", "unattended", "off"}:
        return raw
    if raw in {"", "deny_dangerous"}:
        appr = (approval_mode or "").strip().lower()
        return "supervised" if appr == "interactive" else "auto"
    return "auto"


def resolve_permission_mode(
    override: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """解析当前有效权限模式（优先 *override*，否则读环境变量）。"""
    if override is not None:
        raw = override.strip().lower()
        if raw in VALID_PERMISSION_MODES:
            return normalize_permission_mode(raw)
    source = os.environ if env is None else env
    return normalize_permission_mode(
        source.get("RA_PERMISSION_MODE"),
        approval_mode=source.get("RA_APPROVAL_MODE"),
    )


def effective_ui_permission_mode(
    override: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """返回供前端 UI 消费的 3 档标准模式（``off`` 映射为 ``unattended``）。"""
    mode = resolve_permission_mode(override=override, env=env)
    return "unattended" if mode == "off" else mode


#: High-risk Python code patterns in ``run_python``: not hard-blocked, but
#: routed to the run's approver via ``HookVerdict(allowed=True, ask=True)`` in ``auto`` mode.
_PYTHON_RMTREE_FALLBACK_RE = re.compile(r"\bshutil\.rmtree\s*\(")
_PYTHON_DELETE_OUTSIDE_FALLBACK_RE = re.compile(
    r"(?:\bos\.(?:remove|unlink)\s*\([^)]*(?:\.\.|~|['\"](?:/|[a-zA-Z]:[\\/]))"
    r"|Path\s*\([^)]*(?:\.\.|~|['\"](?:/|[a-zA-Z]:[\\/]))[^)]*\)\s*\.unlink\s*\()"
)
_OUTSIDE_LITERAL_RE = re.compile(r"(?:^\s*(?:/|[a-zA-Z]:[\\/]|~)|(?:^|[\\/])\.\.(?:[\\/]|$))")


def _is_strictly_inside_work_dir(raw_path: str, work_dir: Path | str) -> bool:
    """判断 *raw_path* 解析后是否严格位于 *work_dir* 内部（不能是工作区根目录本身）。"""
    text = (raw_path or "").strip()
    if not text:
        return False
    try:
        work_root = Path(work_dir).resolve()
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            candidate = work_root / candidate
        resolved = candidate.resolve()
        return resolved != work_root and resolved.is_relative_to(work_root)
    except (OSError, ValueError, RuntimeError):
        return False


def _is_outside_delete_target(raw_path: str, work_dir: Path | str | None) -> bool:
    """判断删除目标是否属于工作区外高危路径。"""
    text = (raw_path or "").strip()
    if not text:
        return False
    if work_dir is not None:
        return not _is_strictly_inside_work_dir(text, work_dir)
    return bool(_OUTSIDE_LITERAL_RE.search(text))


def _check_python_high_risk(
    code: str,
    *,
    work_dir: Path | str | None = None,
) -> str | None:
    """Return a human-readable L2 risk label if *code* deletes outside workspace."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        if _PYTHON_RMTREE_FALLBACK_RE.search(code):
            return "recursive directory deletion (shutil.rmtree)"
        if _PYTHON_DELETE_OUTSIDE_FALLBACK_RE.search(code):
            return "file deletion outside workspace (os.remove/unlink)"
        return None

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        # 1. shutil.rmtree(path, ...)
        is_rmtree = (
            isinstance(func, ast.Attribute)
            and func.attr == "rmtree"
            and isinstance(func.value, ast.Name)
            and func.value.id == "shutil"
        ) or (isinstance(func, ast.Name) and func.id == "rmtree")
        if is_rmtree:
            target = _eval_static_str(node.args[0]) if node.args else None
            if target is not None and work_dir is not None and _is_strictly_inside_work_dir(target, work_dir):
                continue
            return "recursive directory deletion (shutil.rmtree)"

        # 2. os.remove(path) / os.unlink(path)
        if (
            isinstance(func, ast.Attribute)
            and func.attr in {"remove", "unlink"}
            and isinstance(func.value, ast.Name)
            and func.value.id == "os"
        ):
            path_node: ast.AST | None = node.args[0] if node.args else None
            if path_node is None:
                for kw in node.keywords:
                    if kw.arg == "path":
                        path_node = kw.value
                        break
            if path_node is not None:
                target = _eval_static_str(path_node)
                if target is None or _is_outside_delete_target(target, work_dir):
                    return "file deletion outside workspace (os.remove/unlink)"

        # 3. Path(path).unlink(...)
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "unlink"
            and isinstance(func.value, ast.Call)
        ):
            inner = func.value
            inner_is_path = (
                (isinstance(inner.func, ast.Name) and inner.func.id == "Path")
                or (isinstance(inner.func, ast.Attribute) and inner.func.attr == "Path")
            )
            if inner_is_path and inner.args:
                target = _eval_static_str(inner.args[0])
                if target is not None and _is_outside_delete_target(target, work_dir):
                    return "file deletion outside workspace (os.remove/unlink)"
    return None

#: 明确只读的工具：既无副作用，也不需要跑命令黑名单。
_READ_ONLY_TOOLS = frozenset({"read_file", "read_document", "glob_files", "grep_search"})

#: 已知的非执行工具：路径安全归工作区围栏，内容不该被 shell 黑名单误伤。
#: （write_file / edit_file / apply_patch 写的是文件内容；
#:   verify_citations 走网络；search_project_sources / lookup_standard_clause 读库。）
_KNOWN_NON_EXEC_TOOLS = frozenset({
    "write_file", "edit_file", "apply_patch", "academic_search", "verify_citations", "browser",
    "save_memory", "recall_memory", "forget_memory",
    "search_project_sources", "lookup_standard_clause",
})

#: 直接携带可执行载荷的内建工具 → 取对应的参数键。
_EXEC_ARG_KEYS = {
    "bash": ("command",),
    "run_python": ("code",),
}


#: 递归强删（rm -r/-R 且 -f）可命中的系统根：拦其本身及以下任意深度。
_RM_SYSTEM_ROOTS = (
    "/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/boot", "/dev",
    "/proc", "/sys", "/root", "/run", "/media", "/mnt", "/opt", "/srv",
)
#: 按 shell 命令分隔符切段：只在同一段内判定 rm 的参数集合。
_SHELL_SEGMENT_RE = re.compile(r"&&|\|\||[;&|\r\n]")
#: 环境变量前缀赋值（如 ``FOO=bar rm -rf /``）。
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*")
#: ``sudo`` 中需要紧跟一个参数值的选项。
_SUDO_VALUE_OPTS = frozenset({
    "-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-T", "-U",
    "--user", "--group", "--close-from", "--chdir", "--host",
    "--prompt", "--role", "--type", "--command-timeout", "--other-user",
})
#: ``env`` 中需要紧跟一个参数值的选项。
_ENV_VALUE_OPTS = frozenset({"-u", "-C", "-S", "--unset", "--chdir", "--split-string"})


def _strip_rm_wrappers(tokens: list[str]) -> list[str]:
    """剥掉命令段首部的 sudo / env / command / nohup / VAR=val 包装。"""
    while tokens:
        head = tokens[0]
        lower = head.lower()
        if _ENV_ASSIGN_RE.match(head):
            tokens.pop(0)
            continue
        if lower == "nohup":
            tokens.pop(0)
            continue
        if lower == "command":
            tokens.pop(0)
            while tokens and tokens[0] in ("-p", "--"):
                tok = tokens.pop(0)
                if tok == "--":
                    break
            continue
        if lower == "env":
            tokens.pop(0)
            while tokens:
                opt = tokens[0]
                if opt == "--":
                    tokens.pop(0)
                    break
                if opt in _ENV_VALUE_OPTS:
                    tokens.pop(0)
                    if tokens:
                        tokens.pop(0)
                    continue
                if opt.startswith("-") and len(opt) > 1:
                    tokens.pop(0)
                    continue
                if _ENV_ASSIGN_RE.match(opt):
                    tokens.pop(0)
                    continue
                break
            continue
        if lower == "sudo":
            tokens.pop(0)
            while tokens:
                opt = tokens[0]
                if opt == "--":
                    tokens.pop(0)
                    break
                if opt in _SUDO_VALUE_OPTS:
                    tokens.pop(0)
                    if tokens:
                        tokens.pop(0)
                    continue
                if opt.startswith("-") and len(opt) > 1:
                    tokens.pop(0)
                    continue
                break
            continue
        break
    return tokens


def _is_dangerous_rm_target(target: str) -> bool:
    """``rm -rf`` 的目标是否属于不可逆破坏面（根/家目录/系统目录）。"""
    t = target.strip().strip("'\"")
    if not t:
        return False
    lowered = t.lower()
    if lowered in ("/", "/*", "~", "~/", "~/*", "$home", "${home}"):
        return True
    if lowered.startswith("~/") or lowered.startswith("$home") or lowered.startswith("${home}"):
        return True
    if not t.startswith("/"):
        return False
    t = t.rstrip("/*") or "/"
    # Collapse leading multiple slashes so posixpath.normpath('//etc') -> '/etc'.
    t = posixpath.normpath(re.sub(r"^/+", "/", t))
    if t == "/":
        return True
    for root in _RM_SYSTEM_ROOTS:
        if t == root or t.startswith(root + "/"):
            return True
    # /home 与 /var 只拦顶层及下一层（深层可能是用户自己的构建产物/缓存）。
    parts = t.split("/")
    return len(parts) <= 3 and parts[1] in ("home", "var")


def _dangerous_rm(text: str) -> bool:
    """按 **token 集合** 判定 ``rm`` 的递归强删，而不是依赖标志同 token。

    旧正则要求 ``r`` 与 ``f`` 出现在同一个 ``-rf`` 里，``rm -r -f /``、
    ``rm --recursive --force /`` 因此漏网。这里逐段解析命令词与参数：
    只要同时出现 recursive（``-r/-R/--recursive``）与 force
    （``-f/--force``），且目标落在破坏面内，即视为危险。
    """
    for segment in _SHELL_SEGMENT_RE.split(text):
        if "rm" not in segment.lower():
            continue
        s = segment.strip()
        while True:
            if s.startswith("$(") and s.endswith(")"):
                s = s[2:-1].strip()
            elif s.startswith("(") and s.endswith(")"):
                s = s[1:-1].strip()
            elif s.startswith("$("):
                s = s[2:].strip()
            elif s.startswith("("):
                s = s[1:].strip()
            else:
                break
        try:
            tokens = shlex.split(s, posix=True)
        except ValueError:
            tokens = s.split()
        tokens = _strip_rm_wrappers(tokens)
        if not tokens or os.path.basename(tokens[0]).lower() != "rm":
            continue
        recursive = force = False
        end_of_opts = False
        targets: list[str] = []
        for tok in tokens[1:]:
            if not end_of_opts:
                if tok == "--":
                    end_of_opts = True
                    continue
                if tok.startswith("--"):
                    name = tok[2:].split("=", 1)[0].lower()
                    if name in ("recursive", "dir"):
                        recursive = True
                    elif name == "force":
                        force = True
                    continue
                if tok.startswith("-") and len(tok) > 1:
                    flags = tok[1:]
                    if "r" in flags or "R" in flags:
                        recursive = True
                    if "f" in flags:
                        force = True
                    continue
            targets.append(tok)
        if recursive and force and any(_is_dangerous_rm_target(t) for t in targets):
            return True
    return False


def _iter_strings(value: object) -> Iterator[str]:
    """递归取出 dict/list 中所有字符串（MCP 参数常有多层嵌套）。"""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _iter_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_strings(item)


def _scan_text(tool_name: str, arguments: dict) -> str:
    """取出待匹配的文本；返回空串表示该工具不在检查面内。

    - bash / run_python：取 command / code；
    - 只读与已知非执行工具：不检查（返回空串）；
    - **其余一律视为可执行面**（MCP 扩展等未知工具）：递归拼接全部字符串
      参数。这是 P1-1 的关键扩围——旧实现用白名单把未知工具完全排除在外，
      接入 MCP 服务器后任意远端工具调用都不受任何拦截。
    """
    keys = _EXEC_ARG_KEYS.get(tool_name)
    if keys is not None:
        for key in keys:
            value = arguments.get(key)
            if isinstance(value, str):
                return value
        return ""
    if tool_name in _READ_ONLY_TOOLS or tool_name in _KNOWN_NON_EXEC_TOOLS:
        return ""
    return "\n".join(s for s in _iter_strings(arguments) if s)


#: Allowed non-secret dotenv template filenames.
_DOTENV_SAFE_TEMPLATES = frozenset({
    ".env.example",
    ".env.sample",
    ".env.template",
})

#: Private-key / keystore extensions denied across all file tools.
_SENSITIVE_KEY_SUFFIXES = frozenset({
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".ppk",
    ".jks",
    ".keystore",
})

#: Exact credential / private-key filenames denied across all file tools.
_SENSITIVE_EXACT_NAMES = frozenset({
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "id_ed25519_sk",
    "id_ecdsa_sk",
    ".netrc",
    "_netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
})

#: Private-key name prefixes (allowing public ``*.pub`` variants outside ``.ssh``).
_SENSITIVE_KEY_PREFIXES = (
    "id_rsa.",
    "id_dsa.",
    "id_ecdsa.",
    "id_ed25519.",
    "id_ed25519_sk.",
    "id_ecdsa_sk.",
)

#: Credential directories denied regardless of child filename.
_SENSITIVE_DIR_NAMES = frozenset({".ssh", ".gnupg", ".aws", ".kube"})

#: Benign filenames used to distinguish generic globs (``*``, ``.*``) from targeted ``.env`` wildcards (``.en?``).
_GLOB_DECOY_NAMES = ("normal.txt", ".gitignore", ".foo", ".editorconfig", "abcd")


def _clean_path_str(path: str | os.PathLike[str]) -> str:
    text = str(path).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        text = text[1:-1].strip()
    return text.replace("\\", "/")


def is_sensitive_credential_path(path: str | os.PathLike[str]) -> bool:
    """Return True if *path* targets ``.env`` secrets, private keys, or credential stores.

    Safe templates (``.env.example``, ``.env.sample``, ``.env.template``) are allowed
    unless located inside a sensitive credential directory such as ``.ssh``.
    """
    norm = _clean_path_str(path)
    if not norm:
        return False
    parts = [seg for seg in norm.split("/") if seg and seg != "."]
    if not parts:
        return False
    for seg in parts:
        raw_low = seg.strip().lower()
        trimmed_low = raw_low.rstrip(" .")
        if not raw_low:
            continue
        if trimmed_low in _SENSITIVE_DIR_NAMES or raw_low in _SENSITIVE_DIR_NAMES:
            return True
        if raw_low in _DOTENV_SAFE_TEMPLATES:
            continue
        if trimmed_low == ".env" or raw_low.startswith(".env") or trimmed_low.endswith(".env"):
            return True
        if trimmed_low in _SENSITIVE_EXACT_NAMES or raw_low in _SENSITIVE_EXACT_NAMES:
            return True
        if any(trimmed_low.startswith(prefix) for prefix in _SENSITIVE_KEY_PREFIXES) and not trimmed_low.endswith(".pub"):
            return True
        if any(trimmed_low.endswith(ext) for ext in _SENSITIVE_KEY_SUFFIXES):
            return True
    return False


def is_sensitive_credential_glob(pattern: str) -> bool:
    """Return True if a glob *pattern* explicitly targets ``.env`` or private-key files.

    Generic workspace globs (``*``, ``**/*``, ``.*``, ``*.py``) return False so normal
    directory browsing continues to work while individual sensitive matches are filtered.
    """
    if not pattern or not pattern.strip():
        return False
    if is_sensitive_credential_path(pattern):
        return True
    norm = _clean_path_str(pattern)
    for seg in norm.split("/"):
        low = seg.strip().lower()
        if not low or low in _DOTENV_SAFE_TEMPLATES:
            continue
        if low in _SENSITIVE_DIR_NAMES:
            return True
        if ".env" in low:
            return True
        if any(low.endswith(ext) for ext in _SENSITIVE_KEY_SUFFIXES):
            return True
        if any(name in low for name in ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")) and not low.endswith(".pub"):
            return True
        if (
            any(ch in low for ch in "*?[")
            and fnmatch.fnmatchcase(".env", low)
            and not any(fnmatch.fnmatchcase(decoy, low) for decoy in _GLOB_DECOY_NAMES)
        ):
            return True
    return False


def reject_sensitive_credential_path(
    path: str | os.PathLike[str],
    *,
    is_glob: bool = False,
) -> str | None:
    """Return an ``Error: ...`` denial message if *path* targets sensitive credentials."""
    blocked = (
        is_sensitive_credential_glob(str(path))
        if is_glob
        else is_sensitive_credential_path(path)
    )
    if blocked:
        return (
            f"Error: 禁止访问敏感凭据路径: {path}（出于凭据与安全隔离要求，"
            "模型不得读写或检索 .env 及私钥文件）。"
        )
    return None


_SHELL_TOKEN_SPLIT_RE = re.compile(r"[\s;|&<>(){}'\",`=$@]+")
_DYNAMIC_DOTENV_RE = re.compile(
    r"(?:"
    r"\b(?:import\s+dotenv|from\s+dotenv\b|load_dotenv\b|dotenv_values\b|find_dotenv\b)"
    r"|['\"]\.['\"]\s*\+\s*['\"]env(?:\.[a-z0-9_-]+)?['\"]"
    r"|chr\s*\(\s*46\s*\)\s*\+\s*['\"]env(?:\.[a-z0-9_-]+)?['\"]"
    r"|['\"]\.['\"]\s*,\s*['\"]env['\"]"
    r")",
    re.IGNORECASE,
)
_QUOTED_LITERAL_RE = re.compile(r"""(['"])((?:\\.|(?!\1).)*)\1""")


def _extract_candidate_tokens(text: str) -> Iterator[str]:
    """Yield candidate path/glob tokens from a shell command or argument string."""
    if not text or not text.strip():
        return
    seen: set[str] = set()

    def _emit(tok: str) -> Iterator[str]:
        cleaned = tok.strip()
        if not cleaned or cleaned in seen:
            return
        seen.add(cleaned)
        yield cleaned
        if "://" in cleaned:
            parsed_path = urlsplit(cleaned).path
            if parsed_path and parsed_path not in seen:
                seen.add(parsed_path)
                yield parsed_path
        if ":" in cleaned and not re.match(r"^[A-Za-z]:[\\/]", cleaned):
            for part in cleaned.split(":"):
                part = part.strip()
                if part and part not in seen:
                    seen.add(part)
                    yield part

    for posix_mode in (False, True):
        try:
            parts = shlex.split(text, posix=posix_mode)
        except ValueError:
            parts = text.split()
        for part in parts:
            yield from _emit(part)
            unescaped = part.replace("^", "").replace('"', "").replace("'", "")
            if unescaped and unescaped != part:
                yield from _emit(unescaped)

    for tok in _SHELL_TOKEN_SPLIT_RE.split(text):
        yield from _emit(tok)
        if "^" in tok:
            yield from _emit(tok.replace("^", ""))


def _is_pwsh_encoded_flag(opt: str) -> bool:
    low = opt.strip().strip("'\"").lower()
    if not low or low[0] not in {"-", "/"}:
        return False
    flag = "-" + low[1:]
    return flag == "-ec" or (len(flag) >= 2 and "-encodedcommand".startswith(flag))


def _decode_pwsh_b64(token: str) -> str | None:
    cleaned = token.strip().strip("'\"").replace("^", "")
    if not cleaned:
        return None
    padded = cleaned + ("=" * ((-len(cleaned)) % 4))
    try:
        raw = base64.b64decode(padded, validate=False)
    except Exception:
        return None
    if not raw:
        return None
    if len(raw) % 2 == 0:
        try:
            dec = raw.decode("utf-16-le")
            if dec.strip() and "\x00" not in dec:
                return dec
        except UnicodeDecodeError:
            pass
    try:
        dec_utf8 = raw.decode("utf-8")
        if dec_utf8.strip():
            return dec_utf8
    except UnicodeDecodeError:
        pass
    return None


def _scan_bash_sensitive_target(command: str) -> str | None:
    """Inspect a bash command string for sensitive credential paths or globs."""
    if _DYNAMIC_DOTENV_RE.search(command):
        return ".env"
    raw_tokens = command.split()
    for idx, tok in enumerate(raw_tokens):
        if _is_pwsh_encoded_flag(tok) and idx + 1 < len(raw_tokens):
            decoded = _decode_pwsh_b64(raw_tokens[idx + 1])
            if decoded:
                nested = _scan_bash_sensitive_target(decoded)
                if nested is not None:
                    return nested
    for cand in _extract_candidate_tokens(command):
        if is_sensitive_credential_path(cand) or is_sensitive_credential_glob(cand):
            return cand
    return None


def _eval_static_arg(node: ast.AST, *, _depth: int = 0) -> str | int | float | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, (int, float))
        and not isinstance(node.operand.value, bool)
    ):
        return -node.operand.value
    return _eval_static_str(node, _depth=_depth + 1)


def _eval_slice_bound(node: ast.AST | None) -> tuple[bool, int | None]:
    if node is None:
        return True, None
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return True, node.value
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, int)
        and not isinstance(node.operand.value, bool)
    ):
        return True, -node.operand.value
    return False, None


def _eval_static_str(node: ast.AST, *, _depth: int = 0) -> str | None:
    """Best-effort static string evaluator for dynamic Python path obfuscation."""
    if _depth > 12:
        return None
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            return node.value
        if isinstance(node.value, bytes):
            return node.value.decode("utf-8", errors="ignore")
        return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _eval_static_str(node.left, _depth=_depth + 1)
        right = _eval_static_str(node.right, _depth=_depth + 1)
        if left is not None and right is not None:
            return left + right
        return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        left = _eval_static_str(node.left, _depth=_depth + 1)
        if left is None:
            return None
        if isinstance(node.right, ast.Tuple):
            fmt_args: list[str | int | float] = []
            for elt in node.right.elts:
                val = _eval_static_arg(elt, _depth=_depth + 1)
                if val is None:
                    return None
                fmt_args.append(val)
            try:
                return left % tuple(fmt_args)
            except (TypeError, ValueError):
                return None
        single = _eval_static_arg(node.right, _depth=_depth + 1)
        if single is not None:
            try:
                return left % single
            except (TypeError, ValueError):
                return None
        return None
    if isinstance(node, ast.Subscript):
        base_val = _eval_static_str(node.value, _depth=_depth + 1)
        if base_val is None:
            return None
        if isinstance(node.slice, ast.Slice):
            ok_l, lower = _eval_slice_bound(node.slice.lower)
            ok_u, upper = _eval_slice_bound(node.slice.upper)
            ok_s, step = _eval_slice_bound(node.slice.step)
            if not (ok_l and ok_u and ok_s) or step == 0:
                return None
            return base_val[lower:upper:step]
        ok_i, idx = _eval_slice_bound(node.slice)
        if ok_i and idx is not None:
            try:
                return base_val[idx]
            except IndexError:
                return None
        return None
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for part_val in node.values:
            if isinstance(part_val, ast.Constant) and isinstance(part_val.value, str):
                parts.append(part_val.value)
            elif isinstance(part_val, ast.FormattedValue):
                folded = _eval_static_str(part_val.value, _depth=_depth + 1)
                if folded is None:
                    return None
                parts.append(folded)
            else:
                return None
        return "".join(parts)
    if isinstance(node, ast.Call):
        if (
            isinstance(node.func, ast.Name)
            and node.func.id == "chr"
            and len(node.args) == 1
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, int)
        ):
            codepoint = node.args[0].value
            if 0 <= codepoint <= 0x10FFFF:
                return chr(codepoint)
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "join"
            and len(node.args) == 1
            and isinstance(node.args[0], (ast.List, ast.Tuple))
        ):
            sep = _eval_static_str(node.func.value, _depth=_depth + 1)
            if sep is None:
                return None
            items: list[str] = []
            for elt in node.args[0].elts:
                item = _eval_static_str(elt, _depth=_depth + 1)
                if item is None:
                    return None
                items.append(item)
            return sep.join(items)
        if isinstance(node.func, ast.Attribute) and node.func.attr == "format":
            tmpl = _eval_static_str(node.func.value, _depth=_depth + 1)
            if tmpl is not None:
                pos_args: list[str | int | float] = []
                for arg in node.args:
                    val = _eval_static_arg(arg, _depth=_depth + 1)
                    if val is None:
                        return None
                    pos_args.append(val)
                kw_args: dict[str, str | int | float] = {}
                for kw in node.keywords:
                    if kw.arg is None:
                        return None
                    val = _eval_static_arg(kw.value, _depth=_depth + 1)
                    if val is None:
                        return None
                    kw_args[kw.arg] = val
                try:
                    return tmpl.format(*pos_args, **kw_args)
                except (IndexError, KeyError, ValueError, TypeError):
                    return None
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "fromhex"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "bytes"
            and len(node.args) == 1
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            try:
                return bytes.fromhex(node.args[0].value).decode("utf-8", errors="ignore")
            except ValueError:
                return None
        is_b64decode = (
            (isinstance(node.func, ast.Name) and node.func.id == "b64decode")
            or (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "b64decode"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "base64"
            )
        )
        if is_b64decode and len(node.args) == 1 and not node.keywords:
            arg0 = node.args[0]
            if isinstance(arg0, ast.Constant) and isinstance(arg0.value, (bytes, str)):
                try:
                    return base64.b64decode(arg0.value).decode("utf-8", errors="ignore")
                except Exception:
                    return None
            arg_str = _eval_static_str(arg0, _depth=_depth + 1)
            if arg_str is not None:
                try:
                    return base64.b64decode(arg_str).decode("utf-8", errors="ignore")
                except Exception:
                    return None
    return None


def _check_sensitive_string(text: str) -> str | None:
    if is_sensitive_credential_path(text) or is_sensitive_credential_glob(text):
        return text
    for tok in _extract_candidate_tokens(text):
        if is_sensitive_credential_path(tok) or is_sensitive_credential_glob(tok):
            return tok
    return None


def _scan_python_sensitive_target(code: str) -> str | None:
    """Detect sensitive credential access (including dynamic dotenv) in ``run_python`` code."""
    if _DYNAMIC_DOTENV_RE.search(code):
        return ".env (dotenv)"
    try:
        tree = ast.parse(code)
    except SyntaxError:
        for match in _QUOTED_LITERAL_RE.finditer(code):
            hit = _check_sensitive_string(match.group(2))
            if hit is not None:
                return hit
        for tok in _extract_candidate_tokens(code):
            if is_sensitive_credential_path(tok) or is_sensitive_credential_glob(tok):
                return tok
        return None

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "dotenv" or alias.name.startswith("dotenv."):
                    return alias.name
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "dotenv" or mod.startswith("dotenv."):
                return mod
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id in {"load_dotenv", "dotenv_values", "find_dotenv"}:
                    return node.func.id
                if node.func.id == "__import__":
                    mod_node: ast.AST | None = node.args[0] if node.args else None
                    if mod_node is None:
                        for kw in node.keywords:
                            if kw.arg == "name":
                                mod_node = kw.value
                                break
                    if mod_node is not None:
                        mod_arg = _eval_static_str(mod_node)
                        if mod_arg and (mod_arg == "dotenv" or mod_arg.startswith("dotenv.")):
                            return mod_arg
            elif isinstance(node.func, ast.Attribute):
                if node.func.attr in {"load_dotenv", "dotenv_values", "find_dotenv"}:
                    return node.func.attr
                if node.func.attr == "import_module":
                    mod_node = node.args[0] if node.args else None
                    if mod_node is None:
                        for kw in node.keywords:
                            if kw.arg == "name":
                                mod_node = kw.value
                                break
                    if mod_node is not None:
                        mod_arg = _eval_static_str(mod_node)
                        if mod_arg and (mod_arg == "dotenv" or mod_arg.startswith("dotenv.")):
                            return mod_arg
        if isinstance(node, (ast.Constant, ast.BinOp, ast.JoinedStr, ast.Call, ast.Subscript)):
            folded = _eval_static_str(node)
            if folded:
                hit = _check_sensitive_string(folded)
                if hit is not None:
                    return hit
    return None


def _find_sensitive_tool_target(tool_name: str, arguments: dict) -> str | None:
    """Return the offending path/pattern if a tool targets sensitive credentials."""
    if not isinstance(arguments, dict):
        return None
    if tool_name in {"read_file", "write_file", "edit_file", "read_document"}:
        for key in ("file_path", "path"):
            val = arguments.get(key)
            if isinstance(val, str) and is_sensitive_credential_path(val):
                return val
        return None
    if tool_name == "apply_patch":
        patches = arguments.get("patches")
        if isinstance(patches, list):
            for patch in patches:
                if isinstance(patch, dict):
                    fp = patch.get("file_path")
                    if isinstance(fp, str) and is_sensitive_credential_path(fp):
                        return fp
        return None
    if tool_name == "glob_files":
        path_val = arguments.get("path")
        if isinstance(path_val, str) and is_sensitive_credential_path(path_val):
            return path_val
        pattern_val = arguments.get("pattern")
        if isinstance(pattern_val, str) and is_sensitive_credential_glob(pattern_val):
            return pattern_val
        return None
    if tool_name == "grep_search":
        path_val = arguments.get("path")
        if isinstance(path_val, str) and is_sensitive_credential_path(path_val):
            return path_val
        glob_val = arguments.get("glob")
        if isinstance(glob_val, str) and is_sensitive_credential_glob(glob_val):
            return glob_val
        return None
    if tool_name == "bash":
        cmd = arguments.get("command")
        if isinstance(cmd, str):
            return _scan_bash_sensitive_target(cmd)
        return None
    if tool_name == "run_python":
        code = arguments.get("code")
        if isinstance(code, str):
            return _scan_python_sensitive_target(code)
        return None
    if tool_name == "verify_citations":
        output_file = arguments.get("output_file")
        if isinstance(output_file, str) and is_sensitive_credential_path(output_file):
            return output_file
        return None
    if tool_name in _KNOWN_NON_EXEC_TOOLS:
        return None
    # Unknown / MCP extension tools: recursively inspect all string arguments.
    for text_val in _iter_strings(arguments):
        hit = _check_sensitive_string(text_val)
        if hit is not None:
            return hit
    return None


class PermissionPolicy:
    """Decides whether a tool call may proceed across 3 canonical modes."""

    def __init__(
        self,
        mode: str = "auto",
        extra_patterns: list[str] | None = None,
        *,
        work_dir: Path | str | None = None,
        session_allowed_tools: set[str] | None = None,
    ) -> None:
        self.mode = normalize_permission_mode(mode)
        self.work_dir: Path | None = Path(work_dir).resolve() if work_dir else None
        self._session_allowed_tools: set[str] = (
            session_allowed_tools if session_allowed_tools is not None else set()
        )
        self._patterns = _DANGEROUS_RES
        if extra_patterns:
            self._patterns = self._patterns + tuple(
                re.compile(p, re.IGNORECASE) for p in extra_patterns
            )

    def allow_tool_for_session(self, tool_name: str) -> None:
        """把指定工具加入当前会话/任务白名单（仍受 L3 红线约束）。"""
        if tool_name:
            self._session_allowed_tools.add(tool_name)

    def check(self, tool_name: str, arguments: dict) -> HookVerdict:
        if self.mode == "off":
            return HookVerdict()

        # L3 致命红线：敏感凭据路径拦截，在所有 3 档模式及会话白名单下均不可绕过。
        sensitive_target = _find_sensitive_tool_target(tool_name, arguments)
        if sensitive_target is not None:
            return HookVerdict(
                allowed=False,
                reason=(
                    f"sensitive credential path access denied: `{sensitive_target}` "
                    f"(policy={self.mode})"
                ),
            )

        text = _scan_text(tool_name, arguments)
        if text:
            # 标志可拆散的 rm 变体（-r -f / --recursive --force）由 token 判定兜底。
            if _dangerous_rm(text):
                return HookVerdict(
                    allowed=False,
                    reason=(
                        "matches dangerous-operation pattern "
                        f"`rm with recursive+force on a system path` (policy={self.mode})"
                    ),
                )
            for pattern in self._patterns:
                if pattern.search(text):
                    return HookVerdict(
                        allowed=False,
                        reason=(
                            f"matches dangerous-operation pattern "
                            f"`{pattern.pattern}` (policy={self.mode})"
                        ),
                    )

        # 会话/任务级「本任务始终允许」白名单（仅豁免 L1/L2 审批，不豁免上面的 L3 红线）
        if tool_name in self._session_allowed_tools:
            return HookVerdict(allowed=True, ask=False)

        if self.mode == "unattended":
            return HookVerdict(allowed=True, ask=False)

        if self.mode == "supervised":
            if tool_name in _L0_READ_ONLY_TOOLS:
                return HookVerdict()
            return HookVerdict(
                allowed=True,
                ask=True,
                reason=f"审慎审批模式：调用 `{tool_name}` 需要人工确认 (policy=supervised)",
            )

        if tool_name == "run_python" and text:
            risk_label = _check_python_high_risk(text, work_dir=self.work_dir)
            if risk_label is not None:
                return HookVerdict(
                    allowed=True,
                    ask=True,
                    reason=(
                        f"high-risk python operation ({risk_label}) "
                        f"requires approval (policy={self.mode})"
                    ),
                )
        return HookVerdict()

    async def as_hook(self, event: AgentEvent) -> HookVerdict | None:
        """Adapter for HookBus PRE_TOOL_USE."""
        verdict = self.check(event.tool_name, event.payload.get("arguments", {}))
        return verdict if (not verdict.allowed or verdict.ask) else None


def policy_from_env(
    *,
    mode_override: str | None = None,
    work_dir: Path | str | None = None,
    session_allowed_tools: set[str] | None = None,
) -> PermissionPolicy | None:
    mode = resolve_permission_mode(override=mode_override)
    if mode == "off":
        return None
    return PermissionPolicy(
        mode=mode,
        work_dir=work_dir,
        session_allowed_tools=session_allowed_tools,
    )
