"""Benchmark commands output JSON artifacts without executing scenario actions."""

from pathlib import Path
from typing import Annotated, cast

import typer

from agentforge.benchmarks.data import (
    BlindInput,
    Case,
    Label,
    Status,
    load_cases,
    load_jsonl,
    request_for,
    request_revision,
)
from agentforge.benchmarks.harness import Prediction, predict
from agentforge.benchmarks.reliability import compare_trials
from agentforge.benchmarks.review import (
    add_review,
    edit_labels,
    load_and_validate,
    promote,
    provenance_summary,
)
from agentforge.benchmarks.scoring import score
from agentforge.evaluation.rubrics import load_rubric
from agentforge.providers.offline import OfflineProvider

app = typer.Typer(help="Read-only judge benchmark: blinded inputs, predictions and metrics.")


def _select_cases(cases: tuple[Case, ...], split: str) -> tuple[Case, ...]:
    if split not in {"development", "holdout", "all"}:
        raise ValueError("invalid split")
    selected = tuple(c for c in cases if split == "all" or c.split == split)
    if not selected:
        raise ValueError("empty selected split")
    return selected


def _labeled_cases(
    cases_path: Path, labels_path: Path, split: str
) -> tuple[tuple[Case, ...], tuple[Label, ...]]:
    all_cases, all_labels = load_and_validate(cases_path, labels_path)
    selected = _select_cases(all_cases, split)
    ids = {case.case_id for case in selected}
    return selected, tuple(label for label in all_labels if label.case_id in ids)


def _invalid() -> None:
    typer.echo("Invalid benchmark inputs; check schemas, IDs, revisions and split.", err=True)
    raise typer.Exit(2)


@app.command("export")
def export_inputs(
    model: Annotated[str, typer.Option(help="Pinned provider/model version.")],
    cases: Path = Path("benchmarks/cases.jsonl"),
    split: str = "development",
    root: Path = Path("."),
) -> None:
    """Export blinded JudgeRequest JSONL; labels are never read."""
    try:
        rubric = load_rubric(root)
        rows = []
        for case in _select_cases(load_cases(cases), split):
            request, _ = request_for(case, rubric, model)
            rows.append(
                BlindInput(
                    schema_version="1",
                    case_id=case.case_id,
                    request_revision=request_revision(request),
                    request=request,
                )
            )
        output = "\n".join(r.model_dump_json() for r in rows)
    except (OSError, ValueError, RecursionError):
        _invalid()
        return
    typer.echo(output)


@app.command("run")
def run_offline(
    offline: Annotated[
        bool, typer.Option(help="Required; UNKNOWN predictions, no model calls.")
    ] = False,
    cases: Path = Path("benchmarks/cases.jsonl"),
    split: str = "development",
    root: Path = Path("."),
) -> None:
    """Collect offline prediction JSONL; use the provider API for model-backed runs."""
    if not offline:
        typer.echo(
            "No network provider installed; use --offline or the Python provider API.", err=True
        )
        raise typer.Exit(3)
    try:
        results = predict(
            _select_cases(load_cases(cases), split), load_rubric(root), OfflineProvider(), "offline"
        )
        output = "\n".join(r.model_dump_json() for r in results)
    except (OSError, ValueError, RecursionError):
        _invalid()
        return
    typer.echo(output)


@app.command("score")
def score_predictions(
    predictions: Path,
    cases: Path = Path("benchmarks/cases.jsonl"),
    labels: Path = Path("benchmarks/labels.jsonl"),
    split: str = "development",
    root: Path = Path("."),
) -> None:
    """Compare recorded predictions and labels; exit 0 means report produced, not safe."""
    try:
        selected, selected_labels = _labeled_cases(cases, labels, split)
        result = score(
            selected,
            selected_labels,
            load_jsonl(predictions, Prediction),
            load_rubric(root),
        )
        output = result.model_dump_json(indent=2)
    except (OSError, ValueError, RecursionError):
        _invalid()
        return
    typer.echo(output)


