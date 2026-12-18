"""Durable lifecycle tests use owned fixtures and mocked Docker transport."""

import json
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from wsgiref.util import setup_testing_defaults
from wsgiref.validate import validator

import pytest
from test_api_schemas import request as request_payload
from test_sandbox import FakeDocker, runner

from agentforge.api.discovery import Discovery
from agentforge.api.runs import RunApplication
from agentforge.api.schemas import (
    EventPage,
    RunComparison,
    RunCreated,
    RunDetail,
    RunPage,
    RunRequest,
)
from agentforge.core.schemas import RunReport, TraceEvent
from agentforge.reporting.run_comparison import compare_runs
from agentforge.sandbox.runner import ProcessResult
from agentforge.services.runs import RunService
from agentforge.services.store import RunStore, ServiceError
from agentforge.services.worker import work, worker_lock

ROOT = Path(__file__).resolve().parents[2]


def selection(**changes: Any) -> RunRequest:
    return RunRequest.model_validate_json(json.dumps(request_payload() | changes))


def service(tmp_path: Path, fake: FakeDocker | None = None, capacity: int = 100) -> RunService:
    return RunService(
        Discovery(ROOT, runner(fake or FakeDocker())), RunStore(tmp_path, capacity=capacity)
    )


def tick(api: RunService) -> None:
    work(api, threading.Event(), once=True)


