"""Tests for research_assistant.docgen — PaperBuilder, BibTeX parsing, templates, cross-refs."""

from pathlib import Path

from docx import Document

from research_assistant.docgen import (
    CrossReferenceManager,
    DocumentTemplate,
    PaperBuilder,
    Reference,
    get_template,
    list_templates,
    parse_bibtex,
)


class TestReference:
    def test_format_apa_article(self):
        ref = Reference(
            key="smith2023",
            authors="Smith, J. and Doe, A.",
            title="A Great Paper",
            year=2023,
            journal="Nature",
            volume="42",
            pages="1-10",
            doi="10.1234/example",
        )
        text = ref.format_apa_year()
        assert not text.startswith("[1]")
        assert "Smith, J., & Doe, A." in text
        assert "(2023)." in text
        assert "A Great Paper." in text
        assert "Nature, 42, 1–10." in text
        assert "https://doi.org/10.1234/example" in text

    def test_format_apa_inproceedings(self):
        ref = Reference(
            key="lee2022",
            authors="Lee, K.",
            title="Conference Paper",
            year=2022,
            booktitle="ICML 2022",
            pages="100-110",
        )
        text = ref.format_apa_year(3)
        assert "[3]" not in text
        assert "Lee, K. (2022)." in text
        assert "In ICML 2022 (pp. 100–110)." in text

    def test_format_apa_minimal(self):
        ref = Reference(key="x", authors="A", title="T", year=2020)
        text = ref.format_apa_year(1)
        assert "[1]" not in text
        assert "(2020)." in text
        assert "T." in text


