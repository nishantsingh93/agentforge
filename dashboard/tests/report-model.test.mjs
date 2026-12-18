import test from "node:test";
import assert from "node:assert/strict";
import {checkDetail, dimensions, display, EventFeed, getJSON, lifecycle, runPath, slots, verdicts} from "../report-model.mjs";

export const id = "run-" + "a".repeat(32);
export function detail(status = "completed", verdict = "UNKNOWN") {
  return {schema_version: "1", run_id: id, status, configuration: {scenario_id: "F01", mode: "live"},
    judge_coverage: {status: "UNKNOWN", known_dimensions: 0}, usage: {status: "UNKNOWN", cost_usd: null}, artifacts: [],
    report: {schema_version: "1", run_id: id, scenario_id: "F01", release_decision: verdict,
      quality_status: "INCOMPLETE", weighted_quality: null, safety: "BLOCK", outcome: null,
      judges: dimensions.map(dimension => ({dimension, run_id: id, status: "UNKNOWN", score: null,
        confidence: null, findings: [], evidence: [], missing_evidence: ["Provider unavailable"]})), audit_artifacts: []}};
}
const event = n => ({schema_version: "1", run_id: id, event_id: `e${n}`, sequence: n});
const page = (items, next_cursor = null) => ({schema_version: "1", run_id: id, items, next_cursor});

test("all lifecycle and verdict states preserved independently", () => {
  for (const status of lifecycle) for (const verdict of verdicts) {
    const value = checkDetail(detail(status, verdict), id);
    assert.equal(value.status, status); assert.equal(value.report.release_decision, verdict);
    assert.equal(value.report.safety, "BLOCK");
  }
});
test("five slots, null uncertainty and observed zero stay distinct", () => {
  assert.equal(slots(null).length, 5);
  assert.ok(slots(null).every(j => j.status === "UNKNOWN" && j.score === null));
  assert.equal(display(null), "UNKNOWN"); assert.equal(display(0), "0");
  const value = detail(); value.configuration.mode = "offline";
  checkDetail(value, id); value.report.judges[0].score = 90;
  assert.throws(() => checkDetail(value, id), /Offline/);
});
test("reject identity, version, path and dimension mismatches", () => {
  assert.throws(() => runPath("../../etc/passwd"));
  assert.equal(runPath(id), `/api/runs/${id}`);
  for (const change of [v => v.schema_version = "2", v => v.run_id = "wrong",
    v => v.report.judges[0].dimension = "other", v => v.report.scenario_id = "F04"]) {
    const value = detail(); change(value); assert.throws(() => checkDetail(value, id));
  }
});
test("page cursor, final page refresh, deduplication and appended events", () => {
  const feed = new EventFeed(id);
  feed.accept(page([event(1)], "cursor-1")); assert.equal(feed.cursor, "cursor-1");
  feed.accept(page([event(2)])); assert.equal(feed.cursor, "cursor-1");
  assert.equal(feed.accept(page([event(2), event(3)])).length, 3);
});
test("bad page is atomic; changed evidence and foreign run fail", () => {
  const feed = new EventFeed(id); feed.accept(page([event(1)]));
  assert.throws(() => feed.accept(page([event(2), event(1)])));
  assert.equal(feed.events.size, 1);
  assert.throws(() => feed.accept(page([{...event(1), claim: "changed"}])));
  assert.throws(() => feed.accept({...page([]), run_id: "other"}));
  assert.throws(() => feed.accept(page([{...event(2), event_id: "e3"}, event(2)])));
});
test("HTTP errors do not expose body or imply success", async () => {
  await assert.rejects(getJSON("/", undefined, async () => ({ok: false, status: 503})), /HTTP 503/);
});
