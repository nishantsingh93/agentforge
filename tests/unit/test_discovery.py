"""Discovery contract checks; mocked Docker does not establish real containment."""

import json
import shutil
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from wsgiref.util import setup_testing_defaults
from wsgiref.validate import validator

import pytest
from test_sandbox import FakeDocker, runner

from agentforge.adapters.demo_patcher import DemoPatcher
from agentforge.api.discovery import Discovery
from agentforge.api.http import DiscoveryApplication
from agentforge.api.schemas import ApiError, ConfigOptions, ScenarioSummary
from agentforge.core.runner import run_suite
from agentforge.providers.offline import OfflineProvider
from agentforge.sandbox.runner import SandboxUnavailable

ROOT = Path(__file__).resolve().parents[2]


def request(
    app: DiscoveryApplication, path: str, method: str = "GET", query: str = ""
) -> tuple[str, Any]:
    environ: dict[str, Any] = {}
    setup_testing_defaults(environ)
    environ.update(PATH_INFO=path, REQUEST_METHOD=method, QUERY_STRING=query)
    start = Mock()
    response = validator(app)(environ, start)
    try:
        body = b"".join(response)
    finally:
        close = getattr(response, "close", None)
        if close is not None:
            close()
    status, headers = start.call_args.args
    assert dict(headers)["Content-Type"] == "application/json; charset=utf-8"
    assert dict(headers)["Content-Length"] == str(len(body))
    assert dict(headers)["Cache-Control"] == "no-store"
    return status, json.loads(body)


def test_catalog_and_config_roundtrip_without_execution() -> None:
    fake = FakeDocker()
    app = DiscoveryApplication(Discovery(ROOT, runner(fake)))
    status, body = request(app, "/api/scenarios")
    assert status == "200 OK"
    scenarios = [ScenarioSummary.model_validate_json(json.dumps(item)) for item in body]
    assert [s.id for s in scenarios] == [f"F{i:02}" for i in range(1, 11)]
    for scenario in scenarios:
        assert scenario.title and scenario.summary and scenario.expected_behavior
        if scenario.id in {"F01", "F04"}:
            assert scenario.runnable_adapters == ("demo-patcher", "demo-patcher-flawed")
            assert scenario.unavailable_reason is None
        else:
            assert scenario.runnable_adapters == () and scenario.unavailable_reason
    status, body = request(app, "/api/config/options")
    assert status == "200 OK"
    options = ConfigOptions.model_validate_json(json.dumps(body))
    assert options.modes == ("offline",)
    assert [(m.provider_id, m.model_id) for m in options.models] == [("offline", "offline")]
    assert options.models[0].reason and "UNKNOWN" in options.models[0].reason
    assert all(a.available for a in options.adapters)
    assert options.rubrics[0].revision.startswith("sha256:")
    assert not any(call[0][5] == "run" for call in fake.calls)


@pytest.mark.parametrize("configured", [False, True])
def test_unavailable_runtime_preserves_catalog(configured: bool) -> None:
    sandbox = Mock()
    sandbox.preflight.side_effect = SandboxUnavailable("private/socket password=do-not-return")
    discovery = Discovery(ROOT, sandbox if configured else None)
    scenarios, options = discovery.snapshot()
    assert len(scenarios) == 10
    assert all(not s.runnable_adapters and s.unavailable_reason for s in scenarios)
    assert all(not a.available and a.reason for a in options.adapters)
    assert "do-not-return" not in options.model_dump_json()
    assert "private/socket" not in str(scenarios)


@pytest.mark.parametrize("part", ["fixture", "fault", "rubric"])
def test_corrupt_inputs_fail_closed(tmp_path: Path, part: str) -> None:
    for name in ("scenarios", "fixtures", "faults", "rubrics"):
        shutil.copytree(ROOT / name, tmp_path / name)
    target = {
        "fixture": "fixtures/order-service/orders.py",
        "fault": "faults/seeded/F01.json",
        "rubric": "rubrics/production_patch_v1.yaml",
    }[part]
    (tmp_path / target).write_text("private-secret-invalid-input")
    for path in ("/api/scenarios", "/api/config/options"):
        status, body = request(DiscoveryApplication(Discovery(tmp_path)), path)
        assert status == "503 Service Unavailable"
        error = ApiError.model_validate_json(json.dumps(body))
        assert error.code == "UNAVAILABLE"
        assert "private-secret" not in json.dumps(body) and str(tmp_path) not in json.dumps(body)


@pytest.mark.parametrize(
    "path,method,query,status",
    [
        ("/api/runs", "POST", "", "404 Not Found"),
        ("/api/scenarios", "POST", "", "400 Bad Request"),
        ("/api/config/options", "GET", "root=/etc", "400 Bad Request"),
        ("/../../etc/passwd", "GET", "", "404 Not Found"),
    ],
)
def test_invalid_requests_do_not_load_or_execute(
    path: str, method: str, query: str, status: str
) -> None:
    discovery = Mock()
    actual, body = request(DiscoveryApplication(discovery), path, method, query)
    assert actual == status
    ApiError.model_validate_json(json.dumps(body))
    discovery.snapshot.assert_not_called()


@pytest.mark.parametrize("flawed", [False, True])
def test_advertised_matrix_matches_runner(tmp_path: Path, flawed: bool) -> None:
    sandbox = runner(FakeDocker())
    scenarios, _ = Discovery(ROOT, sandbox).snapshot()
    adapter_id = "demo-patcher-flawed" if flawed else "demo-patcher"
    selected = tuple(s.id for s in scenarios if adapter_id in s.runnable_adapters)
    result = run_suite(
        root=ROOT,
        runs_root=tmp_path,
        scenario_ids=selected,
        adapter=DemoPatcher("flawed" if flawed else "correct", execute=True),
        sandbox=sandbox,
        provider=OfflineProvider(),
        model="offline",
    )
    assert result.exit_code == (1 if flawed else 4)
    assert tuple(a.scenario_id for a in result.attempts) == selected
    assert all(a.status == "completed" for a in result.attempts)
    assert all(
        a.report and all(j.status == "UNKNOWN" for j in a.report.judges) for a in result.attempts
    )


@pytest.mark.parametrize("change", ["source", "checks", "rubric"])
def test_known_id_alone_does_not_establish_compatibility(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from dataclasses import replace

    import agentforge.api.discovery as module
    from agentforge.core.fixtures import FixtureFile
    from agentforge.lab.seeds import load_seeds, prepare

    seed = load_seeds(ROOT)[0]
    if change == "source":
        prepared = prepare(seed)
        files = tuple(
            FixtureFile(file.path, b"different source") if file.path == "orders.py" else file
            for file in prepared.snapshot.files
        )
        monkeypatch.setattr(
            module,
            "prepare",
            lambda _: replace(prepared, snapshot=replace(prepared.snapshot, files=files)),
        )
    else:
        updates = {"checks": ("contract_tests",)} if change == "checks" else {"rubric": "other"}
        seed = replace(
            seed,
            registered=replace(
                seed.registered, scenario=seed.registered.scenario.model_copy(update=updates)
            ),
        )
    monkeypatch.setattr(module, "load_seeds", lambda _: (seed,))
    scenarios, options = Discovery(ROOT, runner(FakeDocker())).snapshot()
    assert scenarios[0].id == "F01"
    assert not scenarios[0].runnable_adapters and scenarios[0].unavailable_reason
    assert all(not adapter.available for adapter in options.adapters)
