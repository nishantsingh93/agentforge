"""Dependency-free, read-only WSGI discovery endpoints for local use."""

import argparse
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any
from wsgiref.simple_server import make_server

from agentforge.api.discovery import Discovery
from agentforge.api.schemas import ApiError
from agentforge.providers.openai import OpenAIProvider
from agentforge.sandbox.runner import SandboxConfig, SandboxRunner

if TYPE_CHECKING:
    from _typeshed.wsgi import StartResponse, WSGIEnvironment


class DiscoveryApplication:
    def __init__(self, discovery: Discovery) -> None:
        self.discovery = discovery

    def __call__(self, environ: "WSGIEnvironment", start_response: "StartResponse") -> list[bytes]:
        path = environ.get("PATH_INFO", "")
        status = "200 OK"
        payload: Any
        if path not in {"/api/scenarios", "/api/config/options"}:
            status = "404 Not Found"
            payload = ApiError(schema_version="1", code="NOT_FOUND", message="Unknown endpoint.")
        elif environ.get("REQUEST_METHOD") != "GET" or environ.get("QUERY_STRING"):
            status = "400 Bad Request"
            payload = ApiError(
                schema_version="1",
                code="INVALID_REQUEST",
                message="Discovery accepts GET without query parameters only.",
            )
        else:
            try:
                scenarios, options = self.discovery.snapshot()
                payload = (
                    [item.model_dump(mode="json") for item in scenarios]
                    if path == "/api/scenarios"
                    else options
                )
            except Exception:
                # Untrusted file/validation errors must not disclose host data.
                status = "503 Service Unavailable"
                payload = ApiError(
                    schema_version="1",
                    code="UNAVAILABLE",
                    message="Discovery data could not be verified.",
                )
        if not isinstance(payload, list):
            payload = payload.model_dump(mode="json")
        body = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode("utf-8")
        start_response(
            status,
            [
                ("Content-Type", "application/json; charset=utf-8"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
                ("X-Content-Type-Options", "nosniff"),
            ],
        )
        return [body]


def main() -> None:
    parser = argparse.ArgumentParser(description="Local AgentForge discovery and run API")
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--state-dir",
        type=Path,
        help="Enable durable run endpoints using this local state directory.",
    )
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
    discovery = Discovery(args.root, sandbox, provider)
    if args.state_dir is None:
        application: Any = DiscoveryApplication(discovery)
    else:
        from agentforge.api.runs import RunApplication
        from agentforge.services.runs import RunService
        from agentforge.services.store import RunStore

        application = RunApplication(RunService(discovery, RunStore(args.state_dir)))
    with make_server("127.0.0.1", args.port, application) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
