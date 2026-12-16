"""Citation graph snowballing helpers (forward cited-by and backward references).

从 ``academic_search.py`` 拆分（Phase 5 模块化）。
通过 ``academic_search`` 主模块动态解析 ``_shared_client`` 与 ``_guarded_get``，
保证既有测试对 ``academic_search`` 的 monkeypatch 100% 生效。
"""

from __future__ import annotations

import os
import re
import sys
from types import ModuleType
from typing import Any

import httpx

from .academic_search_providers import (
    _cap_author_items,
    _extract_openalex_oa_pdf_url,
    _strip_tags,
)


def _core() -> ModuleType:
    mod = sys.modules.get("research_assistant.tools.academic_search")
    if mod is None:
        from . import academic_search as imported
        return imported
    return mod


def _parse_snowball_identifier(identifier: str) -> tuple[str, str]:
    raw = (identifier or "").strip()
    if not raw:
        return ("", "")
    doi_stripped = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", raw, flags=re.IGNORECASE).strip()
    if doi_stripped.startswith("10."):
        return ("doi", doi_stripped)
    oa_match = re.match(r"^(?:https?://openalex\.org/)?(W\d+)$", raw, flags=re.IGNORECASE)
    if oa_match:
        return ("openalex", oa_match.group(1).upper())
    arxiv_match = re.match(
        r"^(?:https?://arxiv\.org/(?:abs|pdf)/|arXiv:)?(\d{4}\.\d{4,5}(?:v\d+)?)(?:\.pdf)?$",
        raw,
        flags=re.IGNORECASE,
    )
    if arxiv_match:
        return ("arxiv", re.sub(r"v\d+$", "", arxiv_match.group(1)))
    pmid_match = re.match(r"^PMID:\s*(\d+)$", raw, flags=re.IGNORECASE)
    if pmid_match:
        return ("pmid", pmid_match.group(1))
    return ("s2", raw)


def _openalex_item_to_record(item: dict[str, Any]) -> dict[str, Any] | None:
    title = _strip_tags(str(item.get("title") or ""))
    if not title:
        return None
    raw_doi = str(item.get("doi") or "").strip()
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", raw_doi, flags=re.IGNORECASE).strip()
    authors = [
        str(a.get("author", {}).get("display_name") or "").strip()
        for a in _cap_author_items(item.get("authorships") or [])
        if isinstance(a, dict) and isinstance(a.get("author"), dict)
    ]
    authors = [a for a in authors if a]
    loc = item.get("primary_location") or {}
    src = loc.get("source") if isinstance(loc, dict) else {}
    venue = str((src or {}).get("display_name") or "").strip() if isinstance(src, dict) else ""
    oa_id = str(item.get("id") or "").rsplit("/", 1)[-1]
    return {
        "title": title,
        "authors": authors,
        "year": int(item.get("publication_year") or 0),
        "venue": venue,
        "doi": doi,
        "citations": int(item.get("cited_by_count") or 0),
        "openalex_id": oa_id,
        "oa_pdf_url": _extract_openalex_oa_pdf_url(item),
        "sources": ["openalex"],
    }


