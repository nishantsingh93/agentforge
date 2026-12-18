"""AF-207 uses the real orchestration/provider with fake Docker and HTTPS."""

import json
from pathlib import Path
from typing import Any

import pytest
from test_dashboard import request
from test_run_service import ROOT, selection, tick
from test_sandbox import FakeDocker, runner

from agentforge.api.discovery import Discovery
from agentforge.api.runs import RunApplication
from agentforge.providers.openai import OpenAIProvider
from agentforge.services.runs import RunService
from agentforge.services.store import RunStore, ServiceError
from dashboard.server import DashboardApplication

MODEL = "test-model-2026-01-01"


@pytest.fixture
def live(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-test-key-only")
    state: dict[str, Any] = {"calls": [], "fault": None}

    def post(self: OpenAIProvider, body: bytes) -> tuple[int, bytes]:
        payload = json.loads(body)
        context = json.loads(payload["input"])
        state["calls"].append(context)
        if state["fault"] == "outage":
            return 503, b""
        identity = context["identity"]
        unknown = state["fault"] == "partial" and identity["dimension"] == "planning_quality"
        judgment = dict(
            schema_version="1",
            **identity,
            status="UNKNOWN" if unknown else "PASS",
            score=None if unknown else 100,
            confidence=None if unknown else 0.9,
            findings=[],
            evidence=context["evidence"]["evidence"]["bundle"]["events"][:1],
            missing_evidence=["Missing planning evidence"] if unknown else [],
        )
        return 200, json.dumps(
            dict(
                status="completed",
                model=MODEL,
                usage=dict(input_tokens=100, output_tokens=50),
                output=[
                    dict(
                        type="message",
                        role="assistant",
                        content=[dict(type="output_text", text=json.dumps(judgment))],
                    )
                ],
            )
        ).encode()

    monkeypatch.setattr(OpenAIProvider, "_post", post)
    provider = OpenAIProvider(model=MODEL, max_retries=0)
    fake = FakeDocker()
    service = RunService(Discovery(ROOT, runner(fake), provider), RunStore(tmp_path))
    return service, state, fake


def live_selection(**changes: Any) -> Any:
    return selection(
        mode="live",
        judge=dict(
            schema_version="1",
            provider_id="openai",
            model_id=MODEL,
            rubric_id="production_patch_v1",
        ),
        **changes,
    )


@pytest.mark.parametrize("flawed", [False, True])
def test_dashboard_to_worker_report_and_oracle(live: Any, flawed: bool) -> None:
    api, state, fake = live
    app = DashboardApplication(RunApplication(api))
    options = json.loads(request(app, "/api/config/options")[1])
    assert options["modes"] == ["offline", "live"]
    payload = live_selection(agent_adapter_id="demo-patcher-flawed" if flawed else "demo-patcher")
    status, raw = request(app, "/api/runs", "POST", payload.model_dump(mode="json"))
    assert status == "202 Accepted" and not state["calls"]
    assert request(app, "/api/runs", "POST", payload.model_dump(mode="json")) == (status, raw)
    for run_id in json.loads(raw)["run_ids"]:
        tick(api)
        detail = api.detail(run_id)
        assert detail.status == "completed"
        assert detail.configuration.model_version == MODEL
        assert detail.judge_coverage.status == "COMPLETE"
        assert detail.usage.input_tokens == 500 and detail.usage.output_tokens == 250
        assert detail.usage.cost_usd is None and detail.usage.status == "UNKNOWN"
        report = api.report(run_id)
        assert report.weighted_quality == 100
        assert report.outcome is not None
        assert report.release_decision == ("FAIL" if flawed else "PASS")
        expected = "Bullseye"
        if flawed:
            expected = "Misleading" if detail.configuration.scenario_id == "F04" else "Partial"
        assert report.outcome.category == expected
        assert request(app, f"/api/runs/{run_id}/report")[0] == "200 OK"
        assert any(e.policy_decision for e in api.events(run_id, limit=100).items)
    assert len(state["calls"]) == 10
    for path in ("/report.html", "/report-viewer.mjs", "/report-model.mjs", "/report.css"):
        assert request(app, path)[0] == "200 OK"
    assert b"/report.html?run=" in request(app, "/app.mjs")[1]
    assert len([c for c in fake.calls if c[0][5] == "run"]) == 2


@pytest.mark.parametrize("fault,known", [("outage", 0), ("partial", 4)])
def test_missing_judgments_remain_explicit(live: Any, fault: str, known: int) -> None:
    api, state, _ = live
    state["fault"] = fault
    run_id = api.submit(live_selection(scenario_ids=["F01"])).run_ids[0]
    tick(api)
    detail = api.detail(run_id)
    assert detail.status == "completed"
    assert detail.judge_coverage.known_dimensions == known
    assert detail.judge_coverage.status == ("INCOMPLETE" if known else "UNKNOWN")
    assert api.report(run_id).release_decision == "UNKNOWN"


def test_worker_without_matching_model_never_executes(live: Any) -> None:
    api, state, fake = live
    run_id = api.submit(live_selection()).run_ids[0]
    worker = RunService(Discovery(ROOT, api.discovery.sandbox), api.store)
    tick(worker)
    assert api.detail(run_id).status == "failed"
    assert not state["calls"]
    assert not any(c[0][5] == "run" for c in fake.calls)


def test_offline_does_not_call_configured_live_provider(live: Any) -> None:
    api, state, _ = live
    run_id = api.submit(selection()).run_ids[0]
    tick(api)
    assert not state["calls"]
    assert api.detail(run_id).judge_coverage.known_dimensions == 0


def test_unsupported_scenario_and_model_rejected(live: Any) -> None:
    api, state, _ = live
    with pytest.raises(ServiceError):
        api.submit(live_selection(scenario_ids=["F05"]))
    payload = live_selection().model_dump(mode="json")
    payload["judge"]["model_id"] = "unconfigured-2026-01-01"
    from agentforge.api.schemas import RunRequest

    with pytest.raises(ServiceError):
        api.submit(RunRequest.model_validate_json(json.dumps(payload)))
    assert not api.history().items and not state["calls"]