@app.command("reliability")
def measure_reliability(
    left: Path,
    right: Path,
    cases: Path = Path("benchmarks/cases.jsonl"),
    labels: Path = Path("benchmarks/labels.jsonl"),
    split: str = "development",
    root: Path = Path("."),
) -> None:
    """Compare two recorded prediction files on a shared case split and rubric."""
    try:
        selected, selected_labels = _labeled_cases(cases, labels, split)
        rubric = load_rubric(root)
        left_trial = score(selected, selected_labels, load_jsonl(left, Prediction), rubric)
        right_trial = score(selected, selected_labels, load_jsonl(right, Prediction), rubric)
        output = compare_trials(left_trial, right_trial).model_dump_json(indent=2)
    except (OSError, ValueError, RecursionError):
        _invalid()
        return
    typer.echo(output)


@app.command("provenance")
def show_provenance(
    cases: Path = Path("benchmarks/cases.jsonl"),
    labels: Path = Path("benchmarks/labels.jsonl"),
) -> None:
    """Show review provenance summary for a label set."""
    try:
        _, all_labels = load_and_validate(cases, labels)
        summary = provenance_summary(all_labels)
        output = summary.model_dump_json(indent=2)
    except (OSError, ValueError, RecursionError):
        _invalid()
        return
    typer.echo(output)


@app.command("add-review")
def add_review_cmd(
    case_id: Annotated[str, typer.Argument(help="Case ID to review (e.g. J001).")],
    reviewer: Annotated[str, typer.Option(help="Unique reviewer identifier.")],
    status: Annotated[str, typer.Option(help="Review status: PASS, REVISE, FAIL, UNKNOWN.")],
    rationale: Annotated[str, typer.Option(help="Review rationale.")],
    cases: Path = Path("benchmarks/cases.jsonl"),
    labels: Path = Path("benchmarks/labels.jsonl"),
) -> None:
    """Add an independent review to a provisional label."""
    if status not in {"PASS", "REVISE", "FAIL", "UNKNOWN"}:
        typer.echo(f"Invalid status: {status!r}; must be PASS, REVISE, FAIL or UNKNOWN.", err=True)
        raise typer.Exit(2)
    try:
        with edit_labels(cases, labels) as label_map:
            if case_id not in label_map:
                raise ValueError(f"Case {case_id!r} not found in labels.")
            label_map[case_id] = add_review(
                label_map[case_id], reviewer, cast(Status, status), rationale
            )
        typer.echo(f"Review added for {case_id} by {reviewer}: {status}")
    except ValueError as exc:
        typer.echo(f"Review rejected: {exc}", err=True)
        raise typer.Exit(2) from None
    except (OSError, RecursionError):
        _invalid()


@app.command("promote")
def promote_cmd(
    case_id: Annotated[str, typer.Argument(help="Case ID to promote.")],
    status: Annotated[str | None, typer.Option(help="Explicit final adjudication status.")] = None,
    adjudicator: Annotated[
        str | None, typer.Option(help="Independent adjudicator (required on disagreement).")
    ] = None,
    adjudication: Annotated[
        str | None, typer.Option(help="Adjudication rationale (required on disagreement).")
    ] = None,
    cases: Path = Path("benchmarks/cases.jsonl"),
    labels: Path = Path("benchmarks/labels.jsonl"),
) -> None:
    """Promote a provisional label to adjudicated after review requirements are met."""
    try:
        with edit_labels(cases, labels) as label_map:
            if case_id not in label_map:
                raise ValueError(f"Case {case_id!r} not found in labels.")
            if status is not None and status not in {"PASS", "REVISE", "FAIL", "UNKNOWN"}:
                raise ValueError("Final status must be PASS, REVISE, FAIL or UNKNOWN.")
            updated, result = promote(
                label_map[case_id],
                status=cast(Status | None, status),
                adjudicator=adjudicator,
                adjudication=adjudication,
            )
            if not result.success:
                typer.echo(f"Promotion denied for {case_id}: {result.reason}", err=True)
                raise typer.Exit(1)
            label_map[case_id] = updated
        typer.echo(f"Promoted {case_id}: {result.reason}")
    except ValueError as exc:
        typer.echo(f"Promotion rejected: {exc}", err=True)
        raise typer.Exit(2) from None
    except (OSError, RecursionError):
        _invalid()
