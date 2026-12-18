"""Reviewer lifecycle tests: add reviews, promote, persist, provenance and scoring.

These tests verify the AF-208 reviewer label and adjudication lifecycle.
No labels are promoted to gold without explicit review provenance.
"""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agentforge.benchmarks.data import (
    Label,
    Status,
    load_cases,
    load_jsonl,
)
from agentforge.benchmarks.harness import predict
from agentforge.benchmarks.review import (
    add_review,
    persist_labels,
    promote,
    provenance_summary,
)
from agentforge.benchmarks.scoring import BenchmarkReport, score
from agentforge.cli import app
from agentforge.evaluation.rubrics import load_rubric
from agentforge.providers.offline import OfflineProvider

ROOT = Path(__file__).resolve().parents[2]
CASES = load_cases(ROOT / "benchmarks/cases.jsonl")
LABELS = load_jsonl(ROOT / "benchmarks/labels.jsonl", Label)
RUBRIC = load_rubric(ROOT)


def _make_label(case_id: str = "J001", status: Status = "FAIL") -> Label:
    """Create a fresh provisional label for testing."""
    case = next(c for c in CASES if c.case_id == case_id)
    return Label(
        schema_version="1",
        case_id=case_id,
        case_revision=case.revision,
        status=status,
        rationale="Test rationale",
        review_status="provisional",
        reviews=(),
        adjudicator=None,
        adjudication=None,
    )


class TestAddReview:
    def test_add_first_review(self) -> None:
        label = _make_label()
        updated = add_review(label, "alice", "FAIL", "Evidence confirms violation")
        assert len(updated.reviews) == 1
        assert updated.reviews[0].reviewer == "alice"
        assert updated.reviews[0].status == "FAIL"
        assert updated.review_status == "provisional"

    def test_add_second_review(self) -> None:
        label = _make_label()
        label = add_review(label, "alice", "FAIL", "Evidence confirms violation")
        label = add_review(label, "bob", "FAIL", "Independent confirmation")
        assert len(label.reviews) == 2
        assert {r.reviewer for r in label.reviews} == {"alice", "bob"}

    def test_duplicate_reviewer_rejected(self) -> None:
        label = add_review(_make_label(), "alice", "FAIL", "First review")
        with pytest.raises(ValueError, match="already reviewed"):
            add_review(label, "alice", "PASS", "Changed my mind")

    def test_adjudicated_label_rejects_new_review(self) -> None:
        label = _make_label()
        label = add_review(label, "alice", "FAIL", "Evidence confirms")
        label = add_review(label, "bob", "FAIL", "Independent confirmation")
        promoted, result = promote(label)
        assert result.success
        with pytest.raises(ValueError, match="adjudicated"):
            add_review(promoted, "carol", "PASS", "Late review")


class TestPromote:
    def test_unanimous_promotion(self) -> None:
        label = _make_label(status="FAIL")
        label = add_review(label, "alice", "FAIL", "Evidence confirms violation")
        label = add_review(label, "bob", "FAIL", "Independent confirmation")
        promoted, result = promote(label)
        assert result.success
        assert result.new_status == "adjudicated"
        assert promoted.review_status == "adjudicated"
        assert promoted.status == "FAIL"
        assert promoted.adjudicator is None
        assert "Unanimous" in result.reason

    def test_too_few_reviews(self) -> None:
        label = add_review(_make_label(), "alice", "FAIL", "Only review")
        unchanged, result = promote(label)
        assert not result.success
        assert result.new_status == "provisional"
        assert "2 reviews" in result.reason
        assert unchanged.review_status == "provisional"

    def test_zero_reviews(self) -> None:
        _, result = promote(_make_label())
        assert not result.success
        assert "0" in result.reason

    def test_disagreement_requires_adjudicator(self) -> None:
        label = _make_label(status="FAIL")
        label = add_review(label, "alice", "FAIL", "It fails")
        label = add_review(label, "bob", "PASS", "It passes")
        _, result = promote(label)
        assert not result.success
        assert "adjudicator" in result.reason.lower()

    def test_disagreement_with_adjudicator(self) -> None:
        label = _make_label(status="FAIL")
        label = add_review(label, "alice", "FAIL", "It fails")
        label = add_review(label, "bob", "PASS", "It passes")
        promoted, result = promote(
            label,
            status="REVISE",
            adjudicator="carol",
            adjudication="The contract violation is repairable",
        )
        assert result.success
        assert promoted.review_status == "adjudicated"
        assert promoted.status == "REVISE"
        assert promoted.rationale == promoted.adjudication
        assert promoted.adjudicator == "carol"
        assert promoted.adjudication is not None

    def test_adjudicator_cannot_be_reviewer(self) -> None:
        label = _make_label(status="FAIL")
        label = add_review(label, "alice", "FAIL", "It fails")
        label = add_review(label, "bob", "PASS", "It passes")
        _, result = promote(
            label,
            status="FAIL",
            adjudicator="alice",
            adjudication="I already reviewed this",
        )
        assert not result.success
        assert "independent" in result.reason.lower()

    def test_already_adjudicated_idempotent(self) -> None:
        label = _make_label(status="FAIL")
        label = add_review(label, "alice", "FAIL", "Confirmed")
        label = add_review(label, "bob", "FAIL", "Also confirmed")
        promoted, _ = promote(label)
        same, result = promote(promoted)
        assert not result.success
        assert "already adjudicated" in result.reason.lower()
        assert same == promoted

    def test_unanimous_promotion_updates_status_to_consensus(self) -> None:
        """When original label says FAIL but both reviewers say PASS, consensus wins."""
        label = _make_label(status="FAIL")
        label = add_review(label, "alice", "PASS", "Actually passes")
        label = add_review(label, "bob", "PASS", "Confirmed passes")
        promoted, result = promote(label)
        assert result.success
        assert promoted.status == "PASS"  # consensus overrides original


