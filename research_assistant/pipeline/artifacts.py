"""ArtifactStore — content-addressed stage outputs enabling resume.

Every pipeline stage writes its outputs through the store, which records
sha256 hashes in ``manifest.json``. On resume, a stage whose artifacts all
exist with unchanged hashes is skipped entirely.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core import atomic_write_text
from .plan import _sanitize_filename

logger = logging.getLogger(__name__)

PIPELINE_STAGE_ORDER: tuple[str, ...] = (
    "plan",
    "analysis",
    "research_figures",
    "assemble",
    "gates",
    "finalize",
)

_STAGE_ALIASES: dict[str, str] = {
    "plan": "plan",
    "planning": "plan",
    "analysis": "analysis",
    "research_figures": "research_figures",
    "research": "research_figures",
    "figures": "research_figures",
    "assemble": "assemble",
    "writing": "assemble",
    "gates": "gates",
    "revision": "gates",
    "finalize": "finalize",
    "finalization": "finalize",
}


def normalize_pipeline_stage(stage: str) -> str:
    """Normalize a pipeline stage name or alias to a canonical stage in PIPELINE_STAGE_ORDER."""
    key = str(stage or "").strip().lower()
    canonical = _STAGE_ALIASES.get(key)
    if canonical is None:
        valid = ", ".join(PIPELINE_STAGE_ORDER)
        raise ValueError(f"Unknown pipeline stage {stage!r}; expected one of: {valid}")
    return canonical


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class ArtifactEntry:
    key: str
    path: str
    sha256: str
    stage: str
    created_at: float = field(default_factory=time.time)
    inputs_hash: str = ""
    depends_on: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "path": self.path,
            "sha256": self.sha256,
            "stage": self.stage,
            "created_at": self.created_at,
            "inputs_hash": self.inputs_hash,
            "depends_on": list(self.depends_on),
        }


def _match_research_figure_target(key: str, entry: ArtifactEntry, target: str) -> bool:
    """Match a user-supplied target token precisely against a research or figure artifact key."""
    raw = str(target or "").strip()
    if not raw:
        return False
    if key == raw:
        return True

    if key.startswith("figure_") or entry.stage == "figures":
        if raw.startswith(("summary_", "bib_", "research_")):
            return False
        rem = key[len("figure_"):] if key.startswith("figure_") else key
        rem_stem = Path(rem).stem
        cand = raw[len("figure_"):] if raw.startswith("figure_") else raw
        cand_safe = _sanitize_filename(cand, default="")
        for token in {cand, cand_safe} - {""}:
            if (
                rem == token
                or rem_stem == token
                or rem.startswith(f"{token}_")
                or rem.startswith(f"{token}.")
                or rem.startswith(f"{token}-")
                or (token.endswith("_") and rem.startswith(token))
            ):
                return True
        return False

    if key.startswith(("summary_", "bib_")) or entry.stage == "research":
        if raw.startswith("figure_"):
            return False
        if raw.startswith(("summary_", "bib_")):
            return key == raw
        _, _, rem = key.partition("_")
        cand = raw[len("research_"):] if raw.startswith("research_") else raw
        cand_safe = _sanitize_filename(cand, default="")
        for token in {cand, cand_safe} - {""}:
            if rem == token or (not rem and key == token):
                return True
        return False

    return False


class ArtifactStore:
    """Tracks stage outputs under ``<output_dir>/.ra/artifacts``."""

    MANIFEST = "manifest.json"

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = Path(output_dir)
        self._dir = self.output_dir / ".ra" / "artifacts"
        self._manifest_path = self._dir / self.MANIFEST
        self._entries: dict[str, ArtifactEntry] = {}
        self._load()

    # -- persistence ---------------------------------------------------------

    def _load(self) -> None:
        if not self._manifest_path.exists():
            return
        try:
            data = json.loads(self._manifest_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
            logger.warning("读取制品清单 %s 失败，已重置为空清单: %s", self._manifest_path, exc)
            self._entries = {}
            return
        if not isinstance(data, dict):
            logger.warning("制品清单 %s 格式异常（期望 dict），已重置为空清单", self._manifest_path)
            self._entries = {}
            return
        raw_artifacts = data.get("artifacts", [])
        if not isinstance(raw_artifacts, list):
            logger.warning("制品清单 %s 中 artifacts 字段格式异常（期望 list），已重置为空清单", self._manifest_path)
            self._entries = {}
            return
        fields = ArtifactEntry.__dataclass_fields__
        for idx, e in enumerate(raw_artifacts):
            try:
                if not isinstance(e, dict):
                    raise TypeError(f"artifact entry #{idx} is not a dict")
                key = e["key"]
                if not isinstance(key, str) or not key:
                    raise ValueError(f"artifact entry #{idx} has invalid key")
                filtered = {k: v for k, v in e.items() if k in fields}
                if "depends_on" in filtered and filtered["depends_on"] is None:
                    filtered["depends_on"] = []
                self._entries[key] = ArtifactEntry(**filtered)
            except (KeyError, TypeError, AttributeError, ValueError) as exc:
                logger.warning("跳过损坏的制品条目 #%d (%s): %s", idx, self._manifest_path, exc)

    def _save(self) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            self._manifest_path,
            json.dumps({"artifacts": [e.to_dict() for e in self._entries.values()]},
                       indent=2, ensure_ascii=False),
        )

    # -- operations ----------------------------------------------------------

    def register(
        self,
        key: str,
        path: str | Path,
        stage: str,
        *,
        inputs_hash: str = "",
        depends_on: list[str] | None = None,
    ) -> ArtifactEntry:
        """Register an existing file as the artifact for *key*."""
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"cannot register missing artifact: {p}")
        entry = ArtifactEntry(
            key=key,
            path=str(p),
            sha256=sha256_of(p),
            stage=stage,
            inputs_hash=inputs_hash,
            depends_on=list(depends_on or []),
        )
        self._entries[key] = entry
        self._save()
        return entry

    def invalidate(self, *keys: str) -> list[str]:
        """Drop *keys* from the manifest so a failed stage is re-run, not resumed.

        Files are intentionally left on disk: callers decide whether a partial
        output should be deleted (a failed research stage must not let the
        assemble step merge its half-written BibTeX).
        """
        removed = [k for k in keys if self._entries.pop(k, None) is not None]
        if removed:
            self._save()
        return removed

    def get(self, key: str) -> ArtifactEntry | None:
        return self._entries.get(key)

    def is_valid(self, key: str) -> bool:
        """True when the artifact exists and its content hash is unchanged."""
        entry = self._entries.get(key)
        if entry is None:
            return False
        p = Path(entry.path)
        if not p.exists():
            return False
        try:
            return sha256_of(p) == entry.sha256
        except OSError:
            return False

    def all_valid(self, *keys: str) -> bool:
        return all(self.is_valid(k) for k in keys)

    def entries_for_stage(self, stage: str) -> list[ArtifactEntry]:
        return [e for e in self._entries.values() if e.stage == stage]

    def _remove_stage_files(self, invalidated_stages: set[str]) -> None:
        """Delete stale stage files that may not be tracked directly in manifest.json."""
        if "analysis" in invalidated_stages:
            (self.output_dir / "sources" / "metrics.json").unlink(missing_ok=True)
            (self.output_dir / "sources" / "analysis_summary.md").unlink(missing_ok=True)
            (self.output_dir / "sources" / "analysis_snapshot.json").unlink(missing_ok=True)
        if "assemble" in invalidated_stages:
            (self.output_dir / "references" / "references.bib").unlink(missing_ok=True)
            drafts_dir = self.output_dir / "drafts"
            if drafts_dir.is_dir():
                for docx_path in drafts_dir.glob("*.docx"):
                    docx_path.unlink(missing_ok=True)
        if "gates" in invalidated_stages:
            (self.output_dir / "gates_report.json").unlink(missing_ok=True)
            (self.output_dir / "sources" / "CITATION_VERIFICATION.md").unlink(missing_ok=True)
        if "finalize" in invalidated_stages:
            (self.output_dir / "final" / "manuscript.docx").unlink(missing_ok=True)
            (self.output_dir / "PEER_REVIEW.md").unlink(missing_ok=True)
            (self.output_dir / "SUMMARY.md").unlink(missing_ok=True)

    def invalidate_from_stage(
        self,
        stage: str,
        targets: list[str] | None = None,
        *,
        remove_files: bool = True,
    ) -> list[str]:
        """Invalidate artifacts from *stage* onward (optionally scoped to *targets*).

        When *stage* normalizes to ``research_figures`` and *targets* is
        non-empty, only matching section/figure entries are removed alongside
        all downstream stages (``assemble``, ``gates``, ``finalize``); sibling
        research and figure artifacts remain intact.
        """
        canonical = normalize_pipeline_stage(stage)
        start_idx = PIPELINE_STAGE_ORDER.index(canonical)
        cleaned_targets = [str(t).strip() for t in (targets or []) if str(t).strip()]
        scoped_rf = canonical == "research_figures" and bool(cleaned_targets)

        if scoped_rf:
            downstream_stages = set(PIPELINE_STAGE_ORDER[start_idx + 1 :])
        else:
            downstream_stages = set(PIPELINE_STAGE_ORDER[start_idx:])

        removed_keys: list[str] = []
        removed_entries: list[ArtifactEntry] = []

        for key, entry in list(self._entries.items()):
            entry_stage = _STAGE_ALIASES.get(str(entry.stage or "").strip().lower())
            if entry_stage in downstream_stages:
                should_remove = True
            elif scoped_rf and entry_stage == "research_figures":
                should_remove = any(
                    _match_research_figure_target(key, entry, tgt)
                    for tgt in cleaned_targets
                )
            else:
                should_remove = False

            if should_remove:
                removed_keys.append(key)
                removed_entries.append(self._entries.pop(key))

        if remove_files:
            for entry in removed_entries:
                p = Path(entry.path)
                p.unlink(missing_ok=True)
                if entry.key.startswith(("summary_", "bib_")):
                    _, _, sec_name = entry.key.partition("_")
                    if sec_name:
                        (
                            self.output_dir / "sources" / f"citation_verify_{sec_name}.md"
                        ).unlink(missing_ok=True)
            self._remove_stage_files(downstream_stages)

        self._save()
        return removed_keys
