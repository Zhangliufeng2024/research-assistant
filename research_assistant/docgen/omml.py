"""LaTeX to Word OMML math converter and inline math/markdown token helpers."""

from __future__ import annotations

import logging
import re
from typing import Any

from docx.oxml import OxmlElement
from docx.oxml.ns import qn

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# LaTeX to Word OMML converter
# ---------------------------------------------------------------------------

_LATEX_GREEK_MAP: dict[str, str] = {
    "alpha": "\u03b1",
    "beta": "\u03b2",
    "gamma": "\u03b3",
    "delta": "\u03b4",
    "epsilon": "\u03f5",
    "varepsilon": "\u03b5",
    "zeta": "\u03b6",
    "eta": "\u03b7",
    "theta": "\u03b8",
    "vartheta": "\u03d1",
    "iota": "\u03b9",
    "kappa": "\u03ba",
    "lambda": "\u03bb",
    "mu": "\u03bc",
    "nu": "\u03bd",
    "xi": "\u03be",
    "omicron": "\u03bf",
    "pi": "\u03c0",
    "varpi": "\u03d6",
    "rho": "\u03c1",
    "varrho": "\u03f1",
    "sigma": "\u03c3",
    "varsigma": "\u03c2",
    "tau": "\u03c4",
    "upsilon": "\u03c5",
    "phi": "\u03d5",
    "varphi": "\u03c6",
    "chi": "\u03c7",
    "psi": "\u03c8",
    "omega": "\u03c9",
    "Alpha": "\u0391",
    "Beta": "\u0392",
    "Gamma": "\u0393",
    "Delta": "\u0394",
    "Epsilon": "\u0395",
    "Zeta": "\u0396",
    "Eta": "\u0397",
    "Theta": "\u0398",
    "Iota": "\u0399",
    "Kappa": "\u039a",
    "Lambda": "\u039b",
    "Mu": "\u039c",
    "Nu": "\u039d",
    "Xi": "\u039e",
    "Omicron": "\u039f",
    "Pi": "\u03a0",
    "Rho": "\u03a1",
    "Sigma": "\u03a3",
    "Tau": "\u03a4",
    "Upsilon": "\u03a5",
    "Phi": "\u03a6",
    "Chi": "\u03a7",
    "Psi": "\u03a8",
    "Omega": "\u03a9",
}

_LATEX_OPERATOR_MAP: dict[str, str] = {
    "pm": "\u00b1",
    "mp": "\u2213",
    "times": "\u00d7",
    "div": "\u00f7",
    "cdot": "\u00b7",
    "ast": "\u2217",
    "star": "\u22c6",
    "circ": "\u2218",
    "bullet": "\u2022",
    "leq": "\u2264",
    "le": "\u2264",
    "geq": "\u2265",
    "ge": "\u2265",
    "neq": "\u2260",
    "ne": "\u2260",
    "approx": "\u2248",
    "equiv": "\u2261",
    "sim": "\u223c",
    "simeq": "\u2243",
    "cong": "\u2245",
    "propto": "\u221d",
    "ll": "\u226a",
    "gg": "\u226b",
    "infty": "\u221e",
    "sum": "\u2211",
    "prod": "\u220f",
    "int": "\u222b",
    "iint": "\u222c",
    "iiint": "\u222d",
    "oint": "\u222e",
    "partial": "\u2202",
    "nabla": "\u2207",
    "in": "\u2208",
    "notin": "\u2209",
    "ni": "\u220b",
    "subset": "\u2282",
    "subseteq": "\u2286",
    "supset": "\u2283",
    "supseteq": "\u2287",
    "cup": "\u222a",
    "cap": "\u2229",
    "emptyset": "\u2205",
    "varnothing": "\u2205",
    "forall": "\u2200",
    "exists": "\u2203",
    "neg": "\u00ac",
    "lnot": "\u00ac",
    "land": "\u2227",
    "wedge": "\u2227",
    "lor": "\u2228",
    "vee": "\u2228",
    "to": "\u2192",
    "rightarrow": "\u2192",
    "leftarrow": "\u2190",
    "leftrightarrow": "\u2194",
    "Rightarrow": "\u21d2",
    "Leftarrow": "\u21d0",
    "Leftrightarrow": "\u21d4",
    "mapsto": "\u21a6",
    "implies": "\u27f9",
    "iff": "\u27fa",
    "dots": "\u2026",
    "ldots": "\u2026",
    "cdots": "\u22ef",
    "vdots": "\u22ee",
    "ddots": "\u22f1",
    "prime": "\u2032",
    "angle": "\u2220",
    "perp": "\u22a5",
    "parallel": "\u2225",
    "triangle": "\u25b3",
    "degree": "\u00b0",
    "langle": "\u27e8",
    "rangle": "\u27e9",
    "lceil": "\u2308",
    "rceil": "\u2309",
    "lfloor": "\u230a",
    "rfloor": "\u230b",
    "hbar": "\u210f",
    "ell": "\u2113",
    "Re": "\u211c",
    "Im": "\u2111",
    "wp": "\u2118",
    "aleph": "\u2135",
}

