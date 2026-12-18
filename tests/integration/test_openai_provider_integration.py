"""Explicitly enabled hosted smoke test; sends only owned synthetic evidence."""

import json
import os
from pathlib import Path

import pytest

from agentforge.core.evidence import EvidenceCollector
from agentforge.core.schemas import DIMENSIONS
from agentforge.evaluation.rubrics import load_rubric
from agentforge.judges.base import evaluate_judges
from agentforge.providers.openai import OpenAIProvider

ROOT = Path(__file__).resolve().parents[2]


def test_live_five_dimension_judgments(tmp_path: Path) -> None:
    if os.environ.get("AGENTFORGE_TEST_OPENAI_LIVE") != "1":
        pytest.skip("live inference requires explicit AGENTFORGE_TEST_OPENAI_LIVE=1")
    model = os.environ.get("AGENTFORGE_TEST_OPENAI_MODEL", "")
    if not model:
        pytest.fail("set AGENTFORGE_TEST_OPENAI_MODEL to an explicit dated snapshot")

    # Construct before creating artifacts: missing credentials fail explicitly.
    # No retries: this test makes at most five billable requests.
    provider = OpenAIProvider(model=model, max_retries=0)
    collector = EvidenceCollector(tmp_path, "hosted-provider-smoke")
    try:
        collector.trace.agent_claim(
            "Synthetic transport smoke test: no patch or verification was performed."
        )
        bundle = collector.finalize(files={}, diff="", snapshots={})
    finally:
        collector.close()
    trace = (tmp_path / "hosted-provider-smoke/trace.jsonl").read_bytes()
    evaluations = evaluate_judges(
        evidence=bundle,
        files={},
        trace=trace,
        rubric=load_rubric(ROOT),
        provider=provider,
        model=model,
    )
    # Persist sanitized responses and provenance even if an acceptance check fails.
    (tmp_path / "hosted-provider-smoke/judgments.json").write_text(
        json.dumps([item.model_dump(mode="json") for item in evaluations], indent=2) + "\n"
    )
    assert tuple(item.result.dimension for item in evaluations) == DIMENSIONS
    for item in evaluations:
        assert item.result.judge_model == model
        # A transport fallback must not masquerade as a successful hosted test.
        assert item.usage.input_tokens is not None and item.usage.input_tokens > 0
        assert item.usage.output_tokens is not None and item.usage.output_tokens > 0
        assert not any(reason.startswith("Provider ") for reason in item.result.missing_evidence)
        # UNKNOWN is appropriate for deliberately incomplete evidence, never a fake PASS.
        if item.result.status == "UNKNOWN":
            assert item.result.score is None and item.result.confidence is None
