"""LaTeX to Word OMML math converter and inline math/markdown token helpers."""

from __future__ import annotations

import logging
import re
from typing import Any

from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from .omml_split import (  # noqa: F401
    _ACCENT_CHARS,
    _BLACKBOARD_BOLD,
    _LATEX_ESCAPED_SYMBOLS,
    _LATEX_GREEK_MAP,
    _LATEX_OPERATOR_MAP,
    _LATEX_SYMBOL_MAP,
    _MATH_FUNCTIONS,
    _MD_TOKEN_SPLIT_RE,
    _NARY_COMMANDS,
    _SPACE_OP_CHARS,
    _SPACE_OP_COMMANDS,
    _find_closing_delim,
    _has_unmatched_open_paren,
    _is_currency_span,
    _is_infix_space_delim,
    _split_math_and_text,
    sanitize_xml_text,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# LaTeX to Word OMML converter
# ---------------------------------------------------------------------------

_OMML_R_TAG = qn("m:r")
_OMML_RPR_TAG = qn("m:rPr")
_OMML_T_TAG = qn("m:t")
_OMML_SCR_TAG = qn("m:scr")
_OMML_STY_TAG = qn("m:sty")
_OMML_VAL_ATTR = qn("m:val")
_XML_SPACE_ATTR = qn("xml:space")


def _make_m_run(text: str, style: str | None = None, *, script: str | None = None) -> Any:
    """Build an OMML ``<m:r>`` run element containing ``<m:t>text</m:t>``."""
    clean = sanitize_xml_text(text)
    r = OxmlElement("m:r")
    if style is not None or script is not None:
        rpr = OxmlElement("m:rPr")
        if script is not None:
            scr = OxmlElement("m:scr")
            scr.set(_OMML_VAL_ATTR, script)
            rpr.append(scr)
        if style is not None:
            sty = OxmlElement("m:sty")
            sty.set(_OMML_VAL_ATTR, style)
            rpr.append(sty)
        r.append(rpr)
    t = OxmlElement("m:t")
    t.text = clean
    if clean and (clean[0].isspace() or clean[-1].isspace()):
        t.set(_XML_SPACE_ATTR, "preserve")
    r.append(t)
    return r


def _run_style(el: Any) -> tuple[str | None, str | None]:
    rpr = el.find(_OMML_RPR_TAG)
    if rpr is None:
        return None, None
    sty = rpr.find(_OMML_STY_TAG)
    scr = rpr.find(_OMML_SCR_TAG)
    return (
        sty.get(_OMML_VAL_ATTR) if sty is not None else None,
        scr.get(_OMML_VAL_ATTR) if scr is not None else None,
    )


def _coalesce_omml_runs(nodes: list[Any]) -> list[Any]:
    """Merge adjacent ``<m:r>`` elements sharing identical ``<m:rPr>`` styling."""
    out: list[Any] = []
    for node in nodes:
        if (
            out
            and node.tag == _OMML_R_TAG
            and out[-1].tag == _OMML_R_TAG
            and _run_style(out[-1]) == _run_style(node)
        ):
            prev_t = out[-1].find(_OMML_T_TAG)
            cur_t = node.find(_OMML_T_TAG)
            if prev_t is not None and cur_t is not None:
                merged = (prev_t.text or "") + (cur_t.text or "")
                prev_t.text = merged
                if merged and (merged[0].isspace() or merged[-1].isspace()):
                    prev_t.set(_XML_SPACE_ATTR, "preserve")
                continue
        out.append(node)
    return out


def _append_omml_children(parent: Any, nodes: list[Any]) -> None:
    for child in _coalesce_omml_runs(nodes):
        parent.append(child)


def _set_run_style_if_unset(
    r_el: Any,
    style: str | None = None,
    *,
    script: str | None = None,
) -> None:
    if _run_style(r_el) != (None, None):
        return
    if style is None and script is None:
        return
    rpr = r_el.find(_OMML_RPR_TAG)
    if rpr is None:
        rpr = OxmlElement("m:rPr")
        r_el.insert(0, rpr)
    if script is not None:
        scr = OxmlElement("m:scr")
        scr.set(_OMML_VAL_ATTR, script)
        rpr.append(scr)
    if style is not None:
        sty = OxmlElement("m:sty")
        sty.set(_OMML_VAL_ATTR, style)
        rpr.append(sty)


def _apply_style_to_nodes(
    nodes: list[Any],
    style: str | None = None,
    *,
    script: str | None = None,
) -> list[Any]:
    """Recursively apply *style*/*script* to unstyled ``<m:r>`` leaves."""
    def _walk(node: Any) -> None:
        if node.tag == _OMML_R_TAG:
            _set_run_style_if_unset(node, style=style, script=script)
            return
        if node.tag.endswith("Pr"):
            return
        for child in node:
            _walk(child)

    for node in nodes:
        _walk(node)
    return nodes


def _build_script_element(
    base: list[Any],
    sub: list[Any] | None,
    sup: list[Any] | None,
) -> Any:
    """Wrap *base* with subscript and/or superscript in ``<m:sSub>`` / ``<m:sSup>`` / ``<m:sSubSup>``."""
    if sub is not None and sup is not None:
        el = OxmlElement("m:sSubSup")
        e = OxmlElement("m:e")
        _append_omml_children(e, base)
        sub_el = OxmlElement("m:sub")
        _append_omml_children(sub_el, sub)
        sup_el = OxmlElement("m:sup")
        _append_omml_children(sup_el, sup)
        el.append(e)
        el.append(sub_el)
        el.append(sup_el)
        return el
    if sub is not None:
        el = OxmlElement("m:sSub")
        e = OxmlElement("m:e")
        _append_omml_children(e, base)
        sub_el = OxmlElement("m:sub")
        _append_omml_children(sub_el, sub)
        el.append(e)
        el.append(sub_el)
        return el
    el = OxmlElement("m:sSup")
    e = OxmlElement("m:e")
    _append_omml_children(e, base)
    sup_el = OxmlElement("m:sup")
    _append_omml_children(sup_el, sup or [])
    el.append(e)
    el.append(sup_el)
    return el


def _omml_val(tag: str, val: str) -> Any:
    el = OxmlElement(tag)
    el.set(_OMML_VAL_ATTR, val)
    return el


def _build_nary_element(
    chr_val: str,
    lim_loc: str,
    sub: list[Any] | None,
    sup: list[Any] | None,
    expr: list[Any],
) -> Any:
    """Build a native OMML ``<m:nary>`` element for ``\\sum``, ``\\int``, ``\\prod``."""
    nary = OxmlElement("m:nary")
    nary_pr = OxmlElement("m:naryPr")
    nary_pr.append(_omml_val("m:chr", chr_val))
    nary_pr.append(_omml_val("m:limLoc", lim_loc))
    if sub is None:
        nary_pr.append(_omml_val("m:subHide", "1"))
    if sup is None:
        nary_pr.append(_omml_val("m:supHide", "1"))
    nary.append(nary_pr)

    for tag, children in (("m:sub", sub), ("m:sup", sup), ("m:e", expr or None)):
        part = OxmlElement(tag)
        if children:
            _append_omml_children(part, children)
        nary.append(part)
    return nary


def _split_env_rows(body: str) -> list[list[str]]:
    """Split a LaTeX environment body on ``\\\\`` rows and unescaped ``&`` cells."""
    # Strip optional \\[dim] spacing
    cleaned = re.sub(r"\\\\\s*\[[^\]]*\]", r"\\\\", body)
    raw_rows = re.split(r"\\\\", cleaned)
    rows: list[list[str]] = []
    for raw_row in raw_rows:
        stripped = raw_row.strip()
        if not stripped:
            continue
        cells = re.split(r"(?<!\\)&", stripped)
        rows.append([c.strip() for c in cells])
    return rows


def _build_limit_element(
    base: list[Any],
    sub: list[Any] | None,
    sup: list[Any] | None,
) -> Any:
    """Build ``<m:limLow>`` / ``<m:limUpp>`` for ``\\lim\\limits_{...}`` constructs."""
    cur = base
    if sub is not None:
        low = OxmlElement("m:limLow")
        e_el = OxmlElement("m:e")
        _append_omml_children(e_el, cur)
        lim_el = OxmlElement("m:lim")
        _append_omml_children(lim_el, sub)
        low.append(e_el)
        low.append(lim_el)
        cur = [low]
    if sup is not None:
        upp = OxmlElement("m:limUpp")
        e_el = OxmlElement("m:e")
        _append_omml_children(e_el, cur)
        lim_el = OxmlElement("m:lim")
        _append_omml_children(lim_el, sup)
        upp.append(e_el)
        upp.append(lim_el)
        cur = [upp]
    return cur[0]


def _build_delimited_matrix(
    rows: list[list[str]],
    beg_chr: str,
    end_chr: str,
    *,
    col_jc: str = "center",
) -> Any:
    """Build ``<m:d><m:e><m:m>...</m:m></m:e></m:d>`` with ``<m:mcs>`` and uniform columns."""
    d = OxmlElement("m:d")
    d_pr = OxmlElement("m:dPr")
    beg = OxmlElement("m:begChr")
    beg.set(_OMML_VAL_ATTR, beg_chr)
    end = OxmlElement("m:endChr")
    end.set(_OMML_VAL_ATTR, end_chr)
    d_pr.append(beg)
    d_pr.append(end)
    d.append(d_pr)

    max_cols = max(1, max((len(r) for r in rows), default=1))
    e_outer = OxmlElement("m:e")
    m_el = OxmlElement("m:m")
    m_pr = OxmlElement("m:mPr")
    mcs = OxmlElement("m:mcs")
    mc = OxmlElement("m:mc")
    mc_pr = OxmlElement("m:mcPr")
    mc_pr.append(_omml_val("m:count", str(max_cols)))
    mc_pr.append(_omml_val("m:mcJc", col_jc))
    mc.append(mc_pr)
    mcs.append(mc)
    m_pr.append(mcs)
    m_el.append(m_pr)

    effective_rows = rows if rows else [[""]]
    for row in effective_rows:
        mr = OxmlElement("m:mr")
        for idx in range(max_cols):
            cell = row[idx] if idx < len(row) else ""
            cell_e = OxmlElement("m:e")
            if cell:
                _append_omml_children(cell_e, _LatexOmmlParser(cell).parse())
            mr.append(cell_e)
        m_el.append(mr)
    e_outer.append(m_el)
    d.append(e_outer)
    return d


def _build_eq_array(rows: list[list[str]]) -> Any:
    """Build ``<m:eqArr>`` for ``align`` / ``aligned`` environments."""
    eq_arr = OxmlElement("m:eqArr")
    for row in rows:
        row_src = " ".join(c for c in row if c)
        e_el = OxmlElement("m:e")
        if row_src:
            _append_omml_children(e_el, _LatexOmmlParser(row_src).parse())
        eq_arr.append(e_el)
    return eq_arr


class _LatexOmmlParser:
    """Minimal recursive-descent parser converting LaTeX math into OMML XML nodes."""

    def __init__(self, src: str, *, preserve_spaces: bool = False) -> None:
        self.src = src
        self.n = len(src)
        self.pos = 0
        self.preserve_spaces = preserve_spaces

    def parse(self) -> list[Any]:
        return _coalesce_omml_runs(self._parse_sequence(stop_at=None))

    def _consume_limits_modifier(self) -> str | None:
        """Consume ``\\limits`` or ``\\nolimits`` if immediately ahead; return limLoc or None."""
        for cmd, loc in (("\\nolimits", "subSup"), ("\\limits", "undOvr")):
            if self.src.startswith(cmd, self.pos):
                end = self.pos + len(cmd)
                if end >= self.n or not self.src[end].isalpha():
                    self.pos = end
                    return loc
        return None

    def _skip_ws(self) -> bool:
        skipped = False
        while self.pos < self.n and self.src[self.pos].isspace():
            self.pos += 1
            skipped = True
        return skipped

    def _peek_is_operator(self) -> bool:
        if self.pos >= self.n:
            return False
        ch = self.src[self.pos]
        if ch in _SPACE_OP_CHARS:
            return True
        if ch == "\\":
            j = self.pos + 1
            while j < self.n and self.src[j].isalpha():
                j += 1
            return self.src[self.pos + 1 : j] in _SPACE_OP_COMMANDS
        return False

    def _read_env_body(self, env_name: str) -> str:
        """Scan from current position until matching ``\\end{env_name}``."""
        depth = 1
        start = self.pos
        pat = re.compile(r"\\(begin|end)\s*\{([^}]+)\}")
        while self.pos < self.n:
            m = pat.search(self.src, self.pos)
            if m is None:
                body = self.src[start:]
                self.pos = self.n
                return body
            kind, name = m.group(1), m.group(2).strip()
            if kind == "begin" and name == env_name:
                depth += 1
            elif kind == "end" and name == env_name:
                depth -= 1
                if depth == 0:
                    body = self.src[start : m.start()]
                    self.pos = m.end()
                    return body
            self.pos = m.end()
        return self.src[start:]

    def _parse_optional_scripts(self) -> tuple[list[Any] | None, list[Any] | None]:
        """Parse optional ``_sub`` and ``^sup`` in either order."""
        sub_nodes: list[Any] | None = None
        sup_nodes: list[Any] | None = None
        while True:
            saved_pos = self.pos
            self._skip_ws()
            if self.pos >= self.n:
                self.pos = saved_pos
                break
            op = self.src[self.pos]
            if op == "_" and sub_nodes is None:
                self.pos += 1
                sub_nodes = self._parse_arg()
            elif op == "^" and sup_nodes is None:
                self.pos += 1
                sup_nodes = self._parse_arg()
            else:
                self.pos = saved_pos
                break
        return sub_nodes, sup_nodes

    def _peek_has_script(self) -> bool:
        i = self.pos
        while i < self.n and self.src[i].isspace():
            i += 1
        return i < self.n and self.src[i] in ("_", "^")

    def _read_braced_literal(self) -> str:
        """Read ``{...}`` verbatim (preserving whitespace) or one non-brace char."""
        self._skip_ws()
        if self.pos >= self.n:
            return ""
        if self.src[self.pos] != "{":
            ch = self.src[self.pos]
            self.pos += 1
            return ch
        self.pos += 1
        start = self.pos
        depth = 1
        while self.pos < self.n and depth > 0:
            c = self.src[self.pos]
            if c == "\\":
                self.pos += 2
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    txt = self.src[start:self.pos]
                    self.pos += 1
                    return txt
            self.pos += 1
        return self.src[start : self.pos]

    def _parse_sequence(self, stop_at: str | None = None) -> list[Any]:
        items: list[Any] = []
        pending_space = False
        prev_was_alpha_cmd = False
        prev_is_op = False

        while self.pos < self.n:
            ch = self.src[self.pos]
            if stop_at is not None and ch == stop_at:
                self.pos += 1
                break
            if ch.isspace():
                self._skip_ws()
                if self.preserve_spaces:
                    items.append(_make_m_run(" "))
                elif items:
                    pending_space = True
                continue
            if ch == "}" and stop_at is None:
                # Stray closing brace in mildly malformed input: skip without aborting.
                self.pos += 1
                continue

            next_is_op = self._peek_is_operator()
            if (
                pending_space
                and items
                and ch not in ("_", "^", "{", "}", "]")
                and (not prev_was_alpha_cmd or prev_is_op or next_is_op)
            ):
                items.append(_make_m_run(" "))
            pending_space = False

            nodes, was_alpha_cmd, is_op = self._parse_atom_with_scripts()
            items.extend(nodes)
            prev_was_alpha_cmd = was_alpha_cmd
            prev_is_op = is_op

        return items

    def _parse_atom_with_scripts(self) -> tuple[list[Any], bool, bool]:
        base, was_alpha_cmd, is_op = self._parse_atom()

        # Consume optional \limits / \nolimits between base atom and its scripts.
        saved_lim = self.pos
        self._skip_ws()
        lim_mod = self._consume_limits_modifier()
        if lim_mod is None:
            self.pos = saved_lim

        # Handle attached _sub and ^sup (in either order, plus chained scripts).
        while True:
            sub_nodes: list[Any] | None = None
            sup_nodes: list[Any] | None = None
            consumed_script = False

            while True:
                saved_pos = self.pos
                self._skip_ws()
                if self.pos >= self.n:
                    self.pos = saved_pos
                    break
                op = self.src[self.pos]
                if op == "_" and sub_nodes is None:
                    self.pos += 1
                    sub_nodes = self._parse_arg()
                    consumed_script = True
                elif op == "^" and sup_nodes is None:
                    self.pos += 1
                    sup_nodes = self._parse_arg()
                    consumed_script = True
                else:
                    self.pos = saved_pos
                    break

            if not consumed_script:
                break
            if lim_mod == "undOvr":
                base = [_build_limit_element(base, sub_nodes, sup_nodes)]
                lim_mod = None
            else:
                base = [_build_script_element(base, sub_nodes, sup_nodes)]
            was_alpha_cmd = False
            is_op = False

        return base, was_alpha_cmd, is_op

    def _parse_arg(self) -> list[Any]:
        self._skip_ws()
        if self.pos >= self.n:
            return []
        ch = self.src[self.pos]
        if ch == "{":
            self.pos += 1
            return self._parse_sequence(stop_at="}")
        if ch == "\\":
            nodes, _, _ = self._parse_atom()
            return nodes
        self.pos += 1
        return [_make_m_run(ch)]

    def _parse_delimiter_token(self) -> str:
        self._skip_ws()
        if self.pos >= self.n:
            return ""
        ch = self.src[self.pos]
        if ch == ".":
            self.pos += 1
            return ""
        if ch == "\\":
            self.pos += 1
            if self.pos >= self.n:
                return ""
            nxt = self.src[self.pos]
            if not nxt.isalpha():
                self.pos += 1
                return _LATEX_ESCAPED_SYMBOLS.get(nxt, nxt)
            start = self.pos
            while self.pos < self.n and self.src[self.pos].isalpha():
                self.pos += 1
            cmd = self.src[start:self.pos]
            if cmd in _LATEX_SYMBOL_MAP:
                return _LATEX_SYMBOL_MAP[cmd]
            logger.warning("Unrecognized LaTeX delimiter command in OMML conversion: \\%s", cmd)
            return cmd
        self.pos += 1
        return ch

    def _parse_atom(self) -> tuple[list[Any], bool, bool]:
        if self.pos >= self.n:
            return [], False, False
        ch = self.src[self.pos]

        if ch == "{":
            self.pos += 1
            return self._parse_sequence(stop_at="}"), False, False

        if ch in ("_", "^"):
            # Script without preceding base atom: attach to empty base.
            return [], False, False

        if ch == "\\":
            self.pos += 1
            if self.pos >= self.n:
                return [], False, False
            nxt = self.src[self.pos]
            if not nxt.isalpha():
                self.pos += 1
                sym = _LATEX_ESCAPED_SYMBOLS.get(nxt, nxt)
                return ([_make_m_run(sym)] if sym else []), False, False

            start = self.pos
            while self.pos < self.n and self.src[self.pos].isalpha():
                self.pos += 1
            cmd = self.src[start:self.pos]

            if cmd in ("frac", "dfrac", "tfrac", "cfrac"):
                num = self._parse_arg()
                den = self._parse_arg()
                f = OxmlElement("m:f")
                num_el = OxmlElement("m:num")
                _append_omml_children(num_el, num)
                den_el = OxmlElement("m:den")
                _append_omml_children(den_el, den)
                f.append(num_el)
                f.append(den_el)
                return [f], False, False

            if cmd == "binom":
                num = self._parse_arg()
                den = self._parse_arg()
                d = OxmlElement("m:d")
                e = OxmlElement("m:e")
                f = OxmlElement("m:f")
                fpr = OxmlElement("m:fPr")
                ftype = OxmlElement("m:type")
                ftype.set(_OMML_VAL_ATTR, "noBar")
                fpr.append(ftype)
                f.append(fpr)
                num_el = OxmlElement("m:num")
                _append_omml_children(num_el, num)
                den_el = OxmlElement("m:den")
                _append_omml_children(den_el, den)
                f.append(num_el)
                f.append(den_el)
                e.append(f)
                d.append(e)
                return [d], False, False

            if cmd == "sqrt":
                saved = self.pos
                self._skip_ws()
                deg: list[Any] | None = None
                if self.pos < self.n and self.src[self.pos] == "[":
                    self.pos += 1
                    deg = self._parse_sequence(stop_at="]")
                else:
                    self.pos = saved
                expr = self._parse_arg()
                rad = OxmlElement("m:rad")
                if deg is None:
                    rad_pr = OxmlElement("m:radPr")
                    deg_hide = OxmlElement("m:degHide")
                    deg_hide.set(_OMML_VAL_ATTR, "1")
                    rad_pr.append(deg_hide)
                    rad.append(rad_pr)
                deg_el = OxmlElement("m:deg")
                if deg is not None:
                    _append_omml_children(deg_el, deg)
                e_el = OxmlElement("m:e")
                _append_omml_children(e_el, expr)
                rad.append(deg_el)
                rad.append(e_el)
                return [rad], False, False

            if cmd in ("text", "textrm", "mbox"):
                txt = self._read_braced_literal()
                if not txt:
                    return [], False, False
                inner = _LatexOmmlParser(txt, preserve_spaces=True).parse()
                return _apply_style_to_nodes(inner, "p"), False, False

            if cmd in ("mathrm", "operatorname", "mathsf", "mathtt"):
                inner = self._parse_arg()
                return _apply_style_to_nodes(inner, "p"), False, False

            if cmd in ("mathbf", "boldsymbol", "bm", "textbf"):
                inner = self._parse_arg()
                return _apply_style_to_nodes(inner, "b"), False, False

            if cmd == "mathbb":
                raw = self._read_braced_literal()
                mapped = "".join(_BLACKBOARD_BOLD.get(c, c) for c in raw)
                return ([_make_m_run(mapped)] if mapped else []), False, False

            if cmd == "mathcal":
                inner = self._parse_arg()
                return _apply_style_to_nodes(inner, script="script"), False, False

            if cmd in ("mathit", "emph", "textit"):
                inner = self._parse_arg()
                return _apply_style_to_nodes(inner, "i"), False, False

            if cmd in ("left", "right"):
                delim = self._parse_delimiter_token()
                return ([_make_m_run(delim)] if delim else []), False, False

            if cmd in ("big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr", "biggl", "biggr", "limits", "nolimits"):
                return [], False, False

            if cmd in _ACCENT_CHARS:
                inner = self._parse_arg()
                acc = OxmlElement("m:acc")
                acc_pr = OxmlElement("m:accPr")
                chr_el = OxmlElement("m:chr")
                chr_el.set(_OMML_VAL_ATTR, _ACCENT_CHARS[cmd])
                acc_pr.append(chr_el)
                acc.append(acc_pr)
                e_el = OxmlElement("m:e")
                _append_omml_children(e_el, inner)
                acc.append(e_el)
                return [acc], False, False

            if cmd in ("bar", "overline", "underline"):
                inner = self._parse_arg()
                bar = OxmlElement("m:bar")
                bar_pr = OxmlElement("m:barPr")
                pos_el = OxmlElement("m:pos")
                pos_el.set(_OMML_VAL_ATTR, "bot" if cmd == "underline" else "top")
                bar_pr.append(pos_el)
                bar.append(bar_pr)
                e_el = OxmlElement("m:e")
                _append_omml_children(e_el, inner)
                bar.append(e_el)
                return [bar], False, False

            if cmd in ("overset", "underset", "stackrel"):
                lim_nodes = self._parse_arg()
                base_nodes = self._parse_arg()
                tag = "m:limUpp" if cmd in ("overset", "stackrel") else "m:limLow"
                el = OxmlElement(tag)
                e_el = OxmlElement("m:e")
                _append_omml_children(e_el, base_nodes)
                lim_el = OxmlElement("m:lim")
                _append_omml_children(lim_el, lim_nodes)
                el.append(e_el)
                el.append(lim_el)
                return [el], False, False

            if cmd in ("xrightarrow", "xleftarrow"):
                saved = self.pos
                self._skip_ws()
                below_nodes: list[Any] | None = None
                if self.pos < self.n and self.src[self.pos] == "[":
                    self.pos += 1
                    below_nodes = self._parse_sequence(stop_at="]")
                else:
                    self.pos = saved
                above_nodes = self._parse_arg()
                arrow_char = "\u2192" if cmd == "xrightarrow" else "\u2190"
                cur: list[Any] = [_make_m_run(arrow_char)]
                if below_nodes:
                    low_el = OxmlElement("m:limLow")
                    e_el = OxmlElement("m:e")
                    _append_omml_children(e_el, cur)
                    lim_el = OxmlElement("m:lim")
                    _append_omml_children(lim_el, below_nodes)
                    low_el.append(e_el)
                    low_el.append(lim_el)
                    cur = [low_el]
                if above_nodes:
                    upp_el = OxmlElement("m:limUpp")
                    e_el = OxmlElement("m:e")
                    _append_omml_children(e_el, cur)
                    lim_el = OxmlElement("m:lim")
                    _append_omml_children(lim_el, above_nodes)
                    upp_el.append(e_el)
                    upp_el.append(lim_el)
                    cur = [upp_el]
                return cur, False, True

            if cmd in ("underbrace", "overbrace"):
                inner = self._parse_arg()
                gc = OxmlElement("m:groupChr")
                gc_pr = OxmlElement("m:groupChrPr")
                gc_pr.append(
                    _omml_val("m:chr", "\u23df" if cmd == "underbrace" else "\u23de")
                )
                gc_pr.append(
                    _omml_val("m:pos", "bot" if cmd == "underbrace" else "top")
                )
                gc_pr.append(
                    _omml_val("m:vertJc", "top" if cmd == "underbrace" else "bot")
                )
                gc.append(gc_pr)
                e_el = OxmlElement("m:e")
                _append_omml_children(e_el, inner)
                gc.append(e_el)
                return [gc], False, False

            if cmd == "begin":
                env_name = self._read_braced_literal().strip()
                body = self._read_env_body(env_name)
                rows = _split_env_rows(body)
                if env_name == "pmatrix":
                    return [_build_delimited_matrix(rows, "(", ")")], False, False
                if env_name == "bmatrix":
                    return [_build_delimited_matrix(rows, "[", "]")], False, False
                if env_name == "Bmatrix":
                    return [_build_delimited_matrix(rows, "{", "}")], False, False
                if env_name == "vmatrix":
                    return [_build_delimited_matrix(rows, "|", "|")], False, False
                if env_name == "Vmatrix":
                    return [_build_delimited_matrix(rows, "\u2016", "\u2016")], False, False
                if env_name == "matrix":
                    return [_build_delimited_matrix(rows, "", "")], False, False
                if env_name == "cases":
                    return [_build_delimited_matrix(rows, "{", "", col_jc="left")], False, False
                if env_name in ("align", "align*", "aligned", "gather", "gather*", "eqnarray"):
                    return [_build_eq_array(rows)], False, False
                return _LatexOmmlParser(body).parse(), False, False

            if cmd in _NARY_COMMANDS:
                chr_val, lim_loc = _NARY_COMMANDS[cmd]
                saved = self.pos
                self._skip_ws()
                override_lim = self._consume_limits_modifier()
                if override_lim is not None:
                    lim_loc = override_lim
                if self._peek_has_script():
                    sub_nodes, sup_nodes = self._parse_optional_scripts()
                    saved_expr = self.pos
                    self._skip_ws()
                    expr_nodes: list[Any] = []
                    if self.pos < self.n and self.src[self.pos] not in ("}", "]", "&"):
                        expr_nodes, _, _ = self._parse_atom_with_scripts()
                    else:
                        self.pos = saved_expr
                    return [_build_nary_element(chr_val, lim_loc, sub_nodes, sup_nodes, expr_nodes)], False, False
                if override_lim is None:
                    self.pos = saved

            if cmd in ("quad", "qquad"):
                return [_make_m_run("  " if cmd == "quad" else "    ")], False, False

            if cmd in _LATEX_SYMBOL_MAP:
                return [_make_m_run(_LATEX_SYMBOL_MAP[cmd])], True, (cmd in _SPACE_OP_COMMANDS)

            if cmd in _MATH_FUNCTIONS:
                return [_make_m_run(cmd, style="p")], True, False

            logger.warning("Unrecognized LaTeX command in OMML conversion: \\%s", cmd)
            return [_make_m_run(cmd)], True, False

        if ch.isdigit():
            start = self.pos
            while self.pos < self.n and self.src[self.pos].isdigit():
                self.pos += 1
            return [_make_m_run(self.src[start:self.pos])], False, False

        self.pos += 1
        return [_make_m_run(ch)], False, (ch in _SPACE_OP_CHARS)


def latex_to_omml_element(latex: str) -> Any:
    """Convert a LaTeX math expression into a Word OMML ``<m:oMath>`` XML element.

    Emits elements in the ``http://schemas.openxmlformats.org/officeDocument/2006/math``
    (``m:``) namespace without external dependencies. Supports fractions (``\\frac``),
    roots (``\\sqrt``), superscripts/subscripts/combined scripts, Greek letters,
    common math operators, text/font commands, and plain tokens.
    """
    omath = OxmlElement("m:oMath")
    src = (latex or "").strip()
    if not src:
        return omath
    nodes = _LatexOmmlParser(src).parse()
    _append_omml_children(omath, nodes)
    return omath


def _make_omath_para(latex: str) -> Any:
    """Wrap a LaTeX expression in a centered ``<m:oMathPara><m:oMath>...</m:oMath></m:oMathPara>``."""
    omath_para = OxmlElement("m:oMathPara")
    omath_para_pr = OxmlElement("m:oMathParaPr")
    jc = OxmlElement("m:jc")
    jc.set(_OMML_VAL_ATTR, "center")
    omath_para_pr.append(jc)
    omath_para.append(omath_para_pr)
    omath_para.append(latex_to_omml_element(latex))
    return omath_para


# Re-exported for backwards compatibility (imported at top from .omml_split).
