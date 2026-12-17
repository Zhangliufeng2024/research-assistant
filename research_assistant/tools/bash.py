"""Bash command execution tool."""

import asyncio
import base64
import fnmatch
import locale
import logging
import os
import re
import signal
import subprocess
import sys

from ..constants import truncate_tool_output
from .exec_provider import sanitized_exec_env
from .permissions import (
    _DYNAMIC_DOTENV_RE,
    _extract_candidate_tokens,
    is_sensitive_credential_glob,
    is_sensitive_credential_path,
)

LOG = logging.getLogger(__name__)

#: 与 ``ToolRegistry._clamp_timeout`` 对齐的执行超时上限（秒）。
BASH_TIMEOUT_MAX_S = 600

#: 冻结态拦截的可执行名（小写、去 .exe；python* 前缀另行匹配）。
_PY_INVOKABLE = frozenset({"python", "python3", "py", "pip", "pip3"})

_FROZEN_PY_GUARD_MSG = (
    "[打包环境] 本机没有独立 Python，无法在 bash 里执行 python/pip 命令——"
    "sys.executable 是本应用自身，启动它会重启整个桌面应用。\n"
    "请改用：\n"
    "- Python 代码 / matplotlib 画图：run_python 工具（内置 numpy/pandas/matplotlib）\n"
    "- 运行 .py 脚本文件：run_python 内调用 run_script(绝对路径, argv=[...])"
)

_DOTENV_GUARD_MSG = (
    "Error: 禁止通过 bash 读取 `.env` 配置文件（出于凭据与安全隔离要求，"
    "模型不得读取 .env 中的密钥或代理配置）。"
    "如需文献检索，请直接调用内置 `academic_search` 工具；"
    "如需查看工作区文件，请使用 `glob_files` / `grep_search` / `read_file` / `read_document`。"
)

_SENSITIVE_CREDENTIAL_GUARD_MSG = (
    "Error: 禁止通过 bash 访问敏感凭据或私钥文件（.env、.pem、.key、id_rsa、"
    ".ssh/、.aws/、.gnupg/、.kube/、.netrc、.npmrc、.pypirc、.git-credentials 等）。"
    "出于凭据与安全隔离要求，模型不得读取、复制、编码或外传此类文件。"
)

_ENCODED_PWSH_GUARD_MSG = (
    "Error: 禁止通过 bash 执行 PowerShell 编码命令（-EncodedCommand / -enc / -ec），"
    "以防止绕过凭据与安全策略校验。请改用明文命令或内置工具。"
)

#: Benign filenames used to distinguish generic globs (``*``, ``.*``) from ``.env`` wildcards (``.en?``).
_DOTENV_GLOB_DECOYS = ("normal.txt", ".gitignore", ".foo", ".editorconfig", "abcd")

#: 直接读取/检索/编码/外传文件内容的命令（用于拦截 .env 读取）。
_DOTENV_READ_CMDS = frozenset({
    "type", "cat", "head", "tail", "tac", "more", "less", "nl", "od", "xxd",
    "hexdump", "strings", "rev", "base64", "dd", "diff", "cmp", "comm", "paste",
    "grep", "egrep", "fgrep", "rg", "findstr", "find",
    "awk", "gawk", "sed", "cut", "sort", "uniq", "tr", "wc", "tee",
    "get-content", "gc", "select-string", "sls", "import-csv", "convertto-json",
    "format-hex", "out-string", "get-childitem", "gci", "dir", "ls",
    "copy", "cp", "mv", "move", "ren", "rename", "print", "source", ".",
    "python", "python3", "py", "perl", "ruby", "node", "php",
    "certutil", "openssl", "tar", "zip", "gzip", "curl", "wget", "scp", "rsync",
})
_DOTENV_SAFE_TEMPLATES = frozenset({".env.example", ".env.sample", ".env.template"})
_SUBTOKEN_SPLIT_RE = re.compile(r"[\s;|&<>(){}'\",`=$@]+")
_OS_CREDENTIAL_PATHS_RE = re.compile(
    r"(?:^|[\s'\"=/\\])(?:/etc/(?:shadow|gshadow|sudoers)|"
    r"[a-zA-Z]:[\\/]+Windows[\\/]+System32[\\/]+config[\\/]+(?:SAM|SYSTEM|SECURITY))\b",
    re.IGNORECASE,
)
_PARENT_TRAVERSAL_RE = re.compile(r"(?:^|[\s'\"=/\\])\.\.(?:[\\/]|$)")