class TestPaperBuilder:
    def test_create_empty_doc(self, tmp_path):
        paper = PaperBuilder("Test Title")
        out = paper.save(str(tmp_path / "test.docx"))
        assert Path(out).exists()
        doc = Document(out)
        assert len(doc.paragraphs) > 0

    def test_title_and_authors(self, tmp_path):
        paper = PaperBuilder("My Paper", authors=["Alice", "Bob"])
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        texts = [p.text for p in doc.paragraphs]
        assert any("My Paper" in t for t in texts)
        assert any("Alice, Bob" in t for t in texts)

    def test_abstract(self, tmp_path):
        paper = PaperBuilder("Title", abstract="This is the abstract text.")
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        texts = [p.text for p in doc.paragraphs]
        assert any("Abstract" in t for t in texts)
        assert any("abstract text" in t for t in texts)

    def test_affiliation(self, tmp_path):
        paper = PaperBuilder("Title", authors=["A"], affiliation="MIT")
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        texts = [p.text for p in doc.paragraphs]
        assert any("MIT" in t for t in texts)

    def test_add_section(self, tmp_path):
        paper = PaperBuilder("Title")
        paper.add_section("Introduction", "First paragraph.\n\nSecond paragraph.")
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        texts = [p.text for p in doc.paragraphs]
        assert any("Introduction" in t for t in texts)
        assert any("First paragraph." in t for t in texts)
        assert any("Second paragraph." in t for t in texts)

    def test_add_section_levels(self, tmp_path):
        paper = PaperBuilder("Title")
        paper.add_section("Level 1", "Content", level=1)
        paper.add_section("Level 2", "Content", level=2)
        paper.add_section("Level 3", "Content", level=3)
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        headings = [p for p in doc.paragraphs if p.style.name.startswith("Heading")]
        assert len(headings) == 3

    def test_add_section_level_clamped(self, tmp_path):
        paper = PaperBuilder("Title")
        paper.add_section("Too High", "Content", level=5)
        paper.add_section("Too Low", "Content", level=0)
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        headings = [p for p in doc.paragraphs if p.style.name.startswith("Heading")]
        assert len(headings) == 2

    def test_add_figure_missing_image(self, tmp_path):
        paper = PaperBuilder("Title")
        paper.add_figure(str(tmp_path / "nonexistent.png"), "A caption")
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        texts = [p.text for p in doc.paragraphs]
        assert any("Missing figure" in t for t in texts)
        assert paper._figure_count == 0

    def test_add_figure_with_image(self, tmp_path):
        # Create a minimal valid PNG (1x1 pixel)
        import struct
        import zlib
        def _make_png():
            sig = b"\x89PNG\r\n\x1a\n"
            ihdr_data = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
            ihdr_crc = zlib.crc32(b"IHDR" + ihdr_data) & 0xFFFFFFFF
            ihdr = struct.pack(">I", 13) + b"IHDR" + ihdr_data + struct.pack(">I", ihdr_crc)
            raw = b"\x00\x00\x00\x00"
            idat_data = zlib.compress(raw)
            idat_crc = zlib.crc32(b"IDAT" + idat_data) & 0xFFFFFFFF
            idat = struct.pack(">I", len(idat_data)) + b"IDAT" + idat_data + struct.pack(">I", idat_crc)
            iend_crc = zlib.crc32(b"IEND") & 0xFFFFFFFF
            iend = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", iend_crc)
            return sig + ihdr + idat + iend

        img = tmp_path / "fig1.png"
        img.write_bytes(_make_png())

        paper = PaperBuilder("Title")
        paper.add_figure(str(img), "Test caption")
        assert paper._figure_count == 1
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        texts = [p.text for p in doc.paragraphs]
        assert any("Figure 1. Test caption" in t for t in texts)

    def test_figure_auto_numbering(self, tmp_path):
        import struct
        import zlib
        def _make_png():
            sig = b"\x89PNG\r\n\x1a\n"
            ihdr_data = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
            ihdr_crc = zlib.crc32(b"IHDR" + ihdr_data) & 0xFFFFFFFF
            ihdr = struct.pack(">I", 13) + b"IHDR" + ihdr_data + struct.pack(">I", ihdr_crc)
            raw = b"\x00\x00\x00\x00"
            idat_data = zlib.compress(raw)
            idat_crc = zlib.crc32(b"IDAT" + idat_data) & 0xFFFFFFFF
            idat = struct.pack(">I", len(idat_data)) + b"IDAT" + idat_data + struct.pack(">I", idat_crc)
            iend_crc = zlib.crc32(b"IEND") & 0xFFFFFFFF
            iend = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", iend_crc)
            return sig + ihdr + idat + iend

        img1 = tmp_path / "fig1.png"
        img2 = tmp_path / "fig2.png"
        img1.write_bytes(_make_png())
        img2.write_bytes(_make_png())

        paper = PaperBuilder("Title")
        paper.add_figure(str(img1), "First")
        paper.add_figure(str(img2), "Second")
        assert paper._figure_count == 2
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        texts = [p.text for p in doc.paragraphs]
        assert any("Figure 1." in t for t in texts)
        assert any("Figure 2." in t for t in texts)

    def test_add_table(self, tmp_path):
        paper = PaperBuilder("Title")
        paper.add_table(["A", "B"], [["1", "2"], ["3", "4"]], caption="Results")
        assert paper._table_count == 1
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        assert len(doc.tables) == 1
        assert doc.tables[0].rows[0].cells[0].text == "A"
        texts = [p.text for p in doc.paragraphs]
        assert any("Table 1. Results" in t for t in texts)

    def test_table_auto_numbering(self, tmp_path):
        paper = PaperBuilder("Title")
        paper.add_table(["X"], [["1"]], caption="First")
        paper.add_table(["Y"], [["2"]], caption="Second")
        assert paper._table_count == 2
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        texts = [p.text for p in doc.paragraphs]
        assert any("Table 1." in t for t in texts)
        assert any("Table 2." in t for t in texts)

    def test_add_references(self, tmp_path):
        refs = [
            Reference(key="a", authors="Smith", title="Paper A", year=2020, journal="J1"),
            Reference(key="b", authors="Jones", title="Paper B", year=2021, journal="J2"),
        ]
        paper = PaperBuilder("Title")
        paper.add_references(refs)
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        texts = [p.text for p in doc.paragraphs]
        assert any("References" in t for t in texts)
        assert any("[1]" in t for t in texts)
        assert any("[2]" in t for t in texts)

    def test_save_creates_parents(self, tmp_path):
        paper = PaperBuilder("Title")
        out = paper.save(str(tmp_path / "a" / "b" / "paper.docx"))
        assert Path(out).exists()


