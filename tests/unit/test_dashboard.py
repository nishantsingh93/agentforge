"""Dashboard serves only explicit assets and delegates unchanged API requests."""

import io
import json
from pathlib import Path
from typing import Any
from wsgiref.util import setup_testing_defaults

from test_run_service import service

from agentforge.api.discovery import Discovery
from agentforge.api.runs import RunApplication
from agentforge.services.runs import RunService
from agentforge.services.store import RunStore
from dashboard.server import DashboardApplication

ROOT = Path(__file__).resolve().parents[2]


def request(
    app: DashboardApplication, path: str, method: str = "GET", payload: Any = None
) -> tuple[str, bytes]:
    environ: dict[str, Any] = {}
    setup_testing_defaults(environ)
    environ.update(PATH_INFO=path, REQUEST_METHOD=method, HTTP_HOST="127.0.0.1")
    raw = json.dumps(payload).encode() if payload is not None else b""
    environ.update(CONTENT_TYPE="application/json", CONTENT_LENGTH=str(len(raw)))
    environ["wsgi.input"] = io.BytesIO(raw)
    statuses: list[str] = []

    def start(status: str, headers: list[tuple[str, str]], exc_info: Any = None) -> Any:
        statuses.append(status)

    return_body = b"".join(app(environ, start))
    return statuses[0], return_body


def test_assets_and_no_arbitrary_file_serving(tmp_path: Path) -> None:
    app = DashboardApplication(RunApplication(RunService(Discovery(ROOT), RunStore(tmp_path))))
    for path in (
        "/",
        "/style.css",
        "/app.mjs",
        "/model.mjs",
        "/report.html",
        "/report.css",
        "/report-viewer.mjs",
        "/report-model.mjs",
    ):
        status, body = request(app, path)
        assert status == "200 OK" and body
    for path in ("/../AGENTS.md", "/server.py", "/.env", "/index.html"):
        assert request(app, path)[0] == "404 Not Found"
    assert request(app, "/", "POST")[0] == "404 Not Found"


def test_existing_api_is_available_without_runtime(tmp_path: Path) -> None:
    app = DashboardApplication(RunApplication(RunService(Discovery(ROOT), RunStore(tmp_path))))
    status, raw = request(app, "/api/scenarios")
    assert status == "200 OK"
    scenarios = json.loads(raw)
    assert len(scenarios) == 10
    assert all(not scenario["runnable_adapters"] for scenario in scenarios)
    assert request(app, "/api/runs")[0] == "200 OK"
    assert request(app, "/api/runs", "POST")[0] == "422 Unprocessable Entity"


def test_launcher_submission_and_retry_through_dashboard(tmp_path: Path) -> None:
    api = service(tmp_path)
    app = DashboardApplication(RunApplication(api))
    payload = {
        "schema_version": "1",
        "scenario_ids": ["F01"],
        "agent_adapter_id": "demo-patcher",
        "mode": "offline",
        "judge": {
            "schema_version": "1",
            "provider_id": "offline",
            "model_id": "offline",
            "rubric_id": "production_patch_v1",
        },
        "idempotency_key": "dashboard-test-1",
    }
    status, body = request(app, "/api/runs", "POST", payload)
    assert status == "202 Accepted"
    created = json.loads(body)
    assert created["status"] == "queued"
    assert len(created["run_ids"]) == 1
    assert api.detail(created["run_ids"][0]).judge_coverage.status == "UNKNOWN"
    run_id = created["run_ids"][0]
    detail_status, detail_body = request(app, f"/api/runs/{run_id}")
    assert detail_status == "200 OK"
    detail = json.loads(detail_body)
    assert detail["run_id"] == run_id and detail["status"] == "queued"
    assert detail["report"] is None
    event_status, event_body = request(app, f"/api/runs/{run_id}/events")
    assert event_status == "200 OK"
    assert json.loads(event_body)["items"] == []
    assert request(app, "/api/runs", "POST", payload) == (status, body)
    assert len(api.history().items) == 1
    payload["scenario_ids"] = ["F05"]
    payload["idempotency_key"] = "dashboard-test-2"
    assert request(app, "/api/runs", "POST", payload)[0] == "503 Service Unavailable"
    assert len(api.history().items) == 1
