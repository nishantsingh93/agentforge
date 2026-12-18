"""Thin HTTP transport for durable runs, keeping execution out of requests."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs

from agentforge.api.http import DiscoveryApplication
from agentforge.api.schemas import ApiError, RunRequest
from agentforge.services.runs import RunService
from agentforge.services.store import ServiceError

if TYPE_CHECKING:
    from _typeshed.wsgi import StartResponse, WSGIEnvironment

MAX_REQUEST_BYTES = 65_536
RUN_ID = r"run-[a-f0-9]{32}"
STATUSES = {
    "INVALID_REQUEST": "422 Unprocessable Entity",
    "NOT_FOUND": "404 Not Found",
    "UNAVAILABLE": "503 Service Unavailable",
    "CONFLICT": "409 Conflict",
    "INTERNAL_ERROR": "500 Internal Server Error",
}


@dataclass(frozen=True)
class Download:
    body: bytes
    content_type: str
    filename: str


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def service_call(operation: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return operation(*args, **kwargs)
    except ServiceError:
        raise
    except (ValueError, OSError):
        raise ServiceError("UNAVAILABLE", "Run data or runtime could not be verified.") from None


class RunApplication:
    def __init__(self, service: RunService) -> None:
        self.service = service
        self.discovery = DiscoveryApplication(service.discovery)

    def __call__(self, environ: "WSGIEnvironment", start_response: "StartResponse") -> list[bytes]:
        path = environ.get("PATH_INFO", "")
        if path in {"/api/scenarios", "/api/config/options"}:
            return self.discovery(environ, start_response)
        try:
            status, payload = self.dispatch(environ)
        except ServiceError as error:
            status = STATUSES[error.code]
            payload = ApiError.model_validate_json(
                json.dumps(
                    dict(
                        schema_version="1",
                        code=error.code,
                        message=str(error),
                    )
                )
            )
        except (ValueError, TypeError, KeyError, RecursionError, UnicodeError):
            status = STATUSES["INVALID_REQUEST"]
            payload = ApiError(
                schema_version="1", code="INVALID_REQUEST", message="Invalid request."
            )
        except Exception:
            status = STATUSES["INTERNAL_ERROR"]
            payload = ApiError(
                schema_version="1", code="INTERNAL_ERROR", message="Run service unavailable."
            )
        if isinstance(payload, Download):
            body = payload.body
            content_type = payload.content_type
            extra_headers = [("Content-Disposition", f'attachment; filename="{payload.filename}"')]
        else:
            body = payload.model_dump_json().encode()
            content_type = "application/json"
            extra_headers = []
        start_response(
            status,
            [
                ("Content-Type", content_type + "; charset=utf-8"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
                ("X-Content-Type-Options", "nosniff"),
                *extra_headers,
            ],
        )
        return [body]

    def dispatch(self, environ: "WSGIEnvironment") -> tuple[str, Any]:
        path = environ.get("PATH_INFO", "")
        method = environ.get("REQUEST_METHOD", "")
        host = environ.get("HTTP_HOST", "127.0.0.1")
        if re.fullmatch(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?", host) is None:
            raise ServiceError("INVALID_REQUEST", "Local Host header required.")
        raw_query = environ.get("QUERY_STRING", "")
        if len(raw_query) > 2048:
            raise ServiceError("INVALID_REQUEST", "Query exceeds limit.")
        parameters = parse_qs(
            raw_query, keep_blank_values=True, strict_parsing=True, max_num_fields=4
        )
        if any(len(values) != 1 for values in parameters.values()):
            raise ServiceError("INVALID_REQUEST", "Duplicate query parameter.")
        query = {key: values[0] for key, values in parameters.items()}
        if method == "POST":
            # Require JSON and reject cross-site browser requests. No CORS is enabled.
            if (
                environ.get("CONTENT_TYPE", "").split(";", 1)[0] != "application/json"
                or environ.get("HTTP_ORIGIN") not in {None, "http://" + host}
                or environ.get("HTTP_SEC_FETCH_SITE") == "cross-site"
                or environ.get("HTTP_TRANSFER_ENCODING")
                or query
            ):
                raise ServiceError(
                    "INVALID_REQUEST", "POST requires local JSON without query parameters."
                )
            length = int(environ.get("CONTENT_LENGTH", "0"))
            if not 0 < length <= MAX_REQUEST_BYTES:
                raise ServiceError("INVALID_REQUEST", "Invalid request body length.")
            raw = environ["wsgi.input"].read(length)
            if len(raw) != length:
                raise ServiceError("INVALID_REQUEST", "Incomplete request body.")
            payload = json.loads(raw, object_pairs_hook=unique_object)
            if path == "/api/runs":
                request = RunRequest.model_validate_json(json.dumps(payload))
                return "202 Accepted", service_call(self.service.submit, request)
            match = re.fullmatch(rf"/api/runs/({RUN_ID})/cancel", path)
            if match and payload == {}:
                return "202 Accepted", service_call(self.service.store.cancel, match[1])
        elif method == "GET":
            if path == "/api/compare":
                if (
                    set(query) != {"left", "right"}
                    or not all(re.fullmatch(RUN_ID, run_id) for run_id in query.values())
                    or query["left"] == query["right"]
                ):
                    raise ServiceError("INVALID_REQUEST", "Select two distinct run IDs.")
                return "200 OK", service_call(self.service.compare, query["left"], query["right"])
            if path == "/api/runs":
                if set(query) - {"cursor", "limit", "scenario_id", "status"}:
                    raise ServiceError("INVALID_REQUEST", "Unknown history parameter.")
                return "200 OK", service_call(
                    self.service.history,
                    token=query.get("cursor"),
                    limit=int(query.get("limit", "50")),
                    scenario=query.get("scenario_id"),
                    status=query.get("status"),
                )
            match = re.fullmatch(rf"/api/runs/({RUN_ID})(?:/(events|report|export))?", path)
            if match:
                run_id, resource = match.groups()
                if resource == "export":
                    format = query.get("format")
                    if set(query) != {"format"} or format not in {"json", "html"}:
                        raise ServiceError("INVALID_REQUEST", "Select JSON or HTML report format.")
                    if format == "json":
                        detail = service_call(self.service.export_json, run_id)
                        return "200 OK", Download(
                            detail.model_dump_json(indent=2).encode(),
                            "application/json",
                            f"agentforge-{run_id}.json",
                        )
                    html = service_call(self.service.export_html, run_id)
                    return "200 OK", Download(
                        html.encode(), "text/html", f"agentforge-{run_id}.html"
                    )
                if resource == "events":
                    if set(query) - {"cursor", "limit"}:
                        raise ServiceError("INVALID_REQUEST", "Unknown event parameter.")
                    return "200 OK", service_call(
                        self.service.events,
                        run_id,
                        token=query.get("cursor"),
                        limit=int(query.get("limit", "50")),
                    )
                if query:
                    raise ServiceError("INVALID_REQUEST", "This endpoint has no query parameters.")
                operation = self.service.report if resource == "report" else self.service.detail
                return "200 OK", service_call(operation, run_id)
        raise ServiceError("NOT_FOUND", "Unknown run endpoint or method.")
