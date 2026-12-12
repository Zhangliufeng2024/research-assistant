# Scientific Schematics - AI Diagram Generation

**Generate any scientific diagram by describing it in natural language.**

This skill creates publication-quality diagrams automatically using `IMAGE_MODEL` (default: `gpt-image-1`) with automated quality review via `IMAGE_REVIEW_MODEL` (default: `gpt-4o-mini`) — no coding, no templates, no manual drawing required.

## Quick Start

### Generate Any Diagram

```bash
# Set your image generation API key
export IMAGE_API_KEY='your_api_key_here'
# Optional:
export IMAGE_BASE_URL='https://api.openai.com/v1'
export IMAGE_MODEL='gpt-image-1'
export IMAGE_REVIEW_MODEL='gpt-4o-mini'

# Generate any scientific diagram
run_python
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['CONSORT participant flow diagram', '-o', 'figures/consort.png'])

# Neural network architecture
run_python
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['Transformer encoder-decoder architecture', '-o', 'figures/transformer.png'])

# Biological pathway
run_python
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['MAPK signaling pathway', '-o', 'figures/pathway.png'])
```

### What You Get

- **Up to two iterations** (`v1`, `v2`) with smart early stopping when quality threshold is met
- **Automatic quality review** after each iteration via `IMAGE_REVIEW_MODEL`
- **Detailed review log** with scores and critiques (JSON format)
- **Publication-ready images** following scientific standards

## Features

### Smart Iterative Refinement Process

1. **Generation 1**: Create initial diagram from your description using `IMAGE_MODEL`
2. **Review 1**: `IMAGE_REVIEW_MODEL` evaluates clarity, labels, accuracy, and accessibility against the document-type threshold
3. **Early Stop or Refine**: Stop immediately if score >= threshold; otherwise refine prompt and run **Generation 2** + **Review 2**

### Automatic Quality Standards

All diagrams automatically follow:
- Clean white/light background
- High contrast for readability
- Clear labels (minimum 10pt font)
- Professional typography
- Colorblind-friendly colors
- Proper spacing between elements
- Scale bars, legends, axes where appropriate
- **No figure numbers** - diagrams do not include "Figure 1:" or similar labels (added by document/LaTeX)

## Configuration

### Environment Variables

```bash
# Set environment variable
export IMAGE_API_KEY='your_api_key_here'

# Optional overrides
export IMAGE_BASE_URL='https://api.openai.com/v1'
export IMAGE_MODEL='gpt-image-1'
export IMAGE_REVIEW_MODEL='gpt-4o-mini'

# Or add to .env file
echo "IMAGE_API_KEY=your_api_key_here" >> .env

# Install Python dependencies (if not already installed)
pip install requests
```

## Usage Examples

### Example 1: CONSORT Flowchart

```bash
run_python
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['CONSORT participant flow diagram for RCT. Assessed for eligibility (n=500). Excluded (n=150): age<18 (n=80), declined (n=50), other (n=20). Randomized (n=350) into Treatment (n=175) and Control (n=175). Lost to follow-up: 15 and 10 respectively. Final analysis: 160 and 165.', '-o', 'figures/consort.png'])
```

**Output:**
- `figures/consort_v1.png` - Initial generation
- `figures/consort_v2.png` - Refined version (if iteration 1 is below threshold)
- `figures/consort.png` - Copy of final version
- `figures/consort_review_log.json` - Detailed review log

### Example 2: Neural Network Architecture

```bash
run_python
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['Transformer architecture with encoder on left (input embedding, positional encoding, multi-head attention, feed-forward) and decoder on right (masked attention, cross-attention, feed-forward). Show cross-attention connection from encoder to decoder.', '-o', 'figures/transformer.png', '--iterations', '2'])
```

### Example 3: Biological Pathway

```bash
run_python
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['MAPK signaling pathway: EGFR receptor -> RAS -> RAF -> MEK -> ERK -> nucleus. Label each step with phosphorylation. Use different colors for each kinase.', '-o', 'figures/mapk.png'])
```

### Example 4: System Architecture

```bash
run_python
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['IoT system block diagram: sensors (bottom) -> microcontroller -> WiFi module and display (middle) -> cloud server -> mobile app (top). Label all connections with protocols.', '-o', 'figures/iot_system.png'])
```

## Command-Line Options

