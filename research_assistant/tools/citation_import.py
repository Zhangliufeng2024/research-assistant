"""Citation identifier resolution, RIS/BibTeX parsing, OA PDF download, and library export."""

from __future__ import annotations

import os
import re
import tempfile
import threading
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urljoin

import httpx

if TYPE_CHECKING:
    from ..context.sources import SourceStore

from ..core import atomic_write_text, safe_resolve
from ..docgen.bibtex import (
    _FALLBACK_ENTRY_END_RE,
    Reference,
    _parse_fields,
    _scan_braced_value,
    parse_bibtex,
)
from .academic_search import (
    _coerce_authors,
    _escape_bibtex_value,
    _suggest_bib_key,
    format_result_as_bibtex,
)
from .citation_verify import normalize_doi
from .file_ops import _read_text_preserving
from .ssrf import build_pinned_request_target, validate_public_url

_ENTRY_HEAD_RE = re.compile(r"@(\w+)\s*\{\s*([^,\s}]+)\s*,", re.DOTALL)

_BIB_WRITE_LOCK = threading.Lock()
_MAX_PDF_BYTES = 50 * 1024 * 1024
_MAX_REDIRECTS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_DEFAULT_TIMEOUT = 15.0
_USER_AGENT = "ResearchAssistant/3.0 (mailto:research-assistant@example.org)"

_ARXIV_NEW_RE = re.compile(r"^\d{4}\.\d{4,5}(?:v\d+)?$", re.IGNORECASE)
_ARXIV_OLD_RE = re.compile(r"^[a-z-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?$")
_ARXIV_URL_RE = re.compile(
    r"^https?://(?:export\.)?arxiv\.org/(?:abs|pdf)/([^?#]+?)(?:\.pdf)?/?$",
    re.IGNORECASE,
)
_PMID_URL_RE = re.compile(
    r"^https?://pubmed\.ncbi\.nlm\.nih\.gov/(\d+)/?(?:\?.*)?$",
    re.IGNORECASE,
)
_DOI_PATTERN_RE = re.compile(r"^10\.\d{4,9}/\S+$")
_JATS_TAG_RE = re.compile(r"<[^>]+>")
_RIS_LINE_RE = re.compile(r"^([A-Z0-9]{2})\s{1,2}-\s?(.*)$")
_GB_T_DOC_TYPE_RE = re.compile(
    r"\s*\[\s*(?:J|D|M|C|N|P|R|S|G|Z|A|EB|DB|CP)\s*(?:/OL)?\s*\]\s*$",
    re.IGNORECASE,
)
_LATEX_WRAPPER_RE = re.compile(
    r"\\(?:textit|textbf|emph|textrm|texttt|textsc|mathrm|mathbf|mathit|url)\s*\{([^{}]*)\}"
)
_LATEX_SYMBOLS: tuple[tuple[str, str], ...] = (
    ("\\&", "&"),
    ("\\%", "%"),
    ("\\_", "_"),
    ("\\#", "#"),
    ("\\$", "$"),
    ("\\{", "{"),
    ("\\}", "}"),
)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ENTRY_TYPE_ALIASES: dict[str, str] = {
    "journal": "article",
    "article": "article",
    "magazine": "article",
    "newspaper": "article",
    "conference": "inproceedings",
    "conferencepaper": "inproceedings",
    "proceedings": "inproceedings",
    "inproceedings": "inproceedings",
    "dissertation": "phdthesis",
    "thesis": "phdthesis",
    "phdthesis": "phdthesis",
    "mastersthesis": "mastersthesis",
    "book": "book",
    "incollection": "incollection",
    "inbook": "inbook",
    "techreport": "techreport",
    "report": "techreport",
    "misc": "misc",
    "online": "misc",
    "webpage": "misc",
    "electronic": "misc",
}


# ---------------------------------------------------------------------------
# SSRF / URL validation
# ---------------------------------------------------------------------------

def validate_download_url(url: str) -> str:
    """Validate that *url* is a public http/https URL (SSRF-safe)."""
    return validate_public_url(url).url


# ---------------------------------------------------------------------------
# Identifier detection
# ---------------------------------------------------------------------------

def detect_identifier_kind(identifier: str) -> tuple[str, str]:
    """Classify an identifier string into ('doi'|'arxiv'|'pmid'|'unknown', normalized)."""
    raw = str(identifier or "").strip()
    if not raw:
        return "unknown", ""

    # arXiv URL or prefix
    arxiv_url = _ARXIV_URL_RE.match(raw)
    if arxiv_url:
        return "arxiv", arxiv_url.group(1).strip()
    if raw.lower().startswith("arxiv:"):
        cand = raw.split(":", 1)[1].strip()
        if cand:
            return "arxiv", cand
    if _ARXIV_NEW_RE.match(raw) or _ARXIV_OLD_RE.match(raw):
        return "arxiv", raw

    # PubMed URL or prefix
    pmid_url = _PMID_URL_RE.match(raw)
    if pmid_url:
        return "pmid", pmid_url.group(1)
    if raw.lower().startswith("pmid:"):
        digits = re.sub(r"\D", "", raw.split(":", 1)[1])
        if digits:
            return "pmid", digits

    # DOI URL, prefix, or bare 10.xxxx/...
    norm_doi = normalize_doi(raw)
    if _DOI_PATTERN_RE.match(norm_doi):
        return "doi", norm_doi

    # Bare numeric PMID (5-10 digits)
    if re.fullmatch(r"\d{5,10}", raw):
        return "pmid", raw

    return "unknown", raw


# ---------------------------------------------------------------------------
# Metadata resolvers (Crossref, OpenAlex, arXiv, PubMed)
# ---------------------------------------------------------------------------

def _reconstruct_openalex_abstract(inv_index: dict[str, list[int]] | None) -> str:
    if not isinstance(inv_index, dict) or not inv_index:
        return ""
    pairs: list[tuple[int, str]] = []
    for word, positions in inv_index.items():
        if isinstance(positions, list):
            for pos in positions:
                if isinstance(pos, int):
                    pairs.append((pos, str(word)))
    if not pairs:
        return ""
    pairs.sort(key=lambda x: x[0])
    return " ".join(word for _, word in pairs)


