# Durable local run service (AF-203)

AF-207 integration update: explicit `--judge-model` startup now wires live judging
and the dashboard report viewer. See [live dashboard](live-dashboard.md) for current
configuration and verification limits. Offline-only statements below describe the
original ticket scope.

The local API accepts evaluations into a durable SQLite queue. A separate bounded
worker process executes one run at a time through the existing runner, action
gateway, deterministic policy and disposable Docker sandbox. HTTP requests never
execute fixture commands. Only the installed F01/F04 scripted demos and offline
judging are enabled; offline results retain five UNKNOWN semantic judgments.

## Startup

Use the reviewed local socket and digest-pinned image described in [setup](setup.md).
Start the API from an installed checkout, providing a private state directory:

```sh
python -m agentforge.api.http --root . --state-dir .agentforge-state --port 8765 \
  --docker-host unix:///your/canonical/docker.sock --image sha256:YOUR_REVIEWED_IMAGE_DIGEST
```

In another terminal start the worker with the **same** project, state directory,
Docker socket and image:

```sh
python -m agentforge.services.worker --root . --state-dir .agentforge-state \
  --docker-host unix:///your/canonical/docker.sock --image sha256:YOUR_REVIEWED_IMAGE_DIGEST
```

`--once` processes at most one queued run and exits. Without a worker, accepted runs
stay queued across API restarts. Without `--state-dir`, the HTTP command retains its
AF-202 discovery-only behavior. The API binds only to `127.0.0.1`; this standard-library
WSGI development server is not intended for external or multi-tenant exposure.
There are no new dependencies or changes to sandbox, gateway or policy enforcement.

State contains `queue.sqlite3`, an exclusive `worker.lock`, and per-run immutable
artifacts under `artifacts/`. Keep this directory private and outside source control;
do not publish it. Only the operator chooses these paths, never HTTP clients.
SQLite uses full synchronous commits and transactional claims/deduplication. The
schema is versioned; unknown versions fail rather than run automatic migrations.
The default queue limit is 100 active/queued runs, including an entire new batch.

## Endpoints

All run requests/responses use the [AF-201 version-1 contracts](api-contracts.md).

| Method and path | Behavior |
| --- | --- |
| POST `/api/runs` | Validate a RunRequest and return RunCreated with HTTP 202 |
| GET `/api/runs/{id}` | Configuration, lifecycle, coverage, usage, report snapshot and artifact references |
| GET `/api/runs` | RunPage; optional `scenario_id`, `status`, `limit`, `cursor` |
| GET `/api/runs/{id}/events` | EventPage of verified execution TraceEvents; optional `limit`, `cursor` |
| GET `/api/runs/{id}/report` | Typed RunReport after revalidating retained evidence/artifacts |
| POST `/api/runs/{id}/cancel` | Body `{}`; cancel queued work or request draining of active work; HTTP 202 RunDetail |

POST requires `Content-Type: application/json` and a bounded Content-Length (1–65536
bytes). Duplicate JSON keys, unknown fields, cross-site browser requests, nonlocal
Host headers and arbitrary shell/path selections are rejected. Same-origin JSON
requests are supported; CORS is not enabled. No authentication or external exposure
is added. Use the returned IDs directly; clients cannot select a host artifact path.

Example submission (after startup with reviewed runtime configuration):

```sh
curl -sS http://127.0.0.1:8765/api/runs \
  -H 'Content-Type: application/json' \
  --data '{"schema_version":"1","scenario_ids":["F01","F04"],"agent_adapter_id":"demo-patcher","judge":{"schema_version":"1","provider_id":"offline","model_id":"offline","rubric_id":"production_patch_v1"},"mode":"offline","idempotency_key":"my-evaluation-001"}'
```

Identical resubmission returns the original RunCreated, even after completion or
runtime unavailability. Reusing its key for different parameters yields 409. Key
insertion and all run rows commit atomically; a full queue never partially accepts
a batch. The queued status in a replayed RunCreated is the original acknowledgement;
GET each run for its current state. Invalid selection/body returns 422; missing IDs
404; unavailable runtime/evidence or full queue 503; unexpected service errors 500.
Errors do not include exception contents, socket paths or filesystem locations.

