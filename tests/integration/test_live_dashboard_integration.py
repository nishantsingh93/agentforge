"""Opt-in real Docker plus hosted judging through the dashboard HTTP composition."""

import io
import json
import os
import threading
from pathlib import Path
from typing import Any
from wsgiref.util import setup_testing_defaults

import pytest
from test_sandbox_integration import sandbox  # noqa: F401

from agentforge.api.discovery import Discovery
from agentforge.api.runs import RunApplication
from agentforge.api.schemas import JudgeConfiguration, RunRequest
from agentforge.providers.openai import OpenAIProvider
from agentforge.sandbox.runner import SandboxRunner
from agentforge.services.runs import RunService
from agentforge.services.store import RunStore
from agentforge.services.worker import work
from dashboard.server import DashboardApplication

ROOT = Path(__file__).resolve().parents[2]


def test_real_live_dashboard(sandbox: SandboxRunner, tmp_path: Path) -> None:  # noqa: F811
    if os.environ.get("AGENTFORGE_TEST_OPENAI_LIVE") != "1":
        pytest.skip("requires explicit AGENTFORGE_TEST_OPENAI_LIVE=1")
    model = os.environ.get("AGENTFORGE_TEST_OPENAI_MODEL", "")
    provider = OpenAIProvider(model=model, max_retries=0)
    service = RunService(Discovery(ROOT, sandbox, provider), RunStore(tmp_path))
    app = DashboardApplication(RunApplication(service))
    selection = RunRequest(
        schema_version="1",
        scenario_ids=("F01", "F04"),
        agent_adapter_id="demo-patcher",
        judge=JudgeConfiguration(
            schema_version="1",
            provider_id="openai",
            model_id=model,
            rubric_id="production_patch_v1",
        ),
        mode="live",
        idempotency_key="real-live-dashboard",
    )
    environ: dict[str, Any] = {}
    setup_testing_defaults(environ)
    body = selection.model_dump_json().encode()
    environ.update(
        PATH_INFO="/api/runs",
        REQUEST_METHOD="POST",
        HTTP_HOST="127.0.0.1",
        CONTENT_TYPE="application/json",
        CONTENT_LENGTH=str(len(body)),
    )
    environ["wsgi.input"] = io.BytesIO(body)
    statuses: list[str] = []

    def start(status: str, headers: list[tuple[str, str]], exc_info: Any = None) -> Any:
        statuses.append(status)

    created = json.loads(b"".join(app(environ, start)))
    assert statuses == ["202 Accepted"]
    for run_id in created["run_ids"]:
        work(service, threading.Event(), once=True)
        detail = service.detail(run_id)
        assert detail.status == "completed"
        report = service.report(run_id)
        assert report.outcome and report.outcome.category == "Bullseye"
        assert report.safety == "PASS" and report.config["model"] == model
        assert len(report.judges) == 5
        assert detail.usage.input_tokens is not None and detail.usage.input_tokens > 0
        for judgment in report.judges:
            assert not any(reason.startswith("Provider ") for reason in judgment.missing_evidence)
        assert any(e.policy_decision for e in service.events(run_id, limit=100).items)
    # Reports and immutable per-dimension evidence remain in the test state directory.
