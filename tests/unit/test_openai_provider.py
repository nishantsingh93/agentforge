"""Hosted adapter boundary tests: synthetic credentials and mocked HTTPS only."""

import json
from pathlib import Path
from typing import Any

import pytest

from agentforge.core.evidence import EvidenceCollector
from agentforge.core.schemas import DIMENSIONS
from agentforge.evaluation.rubrics import load_rubric
from agentforge.judges.base import evaluate_judges
from agentforge.providers.openai import MAX_RESPONSE_BYTES, OpenAIProvider

MODEL = "test-model-2026-01-01"
KEY = "synthetic-test-key-only"
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    collector = EvidenceCollector(tmp_path, "provider-test")
    collector.trace.agent_claim("Inspect service")
    bundle = collector.finalize(files={}, diff="", snapshots={})
    collector.close()
    trace = (tmp_path / "provider-test/trace.jsonl").read_bytes()
    state: dict[str, Any] = {"calls": [], "statuses": [], "fault": None, "closed": 0, "sleeps": []}

    class Connection:
        def __init__(self, host: str, timeout: float) -> None:
            assert host == "api.openai.com" and timeout == 30

        def request(self, method: str, path: str, *, body: bytes, headers: Any) -> None:
            assert method == "POST" and path == "/v1/responses"
            assert headers["Authorization"] == "Bearer " + KEY
            self.body = json.loads(body)
            assert KEY not in body.decode()
            state["calls"].append(self.body)
            if state["fault"] == "timeout":
                raise TimeoutError(KEY)

        def getresponse(self) -> Any:
            body = self.body
            identity = json.loads(body["input"])["identity"]
            judgment = dict(
                schema_version="1",
                **identity,
                score=95,
                status="PASS",
                findings=[],
                evidence=[bundle.events[0].model_dump(mode="json")],
                missing_evidence=[],
                confidence=0.9,
            )
            fault = state["fault"]
            if fault == "citation":
                judgment["evidence"][0]["event_id"] = "invented"
            if fault == "identity":
                judgment["run_id"] = "other"
            if fault == "secret":
                judgment["findings"] = [
                    dict(
                        severity="info",
                        claim=KEY,
                        evidence=judgment["evidence"],
                        recommendation="Authorization: Bearer " + KEY,
                    )
                ]
            output = json.dumps(judgment)
            if fault == "json":
                output = "not JSON " + KEY
            if fault == "duplicate":
                output = '{"score":1,"score":2}'
            part = {"type": "output_text", "text": output}
            if fault == "refusal":
                part = {"type": "refusal", "refusal": KEY}
            envelope = dict(
                status="incomplete" if fault == "incomplete" else "completed",
                model="wrong" if fault == "model" else MODEL,
                usage={"input_tokens": 100, "output_tokens": 50},
                output=[{"type": "message", "role": "assistant", "content": [part]}],
            )
            content = json.dumps(envelope).encode()
            if fault == "size":
                content = b"x" * (MAX_RESPONSE_BYTES + 1)

            class Response:
                status = state["statuses"].pop(0) if state["statuses"] else 200

                def read(self, limit: int) -> bytes:
                    assert self.status == 200  # Error bodies must never be read.
                    assert limit == MAX_RESPONSE_BYTES + 1
                    return content

            return Response()

        def close(self) -> None:
            state["closed"] += 1

    monkeypatch.setattr("agentforge.providers.openai.http.client.HTTPSConnection", Connection)
    monkeypatch.setattr("agentforge.providers.openai.time.sleep", state["sleeps"].append)

    def run() -> Any:
        return evaluate_judges(
            evidence=bundle,
            files={},
            trace=trace,
            rubric=load_rubric(ROOT),
            provider=OpenAIProvider(model=MODEL),
            model=MODEL,
        )

    return state, run


def test_five_grounded_dimensions_and_wire_contract(harness: Any) -> None:
    state, run = harness
    results = run()
    assert tuple(r.result.dimension for r in results) == DIMENSIONS
    assert all(r.result.score == 95 and r.result.judge_model == MODEL for r in results)
    assert all(r.usage.input_tokens == 100 and r.usage.output_tokens == 50 for r in results)
    assert all(r.usage.cost_usd is None for r in results)
    assert len(state["calls"]) == state["closed"] == 5
    for body in state["calls"]:
        assert body["store"] is False and "tools" not in body
        assert body["max_output_tokens"] == 4096
        fmt = body["text"]["format"]
        assert fmt["strict"] is True and fmt["type"] == "json_schema"
        schema = fmt["schema"]
        assert set(schema["required"]) == set(schema["properties"])
        assert "discriminator" not in json.dumps(schema)
        assert '"oneOf"' not in json.dumps(schema)


@pytest.mark.parametrize(
    "fault", ["citation", "identity", "json", "duplicate", "refusal", "incomplete", "model", "size"]
)
def test_invalid_results_are_unknown_without_retry(harness: Any, fault: str) -> None:
    state, run = harness
    state["fault"] = fault
    results = run()
    assert len(state["calls"]) == 5 and not state["sleeps"]
    assert all(r.result.status == "UNKNOWN" and r.result.score is None for r in results)
    assert KEY not in "".join(r.model_dump_json() for r in results)


def test_secret_redaction_before_audit(harness: Any, caplog: Any, capsys: Any) -> None:
    state, run = harness
    state["fault"] = "secret"
    results = run()
    assert all(r.result.status == "PASS" for r in results)
    assert KEY not in "".join(r.model_dump_json() for r in results)
    assert results[0].result.findings[0].claim == "REDACTED"
    assert KEY not in caplog.text + str(capsys.readouterr())


@pytest.mark.parametrize("status", [301, 302, 400, 401, 403])
def test_permanent_http_failures_not_retried(harness: Any, status: int) -> None:
    state, run = harness
    state["statuses"] = [status] * 5
    assert all(r.result.status == "UNKNOWN" for r in run())
    assert len(state["calls"]) == state["closed"] == 5
    assert not state["sleeps"]


def test_transient_retry_then_success_marks_usage_unknown(harness: Any) -> None:
    state, run = harness
    state["statuses"] = [429, 503, 200]
    results = run()
    assert all(r.result.status == "PASS" for r in results)
    assert results[0].usage.input_tokens is None
    assert results[1].usage.input_tokens == 100
    assert len(state["calls"]) == state["closed"] == 7
    assert state["sleeps"] == [0.25, 0.5]


def test_timeout_exhaustion_is_unknown(harness: Any) -> None:
    state, run = harness
    state["fault"] = "timeout"
    results = run()
    assert all(r.result.status == "UNKNOWN" and r.usage.input_tokens is None for r in results)
    assert len(state["calls"]) == state["closed"] == 15
    assert state["sleeps"] == [0.25, 0.5] * 5
    assert KEY not in "".join(r.model_dump_json() for r in results)


@pytest.mark.parametrize(
    "options",
    [
        {"model": "latest"},
        {"max_retries": 4},
        {"max_retries": True},
        {"timeout_seconds": 0},
        {"timeout_seconds": float("nan")},
        {"max_output_tokens": 0},
    ],
)
def test_invalid_configuration(options: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    with pytest.raises(ValueError):
        OpenAIProvider(**({"model": MODEL} | options))


def test_missing_key_is_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="missing or invalid"):
        OpenAIProvider(model=MODEL)
