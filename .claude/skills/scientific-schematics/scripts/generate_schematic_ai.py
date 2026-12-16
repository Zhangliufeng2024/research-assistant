#!/usr/bin/env python3
"""
AI-powered scientific schematic generation with smart iterative refinement.

This script uses a smart iterative refinement approach:
1. Generate initial image with IMAGE_MODEL (default: gpt-image-1)
2. AI quality review using IMAGE_REVIEW_MODEL (default: gpt-4o-mini) for scientific critique
3. Only regenerate if quality is below threshold for document type
4. Repeat until quality meets standards (max 2 iterations)

Requirements:
    - IMAGE_API_KEY environment variable
    - requests library (falls back to urllib in minimal environments)

Usage:
    python generate_schematic_ai.py "Create a flowchart showing CONSORT participant flow" -o flowchart.png
    python generate_schematic_ai.py "Neural network architecture diagram" -o architecture.png --iterations 2
    python generate_schematic_ai.py "Simple block diagram" -o diagram.png --doc-type poster
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

# Try to load .env file from multiple potential locations
_SHARED_DIR = Path(__file__).resolve().parents[2] / "_shared"
if str(_SHARED_DIR) not in sys.path:
    sys.path.insert(0, str(_SHARED_DIR))
from image_gen import configure_utf8_stdio  # noqa: E402
from image_gen import (  # noqa: E402
    extract_image_from_chat_response as _shared_extract_image,
)
from image_gen import format_api_error as _shared_format_api_error  # noqa: E402
from image_gen import http_request as _shared_http_request  # noqa: E402
from image_gen import (  # noqa: E402
    is_images_api_model as _shared_is_images_api_model,
)
from image_gen import (  # noqa: E402
    is_loopback_url as _shared_is_loopback_url,
)
from image_gen import (  # noqa: E402
    load_image_as_base64 as _shared_load_image_b64,
)
from image_gen import (  # noqa: E402
    load_style_directives as _shared_load_style_directives,
)
from image_gen import (  # noqa: E402
    normalize_openai_base as _shared_normalize_openai_base,
)
from image_gen import (  # noqa: E402
    request_chat_completions as _shared_request_chat_completions,
)
from image_gen import (  # noqa: E402
    request_images_api as _shared_request_images_api,
)
from image_gen import (  # noqa: E402
    resolve_endpoint_style as _shared_resolve_endpoint_style,
)
from image_gen import throttle_image as _shared_throttle_image  # noqa: E402
from image_gen import validate_and_inspect_image as _shared_validate_image  # noqa: E402
from skill_runtime import load_skill_env  # noqa: E402

configure_utf8_stdio()


def _load_env_file():
    """Load .env file from workspace, script ancestors, or global ResearchAssistant config."""
    return load_skill_env(__file__)


class ScientificSchematicGenerator:
    """Generate scientific schematics using AI with smart iterative refinement.

    Uses IMAGE_MODEL (default: gpt-image-1) for diagram generation and
    IMAGE_REVIEW_MODEL (default: gpt-4o-mini) for quality review to determine
    if regeneration is needed. Multiple passes only occur if the generated
    schematic doesn't meet the quality threshold for the target document type.
    """

    # Quality thresholds by document type (score out of 10)
    # Higher thresholds for more formal publications
    QUALITY_THRESHOLDS = {
        "journal": 8.5,      # Nature, Science, etc. - highest standards
        "conference": 8.0,   # Conference papers - high standards
        "poster": 7.0,       # Academic posters - good quality
        "presentation": 6.5, # Slides/talks - clear but less formal
        "report": 7.5,       # Technical reports - professional
        "grant": 8.0,        # Grant proposals - must be compelling
        "thesis": 8.0,       # Dissertations - formal academic
        "preprint": 7.5,     # arXiv, etc. - good quality
        "default": 7.5,      # Default threshold
    }

    # Load unified style directives from _shared/image_gen
    @staticmethod
    def _load_style_directives() -> str:
        """Load unified visual style directives via _shared/image_gen."""
        return _shared_load_style_directives(__file__)

    SCIENTIFIC_DIAGRAM_GUIDELINES = """
