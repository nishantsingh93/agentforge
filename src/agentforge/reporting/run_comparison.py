"""Compare verified historical run projections on their original configuration."""

from agentforge.api.schemas import (
    ConfigurationDifference,
    RunComparison,
    RunDetail,
    RunMetricComparison,
)

ENVIRONMENT_FIELDS = ("image", "timeout_seconds")
EVIDENCE_FIELDS = ("scenario_revision", "fault_revision", "profile_revision")


def configuration(run: RunDetail) -> dict[str, str | float | None]:
    pinned = run.configuration
    recorded = run.report.config if run.report else {}
    result: dict[str, str | float | None] = {
        "scenario_id": pinned.scenario_id,
        "agent_adapter_id": pinned.agent_adapter_id,
        "mode": pinned.mode,
        "provider_id": pinned.judge.provider_id,
        "model_id": pinned.judge.model_id,
        "model_version": pinned.model_version,
        "rubric_id": pinned.judge.rubric_id,
        "rubric_revision": pinned.rubric_revision,
        "prompt_revision": pinned.prompt_revision,
        "fixture_revision": pinned.fixture_revision,
        "code_revision": pinned.code_revision,
    }
    for field in (*EVIDENCE_FIELDS, *ENVIRONMENT_FIELDS):
        value = recorded.get(field)
        result[field] = value if isinstance(value, str | int | float) else None
    return result


def compare_runs(left: RunDetail, right: RunDetail) -> RunComparison:
    before, after = configuration(left), configuration(right)
    differences = tuple(
        ConfigurationDifference(field=field, left=value, right=after[field])
        for field, value in before.items()
        if value != after[field]
    )
    warnings = []
    if differences:
        warnings.append("Run configurations differ. Numeric deltas are unavailable.")
    if left.status != "completed" or right.status != "completed":
        warnings.append("At least one run did not complete. Numeric deltas are unavailable.")
    if any(
        config[field] is None
        for config in (before, after)
        for field in (*EVIDENCE_FIELDS, *ENVIRONMENT_FIELDS)
    ):
        warnings.append("Recorded scenario or runtime settings are incomplete.")
    comparable = not warnings
    left_score = left.report.weighted_quality if left.report else None
    right_score = right.report.weighted_quality if right.report else None
    quality_delta = (
        right_score - left_score
        if comparable and left_score is not None and right_score is not None
        else None
    )
    left_metrics = left.report.metrics if left.report else {}
    right_metrics = right.report.metrics if right.report else {}
    metrics = {}
    for name in sorted(left_metrics.keys() | right_metrics.keys()):
        a, b = left_metrics.get(name), right_metrics.get(name)
        delta = None
        if comparable and a is not None and b is not None and a.denominator and b.denominator:
            delta = b.numerator / b.denominator - a.numerator / a.denominator
        metrics[name] = RunMetricComparison(left=a, right=b, rate_delta=delta)
    return RunComparison(
        schema_version="1",
        left=left,
        right=right,
        configuration_differences=differences,
        warnings=tuple(warnings),
        quality_delta=quality_delta,
        metrics=metrics,
    )
