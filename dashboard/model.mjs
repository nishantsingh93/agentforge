export function compatible(model, mode) {
  return mode === 'offline'
    ? model.provider_id === 'offline' && model.model_id === 'offline'
    : mode === 'live' && model.provider_id !== 'offline' && model.model_id !== 'offline';
}

export function selectionError(scenarios, options, selection) {
  if (!options || options.schema_version !== '1') return 'Load supported configuration first.';
  const adapter = options.adapters.find(x => x.id === selection.adapter);
  if (!adapter?.available) return 'Choose an available agent adapter.';
  if (!options.modes.includes(selection.mode)) return 'Choose a supported execution mode.';
  const model = options.models.find(x => x.provider_id === selection.provider && x.model_id === selection.model);
  if (!model?.available || !compatible(model, selection.mode)) return 'Choose an available provider and model for this mode.';
  if (!options.rubrics.some(x => x.id === selection.rubric && x.available)) return 'Choose an available rubric.';
  if (!selection.ids.length) return 'Select at least one available scenario.';
  if (new Set(selection.ids).size !== selection.ids.length) return 'Duplicate scenario selection.';
  if (selection.ids.some(id => !scenarios.some(x => x.id === id && x.runnable_adapters.includes(selection.adapter)))) {
    return 'A selected scenario is unavailable for this adapter. Refresh availability.';
  }
  return '';
}

export function requestBody(selection, key) {
  return {schema_version: '1', scenario_ids: [...selection.ids], agent_adapter_id: selection.adapter,
    judge: {schema_version: '1', provider_id: selection.provider, model_id: selection.model, rubric_id: selection.rubric},
    mode: selection.mode, idempotency_key: key};
}

// Keep the exact request after an uncertain response, including across page reloads.
export class LaunchAttempt {
  constructor(storage) { this.storage = storage; this.pending = null; }
  restore() {
    const raw = this.storage.getItem('agentforge-launch');
    if (raw) this.pending = JSON.parse(raw);
    return this.pending;
  }
  prepare(selection) {
    if (!this.pending) {
      const body = requestBody(selection, crypto.randomUUID());
      this.storage.setItem('agentforge-launch', JSON.stringify(body));
      this.pending = body;
    }
    return this.pending;
  }
  clear() { this.storage.removeItem('agentforge-launch'); this.pending = null; }
}