```bash
run_python
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['description', '-o', 'output.png', '--doc-type', 'journal', '--iterations', '2'])

Options:
  --doc-type TYPE         Document type for quality threshold (journal, conference, poster, presentation, report, grant, thesis, preprint, default)
  --iterations N          Maximum AI refinement iterations (default: 2, max: 2)
  --api-key KEY           Image API key (or use IMAGE_API_KEY env var)
  -v, --verbose           Verbose output
  -h, --help              Show help message
```

## Python API

```python
from scripts.generate_schematic_ai import ScientificSchematicGenerator

# Initialize
generator = ScientificSchematicGenerator(
    api_key="your_image_api_key",
    verbose=True
)

# Generate with iterative refinement
results = generator.generate_iterative(
    user_prompt="CONSORT flowchart",
    output_path="figures/consort.png",
    iterations=2
)

# Access results
print(f"Final score: {results['final_score']}/10")
print(f"Final image: {results['final_image']}")

# Review iterations
for iteration in results['iterations']:
    print(f"Iteration {iteration['iteration']}: {iteration['score']}/10")
    print(f"Critique: {iteration['critique']}")
```

## Prompt Engineering Tips

### Be Specific About Layout
- Good: "Flowchart with vertical flow, top to bottom"
- Good: "Architecture diagram with encoder on left, decoder on right"
- Avoid: "Make a diagram" (too vague)

### Include Quantitative Details
- Good: "Neural network: input (784), hidden (128), output (10)"
- Good: "Flowchart: n=500 screened, n=150 excluded, n=350 randomized"
- Avoid: "Some numbers" (not specific)

### Specify Visual Style
- Good: "Minimalist block diagram with clean lines"
- Good: "Detailed biological pathway with protein structures"
- Good: "Technical schematic with engineering notation"

### Request Specific Labels
- Good: "Label all arrows with activation/inhibition"
- Good: "Include layer dimensions in each box"
- Good: "Show time progression with timestamps"

### Mention Color Requirements
- Good: "Use colorblind-friendly colors"
- Good: "Grayscale-compatible design"
- Good: "Color-code by function: blue=input, green=processing, red=output"

## Review Log Format

Each generation produces a JSON review log:

```json
{
  "user_prompt": "CONSORT participant flow diagram...",
  "doc_type": "journal",
  "quality_threshold": 8.5,
  "iterations": [
    {
      "iteration": 1,
      "image_path": "figures/consort_v1.png",
      "prompt": "Full generation prompt...",
      "critique": "SCORE: 7.5\nISSUES: font too small...",
      "score": 7.5,
      "needs_improvement": true,
      "success": true
    },
    {
      "iteration": 2,
      "image_path": "figures/consort_v2.png",
      "score": 8.8,
      "needs_improvement": false,
      "critique": "SCORE: 8.8\nVERDICT: ACCEPTABLE"
    }
  ],
  "final_image": "figures/consort_v2.png",
  "final_score": 8.8,
  "success": true
}
```

## Why Use AI Schematic Generation

- **Fast**: Results in minutes
- **Easy**: Natural language descriptions (no coding)
- **Quality**: Automatic review and refinement
- **Universal**: Works for all diagram types
- **Publication-ready**: Follows unified visual style and Okabe-Ito colorblind-safe palette

## Troubleshooting

### API Key Issues

```bash
# Check if key is set
echo $IMAGE_API_KEY

# Set temporarily
export IMAGE_API_KEY='your_key'

# Set permanently (add to ~/.bashrc or ~/.zshrc)
echo 'export IMAGE_API_KEY="your_key"' >> ~/.bashrc
```

### Generation Fails

```bash
# Use verbose mode to see detailed errors
run_python
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['diagram', '-o', 'out.png', '-v'])
```

### Low Quality Scores

If iterations consistently score below 7/10:
1. Make your prompt more specific
2. Include more details about layout and labels
3. Specify visual requirements explicitly
4. Use `--iterations 2`

## Testing

Run verification tests:

```bash
run_python
run_script(f"{WS}/.claude/skills/scientific-schematics/test_ai_generation.py", [])
```

This tests:
- File structure
- Module imports
- Class initialization
- Error handling (`IMAGE_API_KEY`)
- Prompt engineering
- Wrapper script

## License

Part of the research-assistant package. See main repository for license information.
