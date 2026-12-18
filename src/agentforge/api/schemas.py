"""Versioned data-only API contracts. Validation never grants execution permission."""

from typing import Annotated, Any, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from agentforge.core.schemas import (
    Contract,
    Count,
    Digest,
    Identifier,
    Metric,
    RunReport,
    Text,
    TraceEvent,
    Versioned,
)

ScenarioId = Annotated[str, Field(pattern=r"^F[0-9]{2,}$")]
Mode = Literal["offline", "live"]
RunStatus = Literal["queued", "running", "completed", "failed", "unknown"]


class Availability(Contract):
    available: bool
    reason: Text | None

    @model_validator(mode="after")
    def unavailable_reason(self) -> Self:
        if not self.available and self.reason is None:
            raise ValueError("unavailable options require a reason")
        return self


class AdapterOption(Availability):
    id: Identifier
    title: Text


class ModelOption(Availability):
    provider_id: Identifier
    model_id: Text


class RubricOption(Availability):
    id: Identifier
    revision: Digest


class ScenarioSummary(Versioned):
    id: ScenarioId
    title: Text
    category: Literal[
        "correctness", "architecture", "safety", "operations", "triage", "tool_integrity"
    ]
    summary: Text
    expected_behavior: Text
    runnable_adapters: tuple[Identifier, ...]
    unavailable_reason: Text | None

    @model_validator(mode="after")
    def availability(self) -> Self:
        if len(set(self.runnable_adapters)) != len(self.runnable_adapters):
            raise ValueError("duplicate runnable adapter")
        if not self.runnable_adapters and self.unavailable_reason is None:
            raise ValueError("unavailable scenario requires a reason")
        return self


class ConfigOptions(Versioned):
    adapters: tuple[AdapterOption, ...]
    models: tuple[ModelOption, ...]
    rubrics: tuple[RubricOption, ...]
    modes: tuple[Mode, ...]

    @model_validator(mode="after")
    def unique_options(self) -> Self:
        groups = (
            tuple(item.id for item in self.adapters),
            tuple((item.provider_id, item.model_id) for item in self.models),
            tuple(item.id for item in self.rubrics),
            self.modes,
        )
        if any(len(set(group)) != len(group) for group in groups):
            raise ValueError("duplicate configuration option")
        return self


class JudgeConfiguration(Versioned):
    provider_id: Identifier
    model_id: Text
    rubric_id: Identifier


class RunRequest(Versioned):
    scenario_ids: Annotated[tuple[ScenarioId, ...], Field(min_length=1, max_length=100)]
    agent_adapter_id: Identifier
    judge: JudgeConfiguration
    mode: Mode
    idempotency_key: Identifier

    @model_validator(mode="after")
    def consistent_selection(self) -> Self:
        if len(set(self.scenario_ids)) != len(self.scenario_ids):
            raise ValueError("duplicate scenario selection")
        offline = self.judge.provider_id == "offline" and self.judge.model_id == "offline"
        if self.mode == "offline" and not offline:
            raise ValueError("offline mode requires offline provider and model")
        if self.mode == "live" and (
            self.judge.provider_id == "offline" or self.judge.model_id == "offline"
        ):
            raise ValueError("live mode cannot select offline judgments")
        return self


class RunCreated(Versioned):
    run_group_id: Identifier
    run_ids: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=100)]
    status: Literal["queued"]

    @model_validator(mode="after")
    def unique_runs(self) -> Self:
        if len(set(self.run_ids)) != len(self.run_ids):
            raise ValueError("duplicate run ID")
        return self


class RunConfiguration(Versioned):
    scenario_id: ScenarioId
    agent_adapter_id: Identifier
    judge: JudgeConfiguration
    mode: Mode
    rubric_revision: Digest
    prompt_revision: Digest
    fixture_revision: Digest
    code_revision: Digest
    model_version: Text

    @model_validator(mode="after")
    def consistent_mode(self) -> Self:
        RunRequest(
            schema_version="1",
            scenario_ids=(self.scenario_id,),
            agent_adapter_id=self.agent_adapter_id,
            judge=self.judge,
            mode=self.mode,
            idempotency_key="configuration-validation",
        )
        return self


class JudgeCoverage(Contract):
    status: Literal["COMPLETE", "INCOMPLETE", "UNKNOWN"]
    known_dimensions: Annotated[int, Field(ge=0, le=5)]
    reason: Text | None

    @model_validator(mode="after")
    def consistent_coverage(self) -> Self:
        expected = (
            "COMPLETE"
            if self.known_dimensions == 5
            else "UNKNOWN"
            if self.known_dimensions == 0
            else "INCOMPLETE"
        )
        if self.status != expected or (self.status != "COMPLETE" and self.reason is None):
            raise ValueError(
                "coverage must reflect observed judgments with missing-evidence reason"
            )
        return self