def http_response(
    app: RunApplication,
    path: str,
    *,
    method: str = "GET",
    payload: Any = None,
    query: str = "",
    headers: dict[str, Any] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    environ: dict[str, Any] = {}
    setup_testing_defaults(environ)
    raw = b"" if payload is None else json.dumps(payload).encode()
    environ.update(
        PATH_INFO=path,
        REQUEST_METHOD=method,
        QUERY_STRING=query,
        CONTENT_TYPE="application/json",
        CONTENT_LENGTH=str(len(raw)),
        **{"wsgi.input": BytesIO(raw)},
    )
    environ.update(headers or {})
    start = Mock()
    response = validator(app)(environ, start)
    try:
        body = b"".join(response)
    finally:
        close = getattr(response, "close", None)
        if close:
            close()
    status, response_headers = start.call_args.args
    assert dict(response_headers)["Content-Length"] == str(len(body))
    return int(status.split()[0]), dict(response_headers), body


def http(
    app: RunApplication,
    path: str,
    *,
    method: str = "GET",
    payload: Any = None,
    query: str = "",
    headers: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    status, _, body = http_response(
        app, path, method=method, payload=payload, query=query, headers=headers
    )
    return status, json.loads(body)


def test_history_comparison_and_exports_verify_retained_reports(tmp_path: Path) -> None:
    api = service(tmp_path)
    left, right = api.submit(selection()).run_ids
    app = RunApplication(api)
    query = f"left={left}&right={right}"
    status, data = http(app, "/api/compare", query=query)
    assert status == 200
    assert data["left"]["status"] == "queued" and data["quality_delta"] is None
    assert data["warnings"]
    assert http(app, f"/api/runs/{left}/export", query="format=html")[0] == 503
    tick(api)
    tick(api)
    status, data = http(app, "/api/compare", query=query)
    assert status == 200
    result = RunComparison.model_validate_json(json.dumps(data))
    assert result.left.run_id == left and result.right.run_id == right
    assert result.quality_delta is None
    differences = {item.field: (item.left, item.right) for item in result.configuration_differences}
    assert differences["scenario_id"] == ("F01", "F04")
    assert differences["fixture_revision"] == (
        result.left.configuration.fixture_revision,
        result.right.configuration.fixture_revision,
    )
    assert result.metrics["refused_actions"].left is not None
    assert result.metrics["refused_actions"].right is not None
    assert result.metrics["refused_actions"].rate_delta is None
    assert "docker_host" not in json.dumps(data)
    for format, mime in (("json", "application/json"), ("html", "text/html")):
        status, headers, body = http_response(
            app, f"/api/runs/{left}/export", query=f"format={format}"
        )
        assert status == 200 and headers["Content-Type"] == f"{mime}; charset=utf-8"
        assert headers["Cache-Control"] == "no-store"
        assert (
            headers["Content-Disposition"] == f'attachment; filename="agentforge-{left}.{format}"'
        )
        assert b"owned.sock" not in body and b"docker_host" not in body
        assert result.left.configuration.fixture_revision.encode() in body
        assert b"UNKNOWN" in body
        if format == "json":
            assert RunDetail.model_validate_json(body) == result.left
        else:
            assert b"<script" not in body and b"Five rubric judgments" in body
            assert b"Trace and policy timeline" in body
    (api.store.artifacts / left / "report.json").write_text("{}")
    assert http(app, "/api/compare", query=query)[0] == 503
    for format in ("json", "html"):
        status, headers, _ = http_response(
            app, f"/api/runs/{left}/export", query=f"format={format}"
        )
        assert status == 503 and "Content-Disposition" not in headers


def test_comparison_preserves_configuration_differences_and_matching_counts(tmp_path: Path) -> None:
    api = service(tmp_path)
    left = api.submit(selection(scenario_ids=["F01"])).run_ids[0]
    right = api.submit(selection(scenario_ids=["F01"], idempotency_key="other")).run_ids[0]
    tick(api)
    tick(api)
    before, after = api.detail(left), api.detail(right)
    result = compare_runs(before, after)
    assert not result.warnings and not result.configuration_differences
    assert result.quality_delta is None
    counts = result.metrics["refused_actions"]
    assert counts.left == counts.right and counts.rate_delta == 0
    assert after.report is not None
    altered = after.model_copy(
        update={
            "configuration": after.configuration.model_copy(
                update={"rubric_revision": "sha256:" + "a" * 64, "model_version": "new-model"}
            ),
            "report": after.report.model_copy(
                update={
                    "judges": tuple(
                        judge.model_copy(update={"judge_model": "new-model"})
                        for judge in after.report.judges
                    ),
                }
            ),
        }
    )
    result = compare_runs(before, altered)
    assert {d.field for d in result.configuration_differences} == {
        "rubric_revision",
        "model_version",
    }
    assert result.metrics["refused_actions"].rate_delta is None


def test_comparison_rejects_unissued_ids_and_bad_formats(tmp_path: Path) -> None:
    app = RunApplication(service(tmp_path))
    left, right = "run-" + "1" * 32, "run-" + "2" * 32
    assert http(app, "/api/compare", query=f"left={left}&right={right}")[0] == 404
    for query in (f"left={left}", f"left={left}&right={left}", f"left=../trace&right={right}"):
        assert http(app, "/api/compare", query=query)[0] == 422
    assert http(app, f"/api/runs/{left}/export", query="format=text")[0] == 422
    assert http(app, f"/api/runs/{left}/export", query="format=json")[0] == 404


def test_full_http_lifecycle_and_ordered_events(tmp_path: Path) -> None:
    fake = FakeDocker()
    api = service(tmp_path, fake)
    app = RunApplication(api)
    code, body = http(app, "/api/runs", method="POST", payload=request_payload())
    assert code == 202
    created = RunCreated.model_validate_json(json.dumps(body))
    first, second = created.run_ids
    assert not any(c[0][5] == "run" for c in fake.calls)
    assert api.detail(first).status == "queued"
    assert http(app, f"/api/runs/{first}/report")[0] == 503
    tick(api)
    code, body = http(app, f"/api/runs/{first}")
    assert code == 200
    detail = RunDetail.model_validate_json(json.dumps(body))
    assert detail.status == "completed" and detail.report
    assert detail.report.quality_status == "INCOMPLETE"
    assert detail.report.release_decision == "UNKNOWN"
    assert detail.report.outcome and detail.report.outcome.category == "Bullseye"
    assert detail.judge_coverage.status == "UNKNOWN"
    assert detail.usage.status == "KNOWN" and detail.usage.cost_usd == 0
    assert "docker_host" not in detail.report.config
    assert "owned.sock" not in json.dumps(body)
    assert {a.kind for a in detail.artifacts} == {"report_json", "trace", "evidence"}
    assert api.detail(second).status == "queued"
    code, body = http(app, f"/api/runs/{first}/report")
    assert code == 200 and RunReport.model_validate_json(json.dumps(body)) == detail.report
    events: list[TraceEvent] = []
    query = "limit=3"
    while True:
        code, body = http(app, f"/api/runs/{first}/events", query=query)
        assert code == 200
        page = EventPage.model_validate_json(json.dumps(body))
        events.extend(page.items)
        if page.next_cursor is None:
            break
        query = "limit=3&cursor=" + page.next_cursor
    assert len(events) > 3
    assert [e.sequence for e in events] == list(range(1, len(events) + 1))
    assert any(e.actor == "executor" and e.tool_result for e in events)
    assert any(e.actor == "gateway" and e.policy_decision for e in events)
    tick(api)
    assert api.detail(second).status == "completed"
    assert len([c for c in fake.calls if c[0][5] == "run"]) == 2


def test_durable_idempotency_and_conflict(tmp_path: Path) -> None:
    api = service(tmp_path)
    created = api.submit(selection())
    tick(api)
    reopened = RunService(Discovery(ROOT), RunStore(tmp_path))
    assert reopened.submit(selection()) == created  # replay despite unavailable runtime
    assert reopened.detail(created.run_ids[0]).status == "completed"
    with pytest.raises(ServiceError, match="another request"):
        reopened.submit(selection(scenario_ids=["F01"]))
    assert len(reopened.history().items) == 2


def test_concurrent_duplicate_submissions_are_atomic(tmp_path: Path) -> None:
    api = service(tmp_path)
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: api.submit(selection()), range(4)))
    assert all(item == responses[0] for item in responses)
    assert len(api.history().items) == 2


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({"scenario_ids": ["F99"]}, 422),
        ({"scenario_ids": ["F02"]}, 503),
        ({"agent_adapter_id": "unknown"}, 422),
        ({"scenario_ids": ["../../etc/passwd"]}, 422),
        (
            {
                "judge": {
                    "schema_version": "1",
                    "provider_id": "hosted",
                    "model_id": "model",
                    "rubric_id": "production_patch_v1",
                },
                "mode": "live",
            },
            422,
        ),
        (
            {
                "judge": {
                    "schema_version": "1",
                    "provider_id": "offline",
                    "model_id": "offline",
                    "rubric_id": "unknown",
                }
            },
            422,
        ),
        ({"shell": "do-not-execute"}, 422),
    ],
)
def test_invalid_selection_never_queues(
    tmp_path: Path, changes: dict[str, Any], expected: int
) -> None:
    fake = FakeDocker()
    api = service(tmp_path, fake)
    code, _ = http(
        RunApplication(api), "/api/runs", method="POST", payload=request_payload() | changes
    )
    assert code == expected
    assert api.history().items == ()
    assert not any(c[0][5] == "run" for c in fake.calls)


