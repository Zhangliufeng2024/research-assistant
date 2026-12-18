"""Dual-system workspace profiles (``sci_en`` vs ``cn_eng``).

A workspace profile binds an active workspace directory (via
``<work_dir>/.ra/workspace_profile.json``, with optional ``RA_DEFAULT_PROFILE``
environment fallback) to its preferred writing language, CSL citation style,
workflow visibility/ordering, skill filtering, citation gate thresholds, and
evidence source priority.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .core import atomic_write_text

VALID_PROFILE_IDS: tuple[str, ...] = ("sci_en", "cn_eng")

_STANDARD_WORKFLOW_IDS: frozenset[str] = frozenset(
    {
        "paper",
        "quick_zh_paper",
        "research_sprint",
        "data_analysis",
        "rebuttal",
        "pre_submission_check",
    }
)

_PROFILE_REL_PATH = Path(".ra") / "workspace_profile.json"


@dataclass(frozen=True)
class WorkspaceProfile:
    """Immutable descriptor for a workspace research/writing system profile."""

    id: str
    label: str
    short_label: str
    tagline: str
    default_language: Literal["en", "zh"]
    default_csl_style: str
    allowed_workflows: tuple[str, ...]
    excluded_skills: frozenset[str]
    citation_max_exemption_ratio: float
    citation_max_non_doi_carrier_ratio: float
    source_priority: Literal["international", "local_cn"]
    prompt_block: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize public profile metadata for REST payloads (omits prompt_block)."""
        return {
            "id": self.id,
            "label": self.label,
            "short_label": self.short_label,
            "tagline": self.tagline,
            "default_language": self.default_language,
            "default_csl_style": self.default_csl_style,
            "allowed_workflows": list(self.allowed_workflows),
            "excluded_skills": sorted(self.excluded_skills),
            "citation_max_exemption_ratio": self.citation_max_exemption_ratio,
            "citation_max_non_doi_carrier_ratio": self.citation_max_non_doi_carrier_ratio,
            "source_priority": self.source_priority,
        }


_SCI_EN_PROFILE = WorkspaceProfile(
    id="sci_en",
    label="国际学术系统 · SCI",
    short_label="国际学术 · SCI",
    tagline="英文 SCI / 国际期刊成稿、8 源引文核验与 Rebuttal 返修",
    default_language="en",
    default_csl_style="ieee",
    allowed_workflows=("paper", "research_sprint", "data_analysis", "rebuttal", "pre_submission_check"),
    excluded_skills=frozenset({"research-grants"}),
    citation_max_exemption_ratio=0.15,
    citation_max_non_doi_carrier_ratio=0.25,
    source_priority="international",
    prompt_block=(
        '<workspace_profile id="sci_en">\n'
        "当前工作区已激活【国际学术系统 · SCI】模式：\n"
        "- 默认采用英文 IMRaD 学术结构与国际期刊成稿规范；引用样式优先使用 IEEE / APA / Nature / Springer 等 CSL 样式（默认 ieee）。\n"
        "- 文献检索优先使用 8 个国际学术源与 Zotero / OA 全文检索，本地资料作为补充证据。\n"
        "- 严格执行 DOI 核验，严禁编造 DOI；非 DOI 载体须补全完整元数据并通过权威检索来源核验。\n"
        "</workspace_profile>"
    ),
)

_CN_ENG_PROFILE = WorkspaceProfile(
    id="cn_eng",
    label="中文工程与学术系统 · CN",
    short_label="中文工程 · CN",
    tagline="中文工程/职称与学术论文、本地资料/规范库与 GB/T 7714 成稿",
    default_language="zh",
    default_csl_style="gbt7714",
    allowed_workflows=("quick_zh_paper", "paper", "data_analysis", "rebuttal", "research_sprint", "pre_submission_check"),
    excluded_skills=frozenset(),
    citation_max_exemption_ratio=0.75,
    citation_max_non_doi_carrier_ratio=0.25,
    source_priority="local_cn",
    prompt_block=(
        '<workspace_profile id="cn_eng">\n'
        "当前工作区已激活【中文工程与学术系统 · CN】模式：\n"
        "- 默认采用中文 A4 版式与 GB/T 7714-2015 顺序编码引文格式（默认 gbt7714），适配中文工程/职称与中文学术论文成稿。\n"
        "- 证据与引文优先检索本地资料库（SourceStore，`verified_local_source`）与现行工程规范 `[S]`（`search_project_sources`、`lookup_standard_clause`），国际学术源作为补充。\n"
        "- 中文期刊/学位论文与工程标准 `[S]` 天然无 DOI，严禁编造 DOI；留空 `doi` 并补全标准号或完整出版元数据完成核验。\n"
        "</workspace_profile>"
    ),
)

