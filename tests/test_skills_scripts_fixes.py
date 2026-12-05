"""Regression tests for DD-12 Part A (FIX-10) skills scripts, templates, and schemas."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import lxml.etree as LET
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / ".claude" / "skills"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# 1. format_bibtex.py brace-depth-aware parser
# ---------------------------------------------------------------------------


class TestFormatBibtex:
    @pytest.fixture
    def formatter(self):
        mod = _load_module(
            "format_bibtex",
            SKILLS_DIR / "citation-management" / "scripts" / "format_bibtex.py",
        )
        return mod.BibTeXFormatter()

    def test_preserves_nested_braces_and_unbraced_values(self, formatter, tmp_path):
        bib_content = (
            "@article{nested2024,\n"
            "  author = {M{\\\"u}ller, Hans and {{Org}}},\n"
            "  title = {A Study of {DNA} Sequencing in {{Org}} Labs},\n"
            "  journal = \"Journal of {AI}\",\n"
            "  year = 2024,\n"
            "  month = jan,\n"
            "  volume = 12,\n"
            "  % inline comment should not drop the next field\n"
            "  pages = {10-20}\n"
            "  }\n"
        )
        bib_path = tmp_path / "refs.bib"
        bib_path.write_text(bib_content, encoding="utf-8")

        entries = formatter.parse_bibtex_file(str(bib_path))
        assert len(entries) == 1
        entry = entries[0]
        assert entry["type"] == "article"
        assert entry["key"] == "nested2024"
        assert entry["fields"]["author"] == 'M{\\"u}ller, Hans and {{Org}}'
        assert entry["fields"]["title"] == "A Study of {DNA} Sequencing in {{Org}} Labs"
        assert entry["fields"]["journal"] == "Journal of {AI}"
        assert entry["fields"]["year"] == "2024"
        assert entry["fields"]["month"] == "jan"
        assert entry["fields"]["volume"] == "12"
        assert entry["fields"]["pages"] == "10-20"

        out_path = tmp_path / "formatted.bib"
        formatter.format_file(str(bib_path), output=str(out_path))
        formatted_text = out_path.read_text(encoding="utf-8")
        assert "{DNA}" in formatted_text
        assert '{\\"u}' in formatted_text
        assert "{{Org}}" in formatted_text
        assert "2024" in formatted_text
        assert "month   = jan" in formatted_text
        assert "10--20" in formatted_text

        reparsed = formatter.parse_bibtex_file(str(out_path))
        assert len(reparsed) == 1
        assert reparsed[0]["fields"]["title"] == entry["fields"]["title"]
        assert reparsed[0]["fields"]["year"] == "2024"
        assert reparsed[0]["fields"]["month"] == "jan"

    def test_single_line_and_special_bibtex_blocks(self, formatter, tmp_path):
        bib_content = (
            '@string{j_nat = "Nature"}\n'
            '@comment{ignore me {with nested braces}}\n'
            "@article{single2023, author={Ada Lovelace}, title={Notes on {Babbage}'s Engine}, year=1843}\n"
            "@inproceedings(paren2024, author={Grace Hopper}, booktitle={Proc. {COBOL}}, year=1959)\n"
        )
        bib_path = tmp_path / "mixed.bib"
        bib_path.write_text(bib_content, encoding="utf-8")

        entries = formatter.parse_bibtex_file(str(bib_path))
        assert [e["key"] for e in entries] == ["single2023", "paren2024"]
        assert entries[0]["fields"]["title"] == "Notes on {Babbage}'s Engine"
        assert entries[0]["fields"]["year"] == "1843"
        assert entries[1]["fields"]["booktitle"] == "Proc. {COBOL}"
        assert entries[1]["fields"]["year"] == "1959"


# ---------------------------------------------------------------------------
# 2. generate_market_visuals.py tuples & --dry-run --all / --only
# ---------------------------------------------------------------------------


class TestGenerateMarketVisuals:
    def test_all_visual_definitions_are_3_tuples(self):
        mod = _load_module(
            "generate_market_visuals",
            SKILLS_DIR / "market-research-reports" / "scripts" / "generate_market_visuals.py",
        )
        all_visuals = mod.CORE_VISUALS + mod.EXTENDED_VISUALS
        assert len(all_visuals) == 27
        for item in all_visuals:
            assert isinstance(item, tuple)
            assert len(item) == 3, f"Expected 3-tuple, got {len(item)} for {item[0]!r}"
        regional = [v for v in all_visuals if v[0] == "08_regional_breakdown.png"]
        assert len(regional) == 1
        assert regional[0][1] == "scientific-schematics"

    @pytest.mark.parametrize(
        "extra_args,expected_fragment",
        [
            (["--all"], "08_regional_breakdown.png"),
            (["--only", "08_"], "Filtered to 1 visuals matching '08_'"),
        ],
    )
    def test_dry_run_cli(self, extra_args, expected_fragment):
        script = SKILLS_DIR / "market-research-reports" / "scripts" / "generate_market_visuals.py"
        proc = subprocess.run(
            [sys.executable, str(script), "--topic", "AI Healthcare", "--dry-run", *extra_args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert expected_fragment in proc.stdout


# ---------------------------------------------------------------------------
# 3. beamerposter_template.tex & pptx-posters/SKILL.md
# ---------------------------------------------------------------------------


class TestPosterTemplatesAndDocs:
    def test_beamerposter_template_passes_geometry_options_before_documentclass(self):
        tex = (
            SKILLS_DIR / "latex-posters" / "assets" / "beamerposter_template.tex"
        ).read_text(encoding="utf-8")

        pass_opt = r"\PassOptionsToPackage{margin=10mm}{geometry}"
        doc_cls = r"\documentclass[final,t]{beamer}"
        assert pass_opt in tex
        assert doc_cls in tex
        assert tex.index(pass_opt) < tex.index(doc_cls)
        assert r"\usepackage[margin=10mm]{geometry}" not in tex

    def test_pptx_posters_skill_documents_html_and_pptx_without_latex(self):
        skill_md = (SKILLS_DIR / "pptx-posters" / "SKILL.md").read_text(encoding="utf-8")
        assert "assets/poster_html_template.html" in skill_md
        assert "python-pptx" in skill_md
        assert "playwright" in skill_md.lower() or "headless" in skill_md.lower()
        for stale_term in (
            "beamerposter",
            "tikzposter",
            "baposter",
            "pdflatex",
            "lualatex",
            "xelatex",
            "tlmgr",
        ):
            assert stale_term not in skill_md.lower()


# ---------------------------------------------------------------------------
# 4. Offline OOXML coreProperties XSDs & zero duplication
# ---------------------------------------------------------------------------


class TestOfflineOoxmlCorePropertiesSchemas:
    SCHEMA_DIR = SKILLS_DIR / "_shared" / "ooxml" / "schemas" / "ecma" / "fouth-edition"

    def test_local_schema_locations_have_no_remote_urls(self):
        core_xsd = self.SCHEMA_DIR / "opc-coreProperties.xsd"
        dc_xsd = self.SCHEMA_DIR / "dc.xsd"
        dcterms_xsd = self.SCHEMA_DIR / "dcterms.xsd"

        for path in (core_xsd, dc_xsd, dcterms_xsd):
            assert path.is_file(), f"Missing {path}"
            root = ET.parse(path).getroot()
            for elem in root.iter():
                loc = elem.attrib.get("schemaLocation")
                if loc is not None:
                    assert not loc.startswith(("http://", "https://")), (
                        f"Remote schemaLocation {loc!r} in {path.name}"
                    )

        core_locs = [
            el.attrib["schemaLocation"]
            for el in ET.parse(core_xsd).getroot().iter()
            if "schemaLocation" in el.attrib
        ]
        assert "dc.xsd" in core_locs
        assert "dcterms.xsd" in core_locs

    def test_lxml_compiles_and_validates_core_properties_offline(self):
        core_xsd = self.SCHEMA_DIR / "opc-coreProperties.xsd"
        xsd_doc = LET.parse(str(core_xsd))
        schema = LET.XMLSchema(xsd_doc)

        sample_core_xml = (
            b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            b'<cp:coreProperties '
            b'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            b'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            b'xmlns:dcterms="http://purl.org/dc/terms/" '
            b'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            b'<dc:title xml:lang="en">Offline Validation</dc:title>'
            b"<dc:creator>Research Assistant</dc:creator>"
            b"<cp:lastModifiedBy>Research Assistant</cp:lastModifiedBy>"
            b"<cp:revision>1</cp:revision>"
            b'<dcterms:created xsi:type="dcterms:W3CDTF">2026-12-05T12:00:00Z</dcterms:created>'
            b'<dcterms:modified xsi:type="dcterms:W3CDTF">2026-12-05T12:00:00Z</dcterms:modified>'
            b"</cp:coreProperties>"
        )
        xml_doc = LET.fromstring(sample_core_xml)
        schema.assertValid(xml_doc)

    def test_audit_skills_duplication_remains_zero(self):
        mod = _load_module(
            "audit_skills_duplication",
            REPO_ROOT / "scripts" / "audit_skills_duplication.py",
        )
        assert mod.find_duplicate_groups() == {}
