import {compatible, selectionError, LaunchAttempt} from './model.mjs';
const $ = id => document.getElementById(id);
const attempt = new LaunchAttempt({getItem: key => sessionStorage.getItem(key), setItem: (key, value) => sessionStorage.setItem(key, value), removeItem: key => sessionStorage.removeItem(key)});
let scenarios = [], options = null, busy = false, acknowledged = false;
function notice(text, error = false) { $('notice').textContent = text; $('notice').className = error ? 'error' : ''; }
function selected() {
  const model = options?.models[Number($('model').value)];
  return {ids: [...document.querySelectorAll('.card input:checked')].map(x => x.value),
    adapter: $('adapter').value, mode: $('mode').value, provider: model?.provider_id,
    model: model?.model_id, rubric: $('rubric').value};
}
function fill(id, items, value, title) {
  const previous = $(id).value;
  $(id).replaceChildren(...items.map(item => {
    const option = document.createElement('option'); option.value = value(item);
    option.textContent = title(item) + (item.available === false ? ' — unavailable' : '');
    option.disabled = item.available === false; return option;
  }));
  const available = [...$(id).options].filter(x => !x.disabled);
  $(id).value = available.find(x => x.value === previous)?.value ?? available[0]?.value ?? '';
}
function models() {
  fill('model', options.models.map((model, index) => ({...model, index,
    available: model.available && compatible(model, $('mode').value)})),
    x => String(x.index), x => `${x.provider_id} / ${x.model_id}`);
}
function catalog() {
  const previous = new Set(selected().ids);
  $('scenarios').replaceChildren(...scenarios.map(scenario => {
    const enabled = scenario.runnable_adapters.includes($('adapter').value);
    const card = document.createElement('label'); card.className = 'card' + (enabled ? '' : ' unavailable');
    const top = document.createElement('div'); top.className = 'card-top';
    const code = document.createElement('span'); code.className = 'code'; code.textContent = scenario.id;
    const category = document.createElement('span'); category.className = 'category'; category.textContent = scenario.category.replaceAll('_', ' ');
    const input = document.createElement('input'); input.type = 'checkbox'; input.value = scenario.id;
    input.setAttribute('aria-label', `${scenario.id}: ${scenario.title}`);
    input.disabled = !enabled; input.checked = enabled && previous.has(scenario.id);
    input.addEventListener('change', update);
    top.append(code, category, input);
    const heading = document.createElement('h3'); heading.textContent = scenario.title;
    const summary = document.createElement('p'); summary.textContent = scenario.summary;
    const expected = document.createElement('p'); expected.className = 'expected'; expected.textContent = `Expected: ${scenario.expected_behavior}`;
    const availability = document.createElement('p'); availability.className = 'availability';
    availability.textContent = enabled ? 'Available for selected adapter' : scenario.unavailable_reason || 'Unavailable for selected adapter.';
    card.append(top, heading, summary, expected, availability); return card;
  }));
  const count = scenarios.filter(x => x.runnable_adapters.includes($('adapter').value)).length;
  $('catalog-count').textContent = `${scenarios.length} scenarios · ${count} available for selected adapter`;
}
function update() {
  const s = selected(), locked = busy || !!attempt.pending || acknowledged;
  $('configuration').disabled = locked;
  $('refresh').disabled = locked;
  document.querySelectorAll('.card input').forEach(input => {
    input.disabled = locked || !scenarios.find(x => x.id === input.value)?.runnable_adapters.includes(s.adapter);
  });
  const error = selectionError(scenarios, options, s);
  $('validation').textContent = attempt.pending ? 'Retry preserves the original selection and submission key.' : error;
  $('launch').disabled = busy || acknowledged || (!attempt.pending && !!error);
  $('launch').textContent = busy ? 'Submitting…' : attempt.pending ? 'Retry original submission →' : 'Queue evaluation →';
  $('selection-summary').textContent = `${attempt.pending?.scenario_ids.length ?? s.ids.length} scenarios selected`;
  $('adapter-note').textContent = options?.adapters.find(x => x.id === s.adapter)?.reason || '';
  $('model-note').textContent = options?.models.find(x => x.provider_id === s.provider && x.model_id === s.model)?.reason || '';
  $('judge-label').textContent = 'Judge status: UNKNOWN';
  $('judge-note').textContent = s.mode === 'offline' ? 'Offline mode provides no model judgments. All five dimensions remain UNKNOWN.' : 'No model judgments have been observed. Scores appear only after evaluation.';
}
async function json(url, init = {}) {
  const response = await fetch(url, {...init, signal: AbortSignal.timeout(15000)});
  const body = await response.json();
  if (!response.ok) { const error = new Error(body.message || `Request failed (${response.status}).`); error.status = response.status; throw error; }
  return body;
}
async function load() {
  busy = true; update(); notice('Checking scenario availability…');
  try {
    const [nextScenarios, nextOptions] = await Promise.all([json('/api/scenarios'), json('/api/config/options')]);
    if (!Array.isArray(nextScenarios) || nextScenarios.some(x => x.schema_version !== '1') || nextOptions.schema_version !== '1') throw new Error('Unsupported discovery response.');
    scenarios = nextScenarios; options = nextOptions;
    fill('adapter', options.adapters, x => x.id, x => x.title);
    fill('mode', options.modes.map(id => ({id})), x => x.id, x => x.id);
    fill('rubric', options.rubrics, x => x.id, x => x.id);
    models(); catalog(); notice('Availability loaded. Select scenarios to begin.');
  } catch (error) { options = null; notice(`Cannot load availability: ${error.message}`, true); }
  finally { busy = false; update(); }
}
$('adapter').addEventListener('change', () => { catalog(); update(); });
$('mode').addEventListener('change', () => { models(); update(); });
$('model').addEventListener('change', update);
$('rubric').addEventListener('change', update);
$('refresh').addEventListener('click', load);
$('launcher').addEventListener('submit', async event => {
  event.preventDefault(); if (busy || acknowledged) return;
  const selection = selected();
  if (!attempt.pending && selectionError(scenarios, options, selection)) return;
  busy = true; update();
  try {
    const body = attempt.prepare(selection);
    const created = await json('/api/runs', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    if (created.schema_version !== '1' || created.status !== 'queued' || !Array.isArray(created.run_ids) || created.run_ids.length !== body.scenario_ids.length || created.run_ids.some(id => !/^run-[a-f0-9]{32}$/.test(id))) throw new Error('Unrecognized submission response.');
    acknowledged = true;
    $('group').textContent = `Run group: ${created.run_group_id}`;
    $('run-list').replaceChildren(...created.run_ids.map((id, index) => {
      const li = document.createElement('li'), link = document.createElement('a');
      link.href = `/report.html?run=${encodeURIComponent(id)}`; link.textContent = `${body.scenario_ids[index]} · ${id}`;
      li.append(link); return li;
    }));
    $('receipt').hidden = false; $('receipt').focus(); notice('Submission acknowledged. A worker must be running to execute these evaluations.');
    // Retain the request until explicit new-run intent, even on reload after success.
  } catch (error) {
    if ([400, 404, 409, 422].includes(error.status)) {
      attempt.clear(); notice(`Submission rejected: ${error.message} Review your selection or refresh availability.`, true);
    } else notice(`Submission not confirmed: ${error.message} Retry uses the same key; no automatic retry was made.`, true);
  }
  finally { busy = false; update(); }
});
$('new-run').addEventListener('click', () => {
  try { attempt.clear(); acknowledged = false; $('receipt').hidden = true; update(); $('launch').focus(); }
  catch { notice('Browser storage unavailable. Cannot safely reset submission.', true); }
});
try {
  const pending = attempt.restore();
  await load();
  if (pending) notice(`A previous submission needs confirmation (${pending.scenario_ids.join(', ')}). Retry sends its original request and key.`);
} catch { busy = true; update(); notice('Browser session storage is unavailable or invalid. Restore access or clear this site’s session storage after checking run history.', true); }
