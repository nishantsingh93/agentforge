"""Local checkout dashboard; delegates every API request to the existing service."""

import argparse
from pathlib import Path
from typing import TYPE_CHECKING
from wsgiref.simple_server import make_server

from agentforge.api.discovery import Discovery
from agentforge.api.runs import RunApplication
from agentforge.providers.openai import OpenAIProvider
from agentforge.sandbox.runner import SandboxConfig, SandboxRunner
from agentforge.services.runs import RunService
from agentforge.services.store import RunStore
from dashboard.serve_report import ASSETS as REPORT_ASSETS
from dashboard.serve_report import ReportApplication

if TYPE_CHECKING:
    from _typeshed.wsgi import StartResponse, WSGIEnvironment

ASSETS = {
    "/": ("index.html", "text/html"),
    "/app.mjs": ("app.mjs", "text/javascript"),
    "/model.mjs": ("model.mjs", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}


class DashboardApplication:
    def __init__(self, api: RunApplication) -> None:
        self.api = api
        self.reports = ReportApplication(api)

    def __call__(self, environ: "WSGIEnvironment", start_response: "StartResponse") -> list[bytes]:
        path = environ.get("PATH_INFO", "")
        if path.startswith("/api/"):
            return self.api(environ, start_response)
        if path in REPORT_ASSETS and path != "/":
            return self.reports(environ, start_response)
        asset = ASSETS.get(path)
        if asset is None or environ.get("REQUEST_METHOD") != "GET":
            body, content_type, status = b"Not found", "text/plain", "404 Not Found"
        else:
            filename, content_type = asset
            body = Path(__file__).with_name(filename).read_bytes()
            status = "200 OK"
        start_response(
            status,
            [
                ("Content-Type", content_type + "; charset=utf-8"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
                ("X-Content-Type-Options", "nosniff"),
            ],
        )
        return [body]


def main() -> None:
    parser = argparse.ArgumentParser(description="Local AgentForge dashboard and run API")
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--docker-host")
    parser.add_argument("--image")
    parser.add_argument("--judge-model", help="Opt in to hosted judging with this dated snapshot.")
    args = parser.parse_args()
    try:
        provider = OpenAIProvider(model=args.judge_model) if args.judge_model else None
    except ValueError:
        parser.error("live judging requires a dated model and valid OPENAI_API_KEY")
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    if bool(args.docker_host) != bool(args.image):
        parser.error("--docker-host and --image must be supplied together")
    sandbox = None
    if args.docker_host:
        try:
            sandbox = SandboxRunner(SandboxConfig(args.docker_host, args.image))
        except ValueError:
            parser.error("invalid Docker configuration; use a local socket and pinned image")
    api = RunApplication(
        RunService(Discovery(args.root, sandbox, provider), RunStore(args.state_dir))
    )
    with make_server("127.0.0.1", args.port, DashboardApplication(api)) as server:
        print(f"Dashboard: http://127.0.0.1:{args.port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
