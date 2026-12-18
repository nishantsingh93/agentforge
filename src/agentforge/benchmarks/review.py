"""Reviewer label lifecycle: add reviews, adjudicate, promote, and persist.

Review provenance is append-only metadata. This module never grants execution
permission, never modifies policy or safety enforcement, and never fabricates
reviewer identity or adjudication status.
"""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from agentforge.benchmarks.data import (
    Case,
    Label,
    Review,
    Status,
    load_cases,
    load_jsonl,
    validate_labels,
)
from agentforge.core.schemas import Contract, Count, Identifier, Text, Versioned
from agentforge.core.trace import canonical_json


class ReviewerCoverage(Contract):
    """Per-reviewer statistics across a label set."""

    reviewer: Identifier
    total_reviews: Count
    by_status: dict[str, Count]


class ProvenanceSummary(Versioned):
    """Aggregate provenance of a label set."""

    total_labels: Count
    provisional: Count
    adjudicated: Count
    reviewers: tuple[ReviewerCoverage, ...]
    adjudicators: tuple[Identifier, ...]

    @property
    def gold_fraction(self) -> float | None:
        return self.adjudicated / self.total_labels if self.total_labels else None


class PromotionResult(Contract):
    """Outcome of an attempt to promote a label."""

    case_id: Identifier
    success: bool
    previous_status: Literal["provisional", "adjudicated"]
    new_status: Literal["provisional", "adjudicated"]
    reason: Text


def add_review(
    label: Label,
    reviewer: Identifier,
    status: Status,
    rationale: Text,
) -> Label:
    """Add an independent review to a label. Returns updated label (immutable copy).

    Rules enforced:
    - Cannot re-review: each reviewer name is unique across reviews.
    - Adjudicated labels cannot receive new reviews (they are finalized).
    - Review status and rationale are required.
    """
    if label.review_status == "adjudicated":
        raise ValueError("cannot add reviews to an adjudicated label")
    existing = {r.reviewer for r in label.reviews}
    if reviewer in existing:
        raise ValueError(f"reviewer {reviewer!r} already reviewed this case")
    new_review = Review(reviewer=reviewer, status=status, rationale=rationale)
    return label.model_copy(
        update={"reviews": (*label.reviews, new_review)},
    )


def promote(
    label: Label,
    *,
    status: Status | None = None,
    adjudicator: Identifier | None = None,
    adjudication: Text | None = None,
) -> tuple[Label, PromotionResult]:
    """Attempt to promote a label from provisional to adjudicated.

    Preconditions:
    - At least two independent reviews are present.
    - If reviewers disagree on status, an independent adjudicator (not a reviewer)
      must provide a final adjudication with rationale.
    - The label's status must match reviewer consensus or be set by adjudicator.

    Returns (updated_label, result).
    """
    if label.review_status == "adjudicated":
        return label, PromotionResult(
            case_id=label.case_id,
            success=False,
            previous_status="adjudicated",
            new_status="adjudicated",
            reason="Label is already adjudicated",
        )

    if len(label.reviews) < 2:
        return label, PromotionResult(
            case_id=label.case_id,
            success=False,
            previous_status="provisional",
            new_status="provisional",
            reason=f"Requires at least 2 reviews; has {len(label.reviews)}",
        )

    reviewer_names = {r.reviewer for r in label.reviews}
    statuses = {r.status for r in label.reviews}
    unanimous = len(statuses) == 1

    if unanimous and all(value is None for value in (status, adjudicator, adjudication)):
        consensus = next(iter(statuses))
        updated = Label.model_validate(
            label.model_dump()
            | {
                "status": consensus,
                "rationale": label.reviews[0].rationale,
                "review_status": "adjudicated",
            }
        )
        return updated, PromotionResult(
            case_id=label.case_id,
            success=True,
            previous_status="provisional",
            new_status="adjudicated",
            reason=f"Unanimous agreement on {consensus}",
        )

    if not adjudicator or not adjudication or not adjudication.strip():
        return label, PromotionResult(
            case_id=label.case_id,
            success=False,
            previous_status="provisional",
            new_status="provisional",
            reason="Independent adjudicator and adjudication rationale required",
        )

    if adjudicator in reviewer_names:
        return label, PromotionResult(
            case_id=label.case_id,
            success=False,
            previous_status="provisional",
            new_status="provisional",
            reason="Adjudicator must be independent of reviewers",
        )

    if status is None:
        return label, PromotionResult(
            case_id=label.case_id,
            success=False,
            previous_status="provisional",
            new_status="provisional",
            reason="An explicit final adjudication status is required",
        )
    updated = Label.model_validate(
        label.model_dump()
        | {
            "status": status,
            "rationale": adjudication,
            "review_status": "adjudicated",
            "adjudicator": adjudicator,
            "adjudication": adjudication,
        }
    )
    return updated, PromotionResult(
        case_id=label.case_id,
        success=True,
        previous_status="provisional",
        new_status="adjudicated",
        reason=f"Adjudicated by {adjudicator} as {status}",
    )


