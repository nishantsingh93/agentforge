import {checkDetail, display, getJSON, label, runPath, slots} from "./report-model.mjs";

const $ = id => document.getElementById(id);
const initial = new URL(location.href).searchParams;
let cursor = null;
let controller;
const loaded = new Map();

function element(tag, text) {
  const result = document.createElement(tag);
  if (text !== undefined) result.textContent = display(text);
  return result;
}

function runLabel(run) {
  const config = run.configuration;
  return `${config.scenario_id} · ${config.agent_adapter_id} · ${run.status} · ${new Date(run.created_at).toLocaleString()} · ${run.run_id}`;
}

function options(select, selected) {
  const prompt = element("option", "Select a run");
  prompt.value = "";
  const items = [prompt];
  if (selected && !loaded.has(selected)) {
    const previous = element("option", selected);
    previous.value = selected;
    items.push(previous);
  }
  for (const run of loaded.values()) {
    const option = element("option", runLabel(run));
    option.value = run.run_id;
    items.push(option);
  }
  select.replaceChildren(...items);
  select.value = selected;
}

function ready() {
  $("submit").disabled = !$("left").value || !$("right").value || $("left").value === $("right").value;
}

async function loadRuns() {
  $("older").disabled = true;
  const status = $("history-status");
  status.textContent = "Loading runs…";
  try {
    const page = await getJSON(`/api/runs?limit=25${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`);
    if (page.schema_version !== "1" || !Array.isArray(page.items)
        || !(page.next_cursor === null || typeof page.next_cursor === "string")) {
      throw new Error("Unsupported run history response.");
    }
    for (const run of page.items) {
      runPath(run.run_id);
      checkDetail(run, run.run_id);
    }
    for (const run of page.items) loaded.set(run.run_id, run);
    cursor = page.next_cursor;
    for (const id of ["left", "right"]) options($(id), $(id).value);
    status.textContent = loaded.size ? `${loaded.size} runs loaded.` : "Run history is empty.";
    $("older").textContent = "Load older runs";
    $("older").disabled = !cursor;
    ready();
  } catch (error) {
    status.textContent = error.message;
    $("older").textContent = "Retry loading runs";
    $("older").disabled = false;
  }
}

function table(title, columns, rows) {
  const grid = element("table");
  grid.append(element("caption", title));
  const head = element("thead");
  const header = element("tr");
  for (const column of columns) {
    const cell = element("th", column);
    cell.scope = "col";
    header.append(cell);
  }
  head.append(header);
  grid.append(head);
  const body = element("tbody");
  for (const [name, ...values] of rows) {
    const row = element("tr");
    const heading = element("th", name);
    heading.scope = "row";
    row.append(heading, ...values.map(value => element("td", display(value))));
    body.append(row);
  }
  grid.append(body);
  const wrapper = element("div");
  wrapper.className = "table-scroll";
  wrapper.append(grid);
  return wrapper;
}

function count(metric) {
  return metric ? `${metric.numerator} / ${metric.denominator}` : "UNKNOWN";
}

function provenance(run) {
  const section = element("details");
  section.append(element("summary", `${run.configuration.scenario_id} · ${run.run_id} provenance`));
  section.append(element("pre", JSON.stringify({
    pinned: run.configuration,
    recorded: run.report?.config,
    artifacts: run.artifacts,
  }, null, 2)));
  return section;
}

function render(data) {
  const {left, right} = data;
  const root = $("comparison");
  const links = element("nav");
  links.className = "controls";
  links.setAttribute("aria-label", "Compared reports");
  for (const [title, run] of [["Open baseline report", left], ["Open current report", right]]) {
    const link = element("a", title);
    link.href = `/report.html?run=${encodeURIComponent(run.run_id)}`;
    links.append(link);
  }
  root.append(links);
  for (const warning of data.warnings) {
    const text = element("p", warning);
    text.className = "warning";
    root.append(text);
  }
  const sides = ["Baseline", "Current"];
  const a = left.report, b = right.report;
  const rightSlots = slots(b);
  root.append(table("Results", ["Result", ...sides], [
    ["Lifecycle", left.status, right.status],
    ["Lifecycle reason", left.failure_reason ?? "—", right.failure_reason ?? "—"],
    ["Quality", a?.weighted_quality, b?.weighted_quality],
    ["Safety", a?.safety, b?.safety],
    ["Independent outcome", a?.outcome?.category, b?.outcome?.category],
    ["Release decision", a?.release_decision, b?.release_decision],
    ["Known judgments", `${left.judge_coverage.known_dimensions} / 5`, `${right.judge_coverage.known_dimensions} / 5`],
    ...slots(a).map((judge, index) => [
      label(judge.dimension), `${judge.status} · ${display(judge.score)}`,
      `${rightSlots[index].status} · ${display(rightSlots[index].score)}`,
    ]),
  ]));
  root.append(element("p", `Quality change (current − baseline): ${display(data.quality_delta)}`));
  if (data.configuration_differences.length) {
    root.append(table("Configuration differences", ["Setting", ...sides],
      data.configuration_differences.map(item => [label(item.field), item.left, item.right])));
  }
  const metrics = Object.entries(data.metrics);
  if (metrics.length) {
    root.append(table("Observed metrics", ["Metric", ...sides, "Rate change (percentage points)"],
      metrics.map(([key, metric]) => [
        label(key), count(metric.left), count(metric.right),
        metric.rate_delta === null ? "UNKNOWN" : (metric.rate_delta * 100).toFixed(2),
      ])));
  }
  root.append(provenance(left), provenance(right));
}

async function compare() {
  const left = $("left").value, right = $("right").value;
  if (!left || !right || left === right) return;
  controller?.abort();
  const request = new AbortController();
  controller = request;
  $("comparison").replaceChildren();
  const status = $("compare-status");
  status.textContent = "Comparing runs…";
  try {
    const params = new URLSearchParams({left, right});
    const data = await getJSON(`/api/compare?${params}`, request.signal);
    if (controller !== request) return;
    if (data.schema_version !== "1") throw new Error("Unsupported comparison response.");
    checkDetail(data.left, left);
    checkDetail(data.right, right);
    render(data);
    history.replaceState(null, "", `/history.html?${params}`);
    status.textContent = "Comparison loaded.";
  } catch (error) {
    if (controller === request) {
      $("comparison").replaceChildren();
      status.textContent = error.message;
    }
  }
}

for (const id of ["left", "right"]) {
  const select = $(id);
  const value = initial.get(id) ?? "";
  options(select, /^run-[a-f0-9]{32}$/.test(value) ? value : "");
  select.addEventListener("change", () => {
    controller?.abort();
    controller = undefined;
    $("comparison").replaceChildren();
    $("compare-status").textContent = "";
    ready();
  });
}
$("older").addEventListener("click", loadRuns);
$("compare").addEventListener("submit", event => { event.preventDefault(); compare(); });
ready();
loadRuns();
compare();
