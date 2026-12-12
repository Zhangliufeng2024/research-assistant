---
name: generate-image
description: Generate or edit images using AI models (gpt imagine, FLUX, Gemini). Use for general-purpose image generation including photos, illustrations, artwork, visual assets, concept art, and any image that isn't a technical diagram or schematic. For flowcharts, circuits, pathways, and technical diagrams, use the scientific-schematics skill instead.
allowed-tools: [Read, Write, Edit, Bash]
---

# Generate Image

Generate and edit high-quality images using LLM API's image generation models including FLUX.2 Pro and Gemini 3 Pro.

## When to Use This Skill

**Use generate-image for:**
- Photos and photorealistic images
- Artistic illustrations and artwork
- Concept art and visual concepts
- Visual assets for presentations or documents
- Image editing and modifications
- Any general-purpose image generation needs

**Use scientific-schematics instead for:**
- Flowcharts and process diagrams
- Circuit diagrams and electrical schematics
- Biological pathways and signaling cascades
- System architecture diagrams
- CONSORT diagrams and methodology flowcharts
- Any technical/schematic diagrams

## Style Reference (MANDATORY)

All images for scientific documents MUST follow the **Unified Visual Style Guide** at `figure-generation/references/unified_visual_style.md`. Before generating any image, read that file and include its "AI-Generated Diagrams" directives in your prompt to ensure visual consistency with all other figures in the project.

## Quick Start

Use `scripts/generate_image.py` via `run_script()` (recommended: run `--check` first to verify config and gateway reachability):

```python
# 1. Preflight diagnostics (checks IMAGE_* config, routing, and /models)
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ["--check"])

# 2. Generate a new image (scientific style by default; use --style art or --no-scientific for artwork)
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ["A beautiful sunset over mountains", "--aspect", "9:16", "--style", "art"])

# 3. Edit an existing image (uses chat/completions multimodal input)
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ["Make the sky purple", "--input", "photo.jpg", "--endpoint", "chat"])
```

This generates/edits an image and saves it as `generated_image.png` in the current directory.

## API Key & Gateway Setup