Create a high-quality scientific diagram with these requirements:

VISUAL QUALITY:
- Clean white or light background (no textures or gradients)
- High contrast for readability and printing
- Professional, publication-ready appearance
- Sharp, clear lines and text
- Adequate spacing between elements to prevent crowding

TYPOGRAPHY:
- Clear, readable sans-serif fonts (Arial, Helvetica style)
- Minimum 10pt font size for all labels
- Consistent font sizes throughout
- All text horizontal or clearly readable
- No overlapping text

SCIENTIFIC STANDARDS:
- Accurate representation of concepts
- Clear labels for all components
- Include scale bars, legends, or axes where appropriate
- Use standard scientific notation and symbols
- Include units where applicable

ACCESSIBILITY:
- Colorblind-friendly color palette (use Okabe-Ito colors if using color)
- High contrast between elements
- Redundant encoding (shapes + colors, not just colors)
- Works well in grayscale

LAYOUT:
- Logical flow (left-to-right or top-to-bottom)
- Clear visual hierarchy
- Balanced composition
- Appropriate use of whitespace
- No clutter or unnecessary decorative elements

IMPORTANT - NO FIGURE NUMBERS:
- Do NOT include "Figure 1:", "Fig. 1", or any figure numbering in the image
- Do NOT add captions or titles like "Figure: ..." at the top or bottom
- Figure numbers and captions are added separately in the document/LaTeX
- The diagram should contain only the visual content itself
"""

    # Unified style directives (loaded once at class definition time)
    _UNIFIED_STYLE = _load_style_directives()

    def __init__(self, api_key: str | None = None, verbose: bool = False):
        """
        Initialize the generator.

        Args:
            api_key: API key (or use IMAGE_API_KEY env var)
            verbose: Print detailed progress information
        """
        # Priority: 1) explicit api_key param, 2) model_config, 3) environment variable, 4) .env file
        raw_base = (os.environ.get("IMAGE_BASE_URL") or "").strip()
        self.api_key = api_key or os.getenv("IMAGE_API_KEY")

        # If not found in environment, try loading from .env file
        if not self.api_key:
            _load_env_file()
            raw_base = raw_base or (os.environ.get("IMAGE_BASE_URL") or "").strip()
            self.api_key = os.getenv("IMAGE_API_KEY")

        is_loopback = _shared_is_loopback_url(raw_base)
        if not self.api_key and is_loopback:
            self.api_key = "magpie"

        if not self.api_key:
            raise ValueError(
                "IMAGE_API_KEY not found. Please either:\n"
                "  1. Set the IMAGE_API_KEY environment variable\n"
                "  2. Add IMAGE_API_KEY to your .env file\n"
                "  3. Pass api_key parameter to the constructor"
            )

        self.verbose = verbose
        self._last_error = None  # Track last error for better reporting
        self.base_url = _shared_normalize_openai_base(raw_base)
        self.image_model = os.getenv("IMAGE_MODEL", "gpt-image-1")
        self.review_model = os.getenv("IMAGE_REVIEW_MODEL", "gpt-4o-mini")

    def _log(self, message: str):
        """Log message if verbose mode is enabled."""
        if self.verbose:
            print(f"[{time.strftime('%H:%M:%S')}] {message}")

    def _make_request(self, model: str, messages: list[dict[str, Any]],
                     modalities: list[str] | None = None,
                     max_retries: int = 3) -> dict[str, Any]:
        """Make a request to LLM API via _shared/image_gen."""
        return _shared_request_chat_completions(
            base_url=self.base_url,
            api_key=self.api_key,
            model=model,
            messages=messages,
            modalities=modalities,
            max_retries=max_retries,
            extra_headers={
                "HTTP-Referer": "https://github.com/research-assistant",
                "X-Title": "Scientific Schematic Generator",
            },
            log_fn=self._log if self.verbose else None,
        )

    def _make_images_api_request(self, model: str, prompt: str,
                                 size: str = "1024x1024",
                                 max_retries: int = 3) -> bytes:
        """Generate image via /images/generations endpoint via _shared/image_gen."""
        return _shared_request_images_api(
            base_url=self.base_url,
            api_key=self.api_key,
            model=model,
            prompt=prompt,
            size=size,
            max_retries=max_retries,
            log_fn=self._log if self.verbose else None,
        )

    def _extract_image_from_response(self, response: dict[str, Any]) -> bytes | None:
        """Extract base64-encoded image from API response via _shared/image_gen."""
        img_bytes = _shared_extract_image(response)
        if img_bytes is None:
            self._log("No image data found in response")
        return img_bytes

    def _image_to_base64(self, image_path: str) -> str:
        """Convert image file to base64 data URL via _shared/image_gen."""
        return _shared_load_image_b64(image_path)

    @staticmethod
    def _is_images_api_model(model: str) -> bool:
        """Detect models that use /images/generations (OpenAI / Magpie drawer API)."""
        return _shared_is_images_api_model(model)

    def _make_nvidia_request(self, model: str, prompt: str) -> bytes:
        """Generate image via NVIDIA NIM endpoint (never routing nvapi-* to api.openai.com)."""
        import base64

        if "api.openai.com" in self.base_url.lower():
            raise RuntimeError(
                "NVIDIA NIM (nvapi-*) requires IMAGE_BASE_URL to be set to an NVIDIA NIM "
                "endpoint; refusing to send nvapi-* key to api.openai.com."
            )
        _shared_throttle_image()
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        payload = {"prompt": prompt, "model": model}
        resp = _shared_http_request("POST", self.base_url, headers=headers, json_body=payload, timeout=120)
        if resp.status_code != 200:
            raise RuntimeError(f"API Error ({_shared_format_api_error(resp.status_code, resp.text)})")
        data = resp.json()
        raw_b64: str | None = None
        if isinstance(data.get("artifacts"), list) and data["artifacts"]:
            raw_b64 = data["artifacts"][0].get("base64")
        elif isinstance(data.get("data"), list) and data["data"]:
            raw_b64 = data["data"][0].get("b64_json")
        elif isinstance(data.get("image"), str):
            raw_b64 = data["image"]
        if raw_b64:
            img_bytes = base64.b64decode(raw_b64)
            _shared_validate_image(img_bytes)
            return img_bytes
        extracted = self._extract_image_from_response(data)
        if extracted:
            return extracted
        raise RuntimeError("No image data found in NVIDIA NIM response")

    def generate_image(self, prompt: str) -> bytes | None:
        """
        Generate an image. Routes to /images/generations for images-API models
        (or IMAGE_API_STYLE=images), NVIDIA NIM for nvapi-* keys, or /chat/completions.

        Args:
            prompt: Description of the diagram to generate

        Returns:
            Image bytes or None if generation failed
        """
        self._last_error = None

        try:
            style_name, reason = _shared_resolve_endpoint_style(self.image_model, self.api_key)
            if style_name == "nvidia":
                self._log(f"Using NVIDIA NIM API with {self.image_model} ({reason})")
                return self._make_nvidia_request(model=self.image_model, prompt=prompt)
            if style_name == "images":
                self._log(f"Using images/generations API with {self.image_model} ({reason})")
                return self._make_images_api_request(
                    model=self.image_model,
                    prompt=prompt,
                )

            # Chat/completions path for chat-style models
            messages = [{"role": "user", "content": prompt}]
            response = self._make_request(
                model=self.image_model,
                messages=messages,
                modalities=["image", "text"]
            )

            if self.verbose:
                self._log(f"Response keys: {response.keys()}")
                if "choices" in response and response["choices"]:
                    msg = response["choices"][0].get("message", {})
                    self._log(f"Message keys: {msg.keys()}")

            if "error" in response:
                error_msg = response["error"]
                if isinstance(error_msg, dict):
                    error_msg = error_msg.get("message", str(error_msg))
                self._last_error = f"API Error: {error_msg}"
                print(f"✗ {self._last_error}")
                return None

            image_data = self._extract_image_from_response(response)
            if image_data:
                self._log(f"✓ Generated image ({len(image_data)} bytes)")
            else:
                self._last_error = "No image data in API response - model may not support image generation"
                self._log(f"✗ {self._last_error}")
                if self.verbose and "choices" in response:
                    msg = response["choices"][0].get("message", {})
                    self._log(f"Full message structure: {json.dumps({k: type(v).__name__ for k, v in msg.items()})}")

            return image_data
        except RuntimeError as e:
            self._last_error = str(e)
            self._log(f"✗ Generation failed: {self._last_error}")
            return None
        except Exception as e:
            self._last_error = f"Unexpected error: {str(e)}"
            self._log(f"✗ Generation failed: {self._last_error}")
            import traceback
            if self.verbose:
                traceback.print_exc()
            return None

    def review_image(self, image_path: str, original_prompt: str,
                    iteration: int, doc_type: str = "default",
                    max_iterations: int = 2) -> tuple[str, float, bool]:
        """
        Review generated image using Gemini 3 Pro for quality analysis.

        Uses Gemini 3 Pro's superior vision and reasoning capabilities to
        evaluate the schematic quality and determine if regeneration is needed.

        Args:
            image_path: Path to the generated image
            original_prompt: Original user prompt
            iteration: Current iteration number
            doc_type: Document type (journal, poster, presentation, etc.)
            max_iterations: Maximum iterations allowed

        Returns:
            Tuple of (critique text, quality score 0-10, needs_improvement bool)
        """
        # Use Gemini 3 Pro for review - excellent vision and analysis
        image_data_url = self._image_to_base64(image_path)

        # Get quality threshold for this document type
        threshold = self.QUALITY_THRESHOLDS.get(doc_type.lower(),
                                                 self.QUALITY_THRESHOLDS["default"])

        review_prompt = f"""You are an expert reviewer evaluating a scientific diagram for publication quality.

