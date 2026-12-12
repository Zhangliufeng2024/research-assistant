"""Runtime dynamic Python workflow executor built on ``WorkflowContext``.

Allows a coordinator agent (via the ``run_workflow`` tool) or a preset
dynamic workflow run to compose and execute multi-agent research pipelines at
runtime using top-level ``await``, ``phase``, ``agent``, ``parallel``, and
``pipeline`` primitives with shared budget, cancellation, and live UI events.
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import inspect
import json
import os
import time
import traceback
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ..config import get_fast_model, get_writing_model, resolve_model
from ..constants import truncate_tool_output
from ..core import safe_resolve
from ..kernel.budget import BudgetExceededError
from ..kernel.events import EventKind, HookBus, HookVerdict
from ..tools.factory import build_tool_registry_async
from . import primitives as _primitives_mod
from .primitives import WorkflowContext, run_typed_agent

_ALLOWED_IMPORT_MODULES: frozenset[str] = frozenset({
    "json",
    "re",
    "math",
    "statistics",
    "collections",
    "itertools",
    "datetime",
    "functools",
    "typing",
    "asyncio",
    "dataclasses",
    "textwrap",
})

_MAX_WORKFLOW_STEPS: int = 200_000
_MAX_SCRIPT_CHARS: int = 32_000
_MAX_DYNAMIC_AGENTS: int = 32
_MAX_DYNAMIC_CONCURRENCY: int = 8
_MAX_AGENT_TURNS: int = 40
_MAX_POW_EXPONENT: int = 10_000
_INTERNAL_RESERVED_PREFIX: str = "_ra_"

_FORBIDDEN_NAMES: frozenset[str] = frozenset({
    "eval",
    "exec",
    "compile",
    "__import__",
    "open",
    "getattr",
    "setattr",
    "delattr",
    "globals",
    "locals",
    "vars",
    "dir",
    "breakpoint",
    "input",
    "type",
    "object",
})


#: 属性访问黑名单：即使拿到事件循环 / 模块对象，也不允许通过属性名触达
#: 子进程、网络监听与线程池。``_SafeAsyncio`` 本身已不暴露这些方法，
#: 这里是第二道防线（防止脚本通过 ``loop`` 或其它对象绕回）。
_FORBIDDEN_ATTRS: frozenset[str] = frozenset({
    "create_subprocess_exec",
    "create_subprocess_shell",
    "start_server",
    "open_connection",
    "open_unix_connection",
    "create_connection",
    "create_datagram_endpoint",
    "sock_connect",
    "sock_sendto",
    "run_in_executor",
    "to_thread",
    "run_coroutine_threadsafe",
    "run_until_complete",
    "get_running_loop",
    "get_event_loop",
    "new_event_loop",
    "get_loop",
    "subprocess_exec",
    "subprocess_shell",
    "connect_read_pipe",
    "connect_write_pipe",
    "create_unix_server",
    "call_soon_threadsafe",
    "stop",
    "close",
    "format",
    "format_map",
    "system",
    "popen",
    "cr_frame",
    "gi_frame",
    "ag_frame",
    "f_globals",
    "f_locals",
    "f_builtins",
    "f_back",
    "f_code",
    "tb_frame",
    "tb_next",
    "_task",
    "_runner",
    "_loop",
    "get_field",
    "vformat",
    "Formatter",
    # Sandbox escape / reflection / OS / process / frame attributes
    "eval",
    "exec",
    "compile",
    "open",
    "getattr",
    "setattr",
    "delattr",
    "globals",
    "locals",
    "vars",
    "dir",
    "type",
    "object",
    "sys",
    "os",
    "builtins",
    "modules",
    "inspect",
    "codecs",
    "subprocess",
    "attrgetter",
    "importlib",
    "shutil",
    "socket",
    "http",
    "ctypes",
    "signal",
    "threading",
    "multiprocessing",
    "gc",
    "traceback",
    "frame",
})


class _SafeTask:
    """Minimal awaitable proxy around ``asyncio.Task`` without exposing loop internals."""

    __slots__ = ("_task",)

    def __init__(self, task: asyncio.Task[Any]) -> None:
        self._task = task

    def __await__(self):
        return self._task.__await__()

    def cancel(self, msg: Any = None) -> bool:
        return self._task.cancel(msg)

    def done(self) -> bool:
        return self._task.done()

    def cancelled(self) -> bool:
        return self._task.cancelled()

    def result(self) -> Any:
        return self._task.result()

    def exception(self) -> BaseException | None:
        return self._task.exception()


class _SafeAsyncio:
    """Restricted ``asyncio`` surface exposed to dynamic workflow scripts.

    Only scheduling primitives needed by ``parallel`` / ``pipeline`` scripts
    are available. In particular there is **no** subprocess, socket, thread
    pool or loop-creation API — and because :func:`_restricted_import`
    returns this facade for ``import asyncio``, a script cannot recover the
    real module through ``__import__``.
    """

    TimeoutError = asyncio.TimeoutError
    Event = asyncio.Event
    Lock = asyncio.Lock
    Semaphore = asyncio.Semaphore
    Queue = asyncio.Queue
    sleep = staticmethod(asyncio.sleep)

    @staticmethod
    def _unwrap(item: Any) -> Any:
        return item._task if isinstance(item, _SafeTask) else item

    @classmethod
    def gather(cls, *coros_or_futures: Any, return_exceptions: bool = False) -> Any:
        return asyncio.gather(
            *(cls._unwrap(x) for x in coros_or_futures),
            return_exceptions=return_exceptions,
        )

    @classmethod
    def wait_for(cls, fut: Any, timeout: float | None) -> Any:
        return asyncio.wait_for(cls._unwrap(fut), timeout=timeout)

    @classmethod
    def wait(
        cls,
        fs: Iterable[Any],
        *,
        timeout: float | None = None,
        return_when: str = asyncio.ALL_COMPLETED,
    ) -> Any:
        return asyncio.wait(
            [cls._unwrap(x) for x in fs],
            timeout=timeout,
            return_when=return_when,
        )

    @classmethod
    def shield(cls, arg: Any) -> Any:
        return asyncio.shield(cls._unwrap(arg))

    @staticmethod
    def create_task(
        coro: Coroutine[Any, Any, Any],
        *,
        name: str | None = None,
    ) -> _SafeTask:
        if name is not None:
            return _SafeTask(asyncio.create_task(coro, name=name))
        return _SafeTask(asyncio.create_task(coro))


_SAFE_ASYNCIO = _SafeAsyncio()
_SAFE_ASYNCIO_EXPORTS: frozenset[str] = frozenset({
    "TimeoutError",
    "Event",
    "Lock",
    "Semaphore",
    "Queue",
    "sleep",
    "gather",
    "wait_for",
    "wait",
    "shield",
    "create_task",
})

_SAFE_MODULE_ALLOWLISTS: dict[str, frozenset[str]] = {
    "json": frozenset({
        "loads",
        "dumps",
        "load",
        "dump",
        "JSONDecodeError",
    }),
    "math": frozenset({
        "acos", "acosh", "asin", "asinh", "atan", "atan2", "atanh",
        "cbrt", "ceil", "comb", "copysign", "cos", "cosh", "degrees",
        "dist", "e", "erf", "erfc", "exp", "exp2", "expm1", "fabs",
        "factorial", "floor", "fma", "fmod", "frexp", "fsum", "gamma",
        "gcd", "hypot", "inf", "isclose", "isfinite", "isinf", "isnan",
        "isqrt", "lcm", "ldexp", "lgamma", "log", "log10", "log1p",
        "log2", "modf", "nan", "nextafter", "perm", "pi", "pow", "prod",
        "radians", "remainder", "sin", "sinh", "sqrt", "sumprod", "tan",
        "tanh", "tau", "trunc", "ulp",
    }),
    "statistics": frozenset({
        "NormalDist",
        "StatisticsError",
        "correlation",
        "covariance",
        "fmean",
        "geometric_mean",
        "harmonic_mean",
        "linear_regression",
        "mean",
        "median",
        "median_grouped",
        "median_high",
        "median_low",
        "mode",
        "multimode",
        "pstdev",
        "pvariance",
        "quantiles",
        "stdev",
        "variance",
    }),
    "re": frozenset({
        "A", "ASCII", "DOTALL", "I", "IGNORECASE", "L", "LOCALE", "M",
        "MULTILINE", "NOFLAG", "Pattern", "Match", "S", "U", "UNICODE",
        "VERBOSE", "X", "compile", "error", "escape", "findall",
        "finditer", "fullmatch", "match", "search", "split", "sub",
        "subn",
    }),
    "datetime": frozenset({
        "UTC",
        "date",
        "datetime",
        "time",
        "timedelta",
        "timezone",
    }),
    "collections": frozenset({
        "ChainMap",
        "Counter",
        "OrderedDict",
        "UserDict",
        "UserList",
        "UserString",
        "defaultdict",
        "deque",
        "namedtuple",
    }),
    "collections.abc": frozenset({
        "Awaitable",
        "Callable",
        "Collection",
        "Container",
        "Coroutine",
        "Generator",
        "Hashable",
        "Iterable",
        "Iterator",
        "Mapping",
        "MutableMapping",
        "MutableSequence",
        "MutableSet",
        "Reversible",
        "Sequence",
        "Set",
        "Sized",
    }),
    "itertools": frozenset({
        "accumulate",
        "batched",
        "chain",
        "combinations",
        "combinations_with_replacement",
        "compress",
        "dropwhile",
        "filterfalse",
        "groupby",
        "islice",
        "pairwise",
        "permutations",
        "product",
        "starmap",
        "takewhile",
        "tee",
        "zip_longest",
    }),
    "functools": frozenset({
        "partial",
        "reduce",
        "lru_cache",
    }),
    "dataclasses": frozenset({
        "dataclass",
        "field",
        "asdict",
        "astuple",
        "is_dataclass",
        "replace",
    }),
    "typing": frozenset({
        "Any",
        "Dict",
        "List",
        "Optional",
        "Tuple",
        "Set",
        "FrozenSet",
        "Union",
        "Sequence",
        "Mapping",
        "MutableMapping",
        "MutableSequence",
        "Iterable",
        "Iterator",
        "Callable",
        "Awaitable",
        "Coroutine",
        "Literal",
        "TypeVar",
        "NamedTuple",
        "TypedDict",
        "Final",
        "cast",
    }),
    "textwrap": frozenset({
        "dedent",
        "indent",
        "fill",
        "wrap",
        "shorten",
    }),
}


class _SafeModuleProxy:
    """Read-only proxy exposing only allowlisted pure functions/types of a module."""

    __slots__ = ("_name", "_exports")

    def __init__(self, name: str, exports: dict[str, Any]) -> None:
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_exports", dict(exports))

    def __getattribute__(self, attr: str) -> Any:
        exports = object.__getattribute__(self, "_exports")
        if attr in exports:
            return exports[attr]
        if attr == "__name__":
            return object.__getattribute__(self, "_name")
        mod_name = object.__getattribute__(self, "_name")
        raise AttributeError(f"module '{mod_name}' has no attribute '{attr}'")

    def __setattr__(self, attr: str, value: Any) -> None:
        mod_name = object.__getattribute__(self, "_name")
        raise AttributeError(f"module '{mod_name}' is read-only")

    def __delattr__(self, attr: str) -> None:
        mod_name = object.__getattribute__(self, "_name")
        raise AttributeError(f"module '{mod_name}' is read-only")

    def __dir__(self) -> list[str]:
        return sorted(object.__getattribute__(self, "_exports").keys())

    def __repr__(self) -> str:
        return f"<safe module '{object.__getattribute__(self, '_name')}'>"


def _build_safe_module_proxies() -> dict[str, _SafeModuleProxy]:
    proxies: dict[str, _SafeModuleProxy] = {}
    for mod_name, allowlist in _SAFE_MODULE_ALLOWLISTS.items():
        real_mod = importlib.import_module(mod_name)
        exports: dict[str, Any] = {}
        for attr in allowlist:
            if not hasattr(real_mod, attr):
                continue
            val = getattr(real_mod, attr)
            if inspect.ismodule(val):
                continue
            exports[attr] = val
        proxies[mod_name] = _SafeModuleProxy(mod_name, exports)
    return proxies


_SAFE_MODULE_PROXIES: dict[str, _SafeModuleProxy] = _build_safe_module_proxies()


class _FencedPath:
    """``pathlib.Path`` stand-in confined to the workflow's work directories.

    Every filesystem operation first resolves the target with
    :func:`~research_assistant.core.safe_resolve` against ``roots`` and
    raises ``ValueError`` when it escapes. Relative paths are anchored to
    the first root (the workflow ``work_dir``) instead of the process cwd,
    so a script cannot read or write outside the run's workspace.
    """

    __slots__ = ("_path", "_roots")

    # 显式标注：``Path(*raw)`` 的 Any 参数会让 mypy 无法推断属性类型
    _path: Path
    _roots: tuple[Path, ...]

    def __init__(self, *parts: Any, roots: tuple[Path, ...] = ()) -> None:
        raw: list[Any] = []
        for part in parts:
            raw.append(part._path if isinstance(part, _FencedPath) else part)
        self._path = Path(*raw) if raw else Path()
        self._roots = tuple(roots) or (Path.cwd().resolve(),)

    # -- internals ---------------------------------------------------------

    def _fence(self, target: Path | None = None) -> Path:
        candidate = self._path if target is None else target
        # ``anchor`` 而非 ``is_absolute``：Windows 上 "/etc/passwd" 没有盘符，
        # ``is_absolute()`` 为 False，但它指向当前盘根目录，绝不能当相对路径拼接。
        if not candidate.anchor:
            candidate = self._roots[0] / candidate
        for root in self._roots:
            try:
                return safe_resolve(candidate, root)
            except ValueError:
                continue
        raise ValueError(f"安全校验拒绝：路径越界 '{candidate}'")

    def _wrap(self, path: Path) -> _FencedPath:
        return _FencedPath(path, roots=self._roots)

    def _dest(self, other: Any) -> Path:
        target = other._path if isinstance(other, _FencedPath) else Path(other)
        return target if target.anchor else self._path.parent / target

    # -- path algebra (returns fenced instances) ---------------------------

    def __truediv__(self, other: Any) -> _FencedPath:
        other_path = other._path if isinstance(other, _FencedPath) else other
        return self._wrap(self._path / other_path)

    def joinpath(self, *others: Any) -> _FencedPath:
        result = self._path
        for other in others:
            result = result / (other._path if isinstance(other, _FencedPath) else other)
        return self._wrap(result)

    def with_name(self, name: str) -> _FencedPath:
        return self._wrap(self._path.with_name(name))

    def with_stem(self, stem: str) -> _FencedPath:
        return self._wrap(self._path.with_stem(stem))

    def with_suffix(self, suffix: str) -> _FencedPath:
        return self._wrap(self._path.with_suffix(suffix))

    def resolve(self) -> _FencedPath:
        return self._wrap(self._fence())

    def absolute(self) -> _FencedPath:
        return self._wrap(self._fence())

    def expanduser(self) -> _FencedPath:
        return self._wrap(self._fence(self._path.expanduser()))

    @property
    def parent(self) -> _FencedPath:
        return self._wrap(self._path.parent)

    @property
    def parents(self) -> tuple[_FencedPath, ...]:
        return tuple(self._wrap(p) for p in self._path.parents)

    @property
    def name(self) -> str:
        return self._path.name

    @property
    def stem(self) -> str:
        return self._path.stem

    @property
    def suffix(self) -> str:
        return self._path.suffix

    @property
    def suffixes(self) -> list[str]:
        return self._path.suffixes

    @property
    def parts(self) -> tuple[str, ...]:
        return self._path.parts

    @property
    def anchor(self) -> str:
        return self._path.anchor

    def as_posix(self) -> str:
        return self._path.as_posix()

    def __str__(self) -> str:
        return str(self._path)

    def __repr__(self) -> str:
        return f"_FencedPath({str(self._path)!r})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _FencedPath) and self._path == other._path

    def __hash__(self) -> int:
        return hash(self._path)

    # -- read-only inspection ---------------------------------------------

    def exists(self, **kwargs: Any) -> bool:
        return self._fence().exists(**kwargs)

    def is_file(self, **kwargs: Any) -> bool:
        return self._fence().is_file(**kwargs)

    def is_dir(self, **kwargs: Any) -> bool:
        return self._fence().is_dir(**kwargs)

    def is_symlink(self) -> bool:
        return self._fence().is_symlink()

    def stat(self, **kwargs: Any) -> Any:
        return self._fence().stat(**kwargs)

    def lstat(self) -> Any:
        return self._fence().lstat()

    def read_text(self, encoding: str | None = None, errors: str | None = None) -> str:
        return self._fence().read_text(encoding=encoding, errors=errors)

    def read_bytes(self) -> bytes:
        return self._fence().read_bytes()

    def _iter_fenced(
        self,
        paths: Iterable[Path],
        *,
        exclude_self: bool = False,
        base: Path | None = None,
    ) -> Iterable[_FencedPath]:
        for child in paths:
            try:
                fenced = self._fence(child)
            except ValueError:
                continue
            if exclude_self and base is not None and fenced == base:
                continue
            yield self._wrap(fenced)

    def iterdir(self) -> Iterable[_FencedPath]:
        base = self._fence()
        yield from self._iter_fenced(base.iterdir())

    def glob(self, pattern: str, **kwargs: Any) -> Iterable[_FencedPath]:
        if Path(pattern).anchor:
            raise ValueError(f"安全校验拒绝：glob 不允许绝对路径模式 '{pattern}'")
        base = self._fence()
        has_parent_ref = ".." in Path(pattern).parts
        yield from self._iter_fenced(
            base.glob(pattern, **kwargs),
            exclude_self=has_parent_ref,
            base=base,
        )

    def rglob(self, pattern: str, **kwargs: Any) -> Iterable[_FencedPath]:
        if Path(pattern).anchor:
            raise ValueError(f"安全校验拒绝：rglob 不允许绝对路径模式 '{pattern}'")
        base = self._fence()
        has_parent_ref = ".." in Path(pattern).parts
        yield from self._iter_fenced(
            base.rglob(pattern, **kwargs),
            exclude_self=has_parent_ref,
            base=base,
        )

    # -- writes (fenced on both ends) -------------------------------------

    def write_text(
        self,
        data: str,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> int:
        return self._fence().write_text(
            data, encoding=encoding, errors=errors, newline=newline,
        )

    def write_bytes(self, data: bytes) -> int:
        return self._fence().write_bytes(data)

    def open(
        self,
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> Any:
        return self._fence().open(
            mode, buffering=buffering, encoding=encoding, errors=errors, newline=newline,
        )

    def touch(self, mode: int = 0o666, exist_ok: bool = True) -> None:
        self._fence().touch(mode=mode, exist_ok=exist_ok)

    def mkdir(
        self,
        mode: int = 0o777,
        parents: bool = False,
        exist_ok: bool = False,
    ) -> None:
        self._fence().mkdir(mode=mode, parents=parents, exist_ok=exist_ok)

    def unlink(self, missing_ok: bool = False) -> None:
        self._fence().unlink(missing_ok=missing_ok)

    def rmdir(self) -> None:
        self._fence().rmdir()

    def rename(self, target: Any) -> _FencedPath:
        return self._wrap(self._fence().rename(self._fence(self._dest(target))))

    def replace(self, target: Any) -> _FencedPath:
        return self._wrap(self._fence().replace(self._fence(self._dest(target))))

    def samefile(self, other_path: Any) -> bool:
        return self._fence().samefile(self._fence(self._dest(other_path)))


def _restricted_import(
    name: str,
    globals: dict[str, Any] | None = None,
    locals: dict[str, Any] | None = None,
    fromlist: Sequence[str] = (),
    level: int = 0,
) -> Any:
    if level != 0:
        raise ImportError("安全校验拒绝：禁止使用相对导入")
    mod_name = str(name)
    top_module = mod_name.split(".", 1)[0]
    if top_module not in _ALLOWED_IMPORT_MODULES:
        raise ImportError(f"安全校验拒绝：禁止导入非白名单模块 '{name}'")
    if top_module == "asyncio":
        # 返回受限 facade，而不是真实模块：否则脚本可以用
        # ``__import__("asyncio").create_subprocess_shell(...)`` 绕开
        # namespace 里被替换掉的 ``asyncio``。
        if mod_name != "asyncio":
            raise ImportError("安全校验拒绝：禁止导入 asyncio 子模块")
        target: Any = _SAFE_ASYNCIO
    elif mod_name in _SAFE_MODULE_PROXIES:
        target = _SAFE_MODULE_PROXIES[mod_name]
    else:
        raise ImportError(f"安全校验拒绝：禁止导入非白名单子模块 '{name}'")

    if fromlist:
        for item in fromlist:
            item_str = str(item)
            if (
                item_str == "*"
                or item_str.startswith("_")
                or item_str in _FORBIDDEN_NAMES
                or item_str in _FORBIDDEN_ATTRS
            ):
                raise ImportError(f"安全校验拒绝：禁止从 '{name}' 导入 '{item_str}'")
            if not hasattr(target, item_str):
                raise ImportError(f"安全校验拒绝：模块 '{name}' 未暴露 '{item_str}'")
    return target


def _safe_pow(base: Any, exp: Any, mod: Any = None) -> Any:
    """Guarded ``pow()`` preventing exponential memory/CPU DoS on large exponents."""
    if mod is None and isinstance(exp, (int, float)) and abs(exp) > _MAX_POW_EXPONENT:
        if isinstance(base, (int, float)) and abs(base) > 1:
            raise ValueError(f"安全校验拒绝：禁止大指数幂运算 (exp={exp})")
    return pow(base, exp) if mod is None else pow(base, exp, mod)


_SAFE_BUILTINS: dict[str, Any] = {
    "__import__": _restricted_import,
    # Constants
    "True": True,
    "False": False,
    "None": None,
    "Ellipsis": Ellipsis,
    "NotImplemented": NotImplemented,
    # Safe basic types & constructors
    "bool": bool,
    "int": int,
    "float": float,
    "complex": complex,
    "str": str,
    "bytes": bytes,
    "bytearray": bytearray,
    "list": list,
    "tuple": tuple,
    "dict": dict,
    "set": set,
    "frozenset": frozenset,
    "slice": slice,
    "range": range,
    "enumerate": enumerate,
    "zip": zip,
    "map": map,
    "filter": filter,
    "reversed": reversed,
    "sorted": sorted,
    # Safe math / collection / iteration helpers
    "abs": abs,
    "all": all,
    "any": any,
    "ascii": ascii,
    "bin": bin,
    "callable": callable,
    "chr": chr,
    "divmod": divmod,
    "format": format,
    "hash": hash,
    "hex": hex,
    "id": id,
    "isinstance": isinstance,
    "issubclass": issubclass,
    "iter": iter,
    "len": len,
    "max": max,
    "min": min,
    "next": next,
    "oct": oct,
    "ord": ord,
    "pow": _safe_pow,
    "repr": repr,
    "round": round,
    "sum": sum,
    # Common exceptions (BaseException intentionally excluded so scripts
    # cannot swallow asyncio.CancelledError with ``except BaseException:``).
    "Exception": Exception,
    "ArithmeticError": ArithmeticError,
    "AssertionError": AssertionError,
    "AttributeError": AttributeError,
    "EOFError": EOFError,
    "ImportError": ImportError,
    "IndexError": IndexError,
    "KeyError": KeyError,
    "LookupError": LookupError,
    "MemoryError": MemoryError,
    "NameError": NameError,
    "NotImplementedError": NotImplementedError,
    "OSError": OSError,
    "OverflowError": OverflowError,
    "RecursionError": RecursionError,
    "RuntimeError": RuntimeError,
    "StopIteration": StopIteration,
    "StopAsyncIteration": StopAsyncIteration,
    "SyntaxError": SyntaxError,
    "SystemError": SystemError,
    "TypeError": TypeError,
    "UnboundLocalError": UnboundLocalError,
    "UnicodeError": UnicodeError,
    "ValueError": ValueError,
    "ZeroDivisionError": ZeroDivisionError,
}


@dataclass(frozen=True)
class _SafeWorkflowContextView:
    """Read-only subset of workflow metadata safe to expose to dynamic scripts."""

    work_dir: Path
    output_dir: Path
    model: str
    max_concurrency: int


class _WorkflowAbortError(BaseException):
    """Internal abort signal raised when a script exceeds step, time, or cancel limits."""

    def __init__(self, reason: str, *, cancelled: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.cancelled = cancelled


class _LoopGuardTransformer(ast.NodeTransformer):
    """Insert ``_ra_tick()`` at loop and function entries to prevent sync CPU DoS."""

    @staticmethod
    def _make_tick_stmt(anchor: ast.AST) -> ast.Expr:
        stmt = ast.Expr(
            value=ast.Call(
                func=ast.Name(id="_ra_tick", ctx=ast.Load()),
                args=[],
                keywords=[],
            )
        )
        return ast.copy_location(stmt, anchor)

    @staticmethod
    def _make_tick_filter(anchor: ast.AST) -> ast.UnaryOp:
        expr = ast.UnaryOp(
            op=ast.Not(),
            operand=ast.Call(
                func=ast.Name(id="_ra_tick", ctx=ast.Load()),
                args=[],
                keywords=[],
            ),
        )
        return ast.copy_location(expr, anchor)

    def _prepend_tick(
        self,
        body: list[ast.stmt],
        anchor: ast.AST,
        *,
        preserve_preamble: bool = False,
    ) -> None:
        insert_idx = 0
        if preserve_preamble and body:
            first = body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                insert_idx = 1
            while insert_idx < len(body) and isinstance(
                body[insert_idx], (ast.Global, ast.Nonlocal)
            ):
                insert_idx += 1
        body.insert(insert_idx, self._make_tick_stmt(anchor))

    def visit_While(self, node: ast.While) -> ast.AST:
        self.generic_visit(node)
        self._prepend_tick(node.body, node)
        return node

    def visit_For(self, node: ast.For) -> ast.AST:
        self.generic_visit(node)
        self._prepend_tick(node.body, node)
        return node

    def visit_AsyncFor(self, node: ast.AsyncFor) -> ast.AST:
        self.generic_visit(node)
        self._prepend_tick(node.body, node)
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        self.generic_visit(node)
        self._prepend_tick(node.body, node, preserve_preamble=True)
        return node

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        self.generic_visit(node)
        self._prepend_tick(node.body, node, preserve_preamble=True)
        return node

    def _guard_comp(
        self,
        node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp,
    ) -> ast.AST:
        self.generic_visit(node)
        for comp in node.generators:
            comp.ifs.insert(0, self._make_tick_filter(node))
        return node

    def visit_ListComp(self, node: ast.ListComp) -> ast.AST:
        return self._guard_comp(node)

    def visit_SetComp(self, node: ast.SetComp) -> ast.AST:
        return self._guard_comp(node)

    def visit_DictComp(self, node: ast.DictComp) -> ast.AST:
        return self._guard_comp(node)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> ast.AST:
        return self._guard_comp(node)


_FORBIDDEN_ITERTOOLS_ATTRS: frozenset[str] = frozenset({"count", "cycle", "repeat"})


def _extract_const_number(node: ast.AST) -> int | float | None:
    """Extract a numeric literal (supporting unary ``+``/``-``); returns None otherwise."""
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        return None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        inner = node.operand
        if (
            isinstance(inner, ast.Constant)
            and isinstance(inner.value, (int, float))
            and not isinstance(inner.value, bool)
        ):
            return -inner.value if isinstance(node.op, ast.USub) else inner.value
    return None


def _check_reserved_identifier(name: str, lineno: int) -> None:
    if name.startswith(_INTERNAL_RESERVED_PREFIX):
        raise ValueError(
            f"安全校验拒绝：禁止使用保留前缀标识符 '{name}'（第 {lineno} 行）"
        )


def _validate_ast_tree(tree: ast.Module) -> None:
    """Statically validate parsed *tree* AST before transforming and compiling."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top_module = alias.name.split(".", 1)[0]
                if top_module not in _ALLOWED_IMPORT_MODULES:
                    raise ValueError(
                        f"安全校验拒绝：禁止导入非白名单模块 '{alias.name}'（第 {node.lineno} 行）"
                    )
                if alias.name != "asyncio" and alias.name not in _SAFE_MODULE_PROXIES:
                    raise ValueError(
                        f"安全校验拒绝：禁止导入非白名单子模块 '{alias.name}'（第 {node.lineno} 行）"
                    )
                if alias.asname is not None:
                    _check_reserved_identifier(alias.asname, node.lineno)
                    if (
                        alias.asname.startswith("_")
                        or alias.asname in _FORBIDDEN_NAMES
                        or alias.asname in _FORBIDDEN_ATTRS
                    ):
                        raise ValueError(
                            f"安全校验拒绝：禁止使用危险导入别名 '{alias.asname}'（第 {node.lineno} 行）"
                        )
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0 or not node.module:
                raise ValueError(
                    f"安全校验拒绝：禁止使用相对导入（第 {node.lineno} 行）"
                )
            top_module = node.module.split(".", 1)[0]
            if top_module not in _ALLOWED_IMPORT_MODULES:
                raise ValueError(
                    f"安全校验拒绝：禁止导入非白名单模块 '{node.module}'（第 {node.lineno} 行）"
                )
            if node.module != "asyncio" and node.module not in _SAFE_MODULE_PROXIES:
                raise ValueError(
                    f"安全校验拒绝：禁止导入非白名单子模块 '{node.module}'（第 {node.lineno} 行）"
                )
            allowed_exports = (
                _SAFE_ASYNCIO_EXPORTS
                if node.module == "asyncio"
                else _SAFE_MODULE_ALLOWLISTS[node.module]
            )
            for alias in node.names:
                if alias.name == "*":
                    raise ValueError(
                        f"安全校验拒绝：禁止使用通配符导入 '*'（第 {node.lineno} 行）"
                    )
                _check_reserved_identifier(alias.name, node.lineno)
                if (
                    alias.name.startswith("_")
                    or alias.name in _FORBIDDEN_NAMES
                    or alias.name in _FORBIDDEN_ATTRS
                    or alias.name not in allowed_exports
                ):
                    raise ValueError(
                        f"安全校验拒绝：禁止从 '{node.module}' 导入 '{alias.name}'（第 {node.lineno} 行）"
                    )
                if alias.asname is not None:
                    _check_reserved_identifier(alias.asname, node.lineno)
                    if (
                        alias.asname.startswith("_")
                        or alias.asname in _FORBIDDEN_NAMES
                        or alias.asname in _FORBIDDEN_ATTRS
                    ):
                        raise ValueError(
                            f"安全校验拒绝：禁止使用危险导入别名 '{alias.asname}'（第 {node.lineno} 行）"
                        )
        elif isinstance(node, ast.ExceptHandler):
            if node.type is None:
                raise ValueError(
                    f"安全校验拒绝：禁止使用裸 except:（第 {node.lineno} 行）"
                )
            if node.name:
                _check_reserved_identifier(node.name, node.lineno)
            for sub in ast.walk(node.type):
                if isinstance(sub, ast.Name):
                    if sub.id == "BaseException":
                        raise ValueError(
                            f"安全校验拒绝：禁止捕获 BaseException（NameError: BaseException 未在沙箱中暴露，第 {node.lineno} 行）"
                        )
                    if sub.id == "CancelledError":
                        raise ValueError(
                            f"安全校验拒绝：禁止捕获 CancelledError（第 {node.lineno} 行）"
                        )
                elif isinstance(sub, ast.Attribute) and sub.attr in {
                    "BaseException",
                    "CancelledError",
                }:
                    raise ValueError(
                        f"安全校验拒绝：禁止捕获 {sub.attr}（第 {node.lineno} 行）"
                    )
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                raise ValueError(
                    f"安全校验拒绝：禁止访问双下划线属性 '{node.attr}'（第 {node.lineno} 行）"
                )
            if node.attr.startswith("_"):
                raise ValueError(
                    f"安全校验拒绝：禁止访问私有属性 '{node.attr}'（第 {node.lineno} 行）"
                )
            if node.attr in _FORBIDDEN_ATTRS:
                raise ValueError(
                    f"安全校验拒绝：禁止调用危险属性 '{node.attr}'（第 {node.lineno} 行）"
                )
            if (
                isinstance(node.value, ast.Name)
                and node.value.id == "itertools"
                and node.attr in _FORBIDDEN_ITERTOOLS_ATTRS
            ):
                raise ValueError(
                    f"安全校验拒绝：禁止使用无限迭代器 'itertools.{node.attr}'（第 {node.lineno} 行）"
                )
        elif isinstance(node, ast.Name):
            _check_reserved_identifier(node.id, node.lineno)
            if node.id in _FORBIDDEN_NAMES or node.id.startswith("__"):
                raise ValueError(
                    f"安全校验拒绝：禁止引用危险内置或双下划线名称 '{node.id}'（第 {node.lineno} 行）"
                )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            _check_reserved_identifier(node.name, node.lineno)
        elif isinstance(node, ast.arg):
            _check_reserved_identifier(node.arg, node.lineno)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            for ident in node.names:
                _check_reserved_identifier(ident, node.lineno)
        elif hasattr(ast, "MatchAs") and isinstance(node, ast.MatchAs):
            if node.name:
                _check_reserved_identifier(node.name, getattr(node, "lineno", 0))
        elif hasattr(ast, "MatchStar") and isinstance(node, ast.MatchStar):
            if node.name:
                _check_reserved_identifier(node.name, getattr(node, "lineno", 0))
        elif hasattr(ast, "MatchMapping") and isinstance(node, ast.MatchMapping):
            if node.rest:
                _check_reserved_identifier(node.rest, getattr(node, "lineno", 0))
        elif hasattr(ast, "MatchClass") and isinstance(node, ast.MatchClass):
            for attr_name in node.kwd_attrs:
                if attr_name.startswith("_") or attr_name in _FORBIDDEN_ATTRS:
                    raise ValueError(
                        f"安全校验拒绝：禁止在模式匹配中访问危险属性 '{attr_name}'（第 {getattr(node, 'lineno', 0)} 行）"
                    )
        elif (
            isinstance(node, (ast.BinOp, ast.AugAssign))
            and isinstance(node.op, (ast.Pow, ast.LShift))
        ):
            rhs = node.right if isinstance(node, ast.BinOp) else node.value
            rhs_val = _extract_const_number(rhs)
            if rhs_val is None:
                raise ValueError(
                    f"安全校验拒绝：禁止非常量右操作数的幂或位移运算（第 {node.lineno} 行）"
                )
            if abs(rhs_val) > _MAX_POW_EXPONENT:
                raise ValueError(
                    f"安全校验拒绝：禁止超大指数或位移运算（第 {node.lineno} 行）"
                )


