# AF-205: local scenario picker and run launcher

AF-207 integration update: explicit `--judge-model` startup now wires live judging
and the dashboard report viewer. See [live dashboard](live-dashboard.md) for current
configuration and verification limits. Offline-only statements below describe the
original ticket scope.

The checkout dashboard lists the discovered scenarios, explains unavailable
combinations, selects adapter/mode/provider-model/rubric, and submits API v1 runs.
Only combinations advertised by discovery can be selected. The server independently
validates every submission. Offline judgments remain UNKNOWN.

Run from the repository root with the installed Python environment. This is a
native HTML/CSS/ES-module implementation, using no frontend dependencies or build
step. React/Vite was a recommendation in the v0.2 plan, not a contract requirement.
The dashboard currently requires the source checkout; it is not included in the
Python wheel. No package or dependency manifest changes are part of AF-205.

## Start

Use the reviewed local Docker host and image from [setup](setup.md):

```sh
.venv/bin/python -m dashboard.server \
  --root . --state-dir .agentforge-state --port 8765 \
  --docker-host "$AGENTFORGE_DOCKER_HOST" --image "$AGENTFORGE_IMAGE"
```

Open `http://127.0.0.1:8765/`. In another terminal start the worker with the same
configuration:

```sh
.venv/bin/python -m agentforge.services.worker \
  --root . --state-dir .agentforge-state \
  --docker-host "$AGENTFORGE_DOCKER_HOST" --image "$AGENTFORGE_IMAGE"
```

The dashboard server already includes the API; do not start another API server on
this port. The worker is still required for execution. Omitting both Docker flags
allows catalog inspection, with execution unavailable and all scenarios disabled.
State directories contain private local artifacts; keep them outside version control.

## Submission behavior

Select available scenarios, review configuration, and choose Queue evaluation.
The acknowledgement includes immutable run IDs linked to the report viewer on
the same server. A queued acknowledgement does not prove current lifecycle status
or PASS. See [report viewing](dashboard-reports.md) for status, rubric judgments,
citations and execution evidence.

Double-clicking cannot create two in-flight requests. Each attempt saves its exact
request and idempotency key in browser session storage before sending. Lost or
unrecognized responses retain that request for explicit retry, including after a
reload in the same tab. No automatic POST retry occurs. A successful submission
stays locked until Start another evaluation is selected. Explicit 400/404/409/422
rejections unlock editing. Uncertain responses (including 5xx) retain the key.
If a retained request can no longer succeed, inspect `/api/runs` before clearing
this site's session storage and starting a new request. Session storage must be
available; there is no unsafe fallback that silently drops the key.

Scenario and error strings are inserted as text, never interpreted as markup.
Static serving uses an explicit asset map. API requests go directly to the existing
RunApplication, with its origin/Host/input checks unchanged. The server binds only
to loopback and is for local development. There is no live-provider registration,
credential entry, policy change, or host-execution fallback in this dashboard.

## Checks

```sh
node --test dashboard/model.test.mjs
.venv/bin/python -m pytest tests/unit/test_dashboard.py -q
.venv/bin/ruff check .
.venv/bin/mypy src dashboard/server.py dashboard/__init__.py tests/unit/test_dashboard.py
```

Manual browser acceptance: check desktop/mobile layout and keyboard access; select
F01, launch, confirm the returned ID appears in API history exactly once; test
availability refresh and a lost-response retry. Browser verification was unavailable
in the implementation session and must not be treated as passed.