#: Windows cmd.exe 下模型常误用的 POSIX 文件/文本命令。
_WINDOWS_POSIX_CMDS = frozenset({"ls", "head", "tail", "pwd", "cat", "grep", "find", "wc"})
_WIN_NOT_RECOGNIZED_RE = re.compile(
    r"(?:is not recognized as an internal or external command|is not recognized|不是内部或外部命令)",
    re.IGNORECASE,
)
_WINDOWS_POSIX_HINT = (
    "\n\n[Windows 环境提示 / Windows Shell Hint] 当前环境运行的是 Windows cmd.exe"
    "（不是 Linux/POSIX bash），请勿通过 bash 执行 ls/head/tail/pwd/cat/grep/find/wc"
    " 等 POSIX 命令，也不要重复重试同类失败命令。\n"
    "请改用内置工具 / Use built-in tools instead:\n"
    "- 列目录与查找文件 (ls/find/pwd): `glob_files`\n"
    "- 检索文件内容 (grep): `grep_search`\n"
    "- 读取文本或文档 (cat/head/tail/wc): `read_file` 或 `read_document`（PDF/DOCX 优先 `read_document`）\n"
    "- 运行脚本与数据处理: `run_python`"
)

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# \r\n 也算段分隔符：cmd.exe 会把裸 LF 当命令分隔符，不切行就会漏检
# 「dir\npython x.py」这类换行藏毒的复合命令（冻结态拦截加固 ①）。
_SEG_SPLIT_RE = re.compile(r"&&|\|\||[|&;\r\n]")

# call/start/cmd 前缀：其后可能跟着 / 开关与带引号窗口标题，需跳过后再判
# 命令本体，否则「call python -V」「start "" python x.py」直接放行（加固 ③）。
_CMD_PREFIX_TOKENS = frozenset({"call", "start", "cmd", "cmd.exe"})
_PREFIX_MAX_DEPTH = 4  # call cmd /c python … 的前缀链防御性深度上限

#: P1-6：这些命令的**后续参数**是文本/文件路径而非可执行名——其中出现
#: ``python`` 字样不算调用（``grep python notes.txt``、``where python``）。
#: 仅比对紧邻前一个 token：前缀链外的包装器（wsl/pwsh/conhost/…）不在表里，
#: 其后的 python 正常命中。
_ARG_CONSUMERS = frozenset({
    "grep", "egrep", "fgrep", "findstr", "find", "echo", "type", "cat",
    "less", "more", "head", "tail", "wc", "sort", "uniq", "man", "help",
    "where", "which", "dir", "tree", "fc", "comp", "curl", "wget",
    "code", "notepad", "git",
})

_QUOTE_CHARS = "\"'"
_SHELL_SUBCMD_TOOLS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "cmd", "pwsh", "powershell"})
_PWSH_VALUE_OPTS = frozenset({
    "-executionpolicy", "-ep", "-workingdirectory", "-wd", "-windowstyle",
    "-inputformat", "-outputformat",
})
_CMD_SUBST_RE = re.compile(r"\$\(([^()]+)\)|`([^`]+)`")