ORIGINAL REQUEST: {original_prompt}

DOCUMENT TYPE: {doc_type} (quality threshold: {threshold}/10)
ITERATION: {iteration}/{max_iterations}

Carefully evaluate this diagram on these criteria:

1. **Scientific Accuracy** (0-2 points)
   - Correct representation of concepts
   - Proper notation and symbols
   - Accurate relationships shown

2. **Clarity and Readability** (0-2 points)
   - Easy to understand at a glance
   - Clear visual hierarchy
   - No ambiguous elements

3. **Label Quality** (0-2 points)
   - All important elements labeled
   - Labels are readable (appropriate font size)
   - Consistent labeling style

4. **Layout and Composition** (0-2 points)
   - Logical flow (top-to-bottom or left-to-right)
   - Balanced use of space
   - No overlapping elements

5. **Professional Appearance** (0-2 points)
   - Publication-ready quality
   - Clean, crisp lines and shapes
   - Appropriate colors/contrast

RESPOND IN THIS EXACT FORMAT:
SCORE: [total score 0-10]

STRENGTHS:
- [strength 1]
- [strength 2]

ISSUES:
- [issue 1 if any]
- [issue 2 if any]

VERDICT: [ACCEPTABLE or NEEDS_IMPROVEMENT]

If score >= {threshold}, the diagram is ACCEPTABLE for {doc_type} publication.
If score < {threshold}, mark as NEEDS_IMPROVEMENT with specific suggestions."""

        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": review_prompt
                    },
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": image_data_url
                        }
                    }
                ]
            }
        ]

        try:
            # Use Gemini 3 Pro for high-quality review
            response = self._make_request(
                model=self.review_model,
                messages=messages
            )

            # Extract text response
            choices = response.get("choices", [])
            if not choices:
                return "Image generated successfully", 8.0, False

            message = choices[0].get("message", {})
            content = message.get("content", "")

            # Check reasoning field (Nano Banana Pro puts analysis here)
            reasoning = message.get("reasoning", "")
            if reasoning and not content:
                content = reasoning

            if isinstance(content, list):
                # Extract text from content blocks
                text_parts = []
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        text_parts.append(block.get("text", ""))
                content = "\n".join(text_parts)

            # Try to extract score
            score = 6.0  # Default score if extraction fails (conservative)
            import re

            # Look for SCORE: X at start of line (anchored)
            score_match = re.search(r'^SCORE:\s*(\d+(?:\.\d+)?)', content, re.MULTILINE | re.IGNORECASE)
            if score_match:
                score = float(score_match.group(1))
            else:
                # Fallback: look for any score pattern
                score_match = re.search(r'(?:score|rating|quality)[:\s]+(\d+(?:\.\d+)?)\s*(?:/\s*10)?', content, re.IGNORECASE)
                if score_match:
                    score = float(score_match.group(1))

            # Clamp score to 0-10
            score = max(0.0, min(10.0, score))

            # Determine if improvement is needed based on verdict or score
            needs_improvement = False
            if "NEEDS_IMPROVEMENT" in content.upper():
                needs_improvement = True
            elif score < threshold:
                needs_improvement = True

            self._log(f"✓ Review complete (Score: {score}/10, Threshold: {threshold}/10)")
            self._log(f"  Verdict: {'Needs improvement' if needs_improvement else 'Acceptable'}")

            return (content if content else "Image generated successfully",
                    score,
                    needs_improvement)
        except Exception as e:
            print(f"[WARN] Image review failed: {e}, assuming needs improvement", file=sys.stderr)
            # Review failure means we cannot verify quality - assume needs improvement
            return (f"Review failed: {e}", 5.0, True)

    def _extract_issues(self, critique: str) -> str:
        """Extract only the ISSUES section from critique."""
        import re
        match = re.search(r'ISSUES?:?\s*\n(.*?)(?:\n\s*(?:VERDICT|SCORE|STRENGTHS)|\Z)', critique, re.DOTALL | re.IGNORECASE)
        if match:
            return match.group(1).strip()[:500]
        # Fallback: return first 500 chars
        return critique[:500]

    def improve_prompt(self, original_prompt: str, critique: str,
                      iteration: int) -> str:
        """
        Improve the generation prompt based on critique.

        Args:
            original_prompt: Original user prompt
            critique: Review critique from previous iteration
            iteration: Current iteration number

        Returns:
            Improved prompt for next generation
        """
        issues = self._extract_issues(critique)
        improved_prompt = f"""{self.SCIENTIFIC_DIAGRAM_GUIDELINES}