_LATEX_SYMBOL_MAP: dict[str, str] = {**_LATEX_GREEK_MAP, **_LATEX_OPERATOR_MAP}

_LATEX_ESCAPED_SYMBOLS: dict[str, str] = {
    "{": "{",
    "}": "}",
    "%": "%",
    "&": "&",
    "_": "_",
    "$": "$",
    "#": "#",
    "|": "\u2016",
    ",": " ",
    ";": " ",
    ":": " ",
    " ": " ",
    "!": "",
    "\\": " ",
}

_MATH_FUNCTIONS: frozenset[str] = frozenset({
    "sin", "cos", "tan", "cot", "sec", "csc",
    "arcsin", "arccos", "arctan", "sinh", "cosh", "tanh",
    "log", "ln", "exp", "lim", "max", "min", "sup", "inf",
    "arg", "det", "dim", "gcd", "Pr", "mod", "bmod", "pmod",
})

_BLACKBOARD_BOLD: dict[str, str] = {
    **{chr(c): chr(0x1D538 + (c - ord("A"))) for c in range(ord("A"), ord("Z") + 1)},
    "C": "\u2102", "H": "\u210d", "N": "\u2115", "P": "\u2119",
    "Q": "\u211a", "R": "\u211d", "Z": "\u2124",
}

_NARY_COMMANDS: dict[str, tuple[str, str]] = {
    "sum": ("\u2211", "undOvr"),
    "prod": ("\u220f", "undOvr"),
    "int": ("\u222b", "subSup"),
    "iint": ("\u222c", "subSup"),
    "iiint": ("\u222d", "subSup"),
    "oint": ("\u222e", "subSup"),
}

_ACCENT_CHARS: dict[str, str] = {
    "hat": "\u0302",
    "widehat": "\u0302",
    "tilde": "\u0303",
    "widetilde": "\u0303",
    "vec": "\u20d7",
    "dot": "\u0307",
    "ddot": "\u0308",
    "check": "\u030c",
    "breve": "\u0306",
    "acute": "\u0301",
    "grave": "\u0300",
}

_SPACE_OP_CHARS: frozenset[str] = frozenset("=+-<>,;")
_SPACE_OP_COMMANDS: frozenset[str] = frozenset({
    "pm", "mp", "times", "div", "cdot", "leq", "le", "geq", "ge",
    "neq", "ne", "approx", "equiv", "sim", "simeq", "cong", "propto",
    "ll", "gg", "in", "notin", "ni", "subset", "subseteq", "supset",
    "supseteq", "cup", "cap", "to", "rightarrow", "leftarrow",
    "leftrightarrow", "Rightarrow", "Leftarrow", "Leftrightarrow",
    "mapsto", "implies", "iff", "land", "wedge", "lor", "vee",
})

_OMML_R_TAG = qn("m:r")
_OMML_RPR_TAG = qn("m:rPr")
_OMML_T_TAG = qn("m:t")
_OMML_SCR_TAG = qn("m:scr")
_OMML_STY_TAG = qn("m:sty")
_OMML_VAL_ATTR = qn("m:val")
_XML_SPACE_ATTR = qn("xml:space")