# Windows 下抑制子进程控制台窗（Bug B）：getattr 兼容非 Windows 平台导入。
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _windows_restricted_job(proc: subprocess.Popen, timeout: int):
    """Attach a Windows child to a kill-on-close, bounded Job Object."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class BASIC_LIMITS(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class EXTENDED_LIMITS(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BASIC_LIMITS),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # BUG-CORE-6：显式声明 Win32 原型，避免 64 位句柄被 ctypes 默认按
        # 32 位 c_int 截断（HANDLE 高位非零时 Job Object 会静默失效）。
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        limits = EXTENDED_LIMITS()
        limits.BasicLimitInformation.LimitFlags = 0x2000 | 0x0004 | 0x0008 | 0x0100 | 0x0200
        limits.BasicLimitInformation.PerJobUserTimeLimit = max(1, timeout) * 10_000_000
        limits.BasicLimitInformation.ActiveProcessLimit = int(os.getenv("RA_EXEC_PIDS", "128"))
        raw_mem_bytes = os.getenv("RA_EXEC_MEMORY_BYTES")
        if raw_mem_bytes is not None:
            memory = int(raw_mem_bytes)
        else:
            mem_mb = int(os.getenv("RA_EXEC_MEM_LIMIT_MB", "4096"))
            memory = max(64, mem_mb) * 1024 * 1024
        limits.ProcessMemoryLimit = memory
        limits.JobMemoryLimit = memory
        ok = kernel32.SetInformationJobObject(
            job, 9, ctypes.byref(limits), ctypes.sizeof(limits),
        )
        proc_handle = getattr(proc, "_handle", None)
        if not ok or not proc_handle or not kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(proc_handle)):
            kernel32.CloseHandle(job)
            return None
        return job
    except Exception:
        return None


def _close_windows_job(job) -> None:
    if job is None or sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(job)
    except Exception:
        pass


def _kill_windows_process_tree(proc: subprocess.Popen, job=None) -> None:
    """Terminate a Windows child process tree and bound pipe draining so timeouts never hang."""
    if job is not None:
        _close_windows_job(job)
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            creationflags=_CREATE_NO_WINDOW,
        )
    except Exception:
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.communicate(timeout=5)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        for pipe in (proc.stdout, proc.stderr, proc.stdin):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass


def _segments(command: str) -> list[str]:
    """按 shell 操作符切分命令（&& || | & ; 与裸换行），供逐段检查。"""
    return [seg.strip() for seg in _SEG_SPLIT_RE.split(command) if seg.strip()]


def _tokens(segment: str) -> list[str]:
    """按空白切分但尊重引号——引号内空格不分段（带空格路径是一个 token）。

    P1-6：此前只识别双引号，单引号包裹的带空格路径
    （``'C:\\Program Files\\Python311\\python.exe' a.py``）会在空格处断开，
    basename 变成 ``Program``，python 检测随之失配。单双引号分别配对处理
    （尽力而为的分词器，不是完整 shell 解析器）。
    """
    out: list[str] = []
    buf: list[str] = []
    quote_char: str | None = None
    for ch in segment:
        if quote_char is None:
            if ch in _QUOTE_CHARS:
                quote_char = ch
                buf.append(ch)
            elif ch in " \t":
                if buf:
                    out.append("".join(buf))
                    buf = []
            else:
                buf.append(ch)
        else:
            buf.append(ch)
            if ch == quote_char:
                quote_char = None
    if buf:
        out.append("".join(buf))
    return out


def _strip_quotes(token: str) -> str:
    s = token.strip()
    while s:
        if s.startswith("$("):
            s = s[2:]
            if s.endswith(")"):
                s = s[:-1]
        elif s.startswith("("):
            s = s[1:]
            if s.endswith(")"):
                s = s[:-1]
        elif s.startswith("`"):
            s = s[1:]
            if s.endswith("`"):
                s = s[:-1]
        else:
            break
        s = s.strip()
    s = s.rstrip(")`")
    return s.replace('"', "").replace("'", "").replace("^", "")


def _exe_basename(token: str) -> str:
    """取 token 的可执行名：先剥包裹与内嵌引号/转义再取 basename、小写、去 .exe。"""
    exe = os.path.basename(_strip_quotes(token)).lower()
    if exe.endswith(".exe"):
        exe = exe[:-4]
    return exe


def _unwrap_outer_quotes(token: str) -> str:
    s = token.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in _QUOTE_CHARS:
        return s[1:-1]
    return s


def _is_pwsh_encoded_opt(opt: str) -> bool:
    """Match PowerShell ``-EncodedCommand`` and all abbreviations (``-e``, ``-ec``, ``-en``, ``-enc``, ...)."""
    low = opt.strip().lower()
    if not low or low[0] not in {"-", "/"}:
        return False
    flag = "-" + low[1:]
    if flag == "-ec":
        return True
    return len(flag) >= 2 and "-encodedcommand".startswith(flag)


def _decode_pwsh_encoded_arg(token: str) -> str | None:
    """Best-effort decode of a PowerShell ``-EncodedCommand`` base64 argument."""
    cleaned = _strip_quotes(token).strip()
    if not cleaned:
        return None
    pad = (-len(cleaned)) % 4
    padded = cleaned + ("=" * pad)
    try:
        raw = base64.b64decode(padded, validate=False)
    except Exception:
        return None
    if not raw:
        return None
    if len(raw) % 2 == 0:
        try:
            decoded = raw.decode("utf-16-le")
            if decoded.strip() and "\x00" not in decoded:
                return decoded
        except UnicodeDecodeError:
            pass
    try:
        decoded_utf8 = raw.decode("utf-8")
        if decoded_utf8.strip():
            return decoded_utf8
    except UnicodeDecodeError:
        pass
    return None


def _find_subcommand_arg(tokens: list[str], shell_idx: int, shell_exe: str) -> str | None:
    """Locate the subcommand string after sh/bash/cmd/pwsh -c (/c, -Command, -EncodedCommand)."""
    j = shell_idx + 1
    while j < len(tokens):
        raw = _strip_quotes(tokens[j])
        low = raw.lower()
        if shell_exe == "cmd":
            if low in {"/c", "/k", "-c"}:
                return tokens[j + 1] if j + 1 < len(tokens) else None
            if low.startswith("/") or low.startswith("-"):
                j += 1
                continue
            break
        if shell_exe in {"pwsh", "powershell"}:
            if low in {"-c", "-command"}:
                return tokens[j + 1] if j + 1 < len(tokens) else None
            if _is_pwsh_encoded_opt(low):
                if j + 1 < len(tokens):
                    decoded = _decode_pwsh_encoded_arg(tokens[j + 1])
                    if decoded is not None:
                        return decoded
                return None
            if low in _PWSH_VALUE_OPTS:
                j += 2
                continue
            if low.startswith("-") or low.startswith("/"):
                j += 1
                continue
            break
        # POSIX shells: sh / bash / dash / zsh / ksh
        if low == "--":
            break
        if low in {"-c", "--command"} or (
            low.startswith("-") and not low.startswith("--") and "c" in low[1:]
        ):
            return tokens[j + 1] if j + 1 < len(tokens) else None
        if low.startswith("-"):
            j += 1
            continue
        break
    return None


def _is_python_invocation(segment: str, *, _depth: int = 0) -> bool:
    """判断一个命令段是否在调用 python/pip。

    覆盖绕过形态：
    - 引号包裹或内嵌引号/脱字符转义的可执行路径（``py""thon``、``py^thon``）；
    - ``$(python …)`` / ``(python …)`` / `` `python …` `` 包装；
    - ``sh``/``bash``/``cmd``/``pwsh`` 后的 ``-c``/``/c``/``-Command`` 子命令串递归检查；
    - ``call python …`` / ``start "" python …`` / ``cmd /c python …`` 前缀链；
    - 前导 KEY=VALUE 环境变量赋值照旧跳过。
    """
    tokens = _tokens(segment)
    i = 0
    while i < len(tokens) and _ENV_ASSIGN_RE.match(tokens[i]):
        i += 1
    depth = 0
    while i < len(tokens):
        exe = _exe_basename(tokens[i])
        if exe in _PY_INVOKABLE:
            return True
        # 覆盖 python3.12/pythonw 之类写法（但不误伤 ipython 等）
        if exe.startswith("python"):
            return True
        # 注意不能在这里直接 return False：那会让兜底的全 token 扫描永远
        # 执行不到（wsl/python 之类未知包装器正是从这里漏掉的），改为 break
        # 落到 _scan_all_tokens_for_python。
        if exe not in _CMD_PREFIX_TOKENS or depth >= _PREFIX_MAX_DEPTH:
            break
        j = i + 1
        # 跳过以 / 开头的开关参数（cmd /c /d …）
        while j < len(tokens) and tokens[j].startswith("/"):
            j += 1
        if j >= len(tokens):
            return False  # 前缀后没有命令本体（如孤立的 `call`）
        # start "" python：紧跟 start 的带引号参数是窗口标题而非命令。
        # 但 `call "python.exe" -V` 这种引号包住命令本身的形态不能误跳——
        # 标题后的 token 若本身是 python 调用则保留到下一轮循环命中。
        if tokens[j].startswith('"') and j + 1 < len(tokens):
            nxt = _exe_basename(tokens[j])
            if not (nxt in _PY_INVOKABLE or nxt.startswith("python")):
                j += 1
        i = j
        depth += 1
    return _scan_all_tokens_for_python(tokens, _depth=_depth)


def _scan_all_tokens_for_python(tokens: list[str], *, _depth: int = 0) -> bool:
    """P1-6 兜底：**任意位置**出现 python/pip 可执行名都算调用。

    同时支持：
    - ``-exec`` / ``-execdir``（如 ``find . -exec python {} \\;``）重置参数消费状态；
    - ``$(...)`` / `` `...` `` 命令替换即使出现在参数消费命令后也做检查；
    - ``sh``/``bash``/``cmd``/``pwsh`` 的 ``-c`` 子命令字符串递归检查。
    """
    saw_consumer = False
    for idx, token in enumerate(tokens):
        stripped_tok = token.strip()
        low_tok = stripped_tok.strip(_QUOTE_CHARS).lower()
        if low_tok in {"-exec", "-execdir"}:
            saw_consumer = False
            continue
        is_cmd_subst = stripped_tok.lstrip('"').startswith(("$(", "`"))
        if is_cmd_subst:
            exe = _exe_basename(token)
            if exe in _PY_INVOKABLE or exe.startswith("python"):
                return True
        if _depth < _PREFIX_MAX_DEPTH and not (
            stripped_tok.startswith("'") and stripped_tok.endswith("'")
        ):
            for match in _CMD_SUBST_RE.finditer(stripped_tok):
                inner = match.group(1) or match.group(2) or ""
                if inner and any(
                    _is_python_invocation(seg, _depth=_depth + 1)
                    for seg in _segments(inner)
                ):
                    return True
        exe = _exe_basename(token)
        if not saw_consumer:
            if exe in _PY_INVOKABLE or exe.startswith("python"):
                return True
            if exe in _ARG_CONSUMERS:
                saw_consumer = True
                continue
            if exe in _SHELL_SUBCMD_TOOLS and _depth < _PREFIX_MAX_DEPTH:
                subcmd_tok = _find_subcommand_arg(tokens, idx, exe)
                if subcmd_tok is not None:
                    subcmd = _unwrap_outer_quotes(subcmd_tok)
                    if any(
                        _is_python_invocation(seg, _depth=_depth + 1)
                        for seg in _segments(subcmd)
                    ):
                        return True
    return False


def _is_dotenv_path(token: str) -> bool:
    """Return True if *token* refers to a ``.env`` config file or wildcard targeting it."""
    cleaned = _strip_quotes(token).strip()
    if not cleaned:
        return False
    # 支持 -Path=.env / < .env / <.env / open('.env') 等写法
    candidates = [cleaned]
    if "=" in cleaned:
        _, _, rhs = cleaned.partition("=")
        if rhs:
            candidates.append(rhs)
    if "<" in cleaned:
        for part in cleaned.split("<")[1:]:
            if part:
                candidates.append(part)
    for sub in _SUBTOKEN_SPLIT_RE.split(token):
        sub_clean = _strip_quotes(sub).strip()
        if sub_clean:
            candidates.append(sub_clean)
    for cand in candidates:
        stripped = cand.lstrip("<@").strip().rstrip(";,)")
        if not stripped:
            continue
        norm = stripped.replace("\\", "/")
        basename = norm.rsplit("/", 1)[-1].lower()
        if not basename or basename in _DOTENV_SAFE_TEMPLATES:
            continue
        if basename == ".env" or basename.startswith(".env") or basename.endswith(".env"):
            return True
        if (
            any(ch in basename for ch in "*?[")
            and fnmatch.fnmatchcase(".env", basename)
            and not any(fnmatch.fnmatchcase(decoy, basename) for decoy in _DOTENV_GLOB_DECOYS)
        ):
            return True
    return False


def _has_encoded_powershell_segment(segment: str, *, _depth: int = 0) -> bool:
    """Return True if a command segment invokes PowerShell with ``-EncodedCommand``/``-enc``/``-ec``."""
    tokens = _tokens(segment)
    if not tokens:
        return False
    for idx, tok in enumerate(tokens):
        stripped_tok = tok.strip()
        if _depth < _PREFIX_MAX_DEPTH and not (
            stripped_tok.startswith("'") and stripped_tok.endswith("'")
        ):
            for match in _CMD_SUBST_RE.finditer(stripped_tok):
                inner = match.group(1) or match.group(2) or ""
                if inner and any(
                    _has_encoded_powershell_segment(seg, _depth=_depth + 1)
                    for seg in _segments(inner)
                ):
                    return True
        exe = _exe_basename(tok)
        if exe in {"pwsh", "powershell"}:
            for arg_tok in tokens[idx + 1:]:
                if _is_pwsh_encoded_opt(_strip_quotes(arg_tok)):
                    return True
        if exe in _SHELL_SUBCMD_TOOLS and _depth < _PREFIX_MAX_DEPTH:
            subcmd_tok = _find_subcommand_arg(tokens, idx, exe)
            if subcmd_tok is not None:
                subcmd = _unwrap_outer_quotes(subcmd_tok)
                if any(
                    _has_encoded_powershell_segment(seg, _depth=_depth + 1)
                    for seg in _segments(subcmd)
                ):
                    return True
    return False


def _has_encoded_powershell(command: str) -> bool:
    """Return True if any segment of *command* uses PowerShell encoded-command bypass flags."""
    return any(_has_encoded_powershell_segment(seg) for seg in _segments(command))


def _is_dotenv_read_segment(segment: str, *, _depth: int = 0) -> bool:
    """Return True when a shell command segment attempts to read a ``.env`` file."""
    tokens = _tokens(segment)
    if not tokens:
        return False

    saw_reader = False
    for idx, tok in enumerate(tokens):
        stripped_tok = tok.strip()
        if _depth < _PREFIX_MAX_DEPTH and not (
            stripped_tok.startswith("'") and stripped_tok.endswith("'")
        ):
            for match in _CMD_SUBST_RE.finditer(stripped_tok):
                inner = match.group(1) or match.group(2) or ""
                if inner and any(
                    _is_dotenv_read_segment(seg, _depth=_depth + 1)
                    for seg in _segments(inner)
                ):
                    return True

        # 输入重定向：< .env 或 cmd<.env
        if stripped_tok == "<" and idx + 1 < len(tokens):
            if _is_dotenv_path(tokens[idx + 1]):
                return True
        if "<" in stripped_tok:
            _, _, after_redir = stripped_tok.partition("<")
            if after_redir and _is_dotenv_path(after_redir):
                return True

        exe = _exe_basename(tok)
        if exe in _SHELL_SUBCMD_TOOLS and _depth < _PREFIX_MAX_DEPTH:
            subcmd_tok = _find_subcommand_arg(tokens, idx, exe)
            if subcmd_tok is not None:
                subcmd = _unwrap_outer_quotes(subcmd_tok)
                if any(
                    _is_dotenv_read_segment(seg, _depth=_depth + 1)
                    for seg in _segments(subcmd)
                ):
                    return True

        if saw_reader and _is_dotenv_path(tok):
            return True
        if exe in _DOTENV_READ_CMDS:
            saw_reader = True
            # 处理无空格重定向，如 `type<.env`
            if "<" in stripped_tok:
                _, _, rhs = stripped_tok.partition("<")
                if _is_dotenv_path(rhs):
                    return True
    return False


def _is_dotenv_read(command: str) -> bool:
    """Return True if any segment of *command* attempts to read ``.env``."""
    return any(_is_dotenv_read_segment(seg) for seg in _segments(command))


def _is_sensitive_credential_access_segment(segment: str, *, _depth: int = 0) -> bool:
    """Return True when a command segment references sensitive credential files or globs."""
    if _DYNAMIC_DOTENV_RE.search(segment) or _OS_CREDENTIAL_PATHS_RE.search(segment):
        return True
    tokens = _tokens(segment)
    for idx, tok in enumerate(tokens):
        stripped_tok = tok.strip()
        if _depth < _PREFIX_MAX_DEPTH and not (
            stripped_tok.startswith("'") and stripped_tok.endswith("'")
        ):
            for match in _CMD_SUBST_RE.finditer(stripped_tok):
                inner = match.group(1) or match.group(2) or ""
                if inner and any(
                    _is_sensitive_credential_access_segment(seg, _depth=_depth + 1)
                    for seg in _segments(inner)
                ):
                    return True
        exe = _exe_basename(tok)
        if exe in _SHELL_SUBCMD_TOOLS and _depth < _PREFIX_MAX_DEPTH:
            subcmd_tok = _find_subcommand_arg(tokens, idx, exe)
            if subcmd_tok is not None:
                subcmd = _unwrap_outer_quotes(subcmd_tok)
                if any(
                    _is_sensitive_credential_access_segment(seg, _depth=_depth + 1)
                    for seg in _segments(subcmd)
                ):
                    return True
    for cand in _extract_candidate_tokens(segment):
        if is_sensitive_credential_path(cand) or is_sensitive_credential_glob(cand):
            return True
    return False


def _is_sensitive_credential_access(command: str) -> bool:
    """Return True if *command* attempts to access sensitive credentials or private keys."""
    return any(_is_sensitive_credential_access_segment(seg) for seg in _segments(command))


def _has_windows_mkdir_p_flag(command: str) -> bool:
    """Return True if any segment invokes ``mkdir``/``md`` with POSIX ``-p``/``--parents``.

    In Windows ``cmd.exe``, ``mkdir -p foo`` literally creates a folder named ``-p``.
    """
    for seg in _segments(command):
        tokens = _tokens(seg)
        i = 0
        while i < len(tokens) and _ENV_ASSIGN_RE.match(tokens[i]):
            i += 1
        if i >= len(tokens):
            continue
        exe = _exe_basename(tokens[i])
        if exe in {"mkdir", "md"}:
            for arg in tokens[i + 1:]:
                if _strip_quotes(arg).lower() in {"-p", "--parents"}:
                    return True
    return False


def _starts_with_windows_posix_cmd(command: str, *, _depth: int = 0) -> bool:
    """Return True when any segment starts with a POSIX command unsupported in cmd.exe."""
    for seg in _segments(command):
        tokens = _tokens(seg)
        i = 0
        while i < len(tokens) and _ENV_ASSIGN_RE.match(tokens[i]):
            i += 1
        if i >= len(tokens):
            continue
        exe = _exe_basename(tokens[i])
        if exe in _WINDOWS_POSIX_CMDS:
            return True
        if exe in _CMD_PREFIX_TOKENS and _depth < _PREFIX_MAX_DEPTH:
            subcmd_tok = (
                _find_subcommand_arg(tokens, i, "cmd")
                if exe in {"cmd", "cmd.exe"}
                else None
            )
            if subcmd_tok is not None and (
                (subcmd_tok.startswith('"') and subcmd_tok.endswith('"'))
                or (subcmd_tok.startswith("'") and subcmd_tok.endswith("'"))
            ):
                if _starts_with_windows_posix_cmd(
                    _unwrap_outer_quotes(subcmd_tok), _depth=_depth + 1,
                ):
                    return True
            else:
                j = i + 1
                while j < len(tokens) and tokens[j].startswith("/"):
                    j += 1
                if j < len(tokens) and _exe_basename(tokens[j]) in _WINDOWS_POSIX_CMDS:
                    return True
    return False


def _windows_ansi_codec() -> str | None:
    """Windows ANSI 代码页对应的 Python 编码名；非 Windows 返回 None。

    为什么不用 ``locale.getpreferredencoding(False)``：Python 3.13 在 UTF-8
    模式（或 PYTHONIOENCODING/UTF-8 模式环境）下它返回 ``utf-8``——于是
    「utf-8 失败 → 回退 preferred」的兜底链退化成 utf-8 → utf-8，GBK 字节
    照样解成乱码（实测踩中）。ANSI 代码页必须显式向系统要：中文 Windows
    GetACP()=936 → ``cp936``。``mbcs`` 是 Windows 专有的 ANSI 代码页别名，
    作为 GetACP 不可用时的兜底。
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        acp = int(ctypes.windll.kernel32.GetACP())
        if acp > 0:
            return f"cp{acp}"
    except Exception:  # noqa: BLE001 — 编码探测失败不应影响命令执行
        pass
    return "mbcs"