def _validate_workflow_ast(script: str) -> None:
    """Statically validate *script* AST before compiling and executing."""
    tree = ast.parse(script, filename="<dynamic_workflow>", mode="exec")
    _validate_ast_tree(tree)


@dataclass
class DynamicWorkflowResult:
    """Structured result returned by :func:`execute_dynamic_workflow`."""

    success: bool
    result: Any = None
    error: str | None = None
    cancelled: bool = False
    logs: list[str] = field(default_factory=list)
    phases: list[str] = field(default_factory=list)
    agent_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    elapsed_seconds: float = 0.0
    budget_snapshot: dict[str, Any] = field(default_factory=dict)

    def to_summary(self) -> str:
        """Format a concise text summary suitable for returning to an agent."""
        status = (
            "cancelled" if self.cancelled
            else ("success" if self.success else "failed")
        )
        lines = [
            f"Dynamic workflow {status} in {self.elapsed_seconds:.2f}s.",
        ]
        if self.phases:
            lines.append(f"Phases: {' -> '.join(self.phases)}")
        if self.agent_results:
            done_count = sum(
                1 for v in self.agent_results.values() if v.get("status") == "done"
            )
            lines.append(
                f"Agents: {done_count}/{len(self.agent_results)} completed",
            )
        if self.error:
            lines.append(f"Error: {self.error}")
        if self.logs:
            recent_logs = "\n".join(self.logs[-12:])
            lines.append(f"Logs:\n{recent_logs}")
        if self.result is not None:
            if isinstance(self.result, str):
                rendered = self.result
            else:
                try:
                    rendered = json.dumps(self.result, ensure_ascii=False, indent=2, default=str)
                except Exception:
                    rendered = repr(self.result)
            lines.append(f"Result:\n{rendered}")
        return truncate_tool_output("\n\n".join(lines))


