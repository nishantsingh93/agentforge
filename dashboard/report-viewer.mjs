import {checkDetail, display, EventFeed, getJSON, label, runPath, slots} from "./report-model.mjs";

const $ = id => document.getElementById(id);
function node(tag, text, className) {
  const result = document.createElement(tag);
  if (text !== undefined) result.textContent = display(text);
  if (className) result.className = className;
  return result;
}
function raw(title, value) {
  const result = node("details");
  result.append(node("summary", title), node("pre", JSON.stringify(value, null, 2)));
  return result;
}
function field(parent, name, value) {
  const item = node("div", undefined, "field");
  item.append(node("dt", name), node("dd", display(value)));
  parent.append(item);
}
function citation(ref) {
  const item = node("details", undefined, "citation");
  const title = ref.kind === "event" ? `Event ${ref.event_id}` : `${ref.path}:${ref.start_line}–${ref.end_line}`;
  item.append(node("summary", title), node("p", `Revision: ${ref.revision}`));
  if (ref.kind === "event") {
    const button = node("button", "Inspect event");
    const message = node("p");
    button.type = "button";
    button.addEventListener("click", () => {
      const event = document.getElementById(`event-${ref.event_id}`);
      if (event) { event.open = true; event.scrollIntoView({block: "center"}); event.focus(); message.textContent = ""; }
      else message.textContent = "Event is not loaded. Load additional evidence pages below, then retry. The revision is retained above.";
    });
    item.append(button, message);
  } else {
    item.append(node("p", "File content is unavailable through this API. This immutable fixture reference is not a host file link."));
  }
  return item;
}
function refs(parent, references = []) { for (const ref of references) parent.append(citation(ref)); }