def _extract_crossref_year(msg: dict[str, Any]) -> int | None:
    for field in ("published-print", "published-online", "issued", "created"):
        part = msg.get(field)
        if isinstance(part, dict):
            date_parts = part.get("date-parts")
            if isinstance(date_parts, list) and date_parts and isinstance(date_parts[0], list) and date_parts[0]:
                try:
                    return int(date_parts[0][0])
                except (TypeError, ValueError):
                    continue
    return None


def _parse_crossref_work(msg: dict[str, Any], doi: str) -> dict[str, Any]:
    titles = msg.get("title") or []
    title = str(titles[0]).strip() if isinstance(titles, list) and titles else str(titles or "").strip()
    authors: list[str] = []
    for a in msg.get("author") or []:
        if not isinstance(a, dict):
            continue
        given = str(a.get("given") or "").strip()
        family = str(a.get("family") or "").strip()
        name = str(a.get("name") or "").strip()
        if family and given:
            authors.append(f"{given} {family}")
        elif family or given or name:
            authors.append(family or given or name)

    containers = msg.get("container-title") or []
    venue = str(containers[0]).strip() if isinstance(containers, list) and containers else str(containers or "").strip()
    abstract_raw = str(msg.get("abstract") or "").strip()
    abstract = re.sub(r"\s+", " ", _JATS_TAG_RE.sub(" ", abstract_raw)).strip() if abstract_raw else ""

    oa_pdf_url = ""
    for link in msg.get("link") or []:
        if isinstance(link, dict) and str(link.get("content-type") or "").lower() == "application/pdf":
            oa_pdf_url = str(link.get("URL") or "").strip()
            break

    return {
        "entry_type": "inproceedings" if msg.get("type") == "proceedings-article" else "article",
        "title": title or f"DOI {doi}",
        "authors": authors,
        "year": _extract_crossref_year(msg),
        "venue": venue,
        "doi": normalize_doi(str(msg.get("DOI") or doi)),
        "volume": str(msg.get("volume") or "").strip(),
        "number": str(msg.get("issue") or "").strip(),
        "pages": str(msg.get("page") or "").strip(),
        "publisher": str(msg.get("publisher") or "").strip(),
        "url": str(msg.get("URL") or f"https://doi.org/{doi}").strip(),
        "abstract": abstract,
        "oa_pdf_url": oa_pdf_url,
    }


def _parse_openalex_work(data: dict[str, Any], doi: str = "") -> dict[str, Any]:
    authors: list[str] = []
    for auth in data.get("authorships") or []:
        if isinstance(auth, dict):
            author_obj = auth.get("author") or {}
            name = str(author_obj.get("display_name") or auth.get("raw_author_name") or "").strip()
            if name:
                authors.append(name)

    primary = data.get("primary_location") or {}
    source_obj = primary.get("source") or {} if isinstance(primary, dict) else {}
    venue = str(source_obj.get("display_name") or "").strip()
    biblio = data.get("biblio") or {}
    first_page = str(biblio.get("first_page") or "").strip()
    last_page = str(biblio.get("last_page") or "").strip()
    pages = f"{first_page}-{last_page}" if first_page and last_page else first_page

    best_oa = data.get("best_oa_location") or {}
    oa_info = data.get("open_access") or {}
    oa_pdf_url = str(
        (best_oa.get("pdf_url") if isinstance(best_oa, dict) else "")
        or (oa_info.get("oa_url") if isinstance(oa_info, dict) else "")
        or ""
    ).strip()

    raw_doi = str(data.get("doi") or doi).strip()
    clean_doi = normalize_doi(raw_doi)
    ids = data.get("ids") or {}
    pmcid = ""
    if isinstance(ids, dict) and ids.get("pmcid"):
        pmcid = str(ids["pmcid"]).rstrip("/").split("/")[-1]

    return {
        "entry_type": "article",
        "title": str(data.get("title") or data.get("display_name") or f"DOI {clean_doi}").strip(),
        "authors": authors,
        "year": data.get("publication_year"),
        "venue": venue,
        "doi": clean_doi,
        "volume": str(biblio.get("volume") or "").strip(),
        "number": str(biblio.get("issue") or "").strip(),
        "pages": pages,
        "publisher": "",
        "url": f"https://doi.org/{clean_doi}" if clean_doi else str(data.get("id") or ""),
        "abstract": _reconstruct_openalex_abstract(data.get("abstract_inverted_index")),
        "oa_pdf_url": oa_pdf_url,
        "pmcid": pmcid,
    }


def _allow_private_hosts() -> bool:
    return os.getenv("RA_ALLOW_PRIVATE_HOSTS", "").strip().lower() in {"1", "true", "yes"}


def _http_client(
    client: httpx.Client | None,
    *,
    trust_env: bool | None = None,
) -> tuple[httpx.Client, bool]:
    if client is not None:
        return client, False
    effective_trust_env = _allow_private_hosts() if trust_env is None else trust_env
    return (
        httpx.Client(
            timeout=_DEFAULT_TIMEOUT,
            headers={"User-Agent": _USER_AGENT},
            trust_env=effective_trust_env,
        ),
        True,
    )


def resolve_doi(doi: str, *, client: httpx.Client | None = None) -> dict[str, Any]:
    """Resolve a DOI via Crossref with OpenAlex fallback and OA PDF enrichment."""
    clean_doi = normalize_doi(doi)
    if not clean_doi:
        raise ValueError("DOI cannot be empty")

    http, should_close = _http_client(client)
    try:
        crossref_url = f"https://api.crossref.org/works/{quote(clean_doi, safe='')}"
        entry: dict[str, Any] | None = None
        try:
            resp = http.get(crossref_url)
            if resp.status_code == 200:
                payload = resp.json()
                msg = payload.get("message")
                if isinstance(msg, dict) and msg.get("title"):
                    entry = _parse_crossref_work(msg, clean_doi)
        except Exception:
            entry = None

        openalex_url = f"https://api.openalex.org/works/https://doi.org/{quote(clean_doi, safe='')}"
        if entry is None:
            resp = http.get(openalex_url)
            if resp.status_code != 200:
                raise ValueError(f"DOI not found in Crossref or OpenAlex: {clean_doi}")
            data = resp.json()
            if not isinstance(data, dict) or not (data.get("title") or data.get("display_name")):
                raise ValueError(f"DOI metadata unavailable: {clean_doi}")
            entry = _parse_openalex_work(data, clean_doi)
        elif not entry.get("oa_pdf_url"):
            # Best-effort OA PDF enrichment from OpenAlex
            try:
                oa_resp = http.get(openalex_url)
                if oa_resp.status_code == 200:
                    oa_data = oa_resp.json()
                    if isinstance(oa_data, dict):
                        oa_entry = _parse_openalex_work(oa_data, clean_doi)
                        if oa_entry.get("oa_pdf_url"):
                            entry["oa_pdf_url"] = oa_entry["oa_pdf_url"]
                        if oa_entry.get("pmcid") and not entry.get("pmcid"):
                            entry["pmcid"] = oa_entry["pmcid"]
            except Exception:
                pass
        return entry
    finally:
        if should_close:
            http.close()