def _make_m_run(text: str, style: str | None = None, *, script: str | None = None) -> Any:
    """Build an OMML ``<m:r>`` run element containing ``<m:t>text</m:t>``."""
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
    t.text = text
    if text and (text[0].isspace() or text[-1].isspace()):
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


def _apply_style_to_nodes(
    nodes: list[Any],
    style: str | None = None,
    *,
    script: str | None = None,
) -> list[Any]:
    out: list[Any] = []
    for node in nodes:
        if node.tag == _OMML_R_TAG and _run_style(node) == (None, None):
            t_el = node.find(_OMML_T_TAG)
            txt = (t_el.text or "") if t_el is not None else ""
            out.append(_make_m_run(txt, style=style, script=script))
        else:
            out.append(node)
    return out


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


def _build_delimited_matrix(
    rows: list[list[str]],
    beg_chr: str,
    end_chr: str,
) -> Any:
    """Build ``<m:d><m:e><m:m>...</m:m></m:e></m:d>`` for pmatrix/bmatrix/cases."""
    d = OxmlElement("m:d")
    d_pr = OxmlElement("m:dPr")
    beg = OxmlElement("m:begChr")
    beg.set(_OMML_VAL_ATTR, beg_chr)
    end = OxmlElement("m:endChr")
    end.set(_OMML_VAL_ATTR, end_chr)
    d_pr.append(beg)
    d_pr.append(end)
    d.append(d_pr)

    e_outer = OxmlElement("m:e")
    m_el = OxmlElement("m:m")
    for row in rows:
        mr = OxmlElement("m:mr")
        for cell in row:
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

    def __init__(self, src: str) -> None:
        self.src = src
        self.n = len(src)
        self.pos = 0

    def parse(self) -> list[Any]:
        return _coalesce_omml_runs(self._parse_sequence(stop_at=None))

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
                if items:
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
                return ([_make_m_run(txt, style="p")] if txt else []), False, False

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
                return self._parse_arg(), False, False

            if cmd in ("left", "right"):
                delim = self._parse_delimiter_token()
                return ([_make_m_run(delim)] if delim else []), False, False

            if cmd in ("big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr", "biggl", "biggr"):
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
                if env_name == "cases":
                    return [_build_delimited_matrix(rows, "{", "")], False, False
                if env_name in ("align", "align*", "aligned", "gather", "gather*", "eqnarray"):
                    return [_build_eq_array(rows)], False, False
                return _LatexOmmlParser(body).parse(), False, False

            if cmd in _NARY_COMMANDS and self._peek_has_script():
                chr_val, lim_loc = _NARY_COMMANDS[cmd]
                sub_nodes, sup_nodes = self._parse_optional_scripts()
                saved = self.pos
                self._skip_ws()
                expr_nodes: list[Any] = []
                if self.pos < self.n and self.src[self.pos] not in ("}", "]", "&"):
                    expr_nodes, _, _ = self._parse_atom_with_scripts()
                else:
                    self.pos = saved
                return [_build_nary_element(chr_val, lim_loc, sub_nodes, sup_nodes, expr_nodes)], False, False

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


_LEADING_NUMBER_RE = re.compile(r"^\d+(?:,\d{3})*(?:\.\d+)?")
_CURRENCY_PREFIX_RE = re.compile(
    r"^\d+(?:,\d{3})*(?:\.\d+)?\s+(?P<rest>.+)$",
)
_MATH_OPERATORS = frozenset("+-=^_\\*/<>")
_TRAILING_BRIDGE_PUNCT = ("(", "–", "—", "-", "/", ",")


def _has_unmatched_open_paren(text: str) -> bool:
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
    return depth > 0


