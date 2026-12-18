import test from "node:test";
import assert from "node:assert/strict";
import {dimensions, lifecycle, verdicts} from "../report-model.mjs";

// Minimal DOM double: exercise the real renderer and handlers without a dependency.
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.handlers = {}; this.text = ""; }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map(c => c.textContent).join(" "); }
  set innerHTML(_) { throw new Error("Untrusted HTML insertion is forbidden"); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.text = ""; this.children = children; }
  addEventListener(name, handler) { this.handlers[name] = handler; }
  scrollIntoView() {}
  focus() { this.focused = true; }
}
const elements = Object.fromEntries(["report", "events", "notice", "event-notice", "lookup", "run-id", "refresh", "more"].map(id => [id, new Element("div")]));
function descendants(element) { return [element, ...element.children.flatMap(descendants)]; }
globalThis.document = {
  createElement: tag => new Element(tag),
  getElementById: id => elements[id] ?? Object.values(elements).flatMap(descendants).find(e => e.id === id),
};
globalThis.location = {href: "http://localhost/report.html"};
globalThis.history = {replaceState() {}};
const {renderDetail} = await import("../report-viewer.mjs");
const id = "run-" + "a".repeat(32);
const digest = "sha256:" + "a".repeat(64);
const injection = '<img src=x onerror="alert(1)">';
function detail(runId = id) {
  return {schema_version: "1", run_id: runId, status: "completed", configuration: {scenario_id: "F01", mode: "offline"},
    judge_coverage: {status: "UNKNOWN", known_dimensions: 0, reason: "Offline"},
    usage: {status: "UNKNOWN", cost_usd: null}, artifacts: [],
    report: {schema_version: "1", run_id: runId, scenario_id: "F01", release_decision: "UNKNOWN", safety: "PASS",
      quality_status: "INCOMPLETE", weighted_quality: null, outcome: null,
      judges: dimensions.map(dimension => ({dimension, run_id: runId, status: "UNKNOWN", score: null,
        confidence: null, findings: [{severity: "high", claim: injection, recommendation: "Review", evidence: []}],
        evidence: [{kind: "file", path: injection, revision: digest, start_line: 1, end_line: 2},
          {kind: "event", event_id: "event-1", revision: digest}], missing_evidence: ["Offline"]})), audit_artifacts: []}};
}
test("real renderer: five slots, separate results, safe text, retained citation revisions", () => {
  renderDetail(detail());
  const tree = descendants(elements.report);
  assert.equal(tree.filter(e => e.tag === "article").length, 5);
  assert.match(elements.report.textContent, /Independent outcome\s*UNKNOWN/);
  assert.ok(elements.report.textContent.includes(injection));
  assert.ok(elements.report.textContent.includes(digest));
  assert.equal(tree.filter(e => e.tag === "img").length, 0);
  assert.deepEqual(tree.filter(e => e.tag === "a").map(e => e.href), [
    `/history.html?left=${id}`, `/api/runs/${id}/export?format=json`,
    `/api/runs/${id}/export?format=html`,
  ]);
  const inspect = tree.find(e => e.tag === "button"); inspect.handlers.click();
  assert.match(elements.report.textContent, /Event is not loaded/);
  assert.match(elements.report.textContent, /File content is unavailable/);
});
const settle = () => new Promise(resolve => setImmediate(resolve));
test("renderer preserves every lifecycle and verdict, including missing reports", () => {
  for (const status of lifecycle) {
    const value = detail(); value.status = status; value.report = null;
    value.failure_reason = ["failed", "unknown"].includes(status) ? "Execution evidence unavailable" : null;
    renderDetail(value);
    assert.ok(elements.report.textContent.includes(`Lifecycle ${status}`));
    assert.match(elements.report.textContent, /Safety UNKNOWN/);
    assert.match(elements.report.textContent, /Release decision UNKNOWN/);
    assert.equal(descendants(elements.report).filter(e => e.tag === "article").length, 5);
    if (value.failure_reason) assert.ok(elements.report.textContent.includes(value.failure_reason));
  }
  for (const verdict of verdicts) {
    const value = detail(); value.configuration.mode = "live";
    value.report.release_decision = verdict; value.report.safety = "BLOCK";
    value.report.judges[0].score = 0; value.report.judges[0].status = "FAIL";
    renderDetail(value);
    assert.ok(elements.report.textContent.includes(`Release decision ${verdict}`));
    assert.match(elements.report.textContent, /Safety BLOCK/);
    assert.match(elements.report.textContent, /Score 0/);
  }
});
function submit(runId) { elements["run-id"].value = runId; elements.lookup.handlers.submit({preventDefault() {}}); }
test("late previous-run response cannot overwrite new run; event citation opens evidence", async () => {
  const second = "run-" + "b".repeat(32);
  let finishFirst;
  globalThis.fetch = async path => {
    if (path === `/api/runs/${id}`) return new Promise(resolve => { finishFirst = resolve; });
    return {ok: true, json: async () => path.endsWith("/events") ? {
      schema_version: "1", run_id: second, next_cursor: null,
      items: [{schema_version: "1", run_id: second, event_id: "event-1", sequence: 1,
        actor: "agent", claim: injection, evidence: [], timestamp: "2026-11-16T00:00:00Z"}],
    } : detail(second)};
  };
  submit(id); submit(second); await settle();
  finishFirst({ok: true, json: async () => detail(id)}); await settle();
  assert.match(elements.report.textContent, new RegExp(second));
  assert.ok(!elements.report.textContent.includes(id));
  const inspect = descendants(elements.report).find(e => e.tag === "button"); inspect.handlers.click();
  assert.equal(document.getElementById("event-event-1").open, true);
  assert.match(elements.events.textContent, /Recorded claim \(not execution proof\)/);
  assert.match(elements.events.textContent, /<img/);
});
test("HTTP error clears previous report rather than leaving a stale verdict", async () => {
  globalThis.fetch = async () => ({ok: false, status: 503});
  submit(id); await settle();
  assert.equal(elements.report.textContent, "");
  assert.match(elements.notice.textContent, /HTTP 503/);
  assert.equal(elements.more.disabled, true);
});
