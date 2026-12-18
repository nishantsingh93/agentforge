# F01/F04 live dashboard integration

Only F01/F04 and the two shipped scripted demo adapters are supported. Live mode
uses the configured hosted model for five read-only judge calls per scenario.
Offline F01/F04 evaluations have run through loopback HTTP and the dedicated
Docker worker.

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

Open http://127.0.0.1:8765 and select F01/F04, `demo-patcher`, live mode, and the
configured OpenAI model. Use `demo-patcher-flawed` to exercise failure reporting.
The separate worker executes queued runs.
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
Immutable run, evidence, and judge artifacts remain in pytest's temporary state
directory. A successful test reports `1 passed` with no skips.

Also run the [standalone provider check](providers.md) on the same revision. It
exercises five requests with deliberately incomplete evidence, so a valid
`UNKNOWN` judgment can be expected. A provider fallback fails that check.

### Browser walkthrough

Start the dashboard and worker with the same configuration. Queue F01 with
`demo-patcher` and open the completed report. Confirm that five judge dimensions,
the independent outcome, and the safety decision are visible. At a phone-width
viewport, check the scenario picker, run history, and report for clipped controls
or text. Use Tab and Shift+Tab to check focus order and visibility. Use Enter and
Space to operate the applicable controls without a mouse. Offline mode is enough
for repeated layout and keyboard checks.

### Verification status

A live run from a local development checkout recorded Bullseye outcomes and
safety PASS for both F01 and F04, with five judgments per scenario from
`gpt-5.4-mini-2026-03-17`. The recorded source revision includes local provider
changes, so repeat live verification on the release revision. The standalone
provider result and the mobile and keyboard walkthrough still need confirmation.
