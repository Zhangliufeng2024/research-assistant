"""LaTeX manuscript quality gate.

Performs static structural verification offline (balanced environments & braces,
``\\cite{...}`` keys vs ``.bib``, ``\\includegraphics{...}`` file existence,
placeholders/TODOs, and required sections) plus an optional compiler pass when
``tectonic``, ``latexmk``, ``xelatex``, or ``pdflatex`` is available on PATH.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from ..docgen.bibtex import parse_bibtex
from .base import Gate, GateResult

_PLACEHOLDER_RE = re.compile(
    r"\bTODO\b|\bTBD\b|\bFIXME\b|PLACEHOLDER|Lorem ipsum|\[citation needed\]|"
    r"\[INSERT|\[Missing figure:|\[待补充\]|"
    r"\[Author Name\]|\[Affiliation\]|\[\?\?[^\]]+\]",
    re.IGNORECASE,
)
_ENV_TOKEN_RE = re.compile(r"\\(begin|end)\s*\{([^}\s]+)\}")
_CITE_RE = re.compile(r"\\cite[pt]?(?:author|year)?\*?(?:\[[^\]]*\])*\{([^}]+)\}")
_INCLUDEGRAPHICS_RE = re.compile(r"\\includegraphics(?:\[[^\]]*\])*\{([^}]+)\}")
_SECTION_RE = re.compile(r"\\(?:sub)*section\*?\{([^}]+)\}")
_BIBLIOGRAPHY_RE = re.compile(r"\\bibliography\{([^}]+)\}")

_COMPILERS: tuple[str, ...] = ("tectonic", "latexmk", "xelatex", "pdflatex")
_IMAGE_EXTENSIONS: tuple[str, ...] = (".pdf", ".png", ".jpg", ".jpeg", ".eps")


def _strip_tex_comments(tex: str) -> str:
    """Strip unescaped ``%...`` comments line by line."""
    out_lines: list[str] = []
    for line in tex.splitlines():
        i = 0
        n = len(line)
        cut = n
        while i < n:
            if line[i] == "\\":
                i += 2
                continue
            if line[i] == "%":
                cut = i
                break
            i += 1
        out_lines.append(line[:cut])
    return "\n".join(out_lines)


def _check_balanced_environments(clean_tex: str) -> list[str]:
    """Verify ``\\begin{env}`` and ``\\end{env}`` are properly nested and closed."""
    stack: list[str] = []
    errors: list[str] = []
    for m in _ENV_TOKEN_RE.finditer(clean_tex):
        kind, env = m.group(1), m.group(2)
        if kind == "begin":
            stack.append(env)
        else:
            if not stack:
                errors.append(f"Unmatched \\end{{{env}}} with no open \\begin{{{env}}}")
            elif stack[-1] != env:
                top = stack.pop()
                errors.append(
                    f"Mismatched environment: expected \\end{{{top}}}, found \\end{{{env}}}"
                )
            else:
                stack.pop()
    for unclosed in reversed(stack):
        errors.append(f"Unclosed environment \\begin{{{unclosed}}}")
    return errors


def _check_balanced_braces(clean_tex: str) -> list[str]:
    """Verify ``{`` and ``}`` are balanced (ignoring ``\\{`` and ``\\}``)."""
    depth = 0
    i = 0
    n = len(clean_tex)
    while i < n:
        ch = clean_tex[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return ["Unmatched closing brace '}' in LaTeX source"]
        i += 1
    if depth > 0:
        return [f"Unclosed opening brace '{{' in LaTeX source (depth={depth})"]
    return []


def _resolve_bib_paths(
    tex_path: Path,
    clean_tex: str,
    explicit_bib: str | Path | None,
) -> list[Path]:
    if explicit_bib:
        return [Path(explicit_bib)]
    paths: list[Path] = []
    for m in _BIBLIOGRAPHY_RE.finditer(clean_tex):
        for stem in m.group(1).split(","):
            s = stem.strip()
            if not s:
                continue
            p = Path(s) if s.endswith(".bib") else Path(f"{s}.bib")
            if not p.is_absolute():
                p = tex_path.parent / p
            paths.append(p)
    if not paths:
        default_bib = tex_path.with_suffix(".bib")
        if default_bib.exists():
            paths.append(default_bib)
    return paths


def _image_exists(tex_dir: Path, raw_path: str) -> bool:
    p = Path(raw_path.strip())
    candidate = p if p.is_absolute() else (tex_dir / p)
    if candidate.exists():
        return True
    if not candidate.suffix:
        for ext in _IMAGE_EXTENSIONS:
            if candidate.with_suffix(ext).exists():
                return True
    return False


def _default_compile(compiler: str, tex_path: Path) -> tuple[bool, str]:
    """Invoke a LaTeX compiler in *tex_path.parent* and return ``(ok, output)``."""
    if compiler == "tectonic":
        cmd = [compiler, str(tex_path.name)]
    elif compiler == "latexmk":
        cmd = [compiler, "-pdf", "-interaction=nonstopmode", "-halt-on-error", str(tex_path.name)]
    else:
        cmd = [compiler, "-interaction=nonstopmode", "-halt-on-error", str(tex_path.name)]
    proc = subprocess.run(
        cmd,
        cwd=str(tex_path.parent),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    output = (proc.stdout or "") + "\n" + (proc.stderr or "")
    return proc.returncode == 0, output.strip()


class TexGate(Gate):
    """Static + optional compiler quality gate for ``.tex`` manuscripts."""

    name = "tex"
    severity = "blocking"

    def __init__(
        self,
        tex_path: str | Path | None = None,
        bib_path: str | Path | None = None,
        *,
        required_sections: Sequence[str] = (),
        run_compile: bool = True,
        which_fn: Callable[[str], str | None] | None = None,
        compile_fn: Callable[[str, Path], tuple[bool, str]] | None = None,
    ) -> None:
        self.tex_path = Path(tex_path) if tex_path else None
        self.bib_path = Path(bib_path) if bib_path else None
        self.required_sections = [s.strip().lower() for s in required_sections if s.strip()]
        self.run_compile = run_compile
        self._which_fn = which_fn or shutil.which
        self._compile_fn = compile_fn or _default_compile

    async def run(self, context: dict[str, Any]) -> GateResult:
        raw_tex_path = context.get("tex_path") or self.tex_path
        if not raw_tex_path:
            return self._result(False, ["tex_path not provided"], {"compile_status": "skipped_no_compiler"})

        tex_path = Path(raw_tex_path)
        if not tex_path.exists():
            return self._result(
                False,
                [f"TeX file not found: {tex_path}"],
                {"compile_status": "skipped_no_compiler"},
            )

        tex_src = tex_path.read_text(encoding="utf-8", errors="replace")
        clean_tex = _strip_tex_comments(tex_src)
        failures: list[str] = []

        # 1. Balanced environments & braces
        failures.extend(_check_balanced_environments(clean_tex))
        failures.extend(_check_balanced_braces(clean_tex))

        # 2. Placeholders / TODOs
        placeholders = sorted({m.group(0) for m in _PLACEHOLDER_RE.finditer(clean_tex)})
        if placeholders:
            failures.append(f"Unresolved placeholders/TODOs: {', '.join(placeholders)}")

        # 3. Citations vs .bib
        explicit_bib = context.get("bib_path") or self.bib_path
        bib_paths = _resolve_bib_paths(tex_path, clean_tex, explicit_bib)
        bib_keys: set[str] = set()
        missing_bibs: list[str] = []
        for bp in bib_paths:
            if not bp.exists():
                missing_bibs.append(str(bp))
                continue
            for ref in parse_bibtex(str(bp)):
                bib_keys.add(ref.key.lower())

        cited_keys: list[str] = []
        for m in _CITE_RE.finditer(clean_tex):
            for tok in m.group(1).split(","):
                k = tok.strip()
                if k:
                    cited_keys.append(k)

        if cited_keys:
            for mb in missing_bibs:
                failures.append(f"Bibliography file not found: {mb}")
            missing_cites = sorted({k for k in cited_keys if k.lower() not in bib_keys})
            if missing_cites:
                failures.append(
                    f"Citation key(s) missing from .bib: {', '.join(missing_cites)}"
                )

        # 4. \includegraphics existence
        missing_figs: list[str] = []
        for m in _INCLUDEGRAPHICS_RE.finditer(clean_tex):
            fig_ref = m.group(1).strip()
            if fig_ref and not _image_exists(tex_path.parent, fig_ref):
                missing_figs.append(fig_ref)
        if missing_figs:
            failures.append(f"Missing figure file(s): {', '.join(missing_figs)}")

        # 5. Required sections
        present_sections = {m.group(1).strip().lower() for m in _SECTION_RE.finditer(clean_tex)}
        if "\\begin{abstract}" in clean_tex:
            present_sections.add("abstract")
        missing_secs = [
            req
            for req in self.required_sections
            if not any(req in sec for sec in present_sections)
        ]
        if missing_secs:
            failures.append(f"Missing required section(s): {', '.join(missing_secs)}")

        # 6. Optional compiler pass
        compiler_found: str | None = None
        compile_status = "skipped_no_compiler"
        if self.run_compile:
            for comp in _COMPILERS:
                if self._which_fn(comp):
                    compiler_found = comp
                    break
            if compiler_found is not None:
                ok, output = await asyncio.to_thread(self._compile_fn, compiler_found, tex_path)
                if ok:
                    compile_status = "passed"
                else:
                    compile_status = "failed"
                    tail = output[-500:] if output else "no compiler output"
                    failures.append(f"{compiler_found} compilation failed: {tail}")

        details: dict[str, Any] = {
            "tex_path": str(tex_path),
            "cited_count": len(set(cited_keys)),
            "bib_key_count": len(bib_keys),
            "sections": sorted(present_sections),
            "compiler": compiler_found,
            "compile_status": compile_status,
        }
        return self._result(len(failures) == 0, failures or None, details)