_PROFILES: dict[str, WorkspaceProfile] = {
    _SCI_EN_PROFILE.id: _SCI_EN_PROFILE,
    _CN_ENG_PROFILE.id: _CN_ENG_PROFILE,
}


def get_profile(profile_id: str | None) -> WorkspaceProfile | None:
    """Return the :class:`WorkspaceProfile` for *profile_id*, or ``None`` if unknown."""
    if profile_id is None:
        return None
    cleaned = str(profile_id).strip()
    if not cleaned:
        return None
    return _PROFILES.get(cleaned)


def list_profiles() -> list[dict[str, Any]]:
    """Return serialized metadata for all built-in workspace profiles in canonical order."""
    return [_PROFILES[pid].to_dict() for pid in VALID_PROFILE_IDS]


def _profile_file(work_dir: Path | str) -> Path:
    return Path(work_dir) / _PROFILE_REL_PATH


def load_workspace_profile(work_dir: Path | str | None) -> WorkspaceProfile | None:
    """Load the active workspace profile from disk, falling back to ``RA_DEFAULT_PROFILE``.

    Missing files, unreadable/corrupt JSON, and unknown profile IDs are silently ignored
    so workspace startup and status endpoints never fail due to stale config.
    """
    if work_dir is not None and str(work_dir).strip():
        cfg_path = _profile_file(work_dir)
        try:
            raw_text = cfg_path.read_text(encoding="utf-8")
            data = json.loads(raw_text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            data = None
        if isinstance(data, dict):
            raw_id = data.get("profile")
            if isinstance(raw_id, str):
                prof = get_profile(raw_id)
                if prof is not None:
                    return prof

    env_default = os.environ.get("RA_DEFAULT_PROFILE")
    return get_profile(env_default)


def save_workspace_profile(
    work_dir: Path | str,
    profile_id: str | None,
) -> WorkspaceProfile | None:
    """Persist or clear ``<work_dir>/.ra/workspace_profile.json``.

    Passing ``None`` or blank text unlinks the config file (resetting the workspace
    to the unconfigured/default state) and returns ``None``.
    Passing an unknown non-empty string raises :class:`ValueError`.
    """
    cfg_path = _profile_file(work_dir)
    if profile_id is None or not str(profile_id).strip():
        cfg_path.unlink(missing_ok=True)
        return None

    pid = str(profile_id).strip()
    prof = get_profile(pid)
    if prof is None:
        raise ValueError(f"Unknown workspace profile: {profile_id!r}")

    payload = {
        "profile": pid,
        "updated_at": time.time(),
    }
    atomic_write_text(cfg_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return prof


def filter_workflows_for_profile(
    workflows: list[dict[str, Any]],
    profile: WorkspaceProfile | None,
) -> list[dict[str, Any]]:
    """Filter and order workflow dicts for *profile*, preserving custom workflows."""
    if profile is None:
        return workflows

    by_id: dict[str, dict[str, Any]] = {}
    for wf in workflows:
        wid = str(wf.get("id") or "")
        if wid:
            by_id[wid] = wf

    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for wid in profile.allowed_workflows:
        if wid in by_id and wid not in seen:
            result.append(by_id[wid])
            seen.add(wid)

    for wf in workflows:
        wid = str(wf.get("id") or "")
        if wid not in _STANDARD_WORKFLOW_IDS and wid not in seen:
            result.append(wf)
            if wid:
                seen.add(wid)
    return result


def render_workspace_profile_block(
    work_dir: Path | str | None,
    profile: WorkspaceProfile | None = None,
) -> str:
    """Return the XML-tagged prompt block for the active workspace profile, or ``""``."""
    active = profile if profile is not None else load_workspace_profile(work_dir)
    if active is None:
        return ""
    return active.prompt_block
