"""Opt-in, read-only OpenAI Responses transport with explicit UNKNOWN failures."""

import http.client
import json
import os
import re
import time
from typing import Any

from agentforge.core.redaction import Redactor
from agentforge.core.schemas import EvidenceBundle, JudgeResult
from agentforge.providers.base import JudgeRequest, ProviderResponse

MAX_RESPONSE_BYTES = 1_048_576
RETRYABLE = {429, 500, 502, 503, 504}


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _schema(value: Any) -> Any:
    """Adapt Pydantic's discriminated unions; local validation remains authoritative."""
    if isinstance(value, list):
        return [_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {
        ("anyOf" if key == "oneOf" else key): _schema(item)
        for key, item in value.items()
        if key not in {"discriminator", "default", "title"}
    }
    if "const" in result:
        result["enum"] = [result.pop("const")]
    if result.get("type") == "object":
        result["additionalProperties"] = False
        result["required"] = list(result.get("properties", {}))
    return result


class OpenAIProvider:
    """Trusted installed transport, not an execution sandbox.

    Construct explicitly after selecting live mode. Only OPENAI_API_KEY is read;
    tests replace HTTPSConnection and supply synthetic environment credentials.
    """

    def __init__(
        self,
        *,
        model: str,
        timeout_seconds: float = 30.0,
        max_retries: int = 2,
        max_output_tokens: int = 4096,
    ) -> None:
        if not re.fullmatch(r"[A-Za-z0-9._-]+-\d{4}-\d{2}-\d{2}", model):
            raise ValueError("an explicit dated model snapshot is required")
        if not 0 < timeout_seconds <= 120:
            raise ValueError("timeout must be between 0 and 120 seconds")
        if type(max_retries) is not int or not 0 <= max_retries <= 3:
            raise ValueError("max_retries must be between 0 and 3")
        if type(max_output_tokens) is not int or not 1 <= max_output_tokens <= 16384:
            raise ValueError("invalid output token limit")
        key = os.environ.get("OPENAI_API_KEY", "")
        if not key or not key.isascii() or any(c.isspace() or ord(c) < 32 for c in key):
            raise ValueError("OPENAI_API_KEY is missing or invalid")
        self._key = key
        self._redactor = Redactor(literals=(key,))
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.max_output_tokens = max_output_tokens

    def _post(self, body: bytes) -> tuple[int, bytes]:
        connection = http.client.HTTPSConnection("api.openai.com", timeout=self.timeout_seconds)
        try:
            connection.request(
                "POST",
                "/v1/responses",
                body=body,
                headers={
                    "Authorization": "Bearer " + self._key,
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            # Never consume or expose an HTTP error body; redirects are not followed.
            if response.status != 200:
                return response.status, b""
            content = response.read(MAX_RESPONSE_BYTES + 1)
            if len(content) > MAX_RESPONSE_BYTES:
                raise ValueError("provider response exceeds size limit")
            return response.status, content
        finally:
            connection.close()

    def complete(self, request: JudgeRequest) -> ProviderResponse:
        # Local import avoids a module cycle through the neutral provider interface.
        from agentforge.judges.base import validate_result

        input_tokens = output_tokens = None
        reason = "Provider unavailable"
        try:
            if request.model != self.model:
                raise ValueError("configured model mismatch")
            body = json.dumps(
                {
                    "model": self.model,
                    "store": False,
                    "max_output_tokens": self.max_output_tokens,
                    "instructions": request.system_prompt,
                    "input": json.dumps(
                        {
                            "identity": {
                                "run_id": request.run_id,
                                "dimension": request.dimension,
                                "judge_model": request.model,
                                "prompt_version": request.prompt_version,
                            },
                            "evidence": json.loads(
                                request.evidence_json, object_pairs_hook=_unique
                            ),
                        }
                    ),
                    "text": {
                        "format": {
                            "type": "json_schema",
                            "name": "judge_result",
                            "strict": True,
                            "schema": _schema(json.loads(request.output_schema_json)),
                        }
                    },
                }
            ).encode()
            for attempt in range(self.max_retries + 1):
                try:
                    status, content = self._post(body)
                except (OSError, http.client.HTTPException):
                    status, content = 503, b""
                if status == 200:
                    break
                if status not in RETRYABLE or attempt == self.max_retries:
                    raise ValueError("provider unavailable")
                time.sleep(0.25 * 2**attempt)
            reason = "Provider returned invalid, incomplete, or ungrounded judgment"
            envelope = json.loads(content, object_pairs_hook=_unique)
            usage = envelope.get("usage") or {}
            for name in ("input_tokens", "output_tokens"):
                value = usage.get(name)
                if value is not None and (type(value) is not int or value < 0):
                    raise ValueError("invalid usage")
            input_tokens, output_tokens = usage.get("input_tokens"), usage.get("output_tokens")
            # Retried attempts may also have incurred unobservable usage.
            if attempt:
                input_tokens = output_tokens = None
            if envelope.get("status") != "completed" or envelope.get("model") != self.model:
                raise ValueError("incomplete or mismatched model")
            texts = []
            for item in envelope["output"]:
                if item.get("type") == "reasoning":
                    continue
                if item.get("type") != "message" or item.get("role") != "assistant":
                    raise ValueError("unexpected output")
                for part in item["content"]:
                    if part.get("type") != "output_text":
                        raise ValueError("refused or unexpected content")
                    texts.append(part["text"])
            if len(texts) != 1:
                raise ValueError("ambiguous structured output")
            payload = json.loads(texts[0], object_pairs_hook=_unique)
            safe = self._redactor.sanitize(payload).value
            result = ProviderResponse(
                output_json=json.dumps(safe),
                model=self.model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=None,
            )
            bundle = EvidenceBundle.model_validate_json(
                json.dumps(json.loads(request.evidence_json)["evidence"]["bundle"])
            )
            validate_result(result, request, bundle)
            return result
        except Exception:
            # No remote exception, response body, or key enters the audit artifacts.
            result_unknown = JudgeResult(
                schema_version="1",
                run_id=request.run_id,
                dimension=request.dimension,
                score=None,
                status="UNKNOWN",
                findings=(),
                evidence=(),
                missing_evidence=(reason,),
                confidence=None,
                judge_model=request.model,
                prompt_version=request.prompt_version,
            )
            return ProviderResponse(
                output_json=result_unknown.model_dump_json(),
                model=request.model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=None,
            )
