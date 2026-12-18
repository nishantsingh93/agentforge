# AF-201: API v1 contracts

Implementation source: `agentforge.api.schemas`. These pure models extend the
existing strict, frozen Pydantic `Versioned`/`Contract` bases without changing
v0.1 artifacts. Every top-level object requires `schema_version: "1"`.
Unknown versions and extra fields fail validation. Use `model_validate_json`
for wire inputs; strict Python validation expects tuples rather than lists.
`export_json_schemas()` returns JSON Schema documents without side effects.

## Endpoint mapping

| Endpoint | Contract | Owner |
| --- | --- | --- |
| GET /api/scenarios | Array of `ScenarioSummary` | AF-202 |
| GET /api/config/options | `ConfigOptions` | AF-202 |
| POST /api/runs | `RunRequest` → `RunCreated` | AF-203 |
| GET /api/runs/{id} | `RunDetail` | AF-203 |
| GET /api/runs/{id}/events | `EventPage` | AF-203 |
| GET /api/runs/{id}/report | Existing `core.schemas.RunReport` | AF-203 |
| POST /api/runs/{id}/cancel | Empty JSON object → `RunDetail` (202) | AF-203 |
| GET /api/runs | `RunPage` | AF-203 |
| GET /api/compare?left={id}&right={id} | `RunComparison` | AF-211 |
| GET /api/runs/{id}/export?format=json | `RunDetail` attachment | AF-211 |
| GET /api/runs/{id}/export?format=html | Script-free HTML attachment | AF-211 |

Comparison accepts two distinct run IDs issued by the run service. The response
retains both run details, configuration differences, warnings, the weighted
quality change, and observed metric counts and rate changes. Deltas are current
minus baseline. A missing delta is JSON `null` and is displayed as UNKNOWN.
Config differences include the saved scenario, adapter, provider, model, rubric,
prompt, fixture, code and recorded runtime settings. Numeric deltas require two
completed runs with matching settings and the underlying measurements.

Downloads require a verified report. The JSON attachment contains the public run
detail and report. The HTML attachment includes the pinned run record and verified
fixture evidence via the existing report renderer. Both omit the Docker socket
path. An unavailable or invalidated report yields a JSON error response.

## Selection and discovery

```json
{
  "schema_version": "1",
  "scenario_ids": ["F01", "F04"],
  "agent_adapter_id": "demo-patcher",
  "judge": {
    "schema_version": "1",
    "provider_id": "offline",
    "model_id": "offline",
    "rubric_id": "production_patch_v1"
  },
  "mode": "offline",
  "idempotency_key": "launch-001"
}
```

One model judges all five dimensions. Provider/model pairs in `ConfigOptions.models`
are the provider discovery list, including explicit availability and reasons.
Model IDs are text because hosted IDs may contain slashes; they are never paths.
Scenario IDs have the existing F-number syntax. Registry membership, supported
scenario/adapter combinations, configured model allowlists and current runtime
availability MUST be checked server-side by AF-202/203 before accepting work.
Schema validity alone neither establishes availability nor grants permission.
Discovery's `runnable_adapters` lists verified supported combinations; an empty
list requires an explanation. It must not imply all ten scenarios execute today.

The body idempotency key is required. AF-203 must persist key + canonical request:
identical resubmission returns the original `RunCreated`; a different request with
the same key returns 409 `CONFLICT`. Run IDs follow scenario selection order.
Keys are not authorization tokens. This ticket defines, but does not implement,
durable deduplication.
The run service issues IDs consisting of `run-` followed by 32 lowercase
hexadecimal digits. Use the IDs from `RunCreated` in lifecycle routes.

## Lifecycle, results and evidence

Lifecycle uses lowercase `queued/running/completed/failed/unknown`; evaluation
verdicts retain uppercase values. `completed` means evaluation produced a report,
not PASS. Offline mode requires the offline provider/model and zero known semantic
dimensions. Its report still contains all five UNKNOWN judgments with reasons.
Coverage has explicit COMPLETE/INCOMPLETE/UNKNOWN status; nullable score or outcome
fields retain existing report semantics. An absent outcome means UNKNOWN, never
success. An absent report means no report is available, with lifecycle and reason
providing context. Safety and quality remain separate fields in the typed report;
before a report exists neither is considered passing.

Terminal runs require a timezone-aware finish time; failed/unknown runs require
a reason. A restart with unconfirmed execution becomes `unknown`, never an assumed
success or automatic retry. Cancellation puts a queued run in `failed` with a
cancellation reason. An active evaluation drains before becoming `unknown`, with
any observed report retained. A terminal run is returned as-is. See the
[run service documentation](run-service.md) for lifecycle details.

Resolved configuration pins rubric, prompt-bundle, fixture and code content hashes,
plus model version. AF-203 must compute these from actual inputs; placeholders
must not be substituted. Hashes are SHA256 digests, including a content digest of
the executing code snapshot (not an untyped Git revision string).
All judgments in a report, including `UNKNOWN`, must identify the resolved
`model_version` recorded in `RunConfiguration`.

Artifact references use opaque IDs and content digests, not server filesystem
locations. Report citations and trace actions may include fixture-relative paths;
these must never be interpreted as arbitrary host access. AF-203 must resolve IDs
through its artifact store and sanitize output with the existing evidence pipeline.
Events reuse immutable `TraceEvent` records, ordered by strictly increasing
sequence within a run. Pages contain at most 100 records and an opaque next cursor;
null cursor means no further records at the time of retrieval. Lifecycle progress
is available through `RunDetail`; event pages contain execution trace records.

Usage has explicit KNOWN/UNKNOWN completeness; unknown cost is not zero. Partial
token accounting can be retained while total usage remains UNKNOWN. Existing
reports preserve policy decisions through immutable audit references and traces.

## Error and compatibility expectations

`ApiError` maps INVALID_REQUEST to 422, NOT_FOUND to 404, UNAVAILABLE to 503,
CONFLICT to 409, and INTERNAL_ERROR to 500. Server messages must be sanitized;
schema validation cannot redact arbitrary free text. No request field accepts
credentials, shell commands, filesystem roots or permission overrides.

The [API schema tests](../tests/unit/test_api_schemas.py) cover validation and
compatibility.