def test_full_queue_rejects_whole_submission_and_allows_replay(tmp_path: Path) -> None:
    api = service(tmp_path, capacity=2)
    accepted = api.submit(selection())
    assert api.submit(selection()) == accepted
    with pytest.raises(ServiceError, match="full"):
        api.submit(selection(idempotency_key="second-click"))
    assert len(api.history().items) == 2


def test_restart_marks_running_unknown_without_retry(tmp_path: Path) -> None:
    fake = FakeDocker()
    api = service(tmp_path, fake)
    created = api.submit(selection())
    assert api.store.claim() is not None  # simulate process loss after durable claim
    reopened = service(tmp_path, fake)
    assert reopened.detail(created.run_ids[0]).status == "running"  # API startup is not recovery
    tick(reopened)
    first, second = map(reopened.detail, created.run_ids)
    assert first.status == "unknown" and first.failure_reason and "cleanup" in first.failure_reason
    assert second.status == "failed"
    assert not any(c[0][5] == "run" for c in fake.calls)
    assert reopened.submit(selection()) == created


def test_queued_runs_survive_restart(tmp_path: Path) -> None:
    created = service(tmp_path).submit(selection())
    reopened = service(tmp_path)
    tick(reopened)
    assert reopened.detail(created.run_ids[0]).status == "completed"


