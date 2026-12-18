# Local discovery API (AF-202)

AF-207 integration update: explicit `--judge-model` startup now wires live judging
and the dashboard report viewer. See [live dashboard](live-dashboard.md) for current
configuration and verification limits. Offline-only statements below describe the
original ticket scope.

Start from an installed checkout:

```sh
python -m agentforge.api.http --root . --port 8765
```

The standard-library WSGI development server binds only to `127.0.0.1`.
No additional HTTP dependencies are required. This is a local, read-only API;
it is not a production server. Durable run submission and event polling are available separately with
`--state-dir`; see the [AF-203 run service](run-service.md).
The existing AF-201 version-1 response contracts are unchanged.

- `GET /api/scenarios` returns an array of versioned `ScenarioSummary` objects,
  including all registered F01–F10 scenarios, tasks, expected assertion IDs,
  supported adapter IDs and explicit unavailable reasons.
- `GET /api/config/options` returns versioned `ConfigOptions`: installed adapters,
  provider/model pairs, rubric IDs with canonical revisions, and supported modes.
  Provider IDs are represented in the `models` entries, as defined by AF-201.

Without Docker configuration, all scenarios remain visible but none is advertised
as runnable. To check availability with an operator-reviewed image and local socket:

```sh
python -m agentforge.api.http --root . --port 8765 \
  --docker-host unix:///your/canonical/docker.sock --image sha256:YOUR_REVIEWED_IMAGE_DIGEST
```

Both endpoints reload the validated registry, fixture pins, seeded fault/profile
pins, and registered rubric. Configured Docker is checked through the existing
preflight (daemon/image inspection only); no container, adapter, fixture command,
judge inference, or run is executed by discovery. F01/F04 must match the shipped
demo's source inputs and supported checks before either demo adapter is advertised.
F02/F03/F05–F10 remain unavailable because there is no shipped adapter for them.
A deliberately flawed adapter is runnable but is expected to fail evaluation.

Only `offline/offline` and mode `offline` are exposed. Offline semantic judgments
remain UNKNOWN. No live provider or model is advertised based on environment
variables or the presence of credentials. Availability is a current preflight
observation, not a guarantee of successful execution; AF-203 must revalidate at
submission and execution. Discovery does not authorize actions.

Unknown routes return 404. Methods other than GET and any query parameters return
400 on discovery routes. Invalid registry/fixture/fault/rubric data returns 503
with a versioned `ApiError`, rather than a partially verified catalog. Responses
are JSON with `Cache-Control: no-store`; validation exceptions, host paths, and
process output are not included. Project root and Docker configuration are trusted
startup arguments and cannot be supplied through HTTP.

Verification:

```sh
python -m pytest tests/unit/test_discovery.py -q
```

These contract tests validate the WSGI interface, schema round trips, corrupt-input
failures, unavailable infrastructure, and the advertised matrix against the runner
with mocked Docker. They do not establish real container isolation. Real runtime
integration checks remain in `tests/integration/test_run_integration.py`.