def resolve_arxiv(arxiv_id: str, *, client: httpx.Client | None = None) -> dict[str, Any]:
    """Resolve an arXiv ID via the arXiv Atom API."""
    clean_id = str(arxiv_id or "").strip()
    if clean_id.lower().startswith("arxiv:"):
        clean_id = clean_id.split(":", 1)[1].strip()
    if not clean_id:
        raise ValueError("arXiv ID cannot be empty")

    http, should_close = _http_client(client)
    try:
        url = f"https://export.arxiv.org/api/query?id_list={quote(clean_id, safe='')}"
        resp = http.get(url)
        if resp.status_code != 200:
            raise ValueError(f"arXiv API returned HTTP {resp.status_code} for {clean_id}")

        ns = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
        root = ET.fromstring(resp.text)
        entry_el = root.find("atom:entry", ns)
        if entry_el is None:
            raise ValueError(f"arXiv entry not found: {clean_id}")

        title_el = entry_el.find("atom:title", ns)
        title = re.sub(r"\s+", " ", (title_el.text or "")).strip() if title_el is not None else ""
        if not title:
            raise ValueError(f"arXiv entry missing title: {clean_id}")

        summary_el = entry_el.find("atom:summary", ns)
        abstract = re.sub(r"\s+", " ", (summary_el.text or "")).strip() if summary_el is not None else ""

        authors: list[str] = []
        for author_el in entry_el.findall("atom:author", ns):
            name_el = author_el.find("atom:name", ns)
            if name_el is not None and (name_el.text or "").strip():
                authors.append((name_el.text or "").strip())

        pub_el = entry_el.find("atom:published", ns)
        year: int | None = None
        if pub_el is not None and pub_el.text:
            m = re.match(r"(\d{4})", pub_el.text.strip())
            if m:
                year = int(m.group(1))

        doi_el = entry_el.find("arxiv:doi", ns)
        doi = normalize_doi(doi_el.text or "") if doi_el is not None and doi_el.text else ""
        jref_el = entry_el.find("arxiv:journal_ref", ns)
        venue = (jref_el.text or "").strip() if jref_el is not None and jref_el.text else f"arXiv:{clean_id}"

        pdf_url = f"https://arxiv.org/pdf/{clean_id}.pdf"
        for link_el in entry_el.findall("atom:link", ns):
            if link_el.attrib.get("title") == "pdf" and link_el.attrib.get("href"):
                href = link_el.attrib["href"].strip()
                if href.startswith("http://"):
                    href = "https://" + href[len("http://"):]
                pdf_url = href
                break

        return {
            "entry_type": "article",
            "title": title,
            "authors": authors,
            "year": year,
            "venue": venue,
            "doi": doi,
            "url": f"https://arxiv.org/abs/{clean_id}",
            "abstract": abstract,
            "arxiv_id": clean_id,
            "oa_pdf_url": pdf_url,
        }
    finally:
        if should_close:
            http.close()


def resolve_pmid(pmid: str, *, client: httpx.Client | None = None) -> dict[str, Any]:
    """Resolve a PubMed PMID via NCBI E-utilities esummary.fcgi."""
    clean_pmid = re.sub(r"\D", "", str(pmid or ""))
    if not clean_pmid:
        raise ValueError("PMID cannot be empty")

    http, should_close = _http_client(client)
    try:
        url = (
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
            f"?db=pubmed&id={clean_pmid}&retmode=json"
        )
        resp = http.get(url)
        if resp.status_code != 200:
            raise ValueError(f"PubMed API returned HTTP {resp.status_code} for PMID {clean_pmid}")

        payload = resp.json()
        result_map = payload.get("result") or {}
        record = result_map.get(clean_pmid)
        if not isinstance(record, dict) or record.get("error"):
            raise ValueError(f"PubMed record not found for PMID {clean_pmid}")

        title = str(record.get("title") or "").strip().rstrip(".")
        authors = [
            str(a.get("name") or "").strip()
            for a in (record.get("authors") or [])
            if isinstance(a, dict) and str(a.get("name") or "").strip()
        ]
        pubdate = str(record.get("pubdate") or "")
        year_match = re.search(r"\b(19\d{2}|20\d{2})\b", pubdate)
        year = int(year_match.group(1)) if year_match else None
        venue = str(record.get("fulljournalname") or record.get("source") or "").strip()

        doi = ""
        pmcid = ""
        for aid in record.get("articleids") or []:
            if not isinstance(aid, dict):
                continue
            idtype = str(aid.get("idtype") or "").lower()
            val = str(aid.get("value") or "").strip()
            if idtype == "doi" and val:
                doi = normalize_doi(val)
            elif idtype == "pmc" and val:
                pmcid = val

        oa_pdf_url = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/pdf/" if pmcid else ""
        return {
            "entry_type": "article",
            "title": title or f"PMID {clean_pmid}",
            "authors": authors,
            "year": year,
            "venue": venue,
            "doi": doi,
            "volume": str(record.get("volume") or "").strip(),
            "number": str(record.get("issue") or "").strip(),
            "pages": str(record.get("pages") or "").strip(),
            "url": f"https://pubmed.ncbi.nlm.nih.gov/{clean_pmid}/",
            "pmid": clean_pmid,
            "pmcid": pmcid,
            "oa_pdf_url": oa_pdf_url,
        }
    finally:
        if should_close:
            http.close()