def _s2_item_to_record(item: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    title = _strip_tags(str(item.get("title") or ""))
    if not title:
        return None
    authors = [
        str(a.get("name") or "").strip()
        for a in _cap_author_items(item.get("authors") or [])
        if isinstance(a, dict) and str(a.get("name") or "").strip()
    ]
    ext_ids = item.get("externalIds") if isinstance(item.get("externalIds"), dict) else {}
    doi = str((ext_ids or {}).get("DOI") or "").strip()
    oa_obj = item.get("openAccessPdf") if isinstance(item.get("openAccessPdf"), dict) else {}
    return {
        "title": title,
        "authors": authors,
        "year": int(item.get("year") or 0),
        "venue": _strip_tags(str(item.get("venue") or "")),
        "doi": doi,
        "citations": int(item.get("citationCount") or 0),
        "oa_pdf_url": str((oa_obj or {}).get("url") or "").strip(),
        "sources": ["semantic_scholar"],
    }


async def _snowball_openalex(
    id_kind: str,
    id_val: str,
    *,
    need_cited_by: bool,
    need_references: bool,
    limit: int,
    client: httpx.AsyncClient,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    core = _core()
    if id_kind == "doi":
        work_url = f"{core._OPENALEX_URL}/https://doi.org/{id_val}"
    elif id_kind == "openalex":
        work_url = f"{core._OPENALEX_URL}/{id_val}"
    elif id_kind == "arxiv":
        work_url = f"{core._OPENALEX_URL}/https://doi.org/10.48550/arXiv.{id_val}"
    else:
        return None, [], []

    email = (os.getenv("OPENALEX_EMAIL") or "").strip()
    base_params: dict[str, str] = {}
    if email:
        base_params["mailto"] = email

    resp, _ = await core._guarded_get(
        "openalex", client, work_url, params=base_params or None, timeout=core._HTTP_TIMEOUT,
    )
    if resp is None or resp.status_code != 200:
        return None, [], []
    try:
        seed_raw = resp.json()
    except ValueError:
        return None, [], []
    if not isinstance(seed_raw, dict):
        return None, [], []

    seed = _openalex_item_to_record(seed_raw)
    oa_short_id = str(seed_raw.get("id") or "").rsplit("/", 1)[-1]
    select_fields = "id,doi,title,authorships,publication_year,primary_location,cited_by_count,best_oa_location,open_access"

    cited_by: list[dict[str, Any]] = []
    if need_cited_by and oa_short_id:
        cb_params = {
            **base_params,
            "filter": f"cites:{oa_short_id}",
            "per_page": str(limit),
            "sort": "cited_by_count:desc",
            "select": select_fields,
        }
        cb_resp, _ = await core._guarded_get(
            "openalex", client, core._OPENALEX_URL, params=cb_params, timeout=core._HTTP_TIMEOUT,
        )
        if cb_resp is not None and cb_resp.status_code == 200:
            try:
                cb_payload = cb_resp.json()
                for item in (cb_payload.get("results") or []) if isinstance(cb_payload, dict) else []:
                    rec = _openalex_item_to_record(item) if isinstance(item, dict) else None
                    if rec:
                        cited_by.append(rec)
            except ValueError:
                pass

    references: list[dict[str, Any]] = []
    if need_references:
        ref_urls = seed_raw.get("referenced_works") or []
        ref_ids = [str(u).rsplit("/", 1)[-1] for u in ref_urls if str(u).strip()][:limit]
        if ref_ids:
            ref_params = {
                **base_params,
                "filter": f"openalex_id:{'|'.join(ref_ids)}",
                "per_page": str(limit),
                "select": select_fields,
            }
            ref_resp, _ = await core._guarded_get(
                "openalex", client, core._OPENALEX_URL, params=ref_params, timeout=core._HTTP_TIMEOUT,
            )
            if ref_resp is not None and ref_resp.status_code == 200:
                try:
                    ref_payload = ref_resp.json()
                    for item in (ref_payload.get("results") or []) if isinstance(ref_payload, dict) else []:
                        rec = _openalex_item_to_record(item) if isinstance(item, dict) else None
                        if rec:
                            references.append(rec)
                except ValueError:
                    pass

    return seed, cited_by[:limit], references[:limit]


async def _snowball_semantic_scholar(
    id_kind: str,
    id_val: str,
    *,
    need_cited_by: bool,
    need_references: bool,
    limit: int,
    client: httpx.AsyncClient,
    need_seed: bool = True,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    core = _core()
    if id_kind == "doi":
        s2_id = f"DOI:{id_val}"
    elif id_kind == "arxiv":
        s2_id = f"ARXIV:{id_val}"
    elif id_kind == "pmid":
        s2_id = f"PMID:{id_val}"
    elif id_kind == "s2":
        s2_id = id_val
    else:
        return None, [], []

    key = (os.getenv("SEMANTIC_SCHOLAR_API_KEY") or "").strip()
    provider = "semantic_scholar_keyed" if key else "semantic_scholar_anon"
    headers: dict[str, str] = {"Accept": "application/json"}
    if key:
        headers["x-api-key"] = key

    fields = "title,authors,year,venue,citationCount,externalIds,openAccessPdf"
    seed: dict[str, Any] | None = None
    cited_by: list[dict[str, Any]] = []
    references: list[dict[str, Any]] = []

    if need_seed:
        seed_url = f"{core._SEMANTIC_SCHOLAR_PAPER_URL}/{s2_id}"
        seed_resp, _ = await core._guarded_get(
            provider,
            client,
            seed_url,
            params={"fields": fields},
            headers=headers,
            timeout=core._HTTP_TIMEOUT,
        )
        if seed_resp is not None and seed_resp.status_code == 200:
            try:
                seed_payload = seed_resp.json()
                if isinstance(seed_payload, dict):
                    seed = _s2_item_to_record(seed_payload)
            except ValueError:
                pass

    if need_cited_by:
        url = f"{core._SEMANTIC_SCHOLAR_PAPER_URL}/{s2_id}/citations"
        resp, _ = await core._guarded_get(
            provider,
            client,
            url,
            params={"fields": fields, "limit": str(limit)},
            headers=headers,
            timeout=core._HTTP_TIMEOUT,
        )
        if resp is not None and resp.status_code == 200:
            try:
                payload = resp.json()
                for row in (payload.get("data") or []) if isinstance(payload, dict) else []:
                    paper = row.get("citingPaper") if isinstance(row, dict) else None
                    rec = _s2_item_to_record(paper) if isinstance(paper, dict) else None
                    if rec:
                        cited_by.append(rec)
            except ValueError:
                pass

    if need_references:
        url = f"{core._SEMANTIC_SCHOLAR_PAPER_URL}/{s2_id}/references"
        resp, _ = await core._guarded_get(
            provider,
            client,
            url,
            params={"fields": fields, "limit": str(limit)},
            headers=headers,
            timeout=core._HTTP_TIMEOUT,
        )
        if resp is not None and resp.status_code == 200:
            try:
                payload = resp.json()
                for row in (payload.get("data") or []) if isinstance(payload, dict) else []:
                    paper = row.get("citedPaper") if isinstance(row, dict) else None
                    rec = _s2_item_to_record(paper) if isinstance(paper, dict) else None
                    if rec:
                        references.append(rec)
            except ValueError:
                pass

    return seed, cited_by[:limit], references[:limit]


async def snowball_citations(
    identifier: str,
    *,
    direction: str = "both",
    limit: int = 20,
) -> dict[str, Any]:
    """Perform forward (``cited_by``) and/or backward (``references``) citation snowballing.

    Args:
        identifier: Paper identifier — DOI, arXiv ID, OpenAlex ID (``W...``),
            ``PMID:...``, or Semantic Scholar paper ID.
        direction: ``"both"`` (default), ``"cited_by"``/``"forward"``, or
            ``"references"``/``"backward"``.
        limit: Maximum papers per direction (clamped to 1..50).
    """
    core = _core()
    raw_dir = (direction or "both").strip().lower()
    dir_map = {
        "both": "both",
        "forward": "cited_by",
        "cited_by": "cited_by",
        "backward": "references",
        "references": "references",
    }
    norm_dir = dir_map.get(raw_dir)
    if norm_dir is None:
        return {
            "identifier": identifier,
            "direction": direction,
            "seed": None,
            "cited_by": [],
            "references": [],
            "counts": {"cited_by": 0, "references": 0},
            "error": f"Invalid direction {direction!r}; expected 'both', 'cited_by'/'forward', or 'references'/'backward'.",
        }

    id_kind, id_val = _parse_snowball_identifier(identifier)
    if not id_val:
        return {
            "identifier": identifier,
            "direction": norm_dir,
            "seed": None,
            "cited_by": [],
            "references": [],
            "counts": {"cited_by": 0, "references": 0},
            "error": "identifier must be a non-empty DOI, arXiv ID, OpenAlex ID, or paper ID.",
        }

    clamped_limit = max(1, min(50, int(limit)))
    need_cited_by = norm_dir in ("both", "cited_by")
    need_references = norm_dir in ("both", "references")
    client = core._shared_client()

    seed, cited_by, references = await _snowball_openalex(
        id_kind,
        id_val,
        need_cited_by=need_cited_by,
        need_references=need_references,
        limit=clamped_limit,
        client=client,
    )

    missing_cb = need_cited_by and not cited_by
    missing_ref = need_references and not references
    if (seed is None or missing_cb or missing_ref) and id_kind in ("doi", "arxiv", "pmid", "s2"):
        s2_seed, s2_cb, s2_ref = await _snowball_semantic_scholar(
            id_kind,
            id_val,
            need_cited_by=missing_cb,
            need_references=missing_ref,
            limit=clamped_limit,
            client=client,
            need_seed=(seed is None),
        )
        if seed is None and s2_seed is not None:
            seed = s2_seed
        if missing_cb and s2_cb:
            cited_by = s2_cb
        if missing_ref and s2_ref:
            references = s2_ref

    return {
        "identifier": identifier,
        "direction": norm_dir,
        "seed": seed,
        "cited_by": cited_by,
        "references": references,
        "counts": {
            "cited_by": len(cited_by),
            "references": len(references),
        },
    }