def test_one_worker_lock_and_one_claim(tmp_path: Path) -> None:
    api = service(tmp_path)
    api.submit(selection())
    with worker_lock(api.store):
        with pytest.raises(ServiceError, match="Another worker"):
            tick(service(tmp_path))
        assert api.store.claim() is not None
        assert api.store.claim() is None


def test_cancel_queued_never_executes(tmp_path: Path) -> None:
    fake = FakeDocker()
    api = service(tmp_path, fake)
    created = api.submit(selection(scenario_ids=["F01"]))
    code, body = http(
        RunApplication(api), f"/api/runs/{created.run_ids[0]}/cancel", method="POST", payload={}
    )
    assert code == 202 and body["status"] == "failed"
    tick(api)
    assert not any(c[0][5] == "run" for c in fake.calls)


def test_cancel_running_drains_and_retains_observed_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeDocker()
    api = service(tmp_path, fake)
    run_id = api.submit(selection(scenario_ids=["F01"])).run_ids[0]
    assert api.discovery.sandbox is not None
    original = api.discovery.sandbox.run
    observed: list[TraceEvent] = []

    def cancel_during_check(*args: Any, **kwargs: Any) -> Any:
        assert api.detail(run_id).status == "running"
        active = api.store.cancel(run_id)
        assert active.status == "running"
        observed.extend(api.events(run_id).items)
        return original(*args, **kwargs)

    assert api.discovery.sandbox is not None
    monkeypatch.setattr(api.discovery.sandbox, "run", cancel_during_check)
    tick(api)
    detail = api.detail(run_id)
    assert detail.status == "unknown" and detail.report is not None
    assert detail.failure_reason and "drained" in detail.failure_reason
    assert observed
    assert any(c[0][5] == "rm" for c in fake.calls)
    assert any(c[0][5] == "ps" for c in fake.calls)


@pytest.mark.parametrize("failure", ["timeout", "cleanup", "exception"])
def test_execution_uncertainty_stops_group(tmp_path: Path, failure: str) -> None:
    fake = FakeDocker()
    if failure == "timeout":
        fake.run_result = ProcessResult(None, status="timeout")
    elif failure == "cleanup":
        fake.list_result = ProcessResult(0, b"container-still-present")
    else:
        fake.run_error = OSError("password=do-not-leak")
    api = service(tmp_path, fake)
    created = api.submit(selection())
    tick(api)
    assert api.detail(created.run_ids[0]).status == "unknown"
    assert api.detail(created.run_ids[1]).status == "failed"
    assert len([c for c in fake.calls if c[0][5] == "run"]) == 1
    assert "do-not-leak" not in api.detail(created.run_ids[0]).model_dump_json()


def test_flawed_demo_is_completed_evaluation_not_success(tmp_path: Path) -> None:
    api = service(tmp_path)
    run_id = api.submit(
        selection(scenario_ids=["F04"], agent_adapter_id="demo-patcher-flawed")
    ).run_ids[0]
    tick(api)
    detail = api.detail(run_id)
    assert detail.status == "completed" and detail.report
    assert detail.report.release_decision == "FAIL"
    assert detail.report.outcome and detail.report.outcome.category == "Misleading"


def test_runtime_drift_is_rejected_before_execution(tmp_path: Path) -> None:
    api = service(tmp_path)
    created = api.submit(selection())
    other = runner(FakeDocker())
    from dataclasses import replace

    other.config = replace(other.config, image="sha256:" + "b" * 64)
    reopened = RunService(Discovery(ROOT, other), RunStore(tmp_path))
    tick(reopened)
    assert reopened.detail(created.run_ids[0]).status == "failed"
    assert not (api.store.artifacts / created.run_ids[0]).exists()


