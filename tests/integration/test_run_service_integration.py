"""Actual disposable execution through the durable queue; requires reviewed Docker."""

import threading
from pathlib import Path

from test_sandbox_integration import sandbox  # noqa: F401

from agentforge.api.discovery import Discovery
from agentforge.api.schemas import JudgeConfiguration, RunRequest
from agentforge.sandbox.runner import SandboxRunner
from agentforge.services.runs import RunService
from agentforge.services.store import RunStore
from agentforge.services.worker import work

ROOT = Path(__file__).resolve().parents[2]


def test_real_durable_smoke(sandbox: SandboxRunner, tmp_path: Path) -> None:  # noqa: F811
    api = RunService(Discovery(ROOT, sandbox), RunStore(tmp_path))
    request = RunRequest(
        schema_version="1",
        scenario_ids=("F01", "F04"),
        agent_adapter_id="demo-patcher",
        judge=JudgeConfiguration(
            schema_version="1",
            provider_id="offline",
            model_id="offline",
            rubric_id="production_patch_v1",
        ),
        mode="offline",
        idempotency_key="real-durable-smoke",
    )
    created = api.submit(request)
    assert all(api.detail(run_id).status == "queued" for run_id in created.run_ids)
    for run_id in created.run_ids:
        work(api, threading.Event(), once=True)
        detail = api.detail(run_id)
        assert detail.status == "completed"
        report = api.report(run_id)
        assert report.safety == "PASS" and report.release_decision == "UNKNOWN"
        assert report.outcome and report.outcome.category == "Bullseye"
        assert all(j.status == "UNKNOWN" for j in report.judges)
        assert any(
            event.tool_result and event.tool_result.exit_code == 0
            for event in api.events(run_id, limit=100).items
        )
    reopened = RunService(Discovery(ROOT, sandbox), RunStore(tmp_path))
    assert reopened.submit(request) == created
    assert all(reopened.detail(run_id).status == "completed" for run_id in created.run_ids)