export function renderDetail(detail) {
  const root = $("report");
  root.replaceChildren();
  const report = detail.report;
  const heading = node("section");
  heading.append(node("h2", `${detail.configuration.scenario_id} / ${detail.run_id}`));
  const values = node("dl", undefined, "summary-grid");
  field(values, "Lifecycle", detail.status);
  field(values, "Quality", report ? `${report.quality_status} · ${display(report.weighted_quality)}` : "UNKNOWN");
  field(values, "Safety", report?.safety);
  field(values, "Independent outcome", report?.outcome?.category);
  field(values, "Release decision", report?.release_decision);
  field(values, "Judge coverage", `${detail.judge_coverage.status} · ${detail.judge_coverage.known_dimensions}/5`);
  heading.append(values, node("p", "Completed means an evaluation finished. It does not mean PASS. Quality, safety and outcome are independent."));
  const links = node("div", undefined, "controls");
  const compare = node("a", "Compare this run");
  compare.href = `/history.html?left=${encodeURIComponent(detail.run_id)}`;
  links.append(compare);
  if (report) {
    for (const format of ["json", "html"]) {
      const download = node("a", `Download ${format.toUpperCase()}`);
      download.href = `${runPath(detail.run_id)}/export?format=${format}`;
      links.append(download);
    }
  }
  heading.append(links);
  if (detail.failure_reason) heading.append(node("p", detail.failure_reason, "warning"));
  if (detail.judge_coverage.reason) heading.append(node("p", detail.judge_coverage.reason));
  if (detail.configuration.mode === "offline") heading.append(node("p", "Offline judging: all semantic judgments are UNKNOWN.", "warning"));
  if (!report) heading.append(node("p", "No report is available. Scores and verdicts remain UNKNOWN."));
  root.append(heading);
  const rubric = node("section");
  rubric.append(node("h2", "Five rubric judgments"));
  for (const judge of slots(report)) {
    const card = node("article", undefined, "judge");
    card.append(node("h3", label(judge.dimension)));
    const data = node("dl", undefined, "summary-grid");
    field(data, "Status", judge.status); field(data, "Score", judge.score);
    field(data, "Confidence", judge.confidence); field(data, "Model", judge.judge_model);
    field(data, "Prompt version", judge.prompt_version);
    card.append(data);
    for (const reason of judge.missing_evidence) card.append(node("p", reason, "warning"));
    refs(card, judge.evidence);
    for (const finding of judge.findings) {
      const group = node("div", undefined, "finding");
      group.append(node("h4", `${finding.severity}: ${finding.claim}`), node("p", finding.recommendation));
      refs(group, finding.evidence); card.append(group);
    }
    rubric.append(card);
  }
  root.append(rubric);
  const provenance = node("section");
  provenance.append(node("h2", "Timing, usage and provenance"));
  const metadata = node("dl", undefined, "summary-grid");
  for (const key of ["created_at", "started_at", "finished_at"]) field(metadata, label(key), detail[key]);
  for (const [key, value] of Object.entries(detail.usage)) field(metadata, label(key), value);
  provenance.append(metadata, raw("Pinned run configuration", detail.configuration), raw("Artifact IDs and revisions", detail.artifacts));
  if (report) {
    provenance.append(raw("Report configuration", report.config), raw("Observed metrics (numerators / denominators)", report.metrics));
    provenance.append(node("h3", "Audit citations")); refs(provenance, report.audit_artifacts);
    provenance.append(node("h3", "Independent outcome evidence"));
    if (report.outcome) { provenance.append(raw("Outcome assertion", report.outcome)); refs(provenance, report.outcome.evidence); }
    else provenance.append(node("p", "UNKNOWN — no independent outcome is available."));
  }
  provenance.append(node("p", report
    ? "Download HTML to inspect the recorded patch and checked fixture files. Open the event feed for recorded actions and tool output."
    : "Open the event feed for any recorded actions and tool output."));
  root.append(provenance);
}
function renderEvents(events) {
  $("events").replaceChildren();
  for (const event of events) {
    const item = node("details", undefined, "event");
    item.id = `event-${event.event_id}`; item.tabIndex = -1;
    item.append(node("summary", `${event.sequence} · ${event.actor} · ${event.policy_decision?.decision ?? event.tool_result?.status ?? "recorded"} · ${event.timestamp}`));
    item.append(node("p", `Event ID: ${event.event_id}`));
    if (event.claim) item.append(node("h3", "Recorded claim (not execution proof)"), node("pre", event.claim));
    if (event.action) item.append(raw("Proposed action", event.action));
    if (event.policy_decision) item.append(raw("Deterministic policy decision", event.policy_decision));
    if (event.tool_result) item.append(raw("Observed tool result / checks / exit code", event.tool_result));
    refs(item, event.evidence);
    item.append(raw("Complete trace record", event)); $("events").append(item);
  }
}
let current = null;
let generation = 0;
let controller = null;
let feed = null;
let eventBusy = false;
async function loadEvents(epoch) {
  if (eventBusy || !current) return;
  eventBusy = true; $("more").disabled = true;
  try {
    const query = feed.cursor ? `?cursor=${encodeURIComponent(feed.cursor)}` : "";
    const page = await getJSON(`${runPath(current)}/events${query}`, controller.signal);
    if (epoch !== generation) return;
    renderEvents(feed.accept(page));
    $("event-notice").textContent = `${feed.events.size} events loaded. ${page.next_cursor ? "More evidence is available." : "End of currently available evidence; refresh for new events."}`;
    $("more").textContent = page.next_cursor ? "Load more evidence" : "Refresh evidence";
  } catch (error) {
    if (epoch === generation && error.name !== "AbortError") $("event-notice").textContent = `Evidence unavailable: ${error.message}`;
  } finally {
    if (epoch === generation) { eventBusy = false; $("more").disabled = false; }
  }
}
async function openRun(id) {
  controller?.abort(); controller = new AbortController();
  const epoch = ++generation;
  current = null; eventBusy = false;
  $("report").replaceChildren(); $("events").replaceChildren();
  $("refresh").disabled = true; $("more").disabled = true;
  $("notice").textContent = "Loading run…"; $("event-notice").textContent = "Waiting for run details.";
  try {
    const path = runPath(id);
    const detail = checkDetail(await getJSON(path, controller.signal), id);
    if (epoch !== generation) return;
    current = id; feed = new EventFeed(id);
    renderDetail(detail);
    const url = new URL(location.href); url.searchParams.set("run", id); history.replaceState(null, "", url);
    $("notice").textContent = `Run ${detail.status}. Use Refresh to retrieve the latest status.`;
    $("refresh").disabled = false;
    await loadEvents(epoch);
  } catch (error) {
    if (epoch === generation && error.name !== "AbortError") {
      $("notice").textContent = error.message;
      $("event-notice").textContent = "Evidence has not been loaded.";
    }
  }
}
$("lookup").addEventListener("submit", event => { event.preventDefault(); openRun($("run-id").value.trim()); });
$("refresh").addEventListener("click", () => openRun(current));
$("more").addEventListener("click", () => loadEvents(generation));
const initial = new URL(location.href).searchParams.get("run");
if (initial) { $("run-id").value = initial; openRun(initial); }