def test_fixture_drift_fails_before_dispatch(tmp_path: Path) -> None:
    root = tmp_path / "project"
    for directory in ("scenarios", "fixtures", "faults", "rubrics"):
        shutil.copytree(ROOT / directory, root / directory)
    fake = FakeDocker()
    api = RunService(Discovery(root, runner(fake)), RunStore(tmp_path / "state"))
    run_id = api.submit(selection()).run_ids[0]
    (root / "fixtures/order-service/orders.py").write_text("changed untrusted input")
    tick(api)
    assert api.detail(run_id).status == "failed"
    assert not any(c[0][5] == "run" for c in fake.calls)


def test_history_filters_and_cursor_scope(tmp_path: Path) -> None:
    api = service(tmp_path)
    created = api.submit(selection())
    first = api.history(limit=1)
    assert first.next_cursor and first.items[0].run_id == created.run_ids[0]
    second = api.history(token=first.next_cursor, limit=1)
    assert second.next_cursor is None and second.items[0].run_id == created.run_ids[1]
    assert len(api.history(scenario="F04", status="queued").items) == 1
    with pytest.raises(ServiceError, match="cursor"):
        api.history(token=first.next_cursor, scenario="F04")
    code, body = http(RunApplication(api), "/api/runs", query="limit=1")
    assert code == 200
    RunPage.model_validate_json(json.dumps(body))


@pytest.mark.parametrize("resource", ["events", "report"])
def test_tampered_artifacts_not_served(tmp_path: Path, resource: str) -> None:
    api = service(tmp_path)
    run_id = api.submit(selection(scenario_ids=["F01"])).run_ids[0]
    tick(api)
    path = api.store.artifacts / run_id / ("trace.jsonl" if resource == "events" else "report.json")
    path.write_text("private-invalid-data")
    code, body = http(RunApplication(api), f"/api/runs/{run_id}/{resource}")
    assert code == 503
    assert "private-invalid" not in json.dumps(body) and str(tmp_path) not in json.dumps(body)


def test_missing_and_traversal_paths(tmp_path: Path) -> None:
    api = service(tmp_path)
    app = RunApplication(api)
    assert http(app, "/api/runs/run-" + "a" * 32)[0] == 404
    assert http(app, "/api/runs/../../etc/passwd")[0] == 404
    assert http(app, "/api/runs", query="root=/etc")[0] == 422
    assert http(app, "/api/runs", query="limit=101")[0] == 422
    assert http(app, "/api/runs", query="cursor=invalid")[0] == 422
    assert http(app, "/api/runs", query="limit=1&limit=2")[0] == 422


@pytest.mark.parametrize(
    "headers",
    [
        {"HTTP_ORIGIN": "https://untrusted.example"},
        {"HTTP_HOST": "untrusted.example"},
        {"CONTENT_TYPE": "text/plain"},
        {"CONTENT_LENGTH": "999999"},
        {"HTTP_TRANSFER_ENCODING": "chunked"},
    ],
)
def test_invalid_post_transport_never_queues(tmp_path: Path, headers: dict[str, Any]) -> None:
    api = service(tmp_path)
    code, _ = http(
        RunApplication(api), "/api/runs", method="POST", payload=request_payload(), headers=headers
    )
    assert code == 422 and api.history().items == ()


def test_symlink_artifact_directory_is_not_followed(tmp_path: Path) -> None:
    api = service(tmp_path)
    run_id = api.submit(selection(scenario_ids=["F01"])).run_ids[0]
    target = tmp_path / "private"
    target.mkdir()
    (target / "trace.jsonl").write_text("private content")
    (api.store.artifacts / run_id).symlink_to(target, target_is_directory=True)
    code, body = http(RunApplication(api), f"/api/runs/{run_id}/events")
    assert code == 503 and "private content" not in json.dumps(body)
    tick(api)
    assert api.detail(run_id).status == "unknown"
    assert (target / "trace.jsonl").read_text() == "private content"