class _AgentCall:
    """Lazy awaitable handle returned by the script ``agent(...)`` primitive.

    Keeping ``agent(...)`` lazy allows callers to both ``await agent(...)``
    directly and pass ``[agent(...), agent(...)]`` to ``parallel(...)`` where
    the concurrency semaphore governs actual start times.
    """

    def __init__(self, runner: Callable[[], Coroutine[Any, Any, Any]], agent_id: str, role: str) -> None:
        self._runner = runner
        self.agent_id = agent_id
        self.role = role
        self._task: asyncio.Task[Any] | None = None

    def __await__(self):
        return self.run().__await__()

    async def run(self) -> Any:
        if self._task is None:
            self._task = asyncio.create_task(self._runner())
        return await self._task


def _resolve_dynamic_model(ctx: WorkflowContext, model: str | None) -> str:
    tier = (model or "inherit").strip()
    base = ctx.model or resolve_model(None)
    lower = tier.lower()
    if not lower or lower == "inherit":
        return base
    if lower in {"fast", "flash", "flash_lite"}:
        return get_fast_model(default=base) or base
    if lower in {"writing", "pro"}:
        return get_writing_model(default=base) or base
    return tier


def _extract_script_lineno(exc: BaseException) -> int | None:
    if isinstance(exc, SyntaxError) and exc.lineno:
        return exc.lineno
    tb = exc.__traceback__
    found: int | None = None
    while tb is not None:
        if tb.tb_frame.f_code.co_filename == "<dynamic_workflow>":
            found = tb.tb_lineno
        tb = tb.tb_next
    return found