def resolve_identifier(identifier: str, *, client: httpx.Client | None = None) -> dict[str, Any]:
    """Auto-detect DOI, arXiv ID, or PubMed PMID and resolve metadata."""
    kind, norm = detect_identifier_kind(identifier)
    if kind == "doi":
        return resolve_doi(norm, client=client)
    if kind == "arxiv":
        return resolve_arxiv(norm, client=client)
    if kind == "pmid":
        return resolve_pmid(norm, client=client)
    raise ValueError(f"Unsupported or unrecognized identifier: {identifier}")


# ---------------------------------------------------------------------------
# RIS & BibTeX parsing
# ---------------------------------------------------------------------------

_RIS_TYPE_TO_BIB: dict[str, str] = {
    "JOUR": "article",
    "EJOUR": "article",
    "MGZN": "article",
    "NEWS": "article",
    "CONF": "inproceedings",
    "CPAPER": "inproceedings",
    "BOOK": "book",
    "EDBOOK": "book",
    "CHAP": "incollection",
    "THES": "phdthesis",
    "RPRT": "techreport",
    "ELEC": "misc",
    "GEN": "misc",
    "UNPB": "misc",
    "PAT": "misc",
    "COMP": "misc",
    "DATA": "misc",
}

_BIB_TYPE_TO_RIS: dict[str, str] = {
    "article": "JOUR",
    "inproceedings": "CONF",
    "conference": "CONF",
    "proceedings": "CONF",
    "book": "BOOK",
    "incollection": "CHAP",
    "inbook": "CHAP",
    "phdthesis": "THES",
    "mastersthesis": "THES",
    "techreport": "RPRT",
    "misc": "GEN",
}


def _clean_citation_text(value: Any, *, keep_braces: bool = False) -> str:
    """Normalize whitespace and strip common BibTeX/LaTeX protection markup."""
    text = str(value or "")
    text = text.replace("\ufeff", "").replace("\u3000", " ").replace("\xa0", " ")
    for _ in range(3):
        stripped = _LATEX_WRAPPER_RE.sub(r"\1", text)
        if stripped == text:
            break
        text = stripped
    for raw, repl in _LATEX_SYMBOLS:
        text = text.replace(raw, repl)
    text = text.replace("~", " ")
    if not keep_braces:
        text = text.replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", text).strip()


def _clean_citation_title(value: Any) -> str:
    title = _clean_citation_text(value)
    title = _GB_T_DOC_TYPE_RE.sub("", title).strip()
    return title.rstrip(" .;；。")


def _extract_year_value(value: Any) -> int | None:
    match = re.search(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)", str(value or ""))
    return int(match.group(1)) if match else None


def _split_author_chunk(text: str) -> list[str]:
    out: list[str] = []
    for piece in re.split(r"[;；\r\n]+", str(text or "")):
        piece = piece.strip()
        if not piece:
            continue
        if re.search(r"\s+and\s+", piece, flags=re.IGNORECASE):
            out.extend(
                p.strip()
                for p in re.split(r"\s+and\s+", piece, flags=re.IGNORECASE)
                if p.strip()
            )
            continue
        if "," in piece:
            comma_parts = [p.strip() for p in piece.split(",") if p.strip()]
            if len(comma_parts) >= 2 and all(
                _CJK_RUN_RE.search(p) and len(p) <= 6 and " " not in p for p in comma_parts
            ):
                out.extend(comma_parts)
                continue
        out.append(piece)
    return out


def _clean_author_list(raw: Any) -> list[str]:
    chunks: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            chunks.extend(_split_author_chunk(str(item or "")))
    else:
        chunks = _split_author_chunk(str(raw or ""))
    authors: list[str] = []
    seen: set[str] = set()
    for chunk in chunks:
        name = _clean_citation_text(chunk).strip(" ,;，；、")
        if not name:
            continue
        if name.lower() in {"et al", "et al.", "etc", "等"}:
            continue
        if name not in seen:
            seen.add(name)
            authors.append(name)
    return authors


def _clean_pages_value(value: Any) -> str:
    text = _clean_citation_text(value)
    text = re.sub(r"\s*[-–—−~]+\s*", "-", text)
    text = re.sub(r"-{2,}", "-", text)
    return text.strip(" ,;；")


def _clean_volume_issue(value: Any) -> str:
    text = _clean_citation_text(value)
    text = re.sub(r"^第\s*", "", text)
    text = re.sub(r"\s*(?:卷|期)\s*$", "", text)
    return text.strip("()（）[]【】 ")


def _classify_serial_number(value: str, record: dict[str, Any]) -> None:
    clean = _clean_citation_text(value)
    if not clean:
        return
    compact = re.sub(r"[^0-9Xx]", "", clean)
    is_isbn = len(compact) == 13 and compact.isdigit() and compact.startswith(("978", "979"))
    if is_isbn and not record.get("isbn"):
        record["isbn"] = clean
    elif not record.get("issn"):
        record["issn"] = clean
    elif not record.get("isbn"):
        record["isbn"] = clean


