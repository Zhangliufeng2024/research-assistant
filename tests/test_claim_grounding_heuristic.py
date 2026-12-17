"""Regression tests for ClaimGroundingGate heuristic tightening (P0-3 / P2-2)."""

from __future__ import annotations

from pathlib import Path

import pytest

from research_assistant.gates.claim_grounding_gate import ClaimGroundingGate, _heuristic_classify


def test_generic_topic_overlap_is_not_supported() -> None:
    """Evaluation P0-3 reproduction: shared generic topic words alone must not be supported."""
    status, score, reason = _heuristic_classify(
        "Our method achieves state-of-the-art accuracy on image classification benchmarks.",
        "Image classification benchmarks: a survey of methods. Table 2 lists dataset sizes.",
        ref_year=2020,
    )
    assert status != "supported"
    assert status == "weak"
    assert score < 0.5
    assert "启发式" in reason or "heuristic" in reason.lower()


@pytest.mark.asyncio
async def test_generic_topic_overlap_gate_level(tmp_path: Path) -> None:
    bib = tmp_path / "refs.bib"
    bib.write_text(
        "@article{survey2020,\n"
        "  author = {Doe, Jane},\n"
        "  title = {Image classification benchmarks: a survey of methods},\n"
        "  year = {2020}\n"
        "}\n",
        encoding="utf-8",
    )
    doc = tmp_path / "paper.md"
    doc.write_text(
        "# Introduction\n"
        "Our method achieves state-of-the-art accuracy on image classification benchmarks [survey2020].\n",
        encoding="utf-8",
    )
    res = await ClaimGroundingGate(doc, bib).run({})
    assert res.details["counts"]["supported"] == 0
    assert res.details["counts"]["weak"] == 1
    assert res.details["counts"]["mismatched"] == 0
    link = res.details["links"][0]
    assert "启发式" in link["reason"] or "heuristic" in link["reason"].lower()


def test_low_recall_numeric_anchor_still_supported() -> None:
    status, score, reason = _heuristic_classify(
        "The model achieves 95% accuracy.",
        "Our proposed method reaches 95% accuracy on the benchmark.",
    )
    assert score < 0.5
    assert status == "supported", reason
    assert "启发式" in reason or "heuristic" in reason.lower()


def test_low_recall_proper_noun_anchor_still_supported() -> None:
    status, score, reason = _heuristic_classify(
        "The ResNet-50 backbone achieves strong accuracy on ImageNet.",
        "ResNet-50 pretrained on ImageNet improves transfer performance.",
    )
    assert score < 0.5
    assert status == "supported", reason


def test_title_keyword_coverage_anchor_still_supported() -> None:
    status, score, reason = _heuristic_classify(
        "Graph neural networks predict molecular property accurately across diverse experimental benchmarks.",
        "Graph Neural Networks for Molecular Property Prediction. Journal of Chemistry.",
        title="Graph Neural Networks for Molecular Property Prediction",
    )
    assert score < 0.5
    assert status == "supported", reason


def test_polarity_and_numeric_contradictions_still_mismatched() -> None:
    st_neg, _, r_neg = _heuristic_classify(
        "The transformer model did not improve crack detection accuracy.",
        "Our transformer model significantly improved crack detection accuracy.",
    )
    assert st_neg == "mismatched"
    assert "Negation" in r_neg or "Polarity" in r_neg

    st_num, _, r_num = _heuristic_classify(
        "The CNN achieved 95% accuracy on concrete crack segmentation.",
        "The CNN achieved 78% accuracy on concrete crack segmentation.",
    )
    assert st_num == "mismatched"
    assert "Numeric contradiction" in r_num