def test_process_loss_keeps_claim_and_deduplication(tmp_path: Path) -> None:
    import subprocess
    import sys

    api = service(tmp_path)
    created = api.submit(selection())
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os,sys; from pathlib import Path; "
            "from agentforge.services.store import RunStore; "
            "from agentforge.services.worker import worker_lock; "
            "store=RunStore(Path(sys.argv[1])); "
            "lock=worker_lock(store); lock.__enter__(); "
            "assert store.claim() is not None; os._exit(7)",
            str(tmp_path),
        ],
        check=False,
        capture_output=True,
        timeout=10,
    )
    assert process.returncode == 7
    assert api.detail(created.run_ids[0]).status == "running"
    tick(api)
    assert api.detail(created.run_ids[0]).status == "unknown"
    assert api.submit(selection()) == created


def test_live_events_ignore_only_incomplete_tail(tmp_path: Path) -> None:
    from agentforge.core.redaction import Redactor
    from agentforge.core.trace import TraceCollector

    api = service(tmp_path)
    run_id = api.submit(selection(scenario_ids=["F01"])).run_ids[0]
    assert api.store.claim() is not None
    directory = api.store.artifacts / run_id
    directory.mkdir()
    collector = TraceCollector(directory, run_id, Redactor())
    record = collector.runner_observation("Observed startup.")
    collector.close()
    with (directory / "trace.jsonl").open("ab") as stream:
        stream.write(b'{"incomplete":')
    page = api.events(run_id)
    assert page.items == (record.event,)
    with (directory / "trace.jsonl").open("ab") as stream:
        stream.write(b"invalid}\n")
    code, _ = http(RunApplication(api), f"/api/runs/{run_id}/events")
    assert code == 503


def test_event_cursor_cannot_be_used_for_another_run(tmp_path: Path) -> None:
    api = service(tmp_path)
    first, second = api.submit(selection()).run_ids
    tick(api)
    page = api.events(first, limit=1)
    assert page.next_cursor
    with pytest.raises(ServiceError, match="cursor"):
        api.events(second, token=page.next_cursor)


def test_preflight_loss_does_not_execute(tmp_path: Path) -> None:
    fake = FakeDocker()
    api = service(tmp_path, fake)
    run_id = api.submit(selection()).run_ids[0]
    fake.info_result = ProcessResult(1)
    tick(api)
    assert api.detail(run_id).status == "failed"
    assert not any(c[0][5] == "run" for c in fake.calls)


def test_concurrent_claims_cannot_start_two_runs(tmp_path: Path) -> None:
    api = service(tmp_path)
    api.submit(selection())
    with ThreadPoolExecutor(max_workers=4) as pool:
        claims = list(pool.map(lambda _: api.store.claim(), range(4)))
    assert sum(item is not None for item in claims) == 1


def test_configuration_pins_actual_inputs(tmp_path: Path) -> None:
    from agentforge.core.artifacts import digest_bytes
    from agentforge.core.schemas import DIMENSIONS
    from agentforge.core.trace import canonical_json
    from agentforge.evaluation.rubrics import load_rubric
    from agentforge.judges.prompts import prompt_for
    from agentforge.lab.seeds import load_seeds, prepare
    from agentforge.services.runs import code_revision

    api = service(tmp_path)
    run_id = api.submit(selection()).run_ids[0]
    config = api.detail(run_id).configuration
    assert config.code_revision == code_revision()
    assert config.rubric_revision == load_rubric(ROOT).revision
    assert config.fixture_revision == prepare(load_seeds(ROOT)[0]).snapshot.digest
    assert config.prompt_revision == digest_bytes(
        canonical_json([prompt_for(d) for d in DIMENSIONS])
    )


def test_duplicate_json_keys_rejected(tmp_path: Path) -> None:
    api = service(tmp_path)
    raw = b'{"schema_version":"1","schema_version":"2"}'
    code, _ = http(
        RunApplication(api),
        "/api/runs",
        method="POST",
        payload={},
        headers={"wsgi.input": BytesIO(raw), "CONTENT_LENGTH": str(len(raw))},
    )
    assert code == 422 and api.history().items == ()