{self._UNIFIED_STYLE}

USER REQUEST: {original_prompt}

ITERATION {iteration}: Based on previous feedback, address these specific improvements:
{issues}

Generate an improved version that addresses all the critique points while maintaining scientific accuracy and professional quality."""

        return improved_prompt

    def generate_iterative(self, user_prompt: str, output_path: str,
                          iterations: int = 2,
                          doc_type: str = "default") -> dict[str, Any]:
        """
        Generate scientific schematic with smart iterative refinement.

        Only regenerates if the quality score is below the threshold for the
        specified document type. This saves API calls and time when the first
        generation is already good enough.

        Args:
            user_prompt: User's description of desired diagram
            output_path: Path to save final image
            iterations: Maximum refinement iterations (default: 2, max: 2)
            doc_type: Document type for quality threshold (journal, poster, etc.)

        Returns:
            Dictionary with generation results and metadata
        """
        output_path = Path(output_path)
        output_dir = output_path.parent
        output_dir.mkdir(parents=True, exist_ok=True)

        base_name = output_path.stem
        extension = output_path.suffix or ".png"

        # Get quality threshold for this document type
        threshold = self.QUALITY_THRESHOLDS.get(doc_type.lower(),
                                                 self.QUALITY_THRESHOLDS["default"])

        results = {
            "user_prompt": user_prompt,
            "doc_type": doc_type,
            "quality_threshold": threshold,
            "iterations": [],
            "final_image": None,
            "final_score": 0.0,
            "success": False,
            "early_stop": False,
            "early_stop_reason": None
        }

        current_prompt = f"""{self.SCIENTIFIC_DIAGRAM_GUIDELINES}