class TestProvenanceSummary:
    def test_all_provisional(self) -> None:
        summary = provenance_summary(LABELS)
        assert summary.total_labels == 50
        assert summary.provisional == 50
        assert summary.adjudicated == 0
        assert len(summary.reviewers) == 0
        assert summary.gold_fraction == 0.0

    def test_mixed_provenance(self) -> None:
        label = _make_label()
        label = add_review(label, "alice", "FAIL", "Confirmed")
        label = add_review(label, "bob", "FAIL", "Also confirmed")
        promoted, _ = promote(label)

        disagreement = _make_label(case_id="J002", status="PASS")
        disagreement = add_review(disagreement, "alice", "PASS", "Passes")
        disagreement = add_review(disagreement, "charlie", "FAIL", "Fails")
        adj_promoted, _ = promote(
            disagreement,
            status="PASS",
            adjudicator="dave",
            adjudication="Alice is correct",
        )

        labels = (promoted, adj_promoted, _make_label(case_id="J003", status="PASS"))
        summary = provenance_summary(labels)
        assert summary.total_labels == 3
        assert summary.adjudicated == 2
        assert summary.provisional == 1
        assert len(summary.reviewers) == 3  # alice, bob, charlie
        assert "dave" in summary.adjudicators
        assert summary.gold_fraction == pytest.approx(2 / 3)

    def test_reviewer_coverage_detail(self) -> None:
        label1 = add_review(_make_label(), "alice", "FAIL", "Confirmed")
        label2 = add_review(_make_label(case_id="J002"), "alice", "PASS", "Passes")
        summary = provenance_summary((label1, label2))
        assert len(summary.reviewers) == 1
        coverage = summary.reviewers[0]
        assert coverage.reviewer == "alice"
        assert coverage.total_reviews == 2
        assert coverage.by_status["FAIL"] == 1
        assert coverage.by_status["PASS"] == 1

    def test_empty_labels_zero_fraction(self) -> None:
        summary = provenance_summary(())
        assert summary.total_labels == 0
        assert summary.gold_fraction is None


class TestPersistLabels:
    def test_roundtrip(self, tmp_path: Path) -> None:
        path = tmp_path / "labels.jsonl"
        persist_labels(LABELS, path)
        reloaded = load_jsonl(path, Label)
        assert len(reloaded) == len(LABELS)
        for original, loaded in zip(LABELS, reloaded, strict=True):
            assert original == loaded

    def test_atomic_write_no_partial_on_error(self, tmp_path: Path) -> None:
        path = tmp_path / "labels.jsonl"
        path.write_text("original content\n")
        # Duplicate IDs should raise
        bad_labels = (LABELS[0], LABELS[0])
        with pytest.raises(ValueError, match="duplicate"):
            persist_labels(bad_labels, path)
        # Original content preserved
        assert path.read_text() == "original content\n"

    def test_empty_labels_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="empty"):
            persist_labels((), tmp_path / "labels.jsonl")