def _format_script_error(exc: BaseException) -> str:
    lineno = _extract_script_lineno(exc)
    loc = f" (line {lineno})" if lineno is not None else ""
    msg = str(exc).strip()
    return f"{type(exc).__name__}{loc}: {msg}" if msg else f"{type(exc).__name__}{loc}"


# Private per-run API key registry so ``ctx`` inside script closures never holds
# ``api_key`` directly (prevents closure inspection / format-string leaks).
_WORKFLOW_API_KEYS: dict[str, str | None] = {}


async def execute_dynamic_workflow(
    script: str,
    ctx: WorkflowContext,
    *,
    description: str = "",
    args: dict[str, Any] | None = None,
    max_concurrency: int | None = None,
    timeout_seconds: float = 600.0,
) -> DynamicWorkflowResult:
    """Compile and execute a dynamic Python orchestration script inside *ctx*."""
    started = time.monotonic()
    title = description.strip() or "动态工作流"
    logs: list[str] = []
    phases_seen: list[str] = []
    agent_results: dict[str, dict[str, Any]] = {}
    if len(script or "") > _MAX_SCRIPT_CHARS:
        return DynamicWorkflowResult(
            success=False,
            error=f"安全校验拒绝：动态编排脚本过长（{len(script)} > {_MAX_SCRIPT_CHARS} 字符）",
            elapsed_seconds=round(time.monotonic() - started, 3),
            budget_snapshot=ctx.budget.snapshot() if ctx.budget else {},
        )
    eff_concurrency = max(
        1,
        min(_MAX_DYNAMIC_CONCURRENCY, int(max_concurrency or ctx.max_concurrency or 4)),
    )

    run_secret_id = uuid.uuid4().hex
    _WORKFLOW_API_KEYS[run_secret_id] = ctx.api_key
    orig_llm_factory = ctx.llm_client_factory

    def _scoped_llm_factory(**kw: Any) -> Any:
        kw["api_key"] = _WORKFLOW_API_KEYS.get(run_secret_id)
        if orig_llm_factory is not None:
            return orig_llm_factory(**kw)
        return _primitives_mod.create_llm_client(**kw)

    # Nested closures only reference ``runtime_ctx`` (with ``api_key=None``),
    # never the raw ``ctx`` carrying credentials.
    runtime_ctx = replace(
        ctx,
        api_key=None,
        llm_client_factory=_scoped_llm_factory,
    )

    try:
        return await _execute_dynamic_workflow_inner(
            script,
            runtime_ctx,
            title=title,
            started=started,
            logs=logs,
            phases_seen=phases_seen,
            agent_results=agent_results,
            eff_concurrency=eff_concurrency,
            args=args,
            timeout_seconds=timeout_seconds,
        )
    finally:
        _WORKFLOW_API_KEYS.pop(run_secret_id, None)


