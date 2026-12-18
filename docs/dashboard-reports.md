# Run reports and evidence

Start the dashboard using [the launcher instructions](dashboard-launcher.md).
After queueing an evaluation, open its run link. You can also open
`http://127.0.0.1:8765/report.html` and enter an existing immutable run ID.
The viewer uses the same API and state directory as the launcher. Use **Refresh**
to retrieve status; a separate worker must execute queued evaluations.

The viewer displays queued, running, completed, failed and unknown lifecycle
states independently of PASS, REVISE, FAIL, BLOCK, ESCALATE and UNKNOWN release
decisions. Completion never implies PASS. Quality, safety, independent outcome
and judge coverage remain separate. All five rubric slots remain visible even
before a report exists. Missing semantic judgments, scores and cost display
UNKNOWN; an observed score of zero displays zero.

Each judgment shows its score, confidence, model, prompt version, missing evidence,
findings and citations. Expand a citation to see its immutable revision. **Inspect
event** opens and focuses the matching loaded trace record. If it is not loaded,
use **Load more evidence** and retry. At the final page, **Refresh evidence**
retrieves appended events without discarding the final page cursor. Recorded
agent claims are labelled separately from observed tool results, checks and exit
codes. Proposed actions and deterministic policy decisions can be expanded.

Timing, token/cost availability, pinned configuration, artifact revisions, metrics
and independent outcome evidence appear below the rubric. Untrusted content is
rendered as text. No citation is treated as a host filesystem link.

## Compare and download

Open **Run history** from the dashboard or report viewer. Choose a baseline and a
current run, then select **Compare runs**. Use **Load older runs** for more
history. **Compare this run** on a report preselects the baseline. Each
comparison links back to both reports and shows the five rubric judgments,
safety and outcome, observed metric counts, and pinned provenance for both sides.
If configurations differ, a run is incomplete, or a measurement is unavailable,
the affected delta stays UNKNOWN.

Use **Download JSON** for the verified public run record. **Download HTML**
includes the pinned run record and the existing report's patch, checked fixture
files, and execution evidence. The browser receives an attachment with the
immutable run ID in its filename. Reports that fail artifact verification
return an error.

For a separate read-only viewer against an existing state directory:

```sh
.venv/bin/python -m dashboard.serve_report --root . --state-dir .agentforge-state --port 8766
```

Open `http://127.0.0.1:8766/report.html`. This optional server rejects non-GET
requests; the combined dashboard retains the existing run API's submission behavior.
Both entry points bind to loopback and require the source checkout.

## Boundaries and verification

The interactive viewer retains immutable citations and trace content. Download
the verified HTML report for the full recorded patch and inspected file contents.
Scenario instructions remain outside the report API.
No scoring, policy, authentication, sandbox or provider behavior is changed.

```sh
node --test dashboard/model.test.mjs dashboard/tests/*.test.mjs
.venv/bin/python -m pytest tests/unit/test_dashboard.py tests/unit/test_dashboard_report.py -q
```

The JavaScript renderer tests use a minimal DOM double. Manual browser
verification covers a queued run through completion, desktop and mobile layout,
keyboard navigation, disclosure controls, and citation focus.