def normalize_citation_entry(entry: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Clean one parsed entry and report ``(cleaned, warnings, errors)``."""
    warnings: list[str] = []
    errors: list[str] = []
    cleaned = dict(entry)

    cleaned["title"] = _clean_citation_title(entry.get("title"))
    cleaned["authors"] = _clean_author_list(entry.get("authors"))

    raw_year = entry.get("year")
    year = _extract_year_value(raw_year)
    if raw_year not in (None, "", 0, "0") and year is None:
        warnings.append(f"年份无法识别，已清空: {raw_year}")
    cleaned["year"] = year

    venue = _clean_citation_text(entry.get("venue") or entry.get("journal") or "")
    cleaned["venue"] = _GB_T_DOC_TYPE_RE.sub("", venue).strip()

    entry_type = str(entry.get("entry_type") or "article").strip().lower() or "article"
    cleaned["entry_type"] = _ENTRY_TYPE_ALIASES.get(entry_type, entry_type)

    raw_doi = str(entry.get("doi") or "").strip()
    doi = normalize_doi(raw_doi)
    if doi and not _DOI_PATTERN_RE.match(doi):
        warnings.append(f"DOI 格式无效，已清空: {raw_doi[:80]}")
        doi = ""
    cleaned["doi"] = doi

    url = _clean_citation_text(entry.get("url"), keep_braces=True)
    if url and not re.match(r"^https?://", url, flags=re.IGNORECASE):
        warnings.append(f"URL 非 http/https，已清空: {url[:80]}")
        url = ""
    cleaned["url"] = url

    cleaned["volume"] = _clean_volume_issue(entry.get("volume"))
    cleaned["number"] = _clean_volume_issue(entry.get("number") or entry.get("issue"))
    pages = _clean_pages_value(entry.get("pages"))
    if not pages:
        start_page = _clean_pages_value(entry.get("start_page"))
        end_page = _clean_pages_value(entry.get("end_page"))
        if start_page and end_page and "-" not in start_page:
            pages = f"{start_page}-{end_page}"
        else:
            pages = start_page or end_page
    cleaned["pages"] = pages

    cleaned["publisher"] = _clean_citation_text(entry.get("publisher"))
    cleaned["abstract"] = re.sub(r"\s+", " ", str(entry.get("abstract") or "")).strip()
    cleaned["issn"] = _clean_citation_text(entry.get("issn"))
    cleaned["isbn"] = _clean_citation_text(entry.get("isbn"))
    cleaned["keywords"] = _clean_citation_text(entry.get("keywords"))
    cleaned["bib_key"] = re.sub(r"\s+", "", str(entry.get("bib_key") or ""))

    if not cleaned["title"]:
        errors.append("缺少标题（title）")
    if not cleaned["authors"]:
        warnings.append("缺少作者")
    if cleaned["year"] is None:
        warnings.append("缺少年份")
    if cleaned["entry_type"] in {"article", "inproceedings"} and not cleaned["venue"]:
        warnings.append("缺少期刊/会议名称")
    return cleaned, warnings, errors


def parse_ris_text(ris_text: str) -> list[dict[str, Any]]:
    """Parse Zotero/EndNote/CNKI/Wanfang/NoteExpress RIS text into normalized dicts."""
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    last_tag = ""

    def _new_record(ty: str = "JOUR") -> dict[str, Any]:
        return {
            "entry_type": _RIS_TYPE_TO_BIB.get(ty.upper(), "article"),
            "title": "",
            "authors": [],
            "year": None,
            "venue": "",
            "doi": "",
            "volume": "",
            "number": "",
            "pages": "",
            "start_page": "",
            "end_page": "",
            "publisher": "",
            "url": "",
            "abstract": "",
            "oa_pdf_url": "",
            "bib_key": "",
            "issn": "",
            "isbn": "",
            "keywords": "",
            "language": "",
        }

    def _finalize(rec: dict[str, Any]) -> None:
        sp = _clean_pages_value(rec.pop("start_page", ""))
        ep = _clean_pages_value(rec.pop("end_page", ""))
        if sp and ep and "-" not in sp:
            rec["pages"] = f"{sp}-{ep}"
        elif sp:
            rec["pages"] = sp
        elif ep:
            rec["pages"] = ep
        rec["title"] = _clean_citation_title(rec.get("title"))
        rec["venue"] = _clean_citation_text(rec.get("venue"))
        rec["authors"] = _clean_author_list(rec.get("authors"))
        rec["keywords"] = _clean_citation_text(rec.get("keywords"))
        if rec.get("title") or rec.get("doi") or rec.get("authors"):
            entries.append(rec)

    text = str(ris_text or "").lstrip("\ufeff")
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r\n")
        match = _RIS_LINE_RE.match(line)
        if match:
            tag, val = match.group(1).upper(), match.group(2).strip()
            last_tag = tag
            if tag == "TY":
                if current is not None:
                    _finalize(current)
                current = _new_record(val)
                continue
            if tag == "ER":
                if current is not None:
                    _finalize(current)
                    current = None
                last_tag = ""
                continue
            if current is None:
                current = _new_record()

            if tag in {"TI", "T1"} and not current["title"]:
                current["title"] = val
            elif tag in {"AU", "A1"} and val:
                current["authors"].extend(_split_author_chunk(val))
            elif tag in {"PY", "Y1", "DA", "Y2"} and current["year"] is None:
                current["year"] = _extract_year_value(val)
            elif tag in {"JO", "JF", "T2", "JA", "J2"} and not current["venue"]:
                current["venue"] = val
            elif tag == "VL" and not current["volume"]:
                current["volume"] = val
            elif tag == "IS" and not current["number"]:
                current["number"] = val
            elif tag == "SP" and not current["start_page"]:
                current["start_page"] = val
            elif tag == "EP" and not current["end_page"]:
                current["end_page"] = val
            elif tag in {"DO", "DI"} and not current["doi"]:
                current["doi"] = normalize_doi(val)
            elif tag in {"AB", "N2"}:
                current["abstract"] = (
                    f"{current['abstract']} {val}".strip() if current["abstract"] else val
                )
            elif tag == "UR" and not current["url"]:
                current["url"] = val
            elif tag in {"L1", "L2"} and not current["oa_pdf_url"]:
                if val.lower().startswith(("http://", "https://")):
                    current["oa_pdf_url"] = val
            elif tag == "PB" and not current["publisher"]:
                current["publisher"] = val
            elif tag == "ID" and not current["bib_key"]:
                current["bib_key"] = val
            elif tag == "SN" and val:
                _classify_serial_number(val, current)
            elif tag == "KW" and val:
                current["keywords"] = (
                    f"{current['keywords']}; {val}".strip("; ")
                    if current["keywords"]
                    else val
                )
            elif tag == "LA" and val and not current["language"]:
                current["language"] = val
        elif current is not None and line.strip() and last_tag in {"AB", "N2", "TI", "T1", "KW"}:
            if last_tag in {"AB", "N2"}:
                current["abstract"] = f"{current['abstract']} {line.strip()}".strip()
            elif last_tag in {"TI", "T1"}:
                current["title"] = f"{current['title']} {line.strip()}".strip()
            else:
                current["keywords"] = f"{current['keywords']}; {line.strip()}".strip("; ")

    if current is not None:
        _finalize(current)
    return entries


def parse_bibtex_text(bib_text: str) -> list[dict[str, Any]]:
    """Parse BibTeX text (Zotero/CNKI/Wanfang/NoteExpress) in-memory into normalized dicts."""
    text = str(bib_text or "").lstrip("\ufeff")
    entries: list[dict[str, Any]] = []
    macros: dict[str, str] = {}
    pos = 0
    n = len(text)
    while pos < n:
        match = _ENTRY_HEAD_RE.search(text, pos)
        if match is None:
            break
        ref_type = match.group(1).lower()
        key = match.group(2).strip()
        brace_pos = text.find("{", match.start())
        if brace_pos == -1:
            pos = match.end()
            continue
        scanned = _scan_braced_value(text, brace_pos)
        if scanned is None:
            fallback_end = _FALLBACK_ENTRY_END_RE.search(text, brace_pos)
            if fallback_end is None:
                pos = match.end()
                continue
            inner = text[brace_pos + 1 : fallback_end.start()]
            next_pos = fallback_end.end()
        else:
            inner, next_pos = scanned
        pos = next_pos
        if ref_type == "string":
            macros.update({k.lower(): v for k, v in _parse_fields(inner, macros=macros).items()})
            continue
        if ref_type in {"comment", "preamble"}:
            continue
        comma_idx = inner.find(",")
        body = inner[comma_idx + 1 :] if comma_idx != -1 else ""
        fields = _parse_fields(body, macros=macros)

        venue = (
            _clean_citation_text(fields.get("journal", ""))
            or _clean_citation_text(fields.get("booktitle", ""))
            or _clean_citation_text(fields.get("school", ""))
            or _clean_citation_text(fields.get("institution", ""))
        )
        entries.append({
            "entry_type": _ENTRY_TYPE_ALIASES.get(ref_type, ref_type),
            "bib_key": key,
            "title": _clean_citation_title(fields.get("title", "")),
            "authors": _clean_author_list(fields.get("author", "")),
            "year": _extract_year_value(fields.get("year") or fields.get("date")),
            "venue": venue,
            "doi": normalize_doi(_clean_citation_text(fields.get("doi", ""))),
            "volume": _clean_volume_issue(fields.get("volume", "")),
            "number": _clean_volume_issue(fields.get("number", "") or fields.get("issue", "")),
            "pages": _clean_pages_value(fields.get("pages", "")),
            "publisher": _clean_citation_text(fields.get("publisher", "")),
            "url": _clean_citation_text(fields.get("url", ""), keep_braces=True),
            "abstract": _clean_citation_text(fields.get("abstract", ""), keep_braces=True),
            "oa_pdf_url": "",
            "issn": _clean_citation_text(fields.get("issn", "")),
            "isbn": _clean_citation_text(fields.get("isbn", "")),
            "keywords": _clean_citation_text(fields.get("keywords", "")),
            "language": _clean_citation_text(fields.get("language", "")),
        })
    return entries


def detect_citation_format(text: str, filename: str = "") -> str:
    """Return ``"ris"``, ``"bib"``, or ``""`` for unrecognized citation text."""
    suffix = Path(filename).suffix.lower() if filename else ""
    if suffix == ".ris":
        return "ris"
    if suffix == ".bib":
        return "bib"
    stripped = str(text or "").lstrip("\ufeff \t\r\n")
    if not stripped:
        return ""
    if _ENTRY_HEAD_RE.search(stripped):
        return "bib"
    ris_lines = 0
    for line in stripped.splitlines()[:200]:
        if re.match(r"^TY\s{0,2}-\s*\S", line.strip(), flags=re.IGNORECASE):
            return "ris"
        if _RIS_LINE_RE.match(line.rstrip()):
            ris_lines += 1
    return "ris" if ris_lines >= 3 else ""


def parse_citation_text(
    text: str,
    *,
    filename: str = "",
    fmt: str = "auto",
) -> tuple[str, list[dict[str, Any]]]:
    """Auto-detect RIS/BibTeX text and parse it into normalized metadata dicts."""
    resolved = fmt if fmt in {"ris", "bib"} else detect_citation_format(text, filename)
    if resolved == "ris":
        return "ris", parse_ris_text(text)
    if resolved == "bib":
        return "bib", parse_bibtex_text(text)
    return "", []


# ---------------------------------------------------------------------------
# OA PDF resolution & safe download
# ---------------------------------------------------------------------------

def resolve_oa_pdf_url(entry: dict[str, Any], *, client: httpx.Client | None = None) -> str:
    """Resolve an Open-Access PDF URL from entry metadata or OpenAlex."""
    direct = str(entry.get("oa_pdf_url") or "").strip()
    if direct:
        return direct
    arxiv_id = str(entry.get("arxiv_id") or "").strip()
    if arxiv_id:
        return f"https://arxiv.org/pdf/{arxiv_id}.pdf"
    pmcid = str(entry.get("pmcid") or "").strip()
    if pmcid:
        return f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/pdf/"

    doi = normalize_doi(str(entry.get("doi") or ""))
    if doi:
        http, should_close = _http_client(client)
        try:
            oa_url = f"https://api.openalex.org/works/https://doi.org/{quote(doi, safe='')}"
            resp = http.get(oa_url)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict):
                    best_oa = data.get("best_oa_location") or {}
                    oa_info = data.get("open_access") or {}
                    pdf = str(
                        (best_oa.get("pdf_url") if isinstance(best_oa, dict) else "")
                        or (oa_info.get("oa_url") if isinstance(oa_info, dict) else "")
                        or ""
                    ).strip()
                    if pdf:
                        return pdf
        except Exception:
            pass
        finally:
            if should_close:
                http.close()
    return ""


def download_oa_pdf(
    url: str,
    dest_dir: Path,
    *,
    filename: str | None = None,
    client: httpx.Client | None = None,
) -> Path:
    """Validate *url* against SSRF, follow safe redirects, stream & verify PDF bytes, and save."""
    validated = validate_public_url(url)
    http, should_close = _http_client(client)
    try:
        for _ in range(_MAX_REDIRECTS + 1):
            pinned_url, req_headers, req_extensions = build_pinned_request_target(validated)
            with http.stream(
                "GET",
                pinned_url,
                headers=req_headers or None,
                extensions=req_extensions or None,
                follow_redirects=False,
            ) as resp:
                if resp.status_code in _REDIRECT_STATUSES:
                    location = resp.headers.get("location")
                    if not location:
                        raise ValueError("Redirect missing Location header")
                    validated = validate_public_url(urljoin(validated.url, location))
                    continue
                if resp.status_code != 200:
                    raise ValueError(f"Failed to download PDF (HTTP {resp.status_code})")

                content_length = resp.headers.get("content-length")
                if content_length is not None:
                    try:
                        if int(content_length) > _MAX_PDF_BYTES:
                            raise ValueError("Downloaded PDF exceeds 50 MB limit")
                    except ValueError as exc:
                        if "exceeds" in str(exc):
                            raise

                dest_dir.mkdir(parents=True, exist_ok=True)
                raw_name = Path(str(filename or "paper.pdf").replace("\\", "/")).name
                if not raw_name.lower().endswith(".pdf"):
                    raw_name = f"{raw_name}.pdf"
                target = safe_resolve(dest_dir / raw_name, dest_dir)
                fd, tmp_name = tempfile.mkstemp(
                    prefix=f".{raw_name}.", suffix=".tmp", dir=dest_dir,
                )
                tmp_path = Path(tmp_name)
                total_bytes = 0
                head_buf = bytearray()
                header_checked = False
                try:
                    with os.fdopen(fd, "wb") as fh:
                        for chunk in resp.iter_bytes(65536):
                            total_bytes += len(chunk)
                            if total_bytes > _MAX_PDF_BYTES:
                                raise ValueError("Downloaded PDF exceeds 50 MB limit")
                            if not header_checked:
                                need = 1024 - len(head_buf)
                                if need > 0:
                                    head_buf.extend(chunk[:need])
                                if len(head_buf) >= 1024:
                                    if b"%PDF-" not in head_buf[:1024]:
                                        raise ValueError("Downloaded resource is not a valid PDF")
                                    header_checked = True
                            fh.write(chunk)
                    if not header_checked and b"%PDF-" not in head_buf[:1024]:
                        raise ValueError("Downloaded resource is not a valid PDF")
                    os.replace(tmp_path, target)
                    return target
                finally:
                    tmp_path.unlink(missing_ok=True)
        raise ValueError("Failed to download PDF (too many redirects)")
    finally:
        if should_close:
            http.close()


def fetch_and_ingest_oa_pdf(
    identifier_or_url: str,
    source_store: SourceStore,
    *,
    dest_dir: str | Path | None = None,
    workspace_root: str | Path | None = None,
    name: str | None = None,
    source_type: str = "paper",
    replace: bool = False,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Resolve an identifier or direct OA PDF URL, download the PDF, and ingest into *source_store*."""
    raw = str(identifier_or_url or "").strip()
    if not raw:
        raise ValueError("identifier_or_url must not be empty")

    kind, normalized = detect_identifier_kind(raw)
    entry: dict[str, Any]
    if kind in {"doi", "arxiv", "pmid"}:
        entry = resolve_identifier(raw, client=client)
        oa_url = resolve_oa_pdf_url(entry, client=client)
        if not oa_url:
            raise ValueError(f"No open-access PDF URL found for {kind}: {normalized}")
    elif raw.lower().startswith(("http://", "https://")):
        oa_url = raw
        entry = {
            "entry_type": "article",
            "title": name or Path(raw.split("?", 1)[0]).stem or "oa_paper",
            "url": raw,
            "oa_pdf_url": raw,
        }
    else:
        raise ValueError(f"Unsupported identifier or URL: {raw}")

    source_id = uuid.uuid4().hex
    suggested_key = _suggest_bib_key(entry) if entry.get("title") else "oa_paper"
    display_name = str(name or "").strip() or f"{suggested_key}.pdf"
    if not display_name.lower().endswith(".pdf"):
        display_name = f"{display_name}.pdf"
    safe_base = Path(display_name.replace("\\", "/")).name

    if dest_dir is not None:
        target_dir = Path(dest_dir)
        pdf_path = download_oa_pdf(
            oa_url,
            target_dir,
            filename=f"{source_id}_{safe_base}",
            client=client,
        )
        rel_path = ""
        if workspace_root is not None:
            try:
                rel_path = pdf_path.resolve().relative_to(Path(workspace_root).resolve()).as_posix()
            except ValueError:
                rel_path = ""
        source_row = source_store.ingest_file(
            pdf_path,
            name=display_name,
            file_rel_path=rel_path,
            source_id=source_id,
            replace=replace,
            source_type=source_type,
        )
        saved_path = str(pdf_path)
    else:
        with tempfile.TemporaryDirectory(prefix="ra_oa_pdf_") as tmp_dir:
            pdf_path = download_oa_pdf(
                oa_url,
                Path(tmp_dir),
                filename=safe_base,
                client=client,
            )
            source_row = source_store.ingest_file(
                pdf_path,
                name=display_name,
                source_id=source_id,
                replace=replace,
                source_type=source_type,
            )
            saved_path = ""

    return {
        "ok": True,
        "source": source_row,
        "oa_pdf_url": oa_url,
        "entry": entry,
        "pdf_path": saved_path,
    }


# ---------------------------------------------------------------------------
# BibTeX deduplication & RIS export
# ---------------------------------------------------------------------------

def _norm_title(title: str) -> str:
    cleaned = re.sub(r"[{}]", "", str(title or ""))
    cleaned = re.sub(r"[^\w\u4e00-\u9fff ]|_", " ", cleaned.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _coerce_year(year: Any) -> int:
    try:
        val = int(str(year or "").strip())
        return val if val > 0 else 0
    except (TypeError, ValueError):
        return 0


def _format_entry_bibtex(entry: dict[str, Any]) -> tuple[str, str]:
    """Return (suggested_key, bibtex_text) for an entry dict."""
    base_bib = format_result_as_bibtex(entry)
    suggested = str(entry.get("bib_key") or "").strip() or _suggest_bib_key(entry)
    entry_type = str(entry.get("entry_type") or "article").strip().lower() or "article"
    if entry_type != "article" or entry.get("bib_key"):
        base_bib = re.sub(
            r"^@\w+\s*\{\s*[^,\s]+\s*,",
            f"@{entry_type}{{{suggested},",
            base_bib,
            count=1,
        )
    extra_lines: list[str] = []
    for field_name in ("issn", "isbn", "keywords", "school", "language"):
        raw_val = _clean_citation_text(entry.get(field_name))
        if not raw_val or f"\n  {field_name} =" in base_bib:
            continue
        extra_lines.append(f"  {field_name} = {{{_escape_bibtex_value(raw_val)}}}")
    if extra_lines:
        stripped = base_bib.rstrip()
        if stripped.endswith("}"):
            base_bib = stripped[:-1].rstrip() + ",\n" + ",\n".join(extra_lines) + "\n}"
    return suggested, base_bib


def sync_entries_to_bib(bib_path: Path, entries: list[dict[str, Any]]) -> list[tuple[str, bool]]:
    """Deduplicate and append *entries* to *bib_path*, returning [(final_key, added)]."""
    results: list[tuple[str, bool]] = []
    with _BIB_WRITE_LOCK:
        bib_path.parent.mkdir(parents=True, exist_ok=True)
        existing_refs = parse_bibtex(str(bib_path)) if bib_path.is_file() else []
        existing_keys = {(ref.key or "").strip().lower() for ref in existing_refs if ref.key}

        if bib_path.is_file():
            prefix_raw, encoding, _ = _read_text_preserving(bib_path)
            content_buf = prefix_raw.rstrip()
        else:
            encoding = "utf-8"
            content_buf = ""

        changed = False
        for entry in entries:
            bib_key, entry_text = _format_entry_bibtex(entry)
            norm_doi = normalize_doi(str(entry.get("doi") or "")).lower()
            matched_key: str | None = None

            if norm_doi:
                for ref in existing_refs:
                    if normalize_doi(ref.doi).lower() == norm_doi:
                        matched_key = ref.key or bib_key
                        break

            if matched_key is None:
                nt = _norm_title(str(entry.get("title") or ""))
                ny = _coerce_year(entry.get("year"))
                if nt:
                    for ref in existing_refs:
                        if _norm_title(ref.title) == nt and _coerce_year(ref.year) == ny:
                            matched_key = ref.key or bib_key
                            break

            if matched_key is not None:
                results.append((matched_key, False))
                continue

            final_key = bib_key
            idx = 2
            while final_key.strip().lower() in existing_keys:
                final_key = f"{bib_key}_{idx}"
                idx += 1
            existing_keys.add(final_key.strip().lower())

            entry_to_write = entry_text.strip()
            if final_key != bib_key:
                entry_to_write = re.sub(
                    r"^(@\w+\s*\{)\s*[^,\s]+\s*,",
                    rf"\g<1>{final_key},",
                    entry_to_write,
                    count=1,
                )
            content_buf = f"{content_buf}\n\n{entry_to_write}" if content_buf else entry_to_write
            existing_refs.append(
                Reference(
                    key=final_key,
                    authors=" and ".join(_coerce_authors(entry.get("authors"))),
                    title=str(entry.get("title") or ""),
                    year=_coerce_year(entry.get("year")),
                    journal=str(entry.get("venue") or entry.get("journal") or ""),
                    doi=norm_doi,
                )
            )
            changed = True
            results.append((final_key, True))

        if changed:
            final_text = content_buf.rstrip() + "\n"
            try:
                final_text.encode(encoding)
            except UnicodeEncodeError:
                encoding = "utf-8"
            atomic_write_text(bib_path, final_text, encoding=encoding, newline="")
    return results


def format_entries_as_ris(entries: Sequence[dict[str, Any] | Reference]) -> str:
    """Format a list of entry dicts or Reference objects into Zotero-compatible RIS."""
    blocks: list[str] = []
    for item in entries:
        if isinstance(item, Reference):
            entry_type = item.ref_type
            title = item.title
            authors = _coerce_authors(item.authors)
            year = str(item.year) if item.year else ""
            venue = item.journal or item.booktitle
            volume = item.volume
            number = item.issue
            pages = item.pages
            doi = normalize_doi(item.doi)
            url = item.url
            publisher = item.publisher
            abstract = ""
            bib_key = item.key
        else:
            entry_type = str(item.get("entry_type") or "article")
            title = str(item.get("title") or "")
            authors = _coerce_authors(item.get("authors"))
            raw_y = item.get("year")
            year = str(raw_y).strip() if raw_y not in (None, "", 0, "0") else ""
            venue = str(item.get("venue") or item.get("journal") or "")
            volume = str(item.get("volume") or "")
            number = str(item.get("number") or item.get("issue") or "")
            pages = str(item.get("pages") or "")
            doi = normalize_doi(str(item.get("doi") or ""))
            url = str(item.get("url") or "")
            publisher = str(item.get("publisher") or "")
            abstract = str(item.get("abstract") or "")
            bib_key = str(item.get("bib_key") or "")

        ris_type = _BIB_TYPE_TO_RIS.get(entry_type.lower(), "JOUR")
        lines = [f"TY  - {ris_type}"]
        if title:
            lines.append(f"TI  - {title}")
        for author in authors:
            lines.append(f"AU  - {author}")
        if year:
            lines.append(f"PY  - {year}")
        if venue:
            lines.append(f"JO  - {venue}")
        if volume:
            lines.append(f"VL  - {volume}")
        if number:
            lines.append(f"IS  - {number}")
        if pages:
            parts = re.split(r"\s*[-–—]+\s*", pages.strip(), maxsplit=1)
            lines.append(f"SP  - {parts[0]}")
            if len(parts) == 2 and parts[1]:
                lines.append(f"EP  - {parts[1]}")
        if doi:
            lines.append(f"DO  - {doi}")
        if url:
            lines.append(f"UR  - {url}")
        if publisher:
            lines.append(f"PB  - {publisher}")
        if abstract:
            lines.append(f"AB  - {abstract}")
        if bib_key:
            lines.append(f"ID  - {bib_key}")
        lines.append("ER  - ")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + ("\n" if blocks else "")
