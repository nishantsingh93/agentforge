"""Viewer transport stays read-only and serves only fixed checkout assets."""

from typing import Any

import pytest

from dashboard.serve_report import ASSETS, ReportApplication


@pytest.mark.parametrize("path", ASSETS)
def test_assets(path: str) -> None:
    def api(environ: Any, start_response: Any) -> list[bytes]:
        pytest.fail("static asset must not invoke API")

    responses: list[Any] = []
    body = ReportApplication(api)(
        {"PATH_INFO": path, "REQUEST_METHOD": "GET"},
        lambda *args: responses.append(args),  # type: ignore[arg-type]
    )
    assert responses[0][0] == "200 OK"
    assert body[0]
    assert "object-src 'none'" in dict(responses[0][1])["Content-Security-Policy"]


def test_only_get_and_allowlisted_assets() -> None:
    calls: list[str] = []

    def api(environ: Any, start_response: Any) -> list[bytes]:
        calls.append(environ["PATH_INFO"])
        start_response("200 OK", [])
        return [b"{}"]

    app = ReportApplication(api)
    for method, path, expected in [
        ("POST", "/api/runs", "405"),
        ("GET", "/../AGENTS.md", "404"),
        ("GET", "/serve_report.py", "404"),
        ("GET", "/api/runs/run-abc/events", "200"),
        ("GET", "/api/compare", "200"),
    ]:
        responses: list[Any] = []
        app(
            {"PATH_INFO": path, "REQUEST_METHOD": method},
            lambda *args, responses=responses: responses.append(args),
        )
        assert responses[0][0].startswith(expected)
    assert calls == ["/api/runs/run-abc/events", "/api/compare"]
