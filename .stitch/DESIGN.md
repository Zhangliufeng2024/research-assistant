# Design System: Research Assistant Studio

## 1. Visual Theme & Atmosphere
A modern, architectural research studio aesthetic — crisp, editorial, and quietly confident. Inspired by Nordic industrial design and contemporary precision publishing tools, the interface balances **Daily App Balanced (Density 5)** clarity with **Fluid Spring (Motion 6)** responsiveness. Surfaces are layered through subtle tonal shifts and razor-thin hairline borders rather than heavy drop shadows. Both Light (Cool Alabaster) and Dark (Obsidian Slate) modes share a single calibrated **Mineral Teal** accent, eliminating visual clutter so deep reading, academic writing, and multi-agent task orchestration feel calm and effortless.

## 2. Color Palette & Roles

### Light Mode (Alabaster & Mineral Slate)
- **Canvas Alabaster** (`#F7F8FA`) — Primary workspace background surface
- **Rail Mist** (`#EEF0F4`) — Left navigation rail and recessed panel background
- **Pure Paper** (`#FFFFFF`) — Elevated cards, floating composer dock, modals, and popovers
- **Soft Mineral** (`#F1F3F6`) — Secondary surface fills, hover states, and inline code wells
- **Whisper Hairline** (`#E2E6ED`) — 1px structural dividers and subtle card borders
- **Obsidian Ink** (`#111318`) — Primary headings and body text (off-black, never pure black)
- **Graphite Slate** (`#4B5563`) — Secondary body text, descriptions, and navigation labels
- **Cool Steel** (`#64748B`) — Tertiary metadata, timestamps, and hints (WCAG AA compliant)
- **Mineral Teal** (`#0F766E`) — Singular primary accent for CTAs, active navigation, and focus rings
- **Deep Teal Hover** (`#115E59`) — Hover and active pressed state for primary accent buttons
- **Mineral Wash** (`#E6F4F1`) — Soft tinted background for active pills, user bubbles, and badges
- **Forest Emerald** (`#15803D`) — Positive status, passed quality gates, completed tasks
- **Amber Ochre** (`#B45309`) — Running status, warnings, and pending approval highlights
- **Crimson Rose** (`#BE123C`) — Destructive actions, errors, and failed gate alerts

### Dark Mode (Obsidian Zinc)
- **Obsidian Rail** (`#0E1014`) — Left navigation rail background
- **Obsidian Canvas** (`#14171D`) — Primary workspace background surface
- **Slate Surface** (`#1B1F27`) — Elevated cards, composer dock, and overlays
- **Elevated Slate** (`#242934`) — Hover surfaces, secondary fills, and input wells
- **Hairline Slate** (`#2C3240`) — 1px structural borders and dividers
- **Alabaster Ink** (`#F1F4F9`) — Primary text and headings
- **Silver Mist** (`#A8B2C2`) — Secondary text and labels
- **Muted Slate** (`#8893A6`) — Metadata, timestamps, and tertiary labels
- **Luminous Mineral Teal** (`#2DD4BF`) — Singular accent for CTAs and active states (on-accent ink `#091C1B`)
- **Deep Teal Wash** (`#132E2D`) — Tinted fill for active pills and user message bubbles

## 3. Typography Rules
- **Display & UI Sans:** `Plus Jakarta Sans` (with `"PingFang SC"`, `"Microsoft YaHei"` CJK pairing) — Tight tracking (`-0.025em`) on headings, weight-driven hierarchy (`500`/`600`/`700`), crisp geometric proportions.
- **Body Reading:** `15px` with relaxed `1.75` line-height for Markdown research outputs and conversation bubbles, constrained to `65ch`–`72ch` optimal reading width.
- **Monospace:** `JetBrains Mono` — Used for code blocks, file paths, token counts, cost figures, timestamps, and keyboard shortcuts (`Ctrl K`). All numeric metrics use `tabular-nums`.
- **Banned:** `Inter`, generic system serif fonts (`Times New Roman`, `Georgia`).

## 4. Component Stylings
- **Navigation Rail (`64px`):** Vertical architectural strip with a refined Mineral Teal geometric compass-star emblem at top, rounded `12px` active pill indicators with crisp 1.75px stroke SVG icons, and a clean bottom utility cluster (Search, Notifications with subtle badge, Theme Toggle, Settings).
- **Sticky Headers & Group Tabs:** `52px` frosted glass bars (`bg-canvas/85 backdrop-blur-md`) with 1px Whisper Hairline bottom border, pill-style active tabs, and a sleek right-aligned `Ctrl K` search trigger.
- **Floating Composer Dock:** Generously rounded (`20px`) Pure Paper container with subtle diffused shadow and Whisper Hairline border that transitions to a crisp Mineral Teal focus ring. Clean monochrome SVG action buttons (Prompt Enhance, Attach File, Solid Teal Send button). Zero emojis.
- **Cards & Panels:** Rounded `16px` (`1rem`) surfaces with tinted whisper elevation (`0 1px 2px rgb(15 23 42 / 0.04), 0 8px 24px -6px rgb(15 23 42 / 0.06)`). Hover state lifts border to `accent/35` with smooth transition. High-density lists use crisp 1px dividers rather than nested cards.
- **Buttons:** Flat, tactile (`active:scale-[0.98]`), zero neon outer glows. Primary uses solid Mineral Teal with high-contrast text; secondary uses Pure Paper with Whisper Hairline border; ghost uses Soft Mineral hover fill.
- **Empty & Loading States:** Editorial welcome hero with asymmetric or composed suggestion cards (with subtle arrow affordances) and layout-matched skeletal shimmer loaders.

## 5. Layout Principles
- **3-Surface Architecture:** Persistent Chat Workbench (default home), Task Pipeline Monitor, and Unified Knowledge Library.
- **Grid-First Structure:** CSS Grid for overview action cards, metric tiles, and approval grids; contained max-width (`72rem` for dashboards, `48rem` for reading streams).
- **Responsive Collapse:** Multi-column layouts collapse cleanly to single-column below `768px`, with slide-over drawers for session lists and file inspectors.

## 6. Motion & Interaction
- **Spring Physics:** Crisp tactile transitions (`stiffness: 320, damping: 28`) for interactive controls and gentle springs (`stiffness: 180, damping: 24`) for drawers, popovers, and modals.
- **GPU-Only Properties:** Animate exclusively `transform` and `opacity`. Full compliance with `prefers-reduced-motion`.

## 7. Anti-Patterns (Banned)
- No emojis anywhere in UI chrome (replace all folder, lightning, lightbulb, paperclip emojis with crisp SVG icons).
- No `Inter` font.
- No pure black (`#000000`).
- No AI purple/blue neon gradients or outer glow shadows.
- No fabricated metrics or filler UI copy.