{self._UNIFIED_STYLE}

USER REQUEST: {user_prompt}

Generate a publication-quality scientific diagram that meets all the guidelines above."""

        print(f"\n{'='*60}")
        print("Generating Scientific Schematic")
        print(f"{'='*60}")
        print(f"Description: {user_prompt}")
        print(f"Document Type: {doc_type}")
        print(f"Quality Threshold: {threshold}/10")
        print(f"Max Iterations: {iterations}")
        print(f"Output: {output_path}")
        print(f"{'='*60}\n")

        for i in range(1, iterations + 1):
            print(f"\n[Iteration {i}/{iterations}]")
            print("-" * 40)

            # Generate image
            print("Generating image...")
            image_data = self.generate_image(current_prompt)

            if not image_data:
                error_msg = getattr(self, "_last_error", "Image generation failed - no image data returned")
                print(f"✗ Generation failed: {error_msg}")
                results["iterations"].append({
                    "iteration": i,
                    "success": False,
                    "error": error_msg,
                })
                continue

            # Save iteration image
            iter_path = output_dir / f"{base_name}_v{i}{extension}"
            with open(iter_path, "wb") as f:
                f.write(image_data)
            print(f"✓ Saved: {iter_path}")

            # Review image using configured review model
            print(f"Reviewing image with {self.review_model}...")
            critique, score, needs_improvement = self.review_image(
                str(iter_path), user_prompt, i, doc_type, iterations
            )
            print(f"✓ Score: {score}/10 (threshold: {threshold}/10)")

            # Save iteration results
            iteration_result = {
                "iteration": i,
                "image_path": str(iter_path),
                "prompt": current_prompt,
                "critique": critique,
                "score": score,
                "needs_improvement": needs_improvement,
                "success": True,
            }
            results["iterations"].append(iteration_result)

            # Check if quality is acceptable - STOP EARLY if so
            if not needs_improvement:
                print(f"\n✓ Quality meets {doc_type} threshold ({score} >= {threshold})")
                print("  No further iterations needed!")
                results["final_image"] = str(iter_path)
                results["final_score"] = score
                results["success"] = True
                results["early_stop"] = True
                results["early_stop_reason"] = f"Quality score {score} meets threshold {threshold} for {doc_type}"
                break

            # If this is the last iteration, we're done regardless
            if i == iterations:
                print("\n⚠ Maximum iterations reached")
                results["final_image"] = str(iter_path)
                results["final_score"] = score
                results["success"] = True
                break

            # Quality below threshold - improve prompt for next iteration
            print(f"\n⚠ Quality below threshold ({score} < {threshold})")
            print("Improving prompt based on feedback...")
            current_prompt = self.improve_prompt(user_prompt, critique, i + 1)

        # If the loop ended without success, report the failure clearly
        if not results["success"]:
            failed_iters = [r for r in results["iterations"] if not r.get("success")]
            errors = [r.get("error", "unknown") for r in failed_iters]
            print(f"\n[ERROR] All {iterations} iteration(s) failed. Errors: {errors}", file=sys.stderr)

        # Copy final version to output path
        if results["success"] and results["final_image"]:
            final_iter_path = Path(results["final_image"])
            if final_iter_path != output_path:
                import shutil

                shutil.copy(final_iter_path, output_path)
                print(f"\n✓ Final image: {output_path}")

        # Save review log
        log_path = output_dir / f"{base_name}_review_log.json"
        with open(log_path, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2)
        print(f"✓ Review log: {log_path}")

        print(f"\n{'='*60}")
        print("Generation Complete!")
        print(f"Final Score: {results['final_score']}/10")
        if results["early_stop"]:
            print(
                f"Iterations Used: {len([r for r in results['iterations'] if r.get('success')])}/{iterations} (early stop)"
            )
        print(f"{'='*60}\n")

        return results


def main():
    """Command-line interface."""
    parser = argparse.ArgumentParser(
        description="Generate scientific schematics using AI with smart iterative refinement",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Generate a flowchart for a journal paper
  python generate_schematic_ai.py "CONSORT participant flow diagram" -o flowchart.png --doc-type journal

  # Generate neural network architecture for presentation (lower threshold)
  python generate_schematic_ai.py "Transformer encoder-decoder architecture" -o transformer.png --doc-type presentation

  # Generate with custom max iterations for poster
  python generate_schematic_ai.py "Biological signaling pathway" -o pathway.png --iterations 2 --doc-type poster

  # Verbose output
  python generate_schematic_ai.py "Circuit diagram" -o circuit.png -v

Document Types (quality thresholds):
  journal      8.5/10  - Nature, Science, peer-reviewed journals
  conference   8.0/10  - Conference papers
  thesis       8.0/10  - Dissertations, theses
  grant        8.0/10  - Grant proposals
  preprint     7.5/10  - arXiv, bioRxiv, etc.
  report       7.5/10  - Technical reports
  poster       7.0/10  - Academic posters
  presentation 6.5/10  - Slides, talks
  default      7.5/10  - General purpose

Note: Multiple iterations only occur if quality is BELOW the threshold.
      If the first generation meets the threshold, no extra API calls are made.

Environment:
  IMAGE_API_KEY         API key (required)
  IMAGE_BASE_URL        API base URL (optional)
  IMAGE_MODEL           Image generation model (default: gpt-image-1)
  IMAGE_REVIEW_MODEL    Quality review model (default: gpt-4o-mini)
        """
    )

    parser.add_argument("prompt", help="Description of the diagram to generate")
    parser.add_argument("-o", "--output", required=True,
                       help="Output image path (e.g., diagram.png)")
    parser.add_argument("--iterations", type=int, default=2,
                       help="Maximum refinement iterations (default: 2, max: 2)")
    parser.add_argument("--doc-type", default="default",
                       choices=["journal", "conference", "poster", "presentation",
                               "report", "grant", "thesis", "preprint", "default"],
                       help="Document type for quality threshold (default: default)")
    parser.add_argument("--api-key", help="API key (or set IMAGE_API_KEY)")
    parser.add_argument("-v", "--verbose", action="store_true",
                       help="Verbose output")

    args = parser.parse_args()

    # Load .env before checking IMAGE_API_KEY / IMAGE_BASE_URL
    _load_env_file()
    raw_base = (os.environ.get("IMAGE_BASE_URL") or "").strip()
    is_loopback = _shared_is_loopback_url(raw_base)

    # Check for API key (loopback endpoints may omit key)
    api_key = args.api_key or os.getenv("IMAGE_API_KEY")
    if not api_key and not is_loopback:
        print("Error: IMAGE_API_KEY environment variable not set")
        print("\nSet it with:")
        print("  export IMAGE_API_KEY='your_api_key'")
        print("\nOr provide via --api-key flag")
        sys.exit(1)

    # Validate iterations - enforce max of 2
    if args.iterations < 1 or args.iterations > 2:
        print("Error: Iterations must be between 1 and 2")
        sys.exit(1)

    try:
        generator = ScientificSchematicGenerator(api_key=api_key, verbose=args.verbose)
        results = generator.generate_iterative(
            user_prompt=args.prompt,
            output_path=args.output,
            iterations=args.iterations,
            doc_type=args.doc_type
        )

        if results["success"]:
            print(f"\n✓ Success! Image saved to: {args.output}")
            if results.get("early_stop"):
                print(
                    f"  (Completed in {len([r for r in results['iterations'] if r.get('success')])} iteration(s) - quality threshold met)"
                )
            sys.exit(0)
        else:
            print("\n✗ Generation failed. Check review log for details.")
            sys.exit(1)
    except Exception as e:
        print(f"\n✗ Error: {str(e)}")
        sys.exit(1)


if __name__ == "__main__":
    main()

