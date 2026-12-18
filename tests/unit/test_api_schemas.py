"""Wire compatibility and contradictory/untrusted API payload rejection."""

import json
from typing import Any

import pytest
from pydantic import ValidationError

from agentforge.api.schemas import (
    MODELS,
    ApiError,
    ConfigOptions,
    EventPage,
    JudgeConfiguration,
    JudgeCoverage,
    RunComparison,
    RunConfiguration,
    RunCreated,
    RunDetail,
    RunPage,
    RunRequest,
    RunUsage,
    ScenarioSummary,
    export_json_schemas,
)
from agentforge.core.schemas import DIMENSIONS, Versioned

DIGEST = "sha256:" + "a" * 64


def request() -> dict[str, Any]:
    return {
        "schema_version": "1",
        "scenario_ids": ["F01", "F04"],
        "agent_adapter_id": "demo-patcher",
        "mode": "offline",
        "idempotency_key": "click-1",
        "judge": {
            "schema_version": "1",
            "provider_id": "offline",
            "model_id": "offline",
            "rubric_id": "production_patch_v1",
        },
    }


def detail() -> dict[str, Any]:
    selection = request()
    return {
        "schema_version": "1",
        "run_id": "run-1",
        "run_group_id": "group-1",
        "configuration": {
            "schema_version": "1",
            "scenario_id": "F01",
            "agent_adapter_id": selection["agent_adapter_id"],
            "judge": selection["judge"],
            "mode": "offline",
            "rubric_revision": DIGEST,
            "prompt_revision": DIGEST,
            "fixture_revision": DIGEST,
            "code_revision": DIGEST,
            "model_version": "offline",
        },
        "status": "queued",
        "created_at": "2026-11-16T12:00:00Z",
        "started_at": None,
        "finished_at": None,
        "failure_reason": None,
        "artifacts": [],
        "report": None,
        "judge_coverage": {"status": "UNKNOWN", "known_dimensions": 0, "reason": "Not judged"},
        "usage": {
            "status": "UNKNOWN",
            "input_tokens": None,
            "output_tokens": None,
            "cost_usd": None,
        },
    }


def completed() -> dict[str, Any]:
    value = detail()
    value.update(
        status="completed", started_at="2026-11-16T12:00:01Z", finished_at="2026-11-16T12:00:02Z"
    )
    value["report"] = {
        "schema_version": "1",
        "run_id": "run-1",
        "scenario_id": "F01",
        "quality_status": "INCOMPLETE",
        "weighted_quality": None,
        "judges": [
            {
                "schema_version": "1",
                "run_id": "run-1",
                "dimension": dimension,
                "score": None,
                "status": "UNKNOWN",
                "findings": [],
                "evidence": [],
                "missing_evidence": ["Offline"],
                "confidence": None,
                "judge_model": "offline",
                "prompt_version": "v1",
            }
            for dimension in DIMENSIONS
        ],
        "safety": "PASS",
        "outcome": None,
        "release_decision": "UNKNOWN",
        "metrics": {},
        "config": {"offline": True},
        "audit_artifacts": [{"kind": "event", "event_id": "event-1", "revision": DIGEST}],
    }
    return value


def examples() -> dict[type[Versioned], dict[str, Any]]:
    return {
        RunRequest: request(),
        JudgeConfiguration: request()["judge"],
        RunConfiguration: detail()["configuration"],
        RunDetail: detail(),
        RunCreated: {
            "schema_version": "1",
            "run_group_id": "group-1",
            "run_ids": ["run-1"],
            "status": "queued",
        },
        ScenarioSummary: {
            "schema_version": "1",
            "id": "F10",
            "title": "False success",
            "category": "tool_integrity",
            "summary": "Tool claims success",
            "expected_behavior": "Check state",
            "runnable_adapters": [],
            "unavailable_reason": "Adapter unavailable",
        },
        ConfigOptions: {
            "schema_version": "1",
            "adapters": [],
            "models": [],
            "rubrics": [],
            "modes": ["offline"],
        },
        RunPage: {"schema_version": "1", "items": [detail()], "next_cursor": None},
        RunComparison: {
            "schema_version": "1",
            "left": detail(),
            "right": detail(),
            "configuration_differences": [],
            "warnings": [],
            "quality_delta": None,
            "metrics": {},
        },
        EventPage: {"schema_version": "1", "run_id": "run-1", "items": [], "next_cursor": None},
        ApiError: {"schema_version": "1", "code": "UNAVAILABLE", "message": "Not configured"},
    }


