"""Paired reliability of recorded benchmark trials."""

from collections import Counter
from typing import Literal

from agentforge.benchmarks.data import Status
from agentforge.benchmarks.metrics import Agreement, kappa
from agentforge.benchmarks.scoring import BenchmarkReport
from agentforge.core.schemas import Count, Digest, Identifier, Metric, Text, Versioned


class ReliabilityReport(Versioned):
    comparison: Literal["same_model", "cross_model"]
    left_model: Text
    right_model: Text
    left_predictions_revision: Digest
    right_predictions_revision: Digest
    cases_revision: Digest
    rubric_revision: Digest
    paired_valid: Metric
    paired_known: Metric
    valid_matches: Metric
    known_matches: Metric
    valid_kappa: Agreement
    known_kappa: Agreement
    disagreement_ids: tuple[Identifier, ...]
    left_unknown: Count
    right_unknown: Count
    left_failures: dict[str, Count]
    right_failures: dict[str, Count]
    warnings: tuple[Text, ...]


def compare_trials(left: BenchmarkReport, right: BenchmarkReport) -> ReliabilityReport:
    """Compare status pairs after validating each trial with the benchmark scorer."""
    if (
        left.cases_revision != right.cases_revision
        or left.rubric_revision != right.rubric_revision
        or len(left.models) != 1
        or len(right.models) != 1
    ):
        raise ValueError("expected the same cases and rubric and one model per trial")
    left_model, right_model = left.models[0], right.models[0]
    valid: list[tuple[Status, Status]] = []
    disagreements = []
    for a, b in zip(left.cases, right.cases, strict=True):
        if a.case.case_id != b.case.case_id:
            raise ValueError("expected aligned case IDs")
        if a.predicted_status is not None and b.predicted_status is not None:
            valid.append((a.predicted_status, b.predicted_status))
            if a.predicted_status != b.predicted_status:
                disagreements.append(a.case.case_id)

    known = [(a, b) for a, b in valid if a != "UNKNOWN" and b != "UNKNOWN"]
    count = len(left.cases)
    warnings = [
        "Agreement describes paired predictions on synthetic cases. It does not establish "
        "judgment accuracy or production safety.",
        "Paired valid agreement includes explicit UNKNOWN. Use paired known coverage and "
        "known agreement to see how often both trials made a substantive judgment.",
    ]
    if left.predictions_revision == right.predictions_revision:
        warnings.append(
            "Prediction artifacts have identical revisions. Independence is unverified."
        )
    return ReliabilityReport(
        schema_version="1",
        comparison="same_model" if left_model == right_model else "cross_model",
        left_model=left_model,
        right_model=right_model,
        left_predictions_revision=left.predictions_revision,
        right_predictions_revision=right.predictions_revision,
        cases_revision=left.cases_revision,
        rubric_revision=left.rubric_revision,
        paired_valid=Metric(numerator=len(valid), denominator=count),
        paired_known=Metric(numerator=len(known), denominator=count),
        valid_matches=Metric(numerator=sum(a == b for a, b in valid), denominator=len(valid)),
        known_matches=Metric(numerator=sum(a == b for a, b in known), denominator=len(known)),
        valid_kappa=kappa([(a, b) for a, b in valid]),
        known_kappa=kappa([(a, b) for a, b in known]),
        disagreement_ids=tuple(disagreements),
        left_unknown=sum(row.predicted_status == "UNKNOWN" for row in left.cases),
        right_unknown=sum(row.predicted_status == "UNKNOWN" for row in right.cases),
        left_failures=dict(Counter(row.validity for row in left.cases if row.validity != "valid")),
        right_failures=dict(
            Counter(row.validity for row in right.cases if row.validity != "valid")
        ),
        warnings=tuple(warnings),
    )