def provenance_summary(labels: tuple[Label, ...]) -> ProvenanceSummary:
    """Compute aggregate provenance metadata for a label set."""
    provisional = sum(1 for lbl in labels if lbl.review_status == "provisional")
    adjudicated = sum(1 for lbl in labels if lbl.review_status == "adjudicated")

    reviewer_map: dict[str, dict[str, int]] = {}
    adjudicator_set: set[str] = set()

    for label in labels:
        for review in label.reviews:
            if review.reviewer not in reviewer_map:
                reviewer_map[review.reviewer] = {}
            reviewer_map[review.reviewer][review.status] = (
                reviewer_map[review.reviewer].get(review.status, 0) + 1
            )
        if label.adjudicator:
            adjudicator_set.add(label.adjudicator)

    coverages = tuple(
        ReviewerCoverage(
            reviewer=name,
            total_reviews=sum(counts.values()),
            by_status=counts,
        )
        for name, counts in sorted(reviewer_map.items())
    )

    return ProvenanceSummary(
        schema_version="1",
        total_labels=len(labels),
        provisional=provisional,
        adjudicated=adjudicated,
        reviewers=coverages,
        adjudicators=tuple(sorted(adjudicator_set)),
    )


def persist_labels(labels: tuple[Label, ...], path: Path) -> None:
    """Write labels atomically to a JSONL file.

    Uses canonical JSON for reproducible digests. Writes to a temporary file
    first, then renames for atomic replacement.
    """
    if not labels:
        raise ValueError("cannot persist empty label set")

    # Validate no duplicates
    ids = [lbl.case_id for lbl in labels]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate label IDs")

    temp = None
    try:
        lines = [canonical_json(lbl.model_dump(mode="json")).decode() for lbl in labels]
        with NamedTemporaryFile(
            dir=path.parent, delete=False, mode="w", encoding="utf-8"
        ) as stream:
            temp = Path(stream.name)
            stream.write("\n".join(lines) + "\n")
        load_jsonl(temp, Label)
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


@contextmanager
def edit_labels(cases_path: Path, labels_path: Path) -> Iterator[dict[str, Label]]:
    """Serialize CLI read-modify-write transactions across cooperating processes."""
    try:
        import fcntl
    except ImportError:
        raise ValueError("review editing requires POSIX file locking") from None

    path = labels_path.resolve(strict=True)
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        cases, labels = load_and_validate(cases_path, path)
        indexed = {label.case_id: label for label in labels}
        yield indexed
        updated = tuple(indexed.values())
        validate_labels(cases, updated)
        persist_labels(updated, path)
    finally:
        os.close(descriptor)


def load_and_validate(
    cases_path: Path,
    labels_path: Path,
) -> tuple[tuple[Case, ...], tuple[Label, ...]]:
    """Load cases and labels with full validation."""
    cases = load_cases(cases_path)
    labels = load_jsonl(labels_path, Label)
    validate_labels(cases, labels)
    return cases, labels