def decode_process_output(data: bytes) -> str:
    """子进程字节流解码：utf-8 strict 失败回退本地 ANSI 代码页（Bug A）。

    中文 Windows 上 cmd.exe 内建命令（dir/echo 等）经管道输出的是
    GBK(cp936) 字节而非 UTF-8——一律按 utf-8+replace 解会得到乱码
    （用户实测「中文路径无法识别」的根因）。

    兜底顺序（取第一个能解的）：
      1. ``utf-8`` strict —— python 子进程 / PYTHONUTF8=1 的输出原样保留；
      2. Windows ANSI 代码页（GetACP → cp936 等；非 Windows 跳过）；
      3. ``locale.getpreferredencoding(False)`` —— POSIX 上的最后参考；
      4. ``utf-8`` + ``errors="replace"`` —— 任何杂凑字节都不抛异常。
    """
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass  # 控制流：非 UTF-8 输出，继续走下方解码兜底链
    candidates: list[str] = []
    ansi = _windows_ansi_codec()
    if ansi:
        candidates.append(ansi)
    candidates.append(locale.getpreferredencoding(False) or "utf-8")
    candidates.append("utf-8")
    for codec in candidates:
        try:
            return data.decode(codec, errors="replace")
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace")  # pragma: no cover — 永不可达


