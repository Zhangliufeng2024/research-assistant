"""Regression tests for skills scripts, calculators, schemas, and self-tests."""

from __future__ import annotations

import importlib.util
import json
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
            '  author = {M{\\"u}ller, Hans and {{Org}}},\n'
            "  title = {A Study of {DNA} Sequencing in {{Org}} Labs},\n"
            '  journal = "Journal of {AI}",\n'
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
            "@comment{ignore me {with nested braces}}\n"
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
# 2. peer-review/scripts/calculate_scores.py math & quality-level boundaries
# ---------------------------------------------------------------------------


class TestPeerReviewCalculateScores:
    @pytest.fixture
    def calc_mod(self):
        return _load_module(
            "peer_review_calculate_scores",
            SKILLS_DIR / "peer-review" / "scripts" / "calculate_scores.py",
        )

    def test_weighted_average_no_overflow_on_partial_dimensions(self, calc_mod):
        # Partial subset of dimensions: must normalize strictly by scored weights (no double division)
        partial = {"problem_formulation": 4.0, "methodology": 4.0}
        avg = calc_mod.calculate_weighted_average(partial, calc_mod.DEFAULT_WEIGHTS)
        assert avg == pytest.approx(4.0, abs=1e-9)

        # Unequal scores on partial subset: (0.15*5 + 0.20*3) / (0.15 + 0.20) = 1.35 / 0.35
        mixed = {"problem_formulation": 5.0, "methodology": 3.0}
        assert calc_mod.calculate_weighted_average(mixed, calc_mod.DEFAULT_WEIGHTS) == pytest.approx(
            (0.15 * 5.0 + 0.20 * 3.0) / 0.35, abs=1e-9
        )

        # Full set of dimensions all 5.0 -> 5.0
        full = dict.fromkeys(calc_mod.DEFAULT_WEIGHTS, 5.0)
        assert calc_mod.calculate_weighted_average(full, calc_mod.DEFAULT_WEIGHTS) == pytest.approx(5.0, abs=1e-9)

        # Unknown dimensions only -> 0.0
        assert calc_mod.calculate_weighted_average({"unknown_dim": 4.0}, calc_mod.DEFAULT_WEIGHTS) == 0.0

    @pytest.mark.parametrize(
        ("score", "expected_level"),
        [
            (5.0, "Exceptional"),
            (4.5, "Exceptional"),
            (4.45, "Strong"),
            (4.4, "Strong"),
            (4.0, "Strong"),
            (3.95, "Good"),
            (3.5, "Good"),
            (3.45, "Acceptable"),
            (3.0, "Acceptable"),
            (2.95, "Weak"),
            (2.0, "Weak"),
            (1.95, "Poor"),
            (0.0, "Poor"),
            (-0.01, "Unknown"),
            (5.01, "Unknown"),
        ],
    )
    def test_quality_levels_have_no_interval_gaps(self, calc_mod, score, expected_level):
        level, _desc = calc_mod.get_quality_level(score)
        assert level == expected_level


# ---------------------------------------------------------------------------
# 3. lca-carbon externalized emission_factors.json & --factors-file override
# ---------------------------------------------------------------------------


class TestLcaCarbonExternalFactors:
    @pytest.fixture
    def carbon_mod(self):
        return _load_module(
            "lca_carbon_calculator",
            SKILLS_DIR / "lca-carbon" / "scripts" / "carbon_calculator.py",
        )

    def test_default_json_schema_and_metadata_fields(self, carbon_mod):
        json_path = SKILLS_DIR / "lca-carbon" / "assets" / "emission_factors.json"
        assert json_path.is_file()
        data = carbon_mod.load_emission_factors()

        for section in ("materials", "energy", "transport", "gwp"):
            assert section in data and data[section]
            for name, entry in data[section].items():
                for field in ("factor", "unit", "source", "year", "uncertainty"):
                    assert field in entry, f"{section}.{name} missing {field}"

        assert carbon_mod.GWP["CH4_biogenic"] == pytest.approx(27.0)
        res = carbon_mod.calculate_material_emissions("concrete_c30", 1000)
        assert res["emissions_kg_CO2eq"] == pytest.approx(132.1)
        assert res["year"] == 2022
        assert "uncertainty" in res

    def test_cli_factors_file_override(self, tmp_path):
        custom = {
            "materials": {
                "custom_steel": {
                    "factor": 2.5,
                    "unit": "kg CO2/kg",
                    "density": 7850,
                    "source": "Custom EPD",
                    "year": 2025,
                    "uncertainty": "±5%",
                }
            },
            "energy": {
                "electricity_global": {
                    "factor": 0.25,
                    "unit": "kg CO2/kWh",
                    "source": "Custom Grid",
                    "year": 2025,
                    "uncertainty": "±5%",
                }
            },
            "transport": {
                "truck_heavy": {
                    "factor": 0.08,
                    "unit": "kg CO2/t*km",
                    "source": "Custom Fleet",
                    "year": 2025,
                    "uncertainty": "±10%",
                }
            },
        }
        custom_path = tmp_path / "custom_factors.json"
        custom_path.write_text(json.dumps(custom), encoding="utf-8")

        script = SKILLS_DIR / "lca-carbon" / "scripts" / "carbon_calculator.py"
        proc = subprocess.run(
            [
                sys.executable,
                str(script),
                "--factors-file",
                str(custom_path),
                "--material",
                "custom_steel",
                "--quantity",
                "100",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["emission_factor"] == pytest.approx(2.5)
        assert payload["emissions_kg_CO2eq"] == pytest.approx(250.0)
        assert payload["source"] == "Custom EPD"
        assert payload["year"] == 2025


# ---------------------------------------------------------------------------
# 4. citation-management doi_to_bibtex.py polite User-Agent & schematics self-test
# ---------------------------------------------------------------------------


def test_doi_to_bibtex_user_agent_env_no_fake_email(monkeypatch):
    mod = _load_module(
        "doi_to_bibtex_test",
        SKILLS_DIR / "citation-management" / "scripts" / "doi_to_bibtex.py",
    )
    monkeypatch.delenv("CROSSREF_EMAIL", raising=False)
    monkeypatch.delenv("OPENALEX_EMAIL", raising=False)
    conv_no_email = mod.DOIConverter()
    ua_no_email = conv_no_email.session.headers["User-Agent"]
    assert "support@example.com" not in ua_no_email
    assert "mailto:" not in ua_no_email

    monkeypatch.setenv("CROSSREF_EMAIL", "researcher@university.edu")
    conv_with_email = mod.DOIConverter()
    assert "mailto:researcher@university.edu" in conv_with_email.session.headers["User-Agent"]


def test_scientific_schematics_ai_generation_self_test_passes():
    script = SKILLS_DIR / "scientific-schematics" / "test_ai_generation.py"
    proc = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"Self-test failed:\n{proc.stdout}\n{proc.stderr}"
    assert "6/6 tests passed" in proc.stdout


# ---------------------------------------------------------------------------
# 5. Offline OOXML coreProperties XSDs & zero duplication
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
            b"<cp:coreProperties "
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