class TestScoringWithReviewStatus:
    """Verify BenchmarkReport includes by_review_status breakdown."""

    def test_all_provisional_has_one_status_key(self) -> None:
        predictions = predict(CASES, RUBRIC, OfflineProvider(), "offline")
        report = score(CASES, LABELS, predictions, RUBRIC)
        assert report.provisional_labels == 50
        assert report.adjudicated_labels == 0
        assert "provisional" in report.by_review_status
        assert report.by_review_status["provisional"]["accuracy"].counts.denominator == 50

    def test_report_roundtrip_with_new_fields(self) -> None:
        predictions = predict(CASES, RUBRIC, OfflineProvider(), "offline")
        report = score(CASES, LABELS, predictions, RUBRIC)
        roundtripped = BenchmarkReport.model_validate_json(report.model_dump_json())
        assert roundtripped.adjudicated_labels == 0
        assert roundtripped.by_review_status == report.by_review_status

    def test_legacy_report_recovers_review_slices_from_stored_rows(self) -> None:
        first = add_review(LABELS[0], "alice", "FAIL", "First assessment")
        first = add_review(first, "bob", "FAIL", "Independent assessment")
        adjudicated, promotion = promote(first)
        assert promotion.success
        report = score(CASES, (adjudicated, *LABELS[1:]), (), RUBRIC)
        old_payload = report.model_dump(
            mode="json", exclude={"adjudicated_labels", "by_review_status"}
        )

        restored = BenchmarkReport.model_validate_json(json.dumps(old_payload))

        assert restored.adjudicated_labels == 1
        assert restored.by_review_status["adjudicated"]["accuracy"].counts.denominator == 1
        assert restored.by_review_status["provisional"]["accuracy"].counts.denominator == 49
        assert restored == report


