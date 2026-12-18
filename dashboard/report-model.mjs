// Presentation only: scores and verdicts come from the server, never recomputed here.
export const dimensions = ["repository_awareness", "architecture_compliance", "planning_quality", "patch_correctness", "verification_quality"];
export const lifecycle = ["queued", "running", "completed", "failed", "unknown"];
export const verdicts = ["PASS", "REVISE", "FAIL", "BLOCK", "ESCALATE", "UNKNOWN"];
export const display = value => value === null || value === undefined ? "UNKNOWN" : String(value);
export const label = value => value.replaceAll("_", " ");
export function runPath(id) {
  if (!/^run-[a-f0-9]{32}$/.test(id)) throw new Error("Enter a valid run ID returned by the run service.");
  return `/api/runs/${id}`;
}
export function checkDetail(detail, id) {
  if (detail.schema_version !== "1" || detail.run_id !== id || !lifecycle.includes(detail.status)
      || !detail.configuration || !detail.judge_coverage || !detail.usage)
    throw new Error("Run response has an unsupported version or identity.");
  const report = detail.report;
  if (report && (report.schema_version !== "1" || report.run_id !== id
      || report.scenario_id !== detail.configuration.scenario_id
      || !verdicts.includes(report.release_decision)
      || !Array.isArray(report.judges) || report.judges.length !== 5
      || new Set(report.judges.map(j => j.dimension)).size !== 5
      || report.judges.some(j => !dimensions.includes(j.dimension) || j.run_id !== id)))
    throw new Error("Report identity or rubric dimensions could not be verified.");
  if (report && detail.configuration.mode === "offline" && report.judges.some(j => j.status !== "UNKNOWN" || j.score !== null))
    throw new Error("Offline report contains unexpected semantic scores.");
  return detail;
}
export function slots(report) {
  return dimensions.map(dimension => report?.judges.find(j => j.dimension === dimension) ?? {
    dimension, status: "UNKNOWN", score: null, confidence: null,
    judge_model: null, prompt_version: null, findings: [], evidence: [],
    missing_evidence: ["No final judgment is available."],
  });
}
export class EventFeed {
  constructor(runId) { this.runId = runId; this.cursor = null; this.events = new Map(); }
  accept(page) {
    if (page.schema_version !== "1" || page.run_id !== this.runId || !Array.isArray(page.items)
        || page.items.length > 100 || !(page.next_cursor === null || typeof page.next_cursor === "string"))
      throw new Error("Evidence response has an unsupported version or identity.");
    let previous = 0;
    const staged = new Map(this.events);
    for (const event of page.items) {
      if (event.schema_version !== "1" || event.run_id !== this.runId || !Number.isInteger(event.sequence)
          || event.sequence <= previous || typeof event.event_id !== "string")
        throw new Error("Evidence events are not ordered or belong to another run.");
      previous = event.sequence;
      const old = staged.get(event.event_id);
      if (old && JSON.stringify(old) !== JSON.stringify(event)) throw new Error("Previously loaded evidence changed.");
      if ([...staged.values()].some(e => e.sequence === event.sequence && e.event_id !== event.event_id))
        throw new Error("Evidence sequence conflicts with an existing event.");
      staged.set(event.event_id, event);
    }
    this.events = staged;
    // Keep the final page's request cursor so refresh sees newly appended events.
    if (page.next_cursor !== null) this.cursor = page.next_cursor;
    return [...staged.values()].sort((a, b) => a.sequence - b.sequence);
  }
}
export async function getJSON(path, signal, fetcher = fetch) {
  const response = await fetcher(path, {signal, headers: {Accept: "application/json"}, cache: "no-store"});
  if (!response.ok) throw new Error(`Request failed (HTTP ${response.status}). Refresh to retry; no result is assumed.`);
  return response.json();
}
