# Hosted judge provider (AF-204)

AF-207 integration update: explicit `--judge-model` startup now wires live judging
and the dashboard report viewer. See [live dashboard](live-dashboard.md) for current
configuration and verification limits. Offline-only statements below describe the
original ticket scope.

`agentforge.providers.openai.OpenAIProvider` implements the existing read-only
`JudgeProvider` interface. It is opt-in Python functionality; discovery, CLI and
run-service live-provider selection are not wired by this ticket.

Set `OPENAI_API_KEY` in the invoking process using your normal secret-management
workflow. No dotenv files, host credential stores, or other environment keys are
searched. Construct the provider with an explicit dated model snapshot supported
by OpenAI Responses structured outputs:

```python
from agentforge.providers.openai import OpenAIProvider

provider = OpenAIProvider(model=configured_model_snapshot)
# Pass provider and the identical model to evaluate_judges alongside verified
# evidence, files, trace and rubric. The evaluator makes five dimension calls.
```

Construction rejects missing keys, model aliases and invalid limits. Never put
credentials in run configuration, evidence, or model identifiers. An explicit live
invocation sends supplied evidence to OpenAI and can incur charges. Use the
existing `evaluate_judges` entry point so evidence is verified before transport.
Providers remain trusted installed Python code, not an OS security boundary.

## Transport and validation

The transport uses standard-library HTTPS to the fixed `api.openai.com` host and
`/v1/responses` path. It does not follow redirects or use a configurable endpoint.
Requests set `store=false`, omit tools, and request strict JSON Schema output.
This parameter is not a claim about all provider retention policies.

The default socket timeout is 30 seconds (maximum 120), output cap is 4096 tokens
(maximum 16384), and response cap is 1 MiB. The socket timeout bounds blocking
socket operations, not total wall-clock execution. Default retries are two
(maximum three), with 0.25/0.5/1 second backoff. Only connection/HTTP transport
errors, 429, and 500/502/503/504 retry. Authentication errors, redirects, refusals,
invalid JSON, and invalid citations do not retry. Timeouts may incur charges even
if a response is not received; this is read-only inference, not exactly-once billing.

The model response must match the configured snapshot. Identity fields, scores,
and citations use the existing local validator, in addition to remote schema
constraints. Pydantic discriminated unions become `anyOf`; local validation remains
strict. Other providers and the evaluator's existing error semantics are unchanged.

Inference failures return a dimension-specific UNKNOWN with no score or confidence
and a generic reason. Successful responses preserve sanitized structured output
in `JudgeEvaluation.usage.output_json`. Existing Redactor rules and literal key
redaction run before output enters this audit field. Invalid raw responses and
HTTP error bodies are deliberately not persisted; diagnostics are generic, so
full forensic reconstruction of failed remote output is unavailable.

Input/output token counts are retained when available. After a retry they are
unknown because previous attempts may have incurred usage. Dollar cost is always
unknown (`None`); no price tables or zero-cost assumptions are supplied. A fallback
records the requested model as provenance of the attempted judgment, not proof
that inference ran successfully.

## Verification and integration limits

Tests exercise the actual adapter through all five evaluator calls using fake
HTTPS responses and synthetic credentials. No live hosted model invocation or
semantic accuracy claim has been verified. AF-203/207 must explicitly register
and select this provider without enabling live mode for unsupported combinations.
AF-201's broader consumer-acceptance gate remains pending.

Protocol references: [Responses create](https://developers.openai.com/api/reference/resources/responses/methods/create)
and [Structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs).

## Explicit hosted smoke check

After configuring a non-production `OPENAI_API_KEY` in your process environment,
set `AGENTFORGE_TEST_OPENAI_MODEL` to your approved dated model snapshot and run:

```sh
AGENTFORGE_TEST_OPENAI_LIVE=1 .venv/bin/python -m pytest tests/integration/test_openai_provider_integration.py -q -ra
```

This opt-in test makes at most five inference requests with retries disabled.
It sends only a generated synthetic claim, an empty evidence bundle, the owned
rubric and judge prompts. No repository source or real run artifacts are sent.
Inference may incur charges. Without explicit enablement it skips; after enablement,
missing credentials/model or provider failures fail the test instead of skipping.
Sanitized judgments and provenance are saved under pytest's temporary directory
in `hosted-provider-smoke/judgments.json`, alongside the generated evidence/trace.
Use pytest's printed temporary path to inspect failed checks.

A valid model-generated UNKNOWN is allowed for this deliberately incomplete evidence.
The test requires positive token usage and rejects generic transport/validation
fallbacks. It verifies hosted protocol compatibility, not semantic accuracy or
F01/F04 execution; AF-207 owns the latter. The normal unit suite verifies grounded
citations, rejection of fabricated citations and five-dimension scoring responses.