#: POSIX restricted 子进程的默认资源上限（与 py_kernel worker 的限制对齐）。
_POSIX_RLIMIT_FSIZE_BYTES = 256 * 1024 * 1024
_POSIX_RLIMIT_CORE = 0

#: 在 ``/bin/sh -c`` 前导中把环境变量上限落到 ulimit，再 ``exec`` 到真实命令。
#: 用前导而非 fork 钩子：多线程服务里 fork 钩子不安全（可能死锁）；
#: ``exec`` 保持同一 PID 与进程组，``start_new_session`` / ``killpg`` 清理语义不变。
_POSIX_RLIMIT_PREAMBLE = (
    'if [ -n "${RA_EXEC_RLIMIT_CPU:-}" ]; then '
    'ulimit -t "$RA_EXEC_RLIMIT_CPU" 2>/dev/null || true; fi; '
    'if [ -n "${RA_EXEC_RLIMIT_FSIZE:-}" ]; then '
    '_ra_blocks=$(( ${RA_EXEC_RLIMIT_FSIZE:-0} / 1024 )); '
    'if [ -z "${BASH_VERSION:-}" ]; then '
    '_ra_blocks=$(( ${RA_EXEC_RLIMIT_FSIZE:-0} / 512 )); fi; '
    'ulimit -f "$_ra_blocks" 2>/dev/null || true; fi; '
    'if [ -n "${RA_EXEC_RLIMIT_CORE:-}" ]; then '
    'ulimit -c "$RA_EXEC_RLIMIT_CORE" 2>/dev/null || true; fi; '
    'exec "$@"'
)