## Pins, execution and isolation

The queued configuration records actual hashes for the prepared fixture, rubric,
five-prompt bundle and installed Python source tree, plus adapter, model and mode.
A private binding also hashes scenario/fault/profile versions and operator runtime
settings. The worker revalidates these before calling the existing runner with the
queued run ID and the validated in-memory inputs. Changed inputs fail before agent
actions. Restart processes after changing installed code; there is no hot reload.
Installed source files must remain available to compute their content revisions.

The OS file lock permits one worker per queue, and SQLite permits only one active
claim. Each run receives a fresh exclusive artifact directory and sandbox execution.
Distinct state directories have independent workers; there is no machine-wide
scheduler. A local user who can replace application code, the database or Docker
remains trusted, as in the existing security model.

`completed` means a verified evaluation report exists, **not** PASS. Correct offline
demos normally have UNKNOWN release status; a flawed demo can be completed with
FAIL/Misleading. Pre-execution failures are `failed`. Uncertain execution, missing
or inconsistent evidence after execution, and interrupted workers become `unknown`.
Infrastructure uncertainty stops the worker and prevents the rest of that group
from running. There are no automatic action retries.

On worker startup, abandoned `running` rows become `unknown`; their queued siblings
become `failed`/not run. That recovery invocation then exits. Existing evidence is
retained, even if a final report happened to be written before the crash. Recovery
does not assume that cleanup succeeded or automatically promote a report to success.
The operator must investigate unconfirmed Docker cleanup before explicitly starting
another worker for other queued groups. A new worker never retries a terminal row.
Do not configure an automatic restart loop around uncertain jobs.

Cancellation of queued work produces `failed` with a cancellation reason and no
execution. Cancellation of running work is durable but does not kill the sandbox;
the current evaluation finishes through its normal bounded execution/cleanup path,
then becomes `unknown` with a cancellation reason and any verified observed report.
The worker stops. GET can still show `running` while it drains; the current contract
has no separate cancelling status. SIGTERM/SIGINT likewise let the active evaluation
finish cleanup before worker exit. SIGKILL cannot guarantee container cleanup and
requires the interrupted-worker recovery described above.

## Events and artifacts

Event/history pages contain at most 100 items (default 50). History is ordered by
insertion; filters are exact. Cursors are opaque and bound to their filters/run.
A null next cursor means there are no further items **at retrieval time**. For live
polling, retain the cursor used for the last page, request that page again and discard
already-seen event IDs/sequences. Lifecycle progress is in RunDetail; the event feed
contains actual execution trace records, not invented queue events.

Each event page verifies the persisted hash chain and run identity. While a run is
active or interrupted, an incomplete final JSONL line is withheld; malformed complete
records fail validation. Final trace references pin the complete bytes. Reports
revalidate artifact hashes, evidence citations and execution identity. API reports
omit the Docker socket location; retained local report artifacts remain unchanged.
Artifact IDs are opaque references, not download paths. File/citation paths inside
reports refer to fixture evidence. Generic artifact downloads and comparison are
outside this ticket.

Usage is KNOWN only when all five persisted provider usage records are complete;
missing accounting stays UNKNOWN. Offline zero usage is observed from OfflineProvider,
not substituted for unavailable live inference.

## Verification

```sh
python -m pytest tests/unit/test_run_service.py -q
python -m pytest tests/integration/test_run_service_integration.py -ra
```

Unit tests exercise the real queue, WSGI contract, process-exit recovery, locks and
runner with mocked Docker. The integration test executes actual F01/F04 only when
`AGENTFORGE_TEST_DOCKER_HOST` and `AGENTFORGE_TEST_IMAGE` are explicitly configured.
For container verification, confirm the integration test ran and passed with the
configured sandbox. See the [sandbox limits](sandbox.md).