class TestParseBibtex:
    def test_nonexistent_file(self):
        refs = parse_bibtex("/nonexistent/path.bib")
        assert refs == []

    def test_empty_file(self, tmp_path):
        bib = tmp_path / "empty.bib"
        bib.write_text("")
        refs = parse_bibtex(str(bib))
        assert refs == []

    def test_single_article(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text("""@article{smith2023,
  author = {Smith, John and Doe, Jane},
  title = {A Great Discovery},
  journal = {Nature},
  year = {2023},
  volume = {42},
  pages = {1-10},
  doi = {10.1234/example},
}
""")
        refs = parse_bibtex(str(bib))
        assert len(refs) == 1
        r = refs[0]
        assert r.key == "smith2023"
        assert r.authors == "Smith, John and Doe, Jane"
        assert r.title == "A Great Discovery"
        assert r.year == 2023
        assert r.journal == "Nature"
        assert r.volume == "42"
        assert r.pages == "1-10"
        assert r.doi == "10.1234/example"
        assert r.ref_type == "article"

    def test_multiple_entries(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text("""@article{a,
  author = {A},
  title = {Title A},
  year = {2020},
}

@inproceedings{b,
  author = {B},
  title = {Title B},
  year = {2021},
  booktitle = {ICML},
}
""")
        refs = parse_bibtex(str(bib))
        assert len(refs) == 2
        assert refs[0].ref_type == "article"
        assert refs[1].ref_type == "inproceedings"
        assert refs[1].booktitle == "ICML"

    def test_invalid_year(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text("""@article{x,
  author = {X},
  title = {Y},
  year = {unknown},
}
""")
        refs = parse_bibtex(str(bib))
        assert len(refs) == 1
        assert refs[0].year == 0

    def test_add_references_from_bibtex(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text("""@article{test,
  author = {Test Author},
  title = {Test Title},
  journal = {Test Journal},
  year = {2024},
}
""")
        paper = PaperBuilder("Title")
        paper.add_references_from_bibtex(str(bib))
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        texts = [p.text for p in doc.paragraphs]
        assert any("References" in t for t in texts)
        assert any("[1]" in t and "Test Author" in t for t in texts)


class TestParseBibtexRobustness:
    """Nested braces, escapes, multi-line values, and mildly malformed input."""

    def test_nested_braces_preserved(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{smith2023,\n"
            "  author = {Smith, John and Doe, Jane},\n"
            "  title = {Deep {Learning} Approaches for {SiO_{2}} Coatings},\n"
            "  journal = {Nature},\n"
            "  year = {2023},\n"
            "}\n"
        )
        refs = parse_bibtex(str(bib))
        assert len(refs) == 1
        # Only the outermost delimiters are stripped; inner braces stay verbatim.
        assert refs[0].title == (
            "Deep {Learning} Approaches for {SiO_{2}} Coatings"
        )
        # Fields following the nested-brace value are still parsed.
        assert refs[0].journal == "Nature"
        assert refs[0].year == 2023
        assert refs[0].authors == "Smith, John and Doe, Jane"

    def test_nested_braces_across_multiple_entries(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{a2020,\n"
            "  title = {Study of {Fe_{3}O_{4}} Nanoparticles},\n"
            "  year = {2020},\n"
            "}\n"
            "\n"
            "@inproceedings{b2021,\n"
            "  title = {On {G}raph {N}eural {N}etworks for {SHM}},\n"
            "  booktitle = {{Proceedings} of EWSHM},\n"
            "  year = {2021},\n"
            "}\n"
        )
        refs = parse_bibtex(str(bib))
        assert len(refs) == 2
        assert refs[0].title == "Study of {Fe_{3}O_{4}} Nanoparticles"
        assert refs[0].year == 2020
        assert refs[1].title == "On {G}raph {N}eural {N}etworks for {SHM}"
        assert refs[1].booktitle == "{Proceedings} of EWSHM"
        assert refs[1].year == 2021

    def test_escaped_braces_in_value(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{esc1,\n"
            "  title = {Escaped \\{Brace\\} Title},\n"
            "  journal = {Journal of \\{Special\\} Materials},\n"
            "  year = {2019},\n"
            "}\n"
        )
        refs = parse_bibtex(str(bib))
        assert len(refs) == 1
        assert refs[0].title == "Escaped \\{Brace\\} Title"
        assert refs[0].journal == "Journal of \\{Special\\} Materials"
        assert refs[0].year == 2019

    def test_quoted_values_still_work(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            '@article{q1,\n'
            '  author = "Quoted, Author",\n'
            '  title = "A Quoted Title",\n'
            '  year = "2018",\n'
            "}\n"
        )
        refs = parse_bibtex(str(bib))
        assert len(refs) == 1
        assert refs[0].title == "A Quoted Title"
        assert refs[0].authors == "Quoted, Author"
        assert refs[0].year == 2018

    def test_quoted_value_containing_braces(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            '@article{q2,\n'
            '  title = "The {Braced} Word",\n'
            '  year = "2017",\n'
            "}\n"
        )
        refs = parse_bibtex(str(bib))
        assert len(refs) == 1
        assert refs[0].title == "The {Braced} Word"

    def test_multiline_field_value(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{ml1,\n"
            "  title = {Multi-line Test},\n"
            "  abstract = {First line of the abstract\n"
            "continues on the second line with a {Protected Name}\n"
            "and ends on the third line.},\n"
            "  year = {2024},\n"
            "}\n"
        )
        refs = parse_bibtex(str(bib))
        assert len(refs) == 1
        assert refs[0].title == "Multi-line Test"
        # The multi-line value (with its nested {Protected Name}) must be
        # consumed in full so that later fields still parse.
        assert refs[0].year == 2024

    def test_unterminated_field_value_skipped_not_crash(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{bad1,\n"
            "  year = {2020},\n"
            "  title = {This value is never closed\n"
            "}\n"
        )
        refs = parse_bibtex(str(bib))  # must not raise
        assert len(refs) == 1
        assert refs[0].key == "bad1"
        assert refs[0].year == 2020
        # The unterminated field yields no title instead of a truncated one.
        assert refs[0].title == ""

    def test_missing_entry_closing_brace_skips_entry(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{good,\n"
            "  title = {Good Title},\n"
            "  year = {2001},\n"
            "}\n"
            "\n"
            "@article{broken,\n"
            "  title = {Broken Entry},\n"
            "  year = {2002},\n"
        )
        refs = parse_bibtex(str(bib))  # must not raise
        assert [r.key for r in refs] == ["good"]
        assert refs[0].title == "Good Title"

    def test_crlf_file_parses(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_bytes(
            b"@article{crlf1,\r\n"
            b"  author = {CRLF Author},\r\n"
            b"  title = {Deep {Learning} on {SiO_{2}} Coatings},\r\n"
            b"  journal = {Nature},\r\n"
            b"  year = {2023},\r\n"
            b"}\r\n"
        )
        refs = parse_bibtex(str(bib))
        assert len(refs) == 1
        assert refs[0].key == "crlf1"
        assert refs[0].title == "Deep {Learning} on {SiO_{2}} Coatings"
        assert refs[0].year == 2023

    def test_bare_unquoted_values(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{bare1,\n"
            "  title = {Bare Values},\n"
            "  volume = 17,\n"
            "  pages = 100--110,\n"
            "  year = 2016,\n"
            "}\n"
        )
        refs = parse_bibtex(str(bib))
        assert len(refs) == 1
        assert refs[0].volume == "17"
        assert refs[0].pages == "100--110"
        assert refs[0].year == 2016


# ---------------------------------------------------------------------------
# Template system
# ---------------------------------------------------------------------------

class TestTemplateRegistry:
    def test_list_templates_returns_only_default(self):
        assert list_templates() == ["default"]

    def test_get_template_default(self):
        t = get_template("default")
        assert t.name == "default"
        assert t.columns == 1
        assert t.body_font == "Times New Roman"

    def test_get_template_unknown_and_legacy_names_return_default(self):
        for name in (
            "nonexistent_venue",
            "ieee_journal",
            "ieee_conference",
            "nature",
            "apa7",
            "asce",
            "elsevier",
            "gbt7714",
        ):
            t = get_template(name)
            assert t.name == "default"
            assert t.columns == 1


class TestPaperBuilderTemplate:
    def test_default_template(self, tmp_path):
        paper = PaperBuilder("Title")
        assert paper.template.name == "default"
        out = paper.save(str(tmp_path / "paper.docx"))
        assert Path(out).exists()

    def test_legacy_template_string_falls_back_to_default(self, tmp_path):
        paper = PaperBuilder("IEEE Paper", template="ieee_journal")
        assert paper.template.name == "default"
        assert paper.template.columns == 1
        paper.add_section("Introduction", "Content here.")
        out = paper.save(str(tmp_path / "ieee.docx"))
        assert Path(out).exists()

    def test_custom_template_object(self, tmp_path):
        custom = DocumentTemplate(
            name="custom",
            display_name="My Custom",
            body_font="Arial",
            body_font_size=14.0,
        )
        paper = PaperBuilder("Custom Paper", template=custom)
        assert paper.template.name == "custom"
        assert paper.template.body_font == "Arial"
        out = paper.save(str(tmp_path / "custom.docx"))
        assert Path(out).exists()

    def test_available_templates_static_method(self):
        templates = PaperBuilder.available_templates()
        assert templates == ["default"]

    def test_numbered_headings_custom_template(self, tmp_path):
        numbered = DocumentTemplate(
            name="numbered",
            display_name="Numbered Headings",
            heading_numbered=True,
        )
        paper = PaperBuilder("Title", template=numbered)
        paper.add_section("Introduction", "Body.")
        paper.add_section("Methods", "Body.")
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        headings = [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]
        assert any("1." in h for h in headings)
        assert any("2." in h for h in headings)

    def test_unnumbered_headings_default(self, tmp_path):
        paper = PaperBuilder("Title", template="default")
        paper.add_section("Introduction", "Body.")
        out = paper.save(str(tmp_path / "paper.docx"))
        doc = Document(out)
        headings = [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]
        assert any("Introduction" == h for h in headings)


# ---------------------------------------------------------------------------
# Cross-reference system
# ---------------------------------------------------------------------------

class TestCrossReferenceManager:
    def test_register_and_get(self):
        refs = CrossReferenceManager()
        refs.register("fig:overview", "Figure", 1)
        entry = refs.get("fig:overview")
        assert entry is not None
        assert entry.ref_type == "Figure"
        assert entry.number == 1

    def test_get_unknown_returns_none(self):
        refs = CrossReferenceManager()
        assert refs.get("nonexistent") is None

    def test_format_ref_known(self):
        refs = CrossReferenceManager()
        refs.register("tab:results", "Table", 3)
        assert refs.format_ref("tab:results") == "Table 3"

    def test_format_ref_unknown(self):
        refs = CrossReferenceManager()
        assert refs.format_ref("missing") == "[??missing]"

    def test_resolve_replaces_markers(self):
        refs = CrossReferenceManager()
        refs.register("fig:a", "Figure", 1)
        refs.register("tab:b", "Table", 2)
        text = "As shown in {ref:fig:a} and {ref:tab:b}, the results are clear."
        resolved = refs.resolve(text)
        assert resolved == "As shown in Figure 1 and Table 2, the results are clear."

    def test_resolve_unknown_label(self):
        refs = CrossReferenceManager()
        text = "See {ref:unknown}."
        resolved = refs.resolve(text)
        assert resolved == "See [??unknown]."

    def test_resolve_no_markers(self):
        refs = CrossReferenceManager()
        text = "Plain text without references."
        assert refs.resolve(text) == text


class TestPaperBuilderCrossRefs:
    def _make_png(self):
        import struct
        import zlib
        sig = b"\x89PNG\r\n\x1a\n"
        ihdr_data = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
        ihdr_crc = zlib.crc32(b"IHDR" + ihdr_data) & 0xFFFFFFFF
        ihdr = struct.pack(">I", 13) + b"IHDR" + ihdr_data + struct.pack(">I", ihdr_crc)
        raw = b"\x00\x00\x00\x00"
        idat_data = zlib.compress(raw)
        idat_crc = zlib.crc32(b"IDAT" + idat_data) & 0xFFFFFFFF
        idat = struct.pack(">I", len(idat_data)) + b"IDAT" + idat_data + struct.pack(">I", idat_crc)
        iend_crc = zlib.crc32(b"IEND") & 0xFFFFFFFF
        iend = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", iend_crc)
        return sig + ihdr + idat + iend

    def test_figure_label_and_ref(self, tmp_path):
        img = tmp_path / "fig.png"
        img.write_bytes(self._make_png())

        paper = PaperBuilder("Title")
        paper.add_figure(str(img), "Overview", label="fig:overview")
        assert paper.ref("fig:overview") == "Figure 1"

    def test_table_label_and_ref(self, tmp_path):
        paper = PaperBuilder("Title")
        paper.add_table(["A"], [["1"]], caption="Results", label="tab:results")
        assert paper.ref("tab:results") == "Table 1"

    def test_section_label_and_ref(self, tmp_path):
        paper = PaperBuilder("Title")
        paper.add_section("Introduction", "Content", label="sec:intro")
        assert paper.ref("sec:intro") == "Section 1"

    def test_ref_unknown_label(self, tmp_path):
        paper = PaperBuilder("Title")
        assert paper.ref("nonexistent") == "[??nonexistent]"

    def test_cross_refs_resolved_in_saved_doc(self, tmp_path):
        img = tmp_path / "fig.png"
        img.write_bytes(self._make_png())

        paper = PaperBuilder("Title")
        paper.add_figure(str(img), "Architecture", label="fig:arch")
        paper.add_table(["X"], [["1"]], caption="Data", label="tab:data")
        paper.add_section("Discussion", "See {ref:fig:arch} and {ref:tab:data} for details.")
        out = paper.save(str(tmp_path / "paper.docx"))

        doc = Document(out)
        all_text = " ".join(p.text for p in doc.paragraphs)
        assert "Figure 1" in all_text
        assert "Table 1" in all_text
        assert "{ref:" not in all_text

    def test_cross_refs_in_tables(self, tmp_path):
        img = tmp_path / "fig.png"
        img.write_bytes(self._make_png())

        paper = PaperBuilder("Title")
        paper.add_figure(str(img), "Arch", label="fig:x")
        paper.add_table(["Col"], [["{ref:fig:x}"]], caption="Refs in table")
        out = paper.save(str(tmp_path / "paper.docx"))

        doc = Document(out)
        table_text = " ".join(
            cell.text for table in doc.tables for row in table.rows for cell in row.cells
        )
        assert "Figure 1" in table_text
        assert "{ref:" not in table_text

    def test_multiple_figures_numbering(self, tmp_path):
        img = tmp_path / "fig.png"
        img.write_bytes(self._make_png())

        paper = PaperBuilder("Title")
        paper.add_figure(str(img), "First", label="fig:a")
        paper.add_figure(str(img), "Second", label="fig:b")
        paper.add_section("Text", "Comparing {ref:fig:a} and {ref:fig:b}.")
        out = paper.save(str(tmp_path / "paper.docx"))

        doc = Document(out)
        all_text = " ".join(p.text for p in doc.paragraphs)
        assert "Figure 1" in all_text
        assert "Figure 2" in all_text

    def test_refs_property_access(self, tmp_path):
        paper = PaperBuilder("Title")
        paper.add_section("Intro", "Hi", label="sec:intro")
        entry = paper.refs.get("sec:intro")
        assert entry is not None
        assert entry.ref_type == "Section"


class TestReferenceFormatNamed:
    def test_format_numbered_is_not_format_apa_year(self):
        # RA-CORE-16: APA must be author–year, not the IEEE numbered output.
        assert Reference.format_apa_year is not Reference.format_numbered
        ref = Reference(key="x", authors="A", title="T", year=2020)
        assert ref.format_numbered(1) != ref.format_apa_year(1)
        assert ref.format_numbered(1).startswith("[1]")
        assert not ref.format_apa_year(1).startswith("[")

    def test_nested_section_number_and_single_line_bibtex_brace_counting(self, tmp_path):
        from research_assistant.docgen import parse_bibtex

        paper = PaperBuilder("Title")
        paper.add_section("Intro", "Body", level=1, label="sec:intro")
        paper.add_section("Sub", "Text {ref:sec:sub}", level=2, label="sec:sub")
        assert paper.refs.get("sec:sub").number == "1.1"  # type: ignore[union-attr]

        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{key2026, author={Alice {van Doe}}, title={Deep {Learning} {Models}}, year={2026}}",
            encoding="utf-8",
        )
        refs = parse_bibtex(str(bib))
        assert len(refs) == 1
        assert refs[0].key == "key2026"
        assert refs[0].title == "Deep {Learning} {Models}"
        assert refs[0].year == 2026


class TestPublicationTypographyAndCitations:
    def test_reference_cleans_latex_accents_escapes_and_others(self):
        ref = Reference(
            key="astrom2015",
            authors=r"{\AA}str{\"o}m, Gunnar and others",
            title=r"Curtain {Walling} -- {ASTM} \& {EN} {Standards}",
            year=2015,
            journal=r"Glass Structures \& Engineering",
            pages="259--261",
        )
        formatted = ref.format_numbered(1)
        assert "Åström, Gunnar et al." in formatted
        assert '"Curtain Walling – ASTM & EN Standards."' in formatted
        assert "Glass Structures & Engineering," in formatted
        assert "pp. 259–261," in formatted
        assert "{\\" not in formatted
        assert "\\&" not in formatted

    def test_cjk_localization_keywords_markdown_and_caption_dedup(self, tmp_path):
        import struct
        import zlib

        sig = b"\x89PNG\r\n\x1a\n"
        ihdr_data = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
        ihdr_crc = zlib.crc32(b"IHDR" + ihdr_data) & 0xFFFFFFFF
        ihdr = struct.pack(">I", 13) + b"IHDR" + ihdr_data + struct.pack(">I", ihdr_crc)
        idat_data = zlib.compress(b"\x00\x00\x00\x00")
        idat_crc = zlib.crc32(b"IDAT" + idat_data) & 0xFFFFFFFF
        idat = struct.pack(">I", len(idat_data)) + b"IDAT" + idat_data + struct.pack(">I", idat_crc)
        iend = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", zlib.crc32(b"IEND") & 0xFFFFFFFF)
        fig_path = tmp_path / "fig.png"
        fig_path.write_bytes(sig + ihdr + idat + iend)

        paper = PaperBuilder(
            "玻璃幕墙检测技术的研究进展综述",
            abstract="本文综述了**多模态感知**与*智能运维*技术。",
            keywords=["玻璃幕墙", "无损检测", "数字孪生"],
        )
        paper.add_section("第1章 引言", "正文中包含**加粗重点**以及*斜体术语*。")
        paper.add_figure(str(fig_path), "Figure 1. 图2 技术框架图")
        paper.add_table(["指标", "说明"], [["**强度**", "值"]], caption="Table 1. 表1 参数对比")
        out = paper.save(str(tmp_path / "zh.docx"))

        doc = Document(out)
        texts = [p.text for p in doc.paragraphs]
        assert "摘要" in texts
        assert "Abstract" not in texts
        assert any("关键词：" in t and "玻璃幕墙；无损检测；数字孪生" in t for t in texts)
        assert "图1 技术框架图" in texts
        assert not any("Figure 1." in t for t in texts)
        assert "表1 参数对比" in texts
        assert not any("Table 1." in t for t in texts)
        assert not any("**" in t for t in texts)
        assert any(r.bold and r.text == "加粗重点" for p in doc.paragraphs for r in p.runs)

    def test_bibtex_dedup_and_cite_key_resolution(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{a2024,\n"
            "  author = {Alpha, A.},\n"
            "  title = {First Paper},\n"
            "  journal = {J1},\n"
            "  year = {2024},\n"
            "  doi = {10.1000/DUP},\n"
            "}\n"
            "@article{a2024_dup,\n"
            "  author = {Alpha, A.},\n"
            "  title = {First Paper Duplicate},\n"
            "  journal = {J1},\n"
            "  year = {2024},\n"
            "  doi = {10.1000/dup},\n"
            "}\n"
            "@article{b2025,\n"
            "  author = {Beta, B.},\n"
            "  title = {Second Paper},\n"
            "  journal = {J2},\n"
            "  year = {2025},\n"
            "}\n",
            encoding="utf-8",
        )
        paper = PaperBuilder("Test Cite Resolution")
        paper.add_section(
            "Intro",
            "See [a2024], duplicate alias [a2024_dup], and pair [a2024][b2025] or [nonexistent_note].",
        )
        paper.add_references_from_bibtex(str(bib))
        out = paper.save(str(tmp_path / "cited.docx"))

        doc = Document(out)
        body = "\n".join(p.text for p in doc.paragraphs)
        assert "[a2024]" not in body
        assert "[a2024_dup]" not in body
        assert "[b2025]" not in body
        assert "See [1], duplicate alias [1], and pair [1, 2] or [nonexistent_note]." in body
        assert "[3]" not in body  # duplicate DOI entry was merged cleanly


class TestReferenceStyleSeparation:
    """RA-CORE-16: APA / GB-T 7714 / IEEE must be genuinely different styles."""

    @staticmethod
    def _refs() -> list[Reference]:
        return [
            Reference(
                key="smith2020",
                authors="Smith, J. A. and Doe, B. B.",
                title="Learning Things",
                year=2020,
                journal="Journal of Tests",
                volume="12",
                issue="3",
                pages="45-67",
                doi="10.1000/xyz123",
                ref_type="article",
            ),
            Reference(
                key="lee2021",
                authors="Lee, K.",
                title="A Conference Paper",
                year=2021,
                booktitle="Proc. ICML",
                pages="100-110",
                ref_type="inproceedings",
            ),
        ]

    def test_apa7_template_renders_author_year_without_numbers(self, tmp_path):
        paper = PaperBuilder("APA Paper", template="apa7")
        paper.add_references(self._refs())
        out = paper.save(str(tmp_path / "apa.docx"))

        texts = [p.text for p in Document(out).paragraphs]
        body = "\n".join(texts)
        assert "[1]" not in body
        assert "(2020)" in body
        assert "Smith, J. A., & Doe, B. B. (2020)." in body
        assert "Journal of Tests, 12(3), 45–67." in body

    def test_ieee_template_keeps_numbered_brackets(self, tmp_path):
        paper = PaperBuilder("IEEE Paper", template="ieee_journal")
        paper.add_references(self._refs())
        out = paper.save(str(tmp_path / "ieee.docx"))

        body = "\n".join(p.text for p in Document(out).paragraphs)
        assert "[1] Smith, J. A. and Doe, B. B." in body
        assert "[2] Lee, K." in body
        assert "(2020)." not in body

    def test_format_gbt7714_type_markers(self):
        article, conference = self._refs()

        art = article.format_gbt7714(1)
        assert art.startswith("[1]")
        assert "[J]" in art
        assert "Smith J A, Doe B B." in art
        assert "Journal of Tests, 2020, 12(3): 45-67." in art

        conf = conference.format_gbt7714(2)
        assert conf.startswith("[2]")
        assert "[C]" in conf

    def test_missing_author_and_year_use_placeholders(self):
        ref = Reference(key="anon", authors="", title="Untitled Work", year=0,
                        journal="Some Journal")

        apa = ref.format_apa_year()
        assert apa.startswith("(n.d.).")
        assert "Untitled Work." in apa

        gbt = ref.format_gbt7714(1)
        assert gbt.startswith("[1]")
        assert "Anon." in gbt
        assert "n.d." in gbt

        ieee = ref.format_ieee(1)
        assert ieee.startswith("[1]")
        assert "Untitled Work." in ieee

    def test_author_name_forms(self):
        two = Reference(key="k1", authors="Last, First; Other, Second", title="T", year=2020)
        assert "Last, F., & Other, S. (2020)." in two.format_apa_year()

        gbt = Reference(key="k2", authors="First Last, Second Other", title="T", year=2020)
        assert "Last F, Other S." in gbt.format_gbt7714(1)

        single = Reference(key="k3", authors="Last, First", title="T", year=2020)
        assert "Last, F. (2020)." in single.format_apa_year()

        broken = Reference(key="k4", authors="!!!", title="T", year=2020)
        assert "!!!" in broken.format_apa_year()  # verbatim, no exception

    def test_gbt_template_name_dispatch(self, tmp_path):
        paper = PaperBuilder("中文论文", template="gbt7714")
        paper.add_references(self._refs())
        body = "\n".join(p.text for p in Document(paper.save(str(tmp_path / "gbt.docx"))).paragraphs)
        assert "[1]" in body
        assert "[J]" in body or "[C]" in body
        assert "(2020)" not in body

    def test_format_for_template_helper(self):
        ref = self._refs()[0]
        assert ref.format_for_template("apa7", 1) == ref.format_apa_year(1)
        assert ref.format_for_template("gbt7714", 1) == ref.format_gbt7714(1)
        assert ref.format_for_template("nature", 1) == ref.format_ieee(1)