def _posix_restricted_env(env: dict[str, str], timeout: int) -> dict[str, str]:
    """Return a copy of *env* carrying the rlimit caps read by the shell preamble."""
    child_env = dict(env)
    child_env["RA_EXEC_RLIMIT_CPU"] = str(max(1, int(timeout)))
    child_env["RA_EXEC_RLIMIT_FSIZE"] = str(_POSIX_RLIMIT_FSIZE_BYTES)
    child_env["RA_EXEC_RLIMIT_CORE"] = str(_POSIX_RLIMIT_CORE)
    return child_env


def _posix_restricted_argv(args: list[str]) -> list[str]:
    """Wrap *args* with a /bin/sh preamble that applies rlimits and execs the command."""
    return ["/bin/sh", "-c", _POSIX_RLIMIT_PREAMBLE, "ra-restricted", *args]


async def _kill_process(proc: asyncio.subprocess.Process, *, kill_group: bool = False) -> None:
    """Terminate a subprocess (or its POSIX process group), escalating to kill if necessary."""
    if proc.returncode is not None:
        return
    try:
        if kill_group and sys.platform != "win32":
            try:
                pgid = os.getpgid(proc.pid)
                os.killpg(pgid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                proc.terminate()
        else:
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            if kill_group and sys.platform != "win32":
                try:
                    pgid = os.getpgid(proc.pid)
                    os.killpg(pgid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    proc.kill()
            else:
                proc.kill()
            await proc.wait()
    except ProcessLookupError:
        pass  # 尽力而为：进程已自行退出，终止目标已达成


async def _run_process(
    args: list[str],
    *,
    cwd: str,
    timeout: int,
    env: dict[str, str] | None = None,
    restricted: bool = False,
) -> tuple[int, bytes, bytes]:
    """Run a child process with fully awaited pipe cleanup.

    Windows' Proactor subprocess transports can outlive short pytest/app event
    loops even after ``communicate``.  A managed ``Popen`` in a worker thread
    avoids those transports while retaining cancellation/timeout cleanup.

    ``env``：None 表示继承**净化后**的父进程环境（``sanitized_exec_env``，
    A+ 阶段 5 / G-4）；传入完整副本则原样使用（调用方自行负责净化，
    python_exec 传入前已过 ``sanitized_exec_env``）。

    在这里做默认净化而不是各调用方自管，理由是这是**所有模型驱动子进程的
    唯一咽喉**：放调用方意味着每新增一个执行工具都要记得净化，漏一处就是
    密钥泄露面（本次修复正是 bash 漏了——run_python 修了、bash 没修）。
    """
    effective_env = sanitized_exec_env() if env is None else env
    if sys.platform == "win32":
        # Bug B：桌面应用（无控制台窗体）里 spawn cmd.exe 不能闪终端黑框，
        # win32 分支统一加 CREATE_NO_WINDOW（asyncio 分支仅 POSIX 走到）。
        popen_kwargs: dict = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "cwd": cwd,
            "creationflags": _CREATE_NO_WINDOW,
        }
        popen_kwargs["env"] = effective_env
        if restricted:
            popen_kwargs["creationflags"] |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        # On Windows, passing [cmd.exe, "/c", command] goes through list2cmdline(),
        # escaping inner `"` to `\"` which cmd.exe rejects ("文件名、目录名或卷标语法不正确").
        # Passing a raw string `f'"{shell}" /c "{command}"'` preserves cmd.exe quoting rules.
        popen_args: list[str] | str = args
        if (
            len(args) == 3
            and args[1].lower() == "/c"
            and os.path.basename(args[0]).lower() in {"cmd", "cmd.exe"}
        ):
            popen_args = f'"{args[0]}" /c "{args[2]}"'
        proc = subprocess.Popen(popen_args, **popen_kwargs)
        job = _windows_restricted_job(proc, timeout) if restricted else None
        try:
            stdout, stderr = await asyncio.to_thread(
                proc.communicate, timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            await asyncio.to_thread(_kill_windows_process_tree, proc, job)
            job = None
            raise asyncio.TimeoutError from exc
        except asyncio.CancelledError:
            await asyncio.to_thread(_kill_windows_process_tree, proc, job)
            job = None
            raise
        finally:
            _close_windows_job(job)
        return proc.returncode, stdout, stderr

    spawn_args = args
    child_env = effective_env
    if restricted:
        child_env = _posix_restricted_env(effective_env, timeout)
        spawn_args = _posix_restricted_argv(args)
    proc = await asyncio.create_subprocess_exec(
        *spawn_args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
        env=child_env,
        start_new_session=restricted,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (asyncio.CancelledError, asyncio.TimeoutError):
        await _kill_process(proc, kill_group=restricted)
        raise
    return (proc.returncode if proc.returncode is not None else -1), stdout, stderr


async def run_bash(
    command: str,
    timeout: int = 120,
    cwd: str = ".",
    restricted: bool = False,
) -> str:
    """Execute a bash command and return stdout + stderr.

    Args:
        command: The shell command to execute.
        timeout: Timeout in seconds (clamped to [1, 600]).
        cwd: Working directory for the command.
    """
    try:
        timeout_val = int(timeout)
    except (TypeError, ValueError):
        timeout_val = 120
    timeout = max(1, min(timeout_val, BASH_TIMEOUT_MAX_S))
    # R12 P1/A4：冻结态没有独立 Python——python/pip 调用只会把应用 exe
    # 再启动一遍（目标机「目录不存在」弹窗的直接成因）。逐段检查复合命令，
    # 命中即不 spawn、直接给出替代路径指引。
    if getattr(sys, "frozen", False) and any(
        _is_python_invocation(seg) for seg in _segments(command)
    ):
        return _FROZEN_PY_GUARD_MSG

    if _is_dotenv_read(command):
        return _DOTENV_GUARD_MSG

    if _is_sensitive_credential_access(command):
        return _SENSITIVE_CREDENTIAL_GUARD_MSG

    if _has_encoded_powershell(command):
        return _ENCODED_PWSH_GUARD_MSG

    if _PARENT_TRAVERSAL_RE.search(command):
        LOG.warning("Bash command contains parent-directory traversal (..): %s", command[:200])

    if not os.path.isdir(cwd):
        return f"Error: working directory does not exist: {cwd}"

    if sys.platform == "win32" and ("\n" in command.strip() or "\r" in command.strip()):
        return (
            "Error: Windows cmd.exe 不支持在 bash 工具中直接执行多行脚本"
            "（换行会导致后续命令静默丢失）。请改用单行命令（使用 && 连接），"
            "或改用 run_python 执行多行 Python 代码。"
        )

    if sys.platform == "win32" and _has_windows_mkdir_p_flag(command):
        return (
            "Error: Windows cmd.exe 的 `mkdir` / `md` 不支持 POSIX `-p` / `--parents` 参数"
            "（传 `-p` 会直接创建一个名为 `-p` 的垃圾目录）。"
            "Windows `mkdir` 默认递归创建父目录，去掉 `-p` 即可；"
            "或在 `run_python` 中使用 `Path(...).mkdir(parents=True, exist_ok=True)`。"
        )

    shell = "/bin/bash"
    if sys.platform == "win32":
        shell = os.environ.get("COMSPEC", "cmd.exe")
        args = [shell, "/c", command]
    else:
        if not os.path.exists(shell):
            shell = "/bin/sh"
        args = [shell, "-c", command]

    try:
        if restricted:
            returncode, stdout, stderr = await _run_process(
                args, cwd=cwd, timeout=timeout, restricted=True,
            )
        else:
            returncode, stdout, stderr = await _run_process(
                args, cwd=cwd, timeout=timeout,
            )
    except asyncio.TimeoutError:
        return f"Error: Command timed out after {timeout} seconds"
    except FileNotFoundError:
        return f"Error: Shell not found: {shell}"
    except Exception as e:
        return f"Error executing command: {e}"

    output_parts = []
    if stdout:
        # Bug A：cmd.exe 内建命令在中文 Windows 输出 GBK——utf-8 strict
        # 失败时回退本地编码，不再一律 replace 成乱码。
        output_parts.append(decode_process_output(stdout))
    if stderr:
        output_parts.append(decode_process_output(stderr))

    result = "\n".join(output_parts).strip()

    if returncode != 0:
        result = f"Exit code: {returncode}\n{result}"

    needs_win_hint = sys.platform == "win32" and (
        _starts_with_windows_posix_cmd(command)
        or bool(_WIN_NOT_RECOGNIZED_RE.search(result))
    )

    result = truncate_tool_output(result)
    if needs_win_hint:
        base = result or "(no output)"
        return f"{base}{_WINDOWS_POSIX_HINT}"

    return result or "(no output)"