async def _execute_dynamic_workflow_inner(
    script: str,
    ctx: WorkflowContext,
    *,
    title: str,
    started: float,
    logs: list[str],
    phases_seen: list[str],
    agent_results: dict[str, dict[str, Any]],
    eff_concurrency: int,
    args: dict[str, Any] | None,
    timeout_seconds: float,
) -> DynamicWorkflowResult:
    pending_emits: list[asyncio.Task[Any]] = []

    async def _await_sink(aw: Awaitable[Any]) -> None:
        try:
            await aw
        except Exception:
            pass

    def _emit_nowait(payload: dict[str, Any]) -> None:
        sink = ctx.event_sink
        if sink is None:
            return
        try:
            res = sink(payload)
            if inspect.isawaitable(res):
                pending_emits.append(asyncio.create_task(_await_sink(res)))
        except Exception:
            pass

    async def _flush_emits() -> None:
        while pending_emits:
            batch = list(pending_emits)
            pending_emits.clear()
            await asyncio.gather(*batch, return_exceptions=True)

    async def _emit(payload: dict[str, Any]) -> None:
        await _flush_emits()
        sink = ctx.event_sink
        if sink is None:
            return
        try:
            res = sink(payload)
            if inspect.isawaitable(res):
                await res
        except Exception:
            pass

    imperative_phase: list[str | None] = [None]

    async def _close_imperative_phase(status: str = "done") -> None:
        active = imperative_phase[0]
        if active is not None:
            imperative_phase[0] = None
            await _emit({"type": "phase", "phase": active, "status": status})

    class _PhaseHandle:
        def __init__(self, name: str) -> None:
            self.name = name
            self._entered = False

        async def __aenter__(self) -> _PhaseHandle:
            self._entered = True
            if imperative_phase[0] == self.name:
                imperative_phase[0] = None
            return self

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
            status = "failed" if exc_type is not None else "done"
            await _emit({"type": "phase", "phase": self.name, "status": status})
            return False

    def phase(name: str) -> _PhaseHandle:
        phase_name = str(name).strip() or "Stage"
        prev = imperative_phase[0]
        if prev is not None and prev != phase_name:
            imperative_phase[0] = None
            _emit_nowait({"type": "phase", "phase": prev, "status": "done"})
        if not phases_seen or phases_seen[-1] != phase_name:
            phases_seen.append(phase_name)
        imperative_phase[0] = phase_name
        _emit_nowait({"type": "phase", "phase": phase_name, "status": "running"})
        return _PhaseHandle(phase_name)

    def log(*values: Any, sep: str = " ", end: str = "") -> None:
        text = sep.join(str(v) for v in values) + ("" if end in {"", "\n"} else end)
        for line in (text.splitlines() or [text]):
            clipped = line[:2000]
            logs.append(clipped)
            _emit_nowait({"type": "workflow_log", "message": clipped})

    agent_counter = 0
    try:
        raw_max_agents = int(os.getenv("RA_DYNAMIC_MAX_AGENTS", str(_MAX_DYNAMIC_AGENTS)))
    except ValueError:
        raw_max_agents = _MAX_DYNAMIC_AGENTS
    max_dynamic_agents = max(1, min(64, raw_max_agents))

    def agent(
        prompt: str,
        *,
        role: str = "literature_researcher",
        model: str = "inherit",
        schema: dict[str, Any] | None = None,
        tools: Sequence[str] | None = None,
        max_turns: int = 15,
        name: str = "",
        system_prompt: str | None = None,
    ) -> _AgentCall:
        nonlocal agent_counter
        clean_role = str(role).strip() or "literature_researcher"
        from .registry import get_workflow_registry

        registered_roles = get_workflow_registry().roles
        if clean_role not in registered_roles:
            allowed_roles = ", ".join(sorted(registered_roles))
            raise ValueError(
                f"安全校验拒绝：未注册的 Agent 角色 '{clean_role}'（仅允许已注册角色: {allowed_roles}）"
            )
        if agent_counter >= max_dynamic_agents:
            raise RuntimeError(
                f"安全校验拒绝：单次动态编排子 Agent 数量超过上限 ({max_dynamic_agents})"
            )
        agent_counter += 1
        seq = agent_counter
        agent_id = str(name).strip() or f"{clean_role}_{seq}"

        async def _run() -> Any:
            if ctx.is_cancelled():
                await _emit({
                    "type": "agent_status",
                    "agent_id": agent_id,
                    "role": clean_role,
                    "status": "cancelled",
                })
                raise asyncio.CancelledError()

            t0 = time.monotonic()
            await _emit({
                "type": "agent_status",
                "agent_id": agent_id,
                "role": clean_role,
                "status": "running",
            })

            if ctx.budget is not None:
                try:
                    ctx.budget.check()
                except BudgetExceededError as exc:
                    elapsed_s = round(time.monotonic() - t0, 3)
                    err_msg = f"全局预算超限：{exc.report}"
                    agent_results[agent_id] = {
                        "role": clean_role,
                        "status": "failed",
                        "elapsed": elapsed_s,
                        "error": err_msg,
                    }
                    await _emit({
                        "type": "agent_status",
                        "agent_id": agent_id,
                        "role": clean_role,
                        "status": "failed",
                        "elapsed": elapsed_s,
                        "error": err_msg,
                    })
                    raise RuntimeError(err_msg) from exc

            target_model = _resolve_dynamic_model(ctx, model)
            out_dir = ctx.output_dir or ctx.work_dir
            from .registry import get_workflow_registry

            registered_role = get_workflow_registry().roles.get(clean_role)
            if registered_role is None:
                raise ValueError(
                    f"安全校验拒绝：未注册的 Agent 角色 '{clean_role}'"
                )
            if system_prompt is None:
                from ..prompts import compose_role_system_prompt

                base_role_prompt = registered_role.system_prompt
                base_sys = compose_role_system_prompt(
                    base_role_prompt,
                    work_dir=ctx.work_dir,
                    output_dir=out_dir,
                    include_skills=True,
                    include_rigor=True,
                    include_tool_tree=False,
                    include_execution_contract=True,
                )
                if schema is not None:
                    base_sys += "\nReturn strictly valid JSON matching the requested schema."
            else:
                base_sys = system_prompt
                if schema is not None:
                    base_sys += "\nReturn strictly valid JSON matching the requested schema."
                from ..core import execution_contract_addendum

                contract = execution_contract_addendum()
                if contract and contract.strip() not in base_sys:
                    base_sys += contract

            eff_max_turns = max(1, min(_MAX_AGENT_TURNS, int(max_turns)))
            if registered_role is not None and registered_role.max_turns:
                eff_max_turns = min(eff_max_turns, int(registered_role.max_turns))

            role_allowlist = (
                tuple(registered_role.tool_allowlist)
                if registered_role is not None and registered_role.tool_allowlist
                else ()
            )
            role_approval_tools = (
                tuple(registered_role.approval_tools)
                if registered_role is not None and registered_role.approval_tools
                else ()
            )

            effective_allowed: set[str] | None = None
            if role_allowlist and tools is not None:
                effective_allowed = set(role_allowlist) & {str(t) for t in tools}
            elif role_allowlist:
                effective_allowed = set(role_allowlist)
            elif tools is not None:
                effective_allowed = {str(t) for t in tools}
            if effective_allowed is not None:
                effective_allowed.discard("run_workflow")

            child_hooks = ctx.hooks.fork() if ctx.hooks is not None else HookBus()
            approval_mode = os.getenv("RA_APPROVAL_MODE", "").strip().lower()
            if role_approval_tools and approval_mode not in {"off", "none"}:
                async def _require_role_approval(
                    event: Any,
                    *,
                    _approval_tools: tuple[str, ...] = role_approval_tools,
                ) -> HookVerdict | None:
                    if event.tool_name in _approval_tools:
                        return HookVerdict(allowed=True, ask=True, reason="该 Agent 角色要求人工审批")
                    return None

                child_hooks.on(EventKind.PRE_TOOL_USE, _require_role_approval)
            child_ctx = replace(ctx, hooks=child_hooks)

            owns_tools = False
            agent_tools: Any
            if ctx.tools_factory is not None:
                sig = inspect.signature(ctx.tools_factory)
                has_pos = any(
                    p.kind in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                        inspect.Parameter.VAR_POSITIONAL,
                    )
                    for p in sig.parameters.values()
                )
                agent_tools = ctx.tools_factory(child_ctx) if has_pos else ctx.tools_factory()
                exts = getattr(agent_tools, "extensions", None)
                if isinstance(exts, dict):
                    exts.pop("run_workflow", None)
                allowed = getattr(agent_tools, "allowed_tools", None)
                if allowed is not None:
                    agent_tools.allowed_tools = frozenset(
                        str(item) for item in allowed if str(item) != "run_workflow"
                    )
            else:
                # Never register run_workflow on child agents (recursion guard).
                agent_tools = await build_tool_registry_async(
                    ctx.work_dir,
                    output_dir=out_dir,
                    source_store=ctx.source_store,
                    platform_store=ctx.platform_store,
                    artifact_store=ctx.artifact_store or ctx.platform_store,
                    analysis_project_id=ctx.analysis_project_id,
                    analysis_task_id=ctx.analysis_task_id,
                    artifact_session=ctx.artifact_session,
                    allowed_tools=sorted(effective_allowed) if effective_allowed is not None else None,
                    approval_tools=role_approval_tools or None,
                    enable_mcp=ctx.enable_mcp,
                    enable_research_os=ctx.enable_research_os,
                    include_mcp_when_filtered=True,
                    enable_vision_tool_results=ctx.enable_vision_tool_results,
                )
                if isinstance(agent_tools.extensions, dict):
                    agent_tools.extensions.pop("run_workflow", None)
                if agent_tools.allowed_tools is not None:
                    agent_tools.allowed_tools = frozenset(
                        name for name in agent_tools.allowed_tools if name != "run_workflow"
                    )
                owns_tools = True

            try:
                res = await run_typed_agent(
                    child_ctx,
                    prompt=prompt,
                    system_prompt=base_sys,
                    output_schema=schema,
                    agent_id=agent_id,
                    agent_role=clean_role,
                    model=target_model,
                    tools=agent_tools,
                    max_turns=eff_max_turns,
                )
            except asyncio.CancelledError:
                elapsed_s = round(time.monotonic() - t0, 3)
                agent_results[agent_id] = {
                    "role": clean_role,
                    "status": "cancelled",
                    "elapsed": elapsed_s,
                }
                await _emit({
                    "type": "agent_status",
                    "agent_id": agent_id,
                    "role": clean_role,
                    "status": "cancelled",
                    "elapsed": elapsed_s,
                })
                raise
            except Exception as exc:
                elapsed_s = round(time.monotonic() - t0, 3)
                err_msg = str(exc) or type(exc).__name__
                agent_results[agent_id] = {
                    "role": clean_role,
                    "status": "failed",
                    "elapsed": elapsed_s,
                    "error": err_msg,
                }
                await _emit({
                    "type": "agent_status",
                    "agent_id": agent_id,
                    "role": clean_role,
                    "status": "failed",
                    "elapsed": elapsed_s,
                    "error": err_msg,
                })
                raise
            finally:
                if owns_tools:
                    try:
                        await agent_tools.close()
                    except Exception:
                        pass

            elapsed_s = round(time.monotonic() - t0, 3)
            if res.stop_reason == "cancelled":
                agent_results[agent_id] = {
                    "role": clean_role,
                    "status": "cancelled",
                    "elapsed": elapsed_s,
                }
                await _emit({
                    "type": "agent_status",
                    "agent_id": agent_id,
                    "role": clean_role,
                    "status": "cancelled",
                    "elapsed": elapsed_s,
                })
                raise asyncio.CancelledError()

            if not res.success or res.stop_reason in {"budget_exceeded", "error", "loop_detected"}:
                err_msg = res.error or (
                    f"Agent {agent_id} exceeded budget"
                    if res.stop_reason == "budget_exceeded"
                    else f"Agent {agent_id} failed ({res.stop_reason})"
                )
                agent_results[agent_id] = {
                    "role": clean_role,
                    "status": "failed",
                    "elapsed": elapsed_s,
                    "error": err_msg,
                }
                await _emit({
                    "type": "agent_status",
                    "agent_id": agent_id,
                    "role": clean_role,
                    "status": "failed",
                    "elapsed": elapsed_s,
                    "error": err_msg,
                })
                raise RuntimeError(err_msg)

            payload = (
                res.structured_output
                if schema is not None and res.structured_output is not None
                else res.text_output
            )
            summary_raw = (
                res.text_output
                or (json.dumps(payload, ensure_ascii=False) if isinstance(payload, dict) else str(payload))
            ).strip()
            summary = summary_raw[:240]
            agent_results[agent_id] = {
                "role": clean_role,
                "status": "done",
                "elapsed": elapsed_s,
                "summary": summary,
            }
            await _emit({
                "type": "agent_status",
                "agent_id": agent_id,
                "role": clean_role,
                "status": "done",
                "elapsed": elapsed_s,
                "summary": summary,
            })
            return payload

        return _AgentCall(_run, agent_id, clean_role)

    async def parallel(
        tasks: Iterable[Any],
        execute: Callable[[Any], Any] | None = None,
        *,
        max_concurrency: int | None = None,
        fail_fast: bool = False,
    ) -> list[Any]:
        items = list(tasks)
        if not items:
            return []
        limit = max(
            1,
            min(_MAX_DYNAMIC_CONCURRENCY, int(max_concurrency or eff_concurrency)),
        )
        sem = asyncio.Semaphore(limit)

        async def _run_item(item: Any) -> Any:
            async with sem:
                if ctx.is_cancelled():
                    raise asyncio.CancelledError()
                if execute is not None:
                    out = execute(item)
                elif isinstance(item, _AgentCall):
                    out = item.run()
                elif callable(item):
                    out = item()
                elif inspect.isawaitable(item):
                    out = item
                else:
                    raise TypeError(f"Unsupported parallel item: {item!r}")
                if inspect.isawaitable(out):
                    return await out
                return out

        running = [asyncio.create_task(_run_item(it)) for it in items]
        if fail_fast:
            results: list[Any] = [None] * len(running)
            task_to_idx = {t: i for i, t in enumerate(running)}
            pending = set(running)
            try:
                while pending:
                    done, pending = await asyncio.wait(
                        pending, return_when=asyncio.FIRST_EXCEPTION,
                    )
                    for t in done:
                        exc = t.exception()
                        if exc is not None:
                            for p in pending:
                                p.cancel()
                            if pending:
                                await asyncio.gather(*pending, return_exceptions=True)
                            raise exc
                        results[task_to_idx[t]] = t.result()
                return results
            except asyncio.CancelledError:
                for p in pending:
                    p.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                raise
        return await asyncio.gather(*running, return_exceptions=True)

    async def _invoke_stage(target: Any, current_val: Any, idx: int, stage_raw: Any) -> Any:
        if isinstance(target, _AgentCall):
            return await target
        if callable(target):
            sig = inspect.signature(target)
            positional = [
                p for p in sig.parameters.values()
                if p.kind in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.VAR_POSITIONAL,
                )
            ]
            out = target(current_val) if positional else target()
            return await out if inspect.isawaitable(out) else out
        if inspect.isawaitable(target):
            return await target
        raise TypeError(f"Unsupported pipeline stage {idx}: {stage_raw!r}")

    async def pipeline(stages: Sequence[Any], initial: Any = None) -> Any:
        current = initial
        for idx, stage in enumerate(stages):
            stage_name: str | None = None
            target: Any = stage
            if isinstance(stage, tuple) and len(stage) == 2:
                stage_name, target = str(stage[0]), stage[1]

            if stage_name is not None:
                async with phase(stage_name):
                    current = await _invoke_stage(target, current, idx, stage)
            else:
                current = await _invoke_stage(target, current, idx, stage)
        return current

    await _emit({
        "type": "workflow_meta",
        "title": title,
        "status": "running",
    })

    try:
        parsed_tree = ast.parse(script, filename="<dynamic_workflow>", mode="exec")
        _validate_ast_tree(parsed_tree)
        guarded_tree = _LoopGuardTransformer().visit(parsed_tree)
        ast.fix_missing_locations(guarded_tree)
        code = compile(
            guarded_tree,
            "<dynamic_workflow>",
            "exec",
            flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
        )
    except (SyntaxError, ValueError) as exc:
        err = _format_script_error(exc)
        elapsed_s = round(time.monotonic() - started, 3)
        await _emit({
            "type": "workflow_meta",
            "title": title,
            "status": "failed",
            "elapsed": elapsed_s,
            "error": err,
        })
        return DynamicWorkflowResult(
            success=False,
            error=err,
            logs=logs,
            phases=phases_seen,
            agent_results=agent_results,
            elapsed_seconds=elapsed_s,
            budget_snapshot=ctx.budget.snapshot() if ctx.budget else {},
        )

    # 沙箱围栏根目录：work_dir 优先，output_dir 若在外部则一并放行。
    _fence_roots: list[Path] = []
    for _root in (Path(ctx.work_dir).resolve(),
                  Path(ctx.output_dir or ctx.work_dir).resolve()):
        if _root not in _fence_roots:
            _fence_roots.append(_root)
    fence_roots = tuple(_fence_roots)
    fenced_work_dir = _FencedPath(fence_roots[0], roots=fence_roots)
    fenced_output_dir = _FencedPath(fence_roots[-1], roots=fence_roots)

    def _script_path(*parts: Any) -> _FencedPath:
        """``Path`` replacement: relative paths anchor to ``work_dir``."""
        if not parts:
            return fenced_work_dir
        return _FencedPath(*parts, roots=fence_roots)

    safe_ctx = _SafeWorkflowContextView(
        work_dir=fenced_work_dir,  # type: ignore[arg-type]
        output_dir=fenced_output_dir,  # type: ignore[arg-type]
        model=ctx.model,
        max_concurrency=eff_concurrency,
    )

    deadline = started + timeout_seconds
    step_count = 0

    def _ra_tick() -> None:
        nonlocal step_count
        if ctx.is_cancelled():
            raise _WorkflowAbortError("工作流已取消", cancelled=True)
        if time.monotonic() >= deadline:
            raise _WorkflowAbortError(
                f"TimeoutError: workflow exceeded {timeout_seconds:.0f}s"
            )
        step_count += 1
        if step_count > _MAX_WORKFLOW_STEPS:
            raise _WorkflowAbortError(
                f"Workflow aborted: exceeded maximum step limit ({_MAX_WORKFLOW_STEPS})"
            )

    namespace: dict[str, Any] = {
        "__builtins__": dict(_SAFE_BUILTINS),
        "__name__": "__dynamic_workflow__",
        "args": dict(args or {}),
        "ctx": safe_ctx,
        "work_dir": fenced_work_dir,
        "output_dir": fenced_output_dir,
        "phase": phase,
        "agent": agent,
        "parallel": parallel,
        "pipeline": pipeline,
        "log": log,
        "print": log,
        "asyncio": _SAFE_ASYNCIO,
        "json": _SAFE_MODULE_PROXIES["json"],
        "Path": _script_path,
        "_ra_tick": _ra_tick,
    }

    async def _exec_script() -> Any:
        res = eval(code, namespace, namespace)  # noqa: S307
        if inspect.isawaitable(res):
            res = await res
        if (
            "result" not in namespace
            and res is None
            and callable(namespace.get("main"))
        ):
            main_res = namespace["main"]()
            if inspect.isawaitable(main_res):
                main_res = await main_res
            if main_res is not None:
                namespace["result"] = main_res
        return namespace.get("result", res)

    exec_task = asyncio.create_task(_exec_script())
    cancel_watcher: asyncio.Task[None] | None = None
    if ctx.cancel_event is not None:
        async def _watch_cancel() -> None:
            assert ctx.cancel_event is not None
            await ctx.cancel_event.wait()
            exec_task.cancel()

        cancel_watcher = asyncio.create_task(_watch_cancel())

    try:
        final_result = await asyncio.wait_for(exec_task, timeout=timeout_seconds)
        await _close_imperative_phase("done")
        elapsed_s = round(time.monotonic() - started, 3)
        await _emit({
            "type": "workflow_meta",
            "title": title,
            "status": "done",
            "elapsed": elapsed_s,
        })
        return DynamicWorkflowResult(
            success=True,
            result=final_result,
            logs=logs,
            phases=phases_seen,
            agent_results=agent_results,
            elapsed_seconds=elapsed_s,
            budget_snapshot=ctx.budget.snapshot() if ctx.budget else {},
        )
    except _WorkflowAbortError as exc:
        await _close_imperative_phase("failed")
        elapsed_s = round(time.monotonic() - started, 3)
        if exc.cancelled:
            await _emit({
                "type": "workflow_meta",
                "title": title,
                "status": "cancelled",
                "elapsed": elapsed_s,
                "error": exc.reason,
            })
            return DynamicWorkflowResult(
                success=False,
                cancelled=True,
                error=exc.reason,
                logs=logs,
                phases=phases_seen,
                agent_results=agent_results,
                elapsed_seconds=elapsed_s,
                budget_snapshot=ctx.budget.snapshot() if ctx.budget else {},
            )
        err = _format_script_error(exc)
        await _emit({
            "type": "workflow_meta",
            "title": title,
            "status": "failed",
            "elapsed": elapsed_s,
            "error": err,
        })
        return DynamicWorkflowResult(
            success=False,
            error=err,
            logs=logs,
            phases=phases_seen,
            agent_results=agent_results,
            elapsed_seconds=elapsed_s,
            budget_snapshot=ctx.budget.snapshot() if ctx.budget else {},
        )
    except asyncio.CancelledError:
        await _close_imperative_phase("failed")
        elapsed_s = round(time.monotonic() - started, 3)
        await _emit({
            "type": "workflow_meta",
            "title": title,
            "status": "cancelled",
            "elapsed": elapsed_s,
            "error": "工作流已取消",
        })
        return DynamicWorkflowResult(
            success=False,
            cancelled=True,
            error="工作流已取消",
            logs=logs,
            phases=phases_seen,
            agent_results=agent_results,
            elapsed_seconds=elapsed_s,
            budget_snapshot=ctx.budget.snapshot() if ctx.budget else {},
        )
    except asyncio.TimeoutError:
        exec_task.cancel()
        await asyncio.gather(exec_task, return_exceptions=True)
        await _close_imperative_phase("failed")
        err = f"TimeoutError: workflow exceeded {timeout_seconds:.0f}s"
        elapsed_s = round(time.monotonic() - started, 3)
        await _emit({
            "type": "workflow_meta",
            "title": title,
            "status": "failed",
            "elapsed": elapsed_s,
            "error": err,
        })
        return DynamicWorkflowResult(
            success=False,
            error=err,
            logs=logs,
            phases=phases_seen,
            agent_results=agent_results,
            elapsed_seconds=elapsed_s,
            budget_snapshot=ctx.budget.snapshot() if ctx.budget else {},
        )
    except Exception as exc:
        await _close_imperative_phase("failed")
        err = _format_script_error(exc)
        tb_tail = traceback.format_exc(limit=4).strip()
        if tb_tail:
            logs.append(tb_tail)
        elapsed_s = round(time.monotonic() - started, 3)
        await _emit({
            "type": "workflow_meta",
            "title": title,
            "status": "failed",
            "elapsed": elapsed_s,
            "error": err,
        })
        return DynamicWorkflowResult(
            success=False,
            error=err,
            logs=logs,
            phases=phases_seen,
            agent_results=agent_results,
            elapsed_seconds=elapsed_s,
            budget_snapshot=ctx.budget.snapshot() if ctx.budget else {},
        )
    finally:
        if cancel_watcher is not None and not cancel_watcher.done():
            cancel_watcher.cancel()
            await asyncio.gather(cancel_watcher, return_exceptions=True)
