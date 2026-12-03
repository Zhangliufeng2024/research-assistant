"""LaTeX gate — undefined citations, missing graphics, unbalanced environments.

This gate is *opt-in*: LaTeX export is a side path and is not wired into the
default pipeline.  It checks a generated ``.tex`` file together with the
``references.bib`` that sits next to it.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

from .base import Gate, GateResult

# \cite{key}, \citep[see][p.~3]{key}, \citet*{key}, comma-separated key lists.
_CITE_RE = re.compile(r"\\(?:cite|citep|citet)\*?(?:\[[^\]]*\]){0,2}\{([^}]*)\}")
_INCLUDEGRAPHICS_RE = re.compile(
    r"\\includegraphics\*?(?:\[[^\]]*\])?\{([^}]*)\}"
)
_BEGIN_RE = re.compile(r"\\begin\{([^}]+)\}")
_END_RE = re.compile(r"\\end\{([^}]+)\}")
_COMMENT_RE = re.compile(r"(?<!\\)%.*$", re.MULTILINE)
# graphicx resolves an extensionless path by trying these in order.
_GRAPHICS_SUFFIXES = (".png", ".jpg", ".jpeg", ".pdf", ".eps")


def _strip_comments(text: str) -> str:
    """Drop TeX comments so commented-out code cannot trigger a failure."""
    return _COMMENT_RE.sub("", text)


def _collect_cite_keys(text: str) -> list[str]:
    """All citation keys in document order, deduplicated."""
    keys: list[str] = []
    seen: set[str] = set()
    for match in _CITE_RE.finditer(text):
        for raw in match.group(1).split(","):
            key = raw.strip()
            if key and key not in seen:
                seen.add(key)
                keys.append(key)
    return keys


class TexGate(Gate):
    """Check a ``.tex`` file for undefined citations, missing figures, bad envs.

    Blocking conditions:
      - citation keys not defined in ``references.bib``
      - ``\\includegraphics`` paths that do not resolve to a file

    Warnings (reported in ``details["warnings"]``, never fail the gate):
      - BibTeX entries defined but never cited
      - ``\\begin{...}`` / ``\\end{...}`` counts that differ per environment
      - missing ``references.bib`` when the document cites nothing
    """

    name = "latex"

    def __init__(
        self,
        tex_path: str | Path,
        bib_path: str | Path | None = None,
        *,
        figures_dir: str | Path | None = None,
    ) -> None:
        self.tex_path = Path(tex_path)
        self.bib_path = (
            Path(bib_path) if bib_path is not None else self.tex_path.parent / "references.bib"
        )
        self.figures_dir = Path(figures_dir) if figures_dir is not None else None

    async def run(self, context: dict[str, Any]) -> GateResult:
        failures: list[str] = []
        warnings: list[str] = []
        details: dict[str, Any] = {"tex": str(self.tex_path), "bib": str(self.bib_path)}

        if not self.tex_path.exists():
            return self._result(False, [f"LaTeX file not found: {self.tex_path}"])

        try:
            raw = self.tex_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return self._result(False, [f"cannot read LaTeX file: {exc}"])

        text = _strip_comments(raw)

        # 1. Citations vs. BibTeX definitions (case-insensitive, like DocGate).
        cite_keys = _collect_cite_keys(text)
        bib_keys: set[str] = set()
        if self.bib_path.exists():
            from ..docgen import parse_bibtex

            bib_keys = {r.key for r in parse_bibtex(str(self.bib_path)) if r.key}
        else:
            warnings.append(f"BibTeX file not found: {self.bib_path}")

        known_lower = {k.lower() for k in bib_keys}
        undefined = [k for k in cite_keys if k.lower() not in known_lower]
        if undefined:
            failures.append(f"undefined citation key(s): {', '.join(undefined)}")

        cited_lower = {k.lower() for k in cite_keys}
        unused = sorted(k for k in bib_keys if k.lower() not in cited_lower)
        if unused:
            warnings.append(f"BibTeX entries never cited ({len(unused)}): {', '.join(unused)}")

        details["cite_keys"] = cite_keys
        details["undefined_cite_keys"] = undefined
        details["unused_cite_keys"] = unused

        # 2. \includegraphics targets must exist on disk.
        base_dir = self.figures_dir if self.figures_dir is not None else self.tex_path.parent
        referenced: list[str] = []
        missing_figures: list[str] = []
        for match in _INCLUDEGRAPHICS_RE.finditer(text):
            raw_path = match.group(1).strip()
            if not raw_path or raw_path in referenced:
                continue
            referenced.append(raw_path)
            if not self._graphic_exists(raw_path, base_dir):
                missing_figures.append(raw_path)
        if missing_figures:
            failures.append(f"figure path(s) not found: {', '.join(missing_figures)}")

        details["figures_referenced"] = referenced
        details["figures_missing"] = missing_figures

        # 3. Coarse environment balance check.
        begins = Counter(_BEGIN_RE.findall(text))
        ends = Counter(_END_RE.findall(text))
        mismatched = {
            env: (begins[env], ends[env])
            for env in set(begins) | set(ends)
            if begins[env] != ends[env]
        }
        if mismatched:
            summary = ", ".join(
                f"{env} (begin={b}, end={e})" for env, (b, e) in sorted(mismatched.items())
            )
            warnings.append(f"unbalanced LaTeX environments: {summary}")
        details["environment_mismatches"] = {
            env: {"begin": b, "end": e} for env, (b, e) in sorted(mismatched.items())
        }

        details["warnings"] = warnings
        return self._result(not failures, failures or None, details)

    def _graphic_exists(self, raw: str, base_dir: Path) -> bool:
        """Resolve a graphicx path against the document (or figures) dir."""
        candidate = Path(raw)
        roots = [base_dir]
        if base_dir.resolve() != self.tex_path.parent.resolve():
            roots.append(self.tex_path.parent)

        for root in roots:
            target = candidate if candidate.is_absolute() else root / candidate
            if target.is_file():
                return True
            if not candidate.suffix:
                for suffix in _GRAPHICS_SUFFIXES:
                    if target.with_name(target.name + suffix).is_file():
                        return True
        return False
