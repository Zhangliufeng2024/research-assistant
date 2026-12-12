# Scientific Schematics - Quick Reference

**How it works:** Describe your diagram -> `IMAGE_MODEL` (default `gpt-image-1`) generates it and `IMAGE_REVIEW_MODEL` (default `gpt-4o-mini`) reviews it automatically.

## Setup (One-Time)

```bash
export IMAGE_API_KEY='your_api_key_here'
# Optional overrides:
export IMAGE_BASE_URL='https://api.openai.com/v1'
export IMAGE_MODEL='gpt-image-1'
export IMAGE_REVIEW_MODEL='gpt-4o-mini'
```

## Basic Usage

```python
# Describe your diagram; the AI pipeline generates and reviews it
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['your diagram description', '-o', 'output.png'])

# Automatic:
# - Smart iterative refinement (up to 2 rounds)
# - Quality review against document-type threshold
# - Publication-ready output
```

## Common Examples

### CONSORT Flowchart
```python
# CONSORT participant flow diagram
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['CONSORT flow: screened n=500, excluded n=150, randomized n=350', '-o', 'consort.png'])
```

### Neural Network
```python
# Transformer architecture diagram
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['Transformer architecture with encoder and decoder stacks', '-o', 'transformer.png'])
```

### Biological Pathway
```python
# MAPK signaling cascade
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['MAPK pathway: EGFR -> RAS -> RAF -> MEK -> ERK', '-o', 'mapk.png'])
```

### Circuit Diagram
```python
# Op-amp circuit schematic
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['Op-amp circuit with 1kΩ resistor and 10µF capacitor', '-o', 'circuit.png'])
```

## Command Options

| Option | Description | Example |
|--------|-------------|---------|
| `-o, --output` | Output file path | `-o figures/diagram.png` |
| `--doc-type TYPE` | Quality threshold preset | `--doc-type journal` |
| `--iterations N` | Max refinement iterations (1-2) | `--iterations 2` |
| `-v, --verbose` | Show detailed output | `-v` |
| `--api-key KEY` | Provide `IMAGE_API_KEY` | `--api-key your_key` |

## Prompt Tips

### Good Prompts (Specific)
- "CONSORT flowchart with screening (n=500), exclusion (n=150), randomization (n=350)"
- "Transformer architecture: encoder on left with 6 layers, decoder on right, cross-attention connections"
- "MAPK signaling: receptor -> RAS -> RAF -> MEK -> ERK -> nucleus, label each phosphorylation"

### Avoid (Too Vague)
- "Make a flowchart"
- "Neural network"
- "Pathway diagram"

## Output Files

For input `diagram.png`, you get:
- `diagram_v1.png` - First iteration
- `diagram_v2.png` - Second iteration (if needed)
- `diagram.png` - Copy of final image
- `diagram_review_log.json` - Quality scores and critiques

## Python API

```python
from scripts.generate_schematic_ai import ScientificSchematicGenerator

# Initialize
gen = ScientificSchematicGenerator(api_key="your_image_api_key")

# Generate
results = gen.generate_iterative(
    user_prompt="diagram description",
    output_path="output.png",
    iterations=2
)

# Check quality
print(f"Score: {results['final_score']}/10")
```

## Troubleshooting

### API Key Not Found
```bash
echo $IMAGE_API_KEY
export IMAGE_API_KEY='your_key'
```

### Low Quality Score
- Make prompt more specific
- Include layout details (left-to-right, top-to-bottom)
- Specify label requirements
- Use `--iterations 2`

## Testing

```python
# Verify installation (should show "6/6 tests passed")
run_script(f"{WS}/.claude/skills/scientific-schematics/test_ai_generation.py", [])
```

## Key Benefits

- No coding required
- No templates needed
- No manual drawing
- Automatic quality review (`IMAGE_REVIEW_MODEL`)
- Publication-ready output
- Works for any diagram type
- No figure numbers included (added separately in document/LaTeX)

## Getting Help

```python
# Show help
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['--help'])

# Verbose mode for debugging
run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ['diagram', '-o', 'out.png', '-v'])
```

## Quick Start Checklist

- [ ] Set `IMAGE_API_KEY` environment variable
- [ ] Run `run_script(f"{WS}/.claude/skills/scientific-schematics/test_ai_generation.py", [])` (should pass 6/6)
- [ ] Try: `run_script(f"{WS}/.claude/skills/scientific-schematics/scripts/generate_schematic.py", ["test diagram", "-o", "test.png"])`
- [ ] Review output files (`test_v1.png`, `test_v2.png`, `test_review_log.json`)
- [ ] Read `SKILL.md` for detailed documentation
- [ ] Check `README.md` for examples