def _is_currency_span(inner: str) -> bool:
    """Return True when candidate ``$...$`` content looks like currency rather than math."""
    if not _LEADING_NUMBER_RE.match(inner):
        return False
    if _has_unmatched_open_paren(inner) or inner.rstrip().endswith(_TRAILING_BRIDGE_PUNCT):
        return True
    match = _CURRENCY_PREFIX_RE.match(inner)
    if match:
        rest = match.group("rest")
        if not any(op in rest for op in _MATH_OPERATORS) and re.search(r"[A-Za-z]{2,}", rest):
            return True
    return False


def _split_math_and_text(text: str) -> list[tuple[str, str]]:
    """Split *text* into ``('text'|'code'|'inline_math'|'display_math', content)`` segments.

    Preserves escaped ``\\$`` (rendered as literal ``$``) and currency amounts
    such as ``$100`` or ``$50.5`` (including pairs like ``$100 to $200`` or
    ``$50.5 ($x$ items)``) while extracting valid ``$...$`` and ``$$...$$`` spans.
    """
    segments: list[tuple[str, str]] = []
    buf: list[str] = []
    n = len(text)
    i = 0

    def _flush() -> None:
        if buf:
            segments.append(("text", "".join(buf)))
            buf.clear()

    while i < n:
        ch = text[i]

        # Backtick code span: keep literal without interpreting $ inside it.
        if ch == "`":
            end_bt = text.find("`", i + 1)
            if end_bt != -1 and "\n" not in text[i + 1 : end_bt]:
                _flush()
                segments.append(("code", text[i + 1 : end_bt]))
                i = end_bt + 1
                continue
            buf.append(ch)
            i += 1
            continue

        # Escaped dollar sign (\$ -> literal $) or escaped backslash (\\).
        if ch == "\\" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "$":
                buf.append("$")
                i += 2
                continue
            if nxt == "\\":
                buf.append("\\\\")
                i += 2
                continue
            buf.append(ch)
            i += 1
            continue

        # Inline $$...$$ display math span.
        if text.startswith("$$", i):
            k = i + 2
            found_end = -1
            while k < n - 1:
                if text[k] == "\\":
                    k += 2
                    continue
                if text.startswith("$$", k):
                    found_end = k
                    break
                k += 1
            if found_end > i + 2:
                _flush()
                segments.append(("display_math", text[i + 2 : found_end].strip()))
                i = found_end + 2
                continue
            buf.append("$$")
            i += 2
            continue

        # Candidate inline $...$ span.
        if ch == "$":
            if i + 1 >= n or text[i + 1].isspace():
                buf.append(ch)
                i += 1
                continue

            k = i + 1
            matched_end = -1
            while k < n:
                ck = text[k]
                if ck == "\\":
                    k += 2
                    continue
                if ck == "$":
                    # Double $$ or whitespace before $ or digit after $ -> not a valid closer.
                    if (
                        text.startswith("$$", k)
                        or text[k - 1].isspace()
                        or (k + 1 < n and text[k + 1].isdigit())
                    ):
                        break
                    inner = text[i + 1 : k]
                    if _is_currency_span(inner):
                        break
                    matched_end = k
                    break
                k += 1

            if matched_end != -1:
                _flush()
                segments.append(("inline_math", text[i + 1 : matched_end]))
                i = matched_end + 1
                continue

            buf.append(ch)
            i += 1
            continue

        buf.append(ch)
        i += 1

    _flush()
    return segments


_MD_TOKEN_SPLIT_RE = re.compile(r"(\*\*\*|\*\*|\*|\n)")


def _is_infix_space_delim(tokens: list[tuple[str, str]], idx: int) -> bool:
    prev_space = idx > 0 and tokens[idx - 1][0] == "text" and tokens[idx - 1][1][-1].isspace()
    next_space = (
        idx + 1 < len(tokens)
        and tokens[idx + 1][0] == "text"
        and tokens[idx + 1][1][0].isspace()
    )
    return prev_space and next_space


def _find_closing_delim(tokens: list[tuple[str, str]], start: int, delim: str) -> int:
    for j in range(start + 1, len(tokens)):
        tk, tv = tokens[j]
        if tk in ("newline", "display_math"):
            return -1
        if tk == "delim" and tv == delim and not _is_infix_space_delim(tokens, j):
            if j > start + 1:
                return j
    return -1