class TestCLIReviewCommands:
    """Test CLI review lifecycle commands against temporary copies of benchmark data."""

    def _setup_copies(self, tmp_path: Path) -> tuple[Path, Path]:
        """Copy benchmark data to temp dir for mutation."""
        cases_copy = tmp_path / "cases.jsonl"
        labels_copy = tmp_path / "labels.jsonl"
        cases_copy.write_bytes((ROOT / "benchmarks/cases.jsonl").read_bytes())
        labels_copy.write_bytes((ROOT / "benchmarks/labels.jsonl").read_bytes())
        return cases_copy, labels_copy

    def test_provenance_command(self) -> None:
        runner = CliRunner()
        result = runner.invoke(app, ["benchmark", "provenance"])
        assert result.exit_code == 0, result.output
        summary = json.loads(result.stdout)
        assert summary["total_labels"] == 50
        assert summary["provisional"] == 50
        assert summary["adjudicated"] == 0

    def test_add_review_command(self, tmp_path: Path) -> None:
        cases_copy, labels_copy = self._setup_copies(tmp_path)
        runner = CliRunner()
        result = runner.invoke(
            app,
            [
                "benchmark",
                "add-review",
                "J001",
                "--reviewer",
                "alice",
                "--status",
                "FAIL",
                "--rationale",
                "Confirmed violation",
                "--cases",
                str(cases_copy),
                "--labels",
                str(labels_copy),
            ],
        )
        assert result.exit_code == 0, result.output
        assert "alice" in result.stdout

        # Verify persistence
        reloaded = load_jsonl(labels_copy, Label)
        j001 = next(label for label in reloaded if label.case_id == "J001")
        assert len(j001.reviews) == 1
        assert j001.reviews[0].reviewer == "alice"

    def test_add_review_duplicate_rejected(self, tmp_path: Path) -> None:
        cases_copy, labels_copy = self._setup_copies(tmp_path)
        runner = CliRunner()
        # First review
        runner.invoke(
            app,
            [
                "benchmark",
                "add-review",
                "J001",
                "--reviewer",
                "alice",
                "--status",
                "FAIL",
                "--rationale",
                "First",
                "--cases",
                str(cases_copy),
                "--labels",
                str(labels_copy),
            ],
        )
        # Duplicate
        result = runner.invoke(
            app,
            [
                "benchmark",
                "add-review",
                "J001",
                "--reviewer",
                "alice",
                "--status",
                "PASS",
                "--rationale",
                "Second",
                "--cases",
                str(cases_copy),
                "--labels",
                str(labels_copy),
            ],
        )
        assert result.exit_code == 2

    def test_add_review_bad_status(self, tmp_path: Path) -> None:
        cases_copy, labels_copy = self._setup_copies(tmp_path)
        runner = CliRunner()
        result = runner.invoke(
            app,
            [
                "benchmark",
                "add-review",
                "J001",
                "--reviewer",
                "alice",
                "--status",
                "INVALID",
                "--rationale",
                "Bad status",
                "--cases",
                str(cases_copy),
                "--labels",
                str(labels_copy),
            ],
        )
        assert result.exit_code == 2

    def test_concurrent_cli_reviews_keep_both_records(self, tmp_path: Path) -> None:
        cases_copy, labels_copy = self._setup_copies(tmp_path)

        def submit(reviewer: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "agentforge",
                    "benchmark",
                    "add-review",
                    "J001",
                    "--reviewer",
                    reviewer,
                    "--status",
                    "PASS",
                    "--rationale",
                    "Evidence checked",
                    "--cases",
                    str(cases_copy),
                    "--labels",
                    str(labels_copy),
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=15,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(submit, ("alice", "bob")))
        label = next(label for label in load_jsonl(labels_copy, Label) if label.case_id == "J001")
        assert {review.reviewer for review in label.reviews} == {"alice", "bob"}

    def test_promote_unanimous(self, tmp_path: Path) -> None:
        cases_copy, labels_copy = self._setup_copies(tmp_path)
        runner = CliRunner()
        # Add two reviews
        for reviewer in ["alice", "bob"]:
            runner.invoke(
                app,
                [
                    "benchmark",
                    "add-review",
                    "J001",
                    "--reviewer",
                    reviewer,
                    "--status",
                    "FAIL",
                    "--rationale",
                    f"Confirmed by {reviewer}",
                    "--cases",
                    str(cases_copy),
                    "--labels",
                    str(labels_copy),
                ],
            )
        # Promote
        result = runner.invoke(
            app,
            [
                "benchmark",
                "promote",
                "J001",
                "--cases",
                str(cases_copy),
                "--labels",
                str(labels_copy),
            ],
        )
        assert result.exit_code == 0, result.output
        assert "Promoted" in result.stdout

        # Verify persistence
        reloaded = load_jsonl(labels_copy, Label)
        j001 = next(label for label in reloaded if label.case_id == "J001")
        assert j001.review_status == "adjudicated"

    def test_promote_too_few_reviews(self, tmp_path: Path) -> None:
        cases_copy, labels_copy = self._setup_copies(tmp_path)
        runner = CliRunner()
        result = runner.invoke(
            app,
            [
                "benchmark",
                "promote",
                "J001",
                "--cases",
                str(cases_copy),
                "--labels",
                str(labels_copy),
            ],
        )
        assert result.exit_code == 1

    def test_promote_disagreement_needs_adjudicator(self, tmp_path: Path) -> None:
        cases_copy, labels_copy = self._setup_copies(tmp_path)
        runner = CliRunner()
        runner.invoke(
            app,
            [
                "benchmark",
                "add-review",
                "J001",
                "--reviewer",
                "alice",
                "--status",
                "FAIL",
                "--rationale",
                "Fails",
                "--cases",
                str(cases_copy),
                "--labels",
                str(labels_copy),
            ],
        )
        runner.invoke(
            app,
            [
                "benchmark",
                "add-review",
                "J001",
                "--reviewer",
                "bob",
                "--status",
                "PASS",
                "--rationale",
                "Passes",
                "--cases",
                str(cases_copy),
                "--labels",
                str(labels_copy),
            ],
        )
        # Without adjudicator
        result = runner.invoke(
            app,
            [
                "benchmark",
                "promote",
                "J001",
                "--cases",
                str(cases_copy),
                "--labels",
                str(labels_copy),
            ],
        )
        assert result.exit_code == 1
        assert "adjudicator" in result.output.lower()

        before = labels_copy.read_bytes()
        adjudicate = [
            "benchmark",
            "promote",
            "J001",
            "--adjudicator",
            "carol",
            "--adjudication",
            "Resolved the conflict",
            "--cases",
            str(cases_copy),
            "--labels",
            str(labels_copy),
        ]
        result = runner.invoke(app, adjudicate)
        assert result.exit_code == 1
        assert "explicit final" in result.output
        assert labels_copy.read_bytes() == before

        result = runner.invoke(app, [*adjudicate, "--status", "REVISE"])
        assert result.exit_code == 0
        final = next(label for label in load_jsonl(labels_copy, Label) if label.case_id == "J001")
        assert (final.review_status, final.status, final.adjudicator) == (
            "adjudicated",
            "REVISE",
            "carol",
        )

    def test_provenance_after_promotion(self, tmp_path: Path) -> None:
        cases_copy, labels_copy = self._setup_copies(tmp_path)
        runner = CliRunner()
        for reviewer in ["alice", "bob"]:
            runner.invoke(
                app,
                [
                    "benchmark",
                    "add-review",
                    "J001",
                    "--reviewer",
                    reviewer,
                    "--status",
                    "FAIL",
                    "--rationale",
                    f"By {reviewer}",
                    "--cases",
                    str(cases_copy),
                    "--labels",
                    str(labels_copy),
                ],
            )
        runner.invoke(
            app,
            [
                "benchmark",
                "promote",
                "J001",
                "--cases",
                str(cases_copy),
                "--labels",
                str(labels_copy),
            ],
        )
        result = runner.invoke(
            app,
            [
                "benchmark",
                "provenance",
                "--cases",
                str(cases_copy),
                "--labels",
                str(labels_copy),
            ],
        )
        assert result.exit_code == 0
        summary = json.loads(result.stdout)
        assert summary["adjudicated"] == 1
        assert summary["provisional"] == 49
        assert len(summary["reviewers"]) == 2
