---
name: pptx-posters
description: "Create professional research posters in HTML/PPTX format using web technologies. Support for conference presentations, academic posters, and scientific communication with responsive layouts, figure integration, and poster-specific best practices for visual communication."
allowed-tools: [Read, Write, Edit, Bash]
---

# HTML/PPTX Research Posters

## Overview

Research posters are a visual medium for scientific communication at conferences, symposia, and academic events. This skill guides the creation of publication-quality research posters using two complementary, non-LaTeX workflows:

1. **HTML/CSS + Headless Browser Export**: Author a multi-column poster starting from `assets/poster_html_template.html` using CSS Flexbox/Grid and exact physical `pt` dimensions, then export print-ready PDF and high-resolution PNG via headless Chromium/Playwright.
2. **Programmatic `.pptx` Construction (`python-pptx` / `html2pptx`)**: Build editable PowerPoint poster slides directly with `python-pptx` (or convert compatible HTML layouts with `document-skills/pptx/scripts/html2pptx.js`), and export to PDF/PNG via LibreOffice for print and visual review.

## When to Use This Skill

Use this skill when:
- Creating research posters for conferences, symposia, or poster sessions in HTML/PDF or PowerPoint (`.pptx`) format
- Customizing `assets/poster_html_template.html` for A0, A1, or 36×48" layouts
- Building editable `.pptx` posters with `python-pptx` for collaborators who prefer PowerPoint
- Converting scientific papers into scannable, figure-driven conference posters
- Generating high-DPI PDF and PNG poster deliverables without requiring a TeX installation

---

## Visual Enhancement with Scientific Schematics

**Every research poster should prioritize visuals over dense prose.** Aim for 2–4 high-impact figures occupying 40–50% of the poster area.

Generate figures **before** assembling the HTML or `.pptx` layout:

```bash
# Methodology flowcharts, architecture diagrams, conceptual frameworks
run_python
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['POSTER FORMAT for 36x48. Simple 4-step workflow: Sample Prep -> Sequencing -> ML Model -> Clinical Biomarker. Large bold labels (48pt+), high contrast, white background.', '-o', 'figures/workflow.png'])

# Hero banners or illustrative scientific visuals
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['Clean scientific hero banner illustrating cellular imaging, modern flat aesthetic, dark navy and teal palette', '--output', 'figures/hero.png'])
```

**Prompt guidelines for poster figures**:
- Keep each diagram focused on one message (3–5 elements, minimal text)
- Request large, bold labels readable from 4–6 feet away
- Use colorblind-friendly, high-contrast palettes on a clean background
- Generate vector graphics (SVG/PDF) or ≥300 DPI PNGs at target print size

---

## Standard Poster Sizes & Dimensions

Use `1 inch = 72 pt` (`1 mm ≈ 2.83465 pt`) when configuring CSS body/page dimensions or `python-pptx` slide sizes:

| Format | Physical Size | CSS Dimensions (`pt`) | Orientation |
|---|---|---|---|
| **US Conference (36×48")** | 36 × 48 in (914 × 1219 mm) | `2592pt × 3456pt` | Portrait |
| **US Landscape (48×36")** | 48 × 36 in (1219 × 914 mm) | `3456pt × 2592pt` | Landscape |
| **A0 Portrait** | 841 × 1189 mm (33.1 × 46.8 in) | `2384pt × 3370pt` | Portrait |
| **A0 Landscape** | 1189 × 841 mm (46.8 × 33.1 in) | `3370pt × 2384pt` | Landscape |
| **A1 Portrait** | 594 × 841 mm (23.4 × 33.1 in) | `1684pt × 2384pt` | Portrait |
| **42×56"** | 42 × 56 in (1067 × 1422 mm) | `3024pt × 4032pt` | Portrait |
| **48×72" (half-scale in PPTX)** | 48 × 72 in (1219 × 1829 mm) | `3456pt × 5184pt` | Portrait |

> **PowerPoint 56-inch limit**: PowerPoint (`.pptx`) caps slide width and height at **56 inches (4032 pt)**. For posters larger than 56" (such as 48×72"), author at **50% scale** (`24×36"`, doubling font sizes relative to the target or instructing the print shop to print at 200% scale).

---

## Workflow 1: HTML/CSS Template + Headless Browser Export

### 1. Start from `assets/poster_html_template.html`

Copy `.claude/skills/pptx-posters/assets/poster_html_template.html` into your working directory and customize its sections:

- **`.header`**: Title banner (`108pt` title, `48pt` authors, `38pt` affiliations) plus an optional `.hero-image`.
- **`.main-content`**: 3-column Flexbox container (`display: flex; gap: 50pt; padding: 60pt 80pt;`). Each `.column` stacks `.block` cards with accented left borders.
- **`.key-finding`**: Highlight callout box for the single most important quantitative result.
- **`.placeholder`**: Reserved slots (e.g., `#chart1`) where SVG/Canvas charts or rendered PNGs can be injected.
- **`.footer`**: Abbreviated references, contact email, lab URL, and optional QR code.

### 2. Configure Exact Print Page Sizing in CSS

Add an `@page` rule matching `body` width and height so headless PDF export produces a single exact-size page without extra margins or page breaks:

```css
@page {
  size: 2592pt 3456pt; /* Match 36x48" body dimensions exactly */
  margin: 0;
}

@media print {
  html, body {
    width: 2592pt;
    height: 3456pt;
    margin: 0;
    padding: 0;
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
  }
}
```

Use web-safe fonts (`Arial, Helvetica, sans-serif` or `Georgia, serif`) or embed local `@font-face` fonts so text metrics stay identical during headless export.

### 3. Add QR Codes

Generate a crisp PNG or SVG QR code in Python and embed it via `<img src="figures/qr.png">`:

```python
import qrcode

img = qrcode.make("https://doi.org/10.1234/your-paper")
img.save("figures/qr.png")
```

### 4. Export PDF and PNG via Headless Browser

**Option A — Playwright (Python, recommended for deterministic sizing and backgrounds):**

```python
from pathlib import Path
from playwright.sync_api import sync_playwright

html_uri = Path("poster.html").resolve().as_uri()

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 3456, "height": 4608})
    page.goto(html_uri, wait_until="networkidle")
    page.pdf(
        path="poster.pdf",
        width="36in",
        height="48in",
        print_background=True,
        margin={"top": "0in", "right": "0in", "bottom": "0in", "left": "0in"},
    )
    page.screenshot(path="poster_preview.png", full_page=True)
    browser.close()
```

**Option B — Headless Chromium / Google Chrome CLI:**

```bash
# Export single-page print PDF (relies on @page size and print-color-adjust CSS)
google-chrome --headless --disable-gpu --no-pdf-header-footer \
  --print-to-pdf=poster.pdf poster.html

# Export high-resolution PNG preview
google-chrome --headless --disable-gpu --window-size=3456,4608 \
  --screenshot=poster_preview.png poster.html
```

---

## Workflow 2: Native `.pptx` Poster Creation with `python-pptx`

Use `python-pptx` when collaborators need an editable PowerPoint file, or when assembling vector shapes, native PowerPoint tables, and embedded charts directly into a `.pptx` slide.

### 1. Create a Blank Single-Slide Poster

```python
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches, Pt

prs = Presentation()
prs.slide_width = Inches(36)   # 36x48" portrait (under 56" PPTX max)
prs.slide_height = Inches(48)

blank_layout = prs.slide_layouts[6]
slide = prs.slides.add_slide(blank_layout)

# Light canvas background
bg = slide.background.fill
bg.solid()
bg.fore_color.rgb = RGBColor(0xF7, 0xFA, 0xFC)

# Header banner
header = slide.shapes.add_shape(
    MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(36), Inches(5.8)
)
header.fill.solid()
header.fill.fore_color.rgb = RGBColor(0x1A, 0x36, 0x5D)
header.line.fill.background()

tf = header.text_frame
tf.word_wrap = True
tf.margin_left = Inches(1.1)
tf.margin_right = Inches(1.1)
tf.margin_top = Inches(0.8)

p_title = tf.paragraphs[0]
p_title.text = "Your Research Title: Concise and Descriptive"
p_title.font.name = "Arial"
p_title.font.size = Pt(96)
p_title.font.bold = True
p_title.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)

p_authors = tf.add_paragraph()
p_authors.text = "Author One¹, Author Two², Author Three¹  |  ¹University · ²Institute"
p_authors.font.name = "Arial"
p_authors.font.size = Pt(40)
p_authors.font.color.rgb = RGBColor(0xE2, 0xE8, 0xF0)

# Helper to add a content card
def add_card(left_in, top_in, width_in, height_in, title, bullets, accent_rgb):
    card = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE,
        Inches(left_in), Inches(top_in), Inches(width_in), Inches(height_in)
    )
    card.adjustments[0] = 0.02
    card.fill.solid()
    card.fill.fore_color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
    card.line.color.rgb = accent_rgb
    card.line.width = Pt(4)

    box = card.text_frame
    box.word_wrap = True
    box.margin_left = box.margin_right = Inches(0.6)
    box.margin_top = box.margin_bottom = Inches(0.5)

    h = box.paragraphs[0]
    h.text = title
    h.font.name = "Arial"
    h.font.size = Pt(52)
    h.font.bold = True
    h.font.color.rgb = RGBColor(0x1A, 0x36, 0x5D)

    for item in bullets:
        bp = box.add_paragraph()
        bp.text = f"• {item}"
        bp.font.name = "Arial"
        bp.font.size = Pt(32)
        bp.font.color.rgb = RGBColor(0x2D, 0x37, 0x48)
        bp.space_before = Pt(14)

add_card(
    1.1, 6.6, 10.8, 12.0,
    "Introduction",
    ["Background context in 1-2 lines", "Research gap addressed", "Primary objective"],
    RGBColor(0x31, 0x82, 0xCE),
)

# Embed a high-resolution figure
slide.shapes.add_picture("figures/workflow.png", Inches(1.4), Inches(19.5), width=Inches(10.2))

prs.save("poster.pptx")
```

### 2. Convert `.pptx` to PDF and PNG for Inspection

```bash
soffice --headless --convert-to pdf poster.pptx
pdftoppm -png -r 150 poster.pdf poster_preview
```

### 3. Converting HTML Layouts to `.pptx` (`html2pptx`)

If you want an editable `.pptx` derived from HTML/CSS, follow the constraints in `.claude/skills/document-skills/pptx/html2pptx.md` and use `.claude/skills/document-skills/pptx/scripts/html2pptx.js`:
- Place all visible text inside `<p>`, `<h1>`–`<h6>`, `<ul>`, or `<ol>` (bare text inside `<div>`/`<span>` is ignored by `html2pptx.js`).
- Use `<ul>`/`<ol>` rather than manual bullet characters.
- Stick to web-safe fonts (`Arial`, `Helvetica`, `Georgia`, `Verdana`).
- Keep dimensions within PowerPoint's 56-inch slide maximum.

---

## Design Principles & Layout Guidelines

For detailed guidance, see `references/poster_layout_design.md`, `references/poster_design_principles.md`, and `references/poster_content_guide.md`.

### Typography Scale
- **Title**: 72–120 pt (bold, legible from 10+ feet)
- **Authors / Affiliations**: 36–48 pt
- **Section Headers**: 48–72 pt (bold, high contrast)
- **Body & Bullet Text**: 24–36 pt minimum (legible from 4–6 feet)
- **Captions, References & Footer**: 18–24 pt

### Layout & Content Rules
- **Word budget**: 300–800 words total; prefer short bullets and bold lead-ins over paragraphs.
- **Visual balance**: 40–50% figures/charts, 30–40% active whitespace, 15–25% concise text.
- **Reading flow**: 3-column or 4-column top-to-bottom / left-to-right flow; place the headline finding in a prominent callout box.
- **Accessibility**: Maintain ≥4.5:1 text-to-background contrast (WCAG AA) and use colorblind-safe palettes (avoid red-green-only distinctions; pair color with labels or shapes).

---

## Quality Control & Print Verification

Follow `assets/poster_quality_checklist.md` before finalizing:

```bash
# 1. Verify exact single-page PDF dimensions
pdfinfo poster.pdf | grep -E "Pages|Page size"
# Expected for 36x48": Pages: 1, Page size: 2592 x 3456 pts
# Expected for A0:     Pages: 1, Page size: 2384 x 3370 pts

# 2. Verify all fonts are embedded
pdffonts poster.pdf

# 3. Verify embedded image dimensions / DPI
pdfimages -list poster.pdf
```

**Pre-print checklist**:
- [ ] Single-page PDF matches conference dimensions and orientation with zero unintended margins or clipped edges
- [ ] All fonts embedded (`emb = yes` in `pdffonts`) and special/Greek symbols render properly
- [ ] Raster figures are ≥300 DPI at print size (or vector SVG/PDF)
- [ ] Viewed at 100% zoom and at 25% reduced scale (simulating 8–12 ft viewing distance)
- [ ] QR codes tested and scannable; no placeholder text or broken `<img>` paths remain

---

## Common Pitfalls to Avoid

- **Text overflow / clipping in fixed-height HTML containers**: Always render `poster_preview.png` and inspect every card for clipped bullets or overlapping images before delivery.
- **Missing CSS background colors in PDF export**: Ensure `print_background=True` in Playwright or `print-color-adjust: exact;` in CSS so colored headers and cards are not stripped to white.
- **Exceeding PowerPoint's 56-inch limit**: Scale large posters (e.g., 48×72") by 50% in `.pptx` and verify final print scaling with the printer.
- **Small fonts or dense paragraphs**: Never drop body text below 24 pt on a full-size poster; cut prose rather than shrinking fonts.
- **Relative asset path errors**: Keep `figures/` paths relative to `poster.html` (or resolve via `file://` URI) so headless browser exports load all images cleanly.

---

## Assets and References

- `assets/poster_html_template.html` — Ready-to-customize 36×48" HTML/CSS 3-column poster template
- `assets/poster_quality_checklist.md` — Pre-print and digital delivery quality checklist (links to canonical `_shared/posters/assets/poster_quality_checklist.md`)
- `references/poster_layout_design.md` — Grid systems, column proportions, and visual flow
- `references/poster_design_principles.md` — Typography, color theory, contrast, and accessibility
- `references/poster_content_guide.md` — Section structure, word budgets, and scientific storytelling