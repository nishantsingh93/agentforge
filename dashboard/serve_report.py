"""Checkout-only report viewer, composed with the existing local run API."""

import argparse
from pathlib import Path
from typing import TYPE_CHECKING
from wsgiref.simple_server import make_server

from agentforge.api.discovery import Discovery
from agentforge.api.runs import RunApplication
from agentforge.services.runs import RunService
from agentforge.services.store import RunStore

if TYPE_CHECKING:
    from _typeshed.wsgi import StartResponse, WSGIApplication, WSGIEnvironment

ASSETS = {
    "/": ("report.html", "text/html"),
    "/report.html": ("report.html", "text/html"),
    "/report.css": ("report.css", "text/css"),
    "/report-viewer.mjs": ("report-viewer.mjs", "text/javascript"),
    "/report-model.mjs": ("report-model.mjs", "text/javascript"),
    "/history.html": ("history.html", "text/html"),
    "/history.mjs": ("history.mjs", "text/javascript"),
}


class ReportApplication:
    def __init__(self, api: "WSGIApplication") -> None:
        self.api = api
        self.assets = Path(__file__).parent

    def __call__(self, environ: "WSGIEnvironment", start_response: "StartResponse") -> list[bytes]:
        path = environ.get("PATH_INFO", "")
        if environ.get("REQUEST_METHOD") != "GET":
            start_response("405 Method Not Allowed", [("Allow", "GET")])
            return [b"This viewer is read-only."]
        if path.startswith("/api/runs") or path == "/api/compare":
            return list(self.api(environ, start_response))
        asset = ASSETS.get(path)
        if asset is None:
            start_response("404 Not Found", [("Content-Type", "text/plain")])
            return [b"Not found."]
        name, mime = asset
        body = (self.assets / name).read_bytes()
        start_response(
            "200 OK",
            [
                ("Content-Type", mime + "; charset=utf-8"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
                ("X-Content-Type-Options", "nosniff"),
                (
                    "Content-Security-Policy",
                    "default-src 'self'; script-src 'self'; style-src 'self'; "
                    "connect-src 'self'; object-src 'none'; base-uri 'none'; "
                    "frame-ancestors 'none'; form-action 'self'",
                ),
            ],
        )
        return [body]


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only local AgentForge report viewer")
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    api = RunApplication(RunService(Discovery(args.root), RunStore(args.state_dir)))
    with make_server("127.0.0.1", args.port, ReportApplication(api)) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
