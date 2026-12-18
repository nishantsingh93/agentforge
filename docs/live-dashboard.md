# F01/F04 live dashboard integration

Only F01/F04 and the two shipped scripted demo adapters are supported. Live mode
uses the configured hosted model for five read-only judge calls. Offline F01/F04
evaluations have run through loopback HTTP and the dedicated Docker worker.
Hosted judging and the mobile and keyboard walkthrough remain open.

Use a reviewed local Docker socket and immutable image, and set OPENAI_API_KEY
through your normal secret-management workflow using a non-production test key.
The existing provider loads this environment variable; the dashboard has no key
entry field or credential storage. Set MODEL to an explicitly dated model snapshot,
DOCKER_HOST to the reviewed local socket, and IMAGE to the pinned image identifier.
Start both processes from the same checkout and with the same configuration:

```sh
.venv/bin/python -m dashboard.server --state-dir runs/dashboard-state --docker-host "$DOCKER_HOST" --image "$IMAGE" --judge-model "$MODEL"
.venv/bin/python -m agentforge.services.worker --state-dir runs/dashboard-state --docker-host "$DOCKER_HOST" --image "$IMAGE" --judge-model "$MODEL"
```

Open http://127.0.0.1:8765, select F01/F04, the scripted adapter, live mode and the
configured OpenAI model. Queuing does not execute a run; the separate worker does.
Run links open the report viewer on the same server. Use Refresh to inspect queued,
running and terminal states, all five dimensions, citations, policy events and the
independent outcome. A completed evaluation does not necessarily pass.

Omit --judge-model to keep startup offline-only. Supplying it constructs the
existing provider without an inference call; missing key/invalid snapshot fails
startup. Discovery advertises only that exact model, not arbitrary client-selected
models or endpoints. Availability means locally configured, not hosted availability
or sufficient credit. Each worker revalidates model, fixture, code and runtime pins
before execution. A worker without the same model fails the queued live run before
agent execution. Restart both processes after code/configuration changes.

Live execution transmits sanitized, owned fixture evidence to OpenAI and may incur
charges. Provider failures produce UNKNOWN dimensions, not fabricated scores.
Known token totals are retained even when dollar cost is UNKNOWN. Offline runs never
invoke the configured live provider. The existing gateway, independent oracle and
scorer retain authority: F04 assertion removal fails despite a high LLM score.

## Verification

The ordinary regression suite uses fake Docker and HTTPS, exercising actual API,
queue, runner, provider validation, independent oracle and report retrieval. This
is integration wiring evidence, not container containment or hosted availability.

After explicitly configuring AGENTFORGE_TEST_DOCKER_HOST, AGENTFORGE_TEST_IMAGE,
OPENAI_API_KEY and AGENTFORGE_TEST_OPENAI_MODEL for non-production tests:

```sh
AGENTFORGE_TEST_OPENAI_LIVE=1 .venv/bin/python -m pytest tests/integration/test_live_dashboard_integration.py -q -ra
```

This test submits both scenarios through the dashboard WSGI composition and runs
the real worker/runtime/provider. It makes at most ten inference calls (retries
are disabled), checks independent Bullseye outcomes, safety, model identity, usage
and absence of provider fallbacks. It does not assert an arbitrary model score.
Immutable run/evidence/judge artifacts remain in pytest's temporary state directory.
A separate manual browser walkthrough is still required for full UI acceptance.
AF-204's isolated provider check is documented in providers.md. Never interpret
skipped integration tests as verified acceptance.