**CRITICAL**: The script uses `IMAGE_*` environment variables (fully decoupled from the writing model's `LLM_*` variables):

- `IMAGE_API_KEY`: API key (auto-defaults to `"magpie"` when `IMAGE_BASE_URL` points to a loopback address such as `http://127.0.0.1:3425` or `localhost`)
- `IMAGE_BASE_URL`: Base URL for OpenAI-compatible or local gateway endpoints (automatically appends `/v1` on loopback URLs when no path is given)
- `IMAGE_MODEL`: Model ID (default: `gpt-image-1`)
- `IMAGE_API_STYLE`: Optional explicit endpoint routing override (`auto` | `images` | `chat` | `nvidia`)

Endpoint routing rules (`--endpoint` or `IMAGE_API_STYLE`):
1. `IMAGE_API_KEY` starting with `nvapi-` → NVIDIA NIM (`/v1/genai/...`)
2. Model leaf matching `/images/generations` prefixes (`gpt-image`, `dall-e`, `hunyuan-image`, `qwen-image`, `imagen`, `flux`, `sdxl`, `stable-diffusion`, `seedream`, `wanx`, `cogview`, `kolors`, `recraft`, `ideogram`; excluding `gemini*`) → `/images/generations`
3. Otherwise → OpenAI-compatible `/chat/completions`

## Model Selection

**Default model**: `gpt-image-1` (routes to `/images/generations`).

Commonly used models:
- `gpt-image-1` / `dall-e-3` — OpenAI Images API (`/images/generations`)
- `workbuddy/hunyuan-image-alpha` / `qwen-image` / `flux` — Drawer models via `/images/generations`
- `google/gemini-3-pro-image-preview` — Multimodal `/chat/completions` (supports generation + `--input` editing)
- `black-forest-labs/flux.1-dev` (with `nvapi-...` key) — NVIDIA NIM

## Common Usage Patterns

### Basic generation
```bash
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['Your prompt here'])
```

### Specify model
```bash
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['A cat in space', '--model', 'black-forest-labs/flux.2-pro'])
```

### Custom output path
```bash
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['Abstract art', '--output', 'artwork.png'])
```

### Edit an existing image
```bash
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['Make the background blue', '--input', 'photo.jpg'])
```

### Edit with a specific model
```bash
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['Add sunglasses to the person', '--input', 'portrait.png', '--model', 'black-forest-labs/flux.2-pro'])
```

### Edit with custom output
```bash
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['Remove the text from the image', '--input', 'screenshot.png', '--output', 'cleaned.png'])
```

### Multiple images
Run the script multiple times with different prompts or output paths:
```bash
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['Image 1 description', '--output', 'image1.png'])
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['Image 2 description', '--output', 'image2.png'])
```

## Script Parameters

- `prompt` (required unless `--check`): Text description of the image to generate, or editing instructions
- `--check`: Run preflight diagnostics (`IMAGE_*` config, routing decision, transport, and `/models` reachability) and exit
- `--input` or `-i`: Input image path for editing (enables edit mode)
- `--model` or `-m`: Image model ID (default: `gpt-image-1` or `IMAGE_MODEL`)
- `--output` or `-o`: Output file path (default: `generated_image.png`)
- `--endpoint`: Override endpoint routing (`auto`, `images`, `chat`, `nvidia`)
- `--aspect`: Aspect ratio preset (`1:1`, `16:9`, `9:16`, `4:3`, `3:4`, `3:2`, `2:3`) mapped to standard dimensions
- `--width` / `--height`: Explicit pixel dimensions (used by `/images/generations` and NVIDIA NIM; ignored by `/chat/completions`)
- `--style`: Prompt style preset (`sci`, `art`, `none`)
- `--no-scientific`: Legacy alias to disable the scientific style suffix
- `--timeout`: HTTP timeout in seconds (default: `120`)
- `--retries`: Max retry attempts on 429/5xx/timeout (default: `3`)
- `--api-key`: Override `IMAGE_API_KEY`
- `--base-url`: Override `IMAGE_BASE_URL`

## Example Use Cases

### For Scientific Documents
```bash
# Generate a conceptual illustration for a paper
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['Microscopic view of cancer cells being attacked by immunotherapy agents, scientific illustration style', '--output', 'figures/immunotherapy_concept.png'])

# Create a visual for a presentation
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['DNA double helix structure with highlighted mutation site, modern scientific visualization', '--output', 'slides/dna_mutation.png'])
```

### For Presentations and Posters
```bash
# Title slide background
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['Abstract blue and white background with subtle molecular patterns, professional presentation style', '--output', 'slides/background.png'])

# Poster hero image
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['Laboratory setting with modern equipment, photorealistic, well-lit', '--output', 'poster/hero.png'])
```

### For General Visual Content
```bash
# Website or documentation images
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['Professional team collaboration around a digital whiteboard, modern office', '--output', 'docs/team_collaboration.png'])

# Marketing materials
run_python
run_script(f"{WS}/.claude/skills/generate-image/scripts/generate_image.py", ['Futuristic AI brain concept with glowing neural networks', '--output', 'marketing/ai_concept.png'])
```

## Error Handling

The script provides clear error messages for:
- Missing API key (with setup instructions)
- API errors (with status codes)
- Unexpected response formats
- Missing dependencies (requests library)

If the script fails, read the error message and address the issue before retrying.

## Critical Prompt Requirements

**IMPORTANT: No Meta Instructions in Output**

When generating prompts for the AI image generation models, ensure the generated image does NOT contain any visible text showing:
- The prompt or instructions that were given to generate it
- System instructions or AI-related metadata
- Any "meta" text describing how the image was created
- Watermarks or labels indicating AI generation
- Layout descriptions (e.g., "left panel", "right panel", "center panel")
- Font specifications or typography instructions
- Color scheme descriptions or palette information

The image should only contain the requested visual content. Always include this instruction in your prompts: "Do not include any text showing the prompt, instructions, layout descriptions, font/color specifications, or metadata in the generated image."

## Notes

- `/images/generations` requests send `return_base64: true`, prefer `data[0].b64_json`, and automatically fall back to downloading `data[0].url` with retries and magic-byte validation (PNG/JPEG/GIF/WebP)
- HTTP requests use `requests` when installed and automatically fall back to stdlib `urllib.request` in minimal/frozen environments
- The script supports both `images` and `content` response formats on `/chat/completions`, and automatically retries once without `modalities` if a backend rejects that parameter with HTTP 400
- For image editing, the input image is encoded as base64 and sent to the model (PNG, JPEG, GIF, WebP)

## Image Editing Tips

- Be specific about what changes you want (e.g., "change the sky to sunset colors" vs "edit the sky")
- Reference specific elements in the image when possible
- For best results, use clear and detailed editing instructions
- Both Gemini 3 Pro and FLUX.2 Pro support image editing through LLM API

## Integration with Other Skills

- **scientific-schematics**: Use for technical diagrams, flowcharts, circuits, pathways
- **generate-image**: Use for photos, illustrations, artwork, visual concepts
- **scientific-slides**: Combine with generate-image for visually rich presentations
- **latex-posters**: Use generate-image for poster visuals and hero images