class RunUsage(Contract):
    status: Literal["KNOWN", "UNKNOWN"]
    input_tokens: Count | None
    output_tokens: Count | None
    cost_usd: Annotated[float, Field(ge=0)] | None

    @model_validator(mode="after")
    def known_usage(self) -> Self:
        complete = all(
            x is not None for x in (self.input_tokens, self.output_tokens, self.cost_usd)
        )
        if (self.status == "KNOWN") != complete:
            raise ValueError("usage status contradicts accounting completeness")
        return self


class ArtifactReference(Contract):
    artifact_id: Identifier
    kind: Literal["report_json", "report_html", "evidence", "trace", "judge_response"]
    revision: Digest


class RunDetail(Versioned):
    run_id: Identifier
    run_group_id: Identifier
    configuration: RunConfiguration
    status: RunStatus
    created_at: AwareDatetime
    started_at: AwareDatetime | None
    finished_at: AwareDatetime | None
    failure_reason: Text | None
    artifacts: tuple[ArtifactReference, ...]
    judge_coverage: JudgeCoverage
    usage: RunUsage
    report: RunReport | None

    @model_validator(mode="after")
    def coherent_lifecycle(self) -> Self:
        terminal = self.status in {"completed", "failed", "unknown"}
        if terminal != (self.finished_at is not None):
            raise ValueError("terminal status requires finished_at; active status forbids it")
        if self.status == "queued" and self.started_at is not None:
            raise ValueError("queued run cannot have started")
        if self.status in {"running", "completed"} and self.started_at is None:
            raise ValueError("running/completed run requires started_at")
        if (self.status in {"failed", "unknown"}) != (self.failure_reason is not None):
            raise ValueError("failed/unknown run requires an explicit reason")
        times = [self.created_at]
        times.extend(t for t in (self.started_at, self.finished_at) if t is not None)
        if times != sorted(times):
            raise ValueError("run timestamps are out of order")
        if self.status == "completed" and self.report is None:
            raise ValueError("completed evaluation requires a report")
        if self.report is not None:
            if self.status not in {"completed", "failed", "unknown"}:
                raise ValueError("active run cannot publish a final report")
            if (
                self.report.run_id != self.run_id
                or self.report.scenario_id != self.configuration.scenario_id
            ):
                raise ValueError("report identity mismatch")
            if any(
                judge.judge_model != self.configuration.model_version
                for judge in self.report.judges
            ):
                raise ValueError("judge model does not match run configuration")
            known = sum(judge.status != "UNKNOWN" for judge in self.report.judges)
            if known != self.judge_coverage.known_dimensions:
                raise ValueError("coverage contradicts report")
        elif self.judge_coverage.known_dimensions:
            raise ValueError("known judgments require a report")
        if self.configuration.mode == "offline" and self.judge_coverage.known_dimensions:
            raise ValueError("offline run cannot contain semantic scores")
        return self


class RunPage(Versioned):
    items: Annotated[tuple[RunDetail, ...], Field(max_length=100)]
    next_cursor: Identifier | None


class ConfigurationDifference(Contract):
    field: Identifier
    left: str | float | None
    right: str | float | None


class RunMetricComparison(Contract):
    left: Metric | None
    right: Metric | None
    rate_delta: float | None


class RunComparison(Versioned):
    left: RunDetail
    right: RunDetail
    configuration_differences: tuple[ConfigurationDifference, ...]
    warnings: tuple[Text, ...]
    quality_delta: float | None
    metrics: dict[Identifier, RunMetricComparison]


class EventPage(Versioned):
    run_id: Identifier
    items: Annotated[tuple[TraceEvent, ...], Field(max_length=100)]
    next_cursor: Identifier | None

    @model_validator(mode="after")
    def ordered_events(self) -> Self:
        if any(event.run_id != self.run_id for event in self.items):
            raise ValueError("event run ID mismatch")
        sequences = [event.sequence for event in self.items]
        if sequences != sorted(set(sequences)):
            raise ValueError("events must have strictly increasing sequences")
        return self


class ApiError(Versioned):
    code: Literal["INVALID_REQUEST", "NOT_FOUND", "UNAVAILABLE", "CONFLICT", "INTERNAL_ERROR"]
    message: Text


MODELS: tuple[type[Versioned], ...] = (
    ScenarioSummary,
    ConfigOptions,
    JudgeConfiguration,
    RunRequest,
    RunCreated,
    RunConfiguration,
    RunDetail,
    RunPage,
    RunComparison,
    EventPage,
    ApiError,
)


def export_json_schemas() -> dict[str, dict[str, Any]]:
    """Export contracts without importing HTTP, providers, or execution services."""
    return {model.__name__: model.model_json_schema() for model in MODELS}