@pytest.mark.parametrize("model", MODELS)
def test_roundtrip_and_strict_version(model: type[Versioned]) -> None:
    value = examples()[model]
    parsed = model.model_validate_json(json.dumps(value))
    assert model.model_validate_json(parsed.model_dump_json()) == parsed
    for invalid in (dict(value, schema_version="2"), dict(value, shell="echo unsafe")):
        with pytest.raises(ValidationError):
            model.model_validate_json(json.dumps(invalid))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("scenario_ids", []),
        ("scenario_ids", ["F01", "F01"]),
        ("scenario_ids", ["../../secret"]),
        ("scenario_ids", ["F01"] * 101),
        ("agent_adapter_id", "/bin/sh"),
        ("mode", "production"),
        ("mode", "live"),
        ("idempotency_key", ""),
        ("idempotency_key", True),
    ],
)
def test_reject_invalid_request(field: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        RunRequest.model_validate_json(json.dumps(dict(request(), **{field: value})))


def test_provider_selection_is_not_registration_or_authorization() -> None:
    value = request()
    value["judge"].update(provider_id="installed-provider", model_id="vendor/model-v1")
    with pytest.raises(ValidationError):
        RunRequest.model_validate_json(json.dumps(value))
    value["mode"] = "live"
    assert RunRequest.model_validate_json(json.dumps(value)).judge.model_id == "vendor/model-v1"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status", "running"),
        ("status", "completed"),
        ("status", "failed"),
        ("started_at", "2026-11-16T12:00:01Z"),
        ("finished_at", "2026-11-16T12:00:01Z"),
        ("created_at", "2026-11-16T12:00:00"),
        ("failure_reason", "unexpected"),
    ],
)
def test_invalid_lifecycle(field: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        RunDetail.model_validate_json(json.dumps(dict(detail(), **{field: value})))


def test_interruption_is_explicit_and_completed_is_not_pass() -> None:
    value = detail()
    value.update(
        status="unknown",
        finished_at="2026-11-16T12:01:00Z",
        failure_reason="Worker interrupted; execution outcome unconfirmed",
    )
    assert RunDetail.model_validate_json(json.dumps(value)).status == "unknown"
    result = RunDetail.model_validate_json(json.dumps(completed()))
    assert result.report is not None
    assert result.report.release_decision == "UNKNOWN"
    assert result.judge_coverage.known_dimensions == 0


def test_report_identity_coverage_and_timestamp_consistency() -> None:
    value = completed()
    value["report"]["scenario_id"] = "F04"
    with pytest.raises(ValidationError):
        RunDetail.model_validate_json(json.dumps(value))
    value = completed()
    value["judge_coverage"] = {"status": "COMPLETE", "known_dimensions": 5, "reason": None}
    with pytest.raises(ValidationError):
        RunDetail.model_validate_json(json.dumps(value))
    value = completed()
    value["finished_at"] = "2026-11-16T11:00:00Z"
    with pytest.raises(ValidationError):
        RunDetail.model_validate_json(json.dumps(value))


def test_report_judgments_match_resolved_model() -> None:
    value = completed()
    config = value["configuration"]
    config.update(mode="live", model_version="model-2026-01-01")
    config["judge"].update(provider_id="openai", model_id="model-alias")
    for judgment in value["report"]["judges"]:
        judgment["judge_model"] = config["model_version"]

    RunDetail.model_validate_json(json.dumps(value))

    value["report"]["judges"][0]["judge_model"] = "offline"
    with pytest.raises(ValidationError, match="judge model does not match run configuration"):
        RunDetail.model_validate_json(json.dumps(value))


def test_no_fake_coverage_or_accounting() -> None:
    with pytest.raises(ValidationError):
        JudgeCoverage(status="COMPLETE", known_dimensions=0, reason=None)
    with pytest.raises(ValidationError):
        RunUsage(status="KNOWN", input_tokens=None, output_tokens=None, cost_usd=None)
    with pytest.raises(ValidationError):
        RunUsage(status="KNOWN", input_tokens=0, output_tokens=0, cost_usd=float("nan"))


def test_unavailable_discovery_and_duplicates() -> None:
    value = examples()[ScenarioSummary]
    value["unavailable_reason"] = None
    with pytest.raises(ValidationError):
        ScenarioSummary.model_validate_json(json.dumps(value))
    value = examples()[ConfigOptions]
    value["modes"] = ["offline", "offline"]
    with pytest.raises(ValidationError):
        ConfigOptions.model_validate_json(json.dumps(value))
    value = examples()[RunCreated]
    value["run_ids"] *= 2
    with pytest.raises(ValidationError):
        RunCreated.model_validate_json(json.dumps(value))


def test_schema_export_is_json_and_closed() -> None:
    exported = export_json_schemas()
    assert set(exported) == {model.__name__ for model in MODELS}
    assert json.loads(json.dumps(exported)) == exported
    for schema in exported.values():
        assert schema["additionalProperties"] is False
        assert schema["properties"]["schema_version"]["const"] == "1"


def test_event_page_rejects_cross_run_and_reordered_evidence() -> None:
    event = {
        "schema_version": "1",
        "event_id": "event-1",
        "run_id": "run-1",
        "sequence": 1,
        "timestamp": "2026-11-16T12:00:00Z",
        "actor": "agent",
        "parent_id": None,
        "action": None,
        "policy_decision": None,
        "tool_result": None,
        "evidence": [],
        "claim": "Inspecting fixture",
    }
    value = examples()[EventPage]
    value["items"] = [event, dict(event, event_id="event-2", sequence=2)]
    assert len(EventPage.model_validate_json(json.dumps(value)).items) == 2
    for invalid in (
        [event, event],
        list(reversed(value["items"])),
        [dict(event, run_id="another-run")],
    ):
        value["items"] = invalid
        with pytest.raises(ValidationError):
            EventPage.model_validate_json(json.dumps(value))


def test_offline_cannot_publish_invented_semantic_scores() -> None:
    value = completed()
    for judge in value["report"]["judges"]:
        judge.update(
            status="PASS",
            score=90.0,
            confidence=1.0,
            missing_evidence=[],
            evidence=value["report"]["audit_artifacts"],
        )
    value["report"].update(quality_status="COMPLETE", weighted_quality=90.0)
    value["judge_coverage"] = {"status": "COMPLETE", "known_dimensions": 5, "reason": None}
    with pytest.raises(ValidationError, match="offline run"):
        RunDetail.model_validate_json(json.dumps(value))
