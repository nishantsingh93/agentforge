import {test} from 'node:test';
import assert from 'node:assert/strict';
import {selectionError, requestBody, LaunchAttempt} from './model.mjs';
const options = {schema_version:'1', adapters:[{id:'demo-patcher',available:true}], modes:['offline'], models:[{provider_id:'offline',model_id:'offline',available:true}], rubrics:[{id:'production_patch_v1',available:true}]};
const scenarios = [{id:'F01',runnable_adapters:['demo-patcher']},{id:'F05',runnable_adapters:[]}];
const selection = {ids:['F01'],adapter:'demo-patcher',mode:'offline',provider:'offline',model:'offline',rubric:'production_patch_v1'};
test('valid selection serializes to API v1 request', () => {
  assert.equal(selectionError(scenarios, options, selection),'');
  assert.deepEqual(requestBody(selection,'key-1'), {schema_version:'1',scenario_ids:['F01'],agent_adapter_id:'demo-patcher',judge:{schema_version:'1',provider_id:'offline',model_id:'offline',rubric_id:'production_patch_v1'},mode:'offline',idempotency_key:'key-1'});
});
test('rejects unavailable, unknown, duplicate and empty scenarios and incompatible config', () => {
  for (const change of [{ids:[]},{ids:['F05']},{ids:['F99']},{ids:['F01','F01']},{adapter:'unknown'},{mode:'live'},{provider:'openai'},{rubric:'unknown'}]) assert.notEqual(selectionError(scenarios, options, {...selection,...change}),'');
  assert.notEqual(selectionError(scenarios, {...options,adapters:[{id:'demo-patcher',available:false}]}, selection),'');
});
test('uncertain submission retains identical request across retries and reloads', () => {
  const memory = new Map();
  const storage = {getItem:k=>memory.get(k),setItem:(k,v)=>memory.set(k,v),removeItem:k=>memory.delete(k)};
  const attempt = new LaunchAttempt(storage), first = attempt.prepare(selection);
  assert.deepEqual(attempt.prepare({...selection,ids:['F05']}),first);
  const restored = new LaunchAttempt(storage); assert.deepEqual(restored.restore(),first);
  assert.deepEqual(restored.prepare(selection), first);
  restored.clear(); assert.notEqual(restored.prepare(selection).idempotency_key,first.idempotency_key);
});
test('storage failure prevents preparing a submission', () => {
  const attempt = new LaunchAttempt({setItem:()=>{throw new Error('blocked');}});
  assert.throws(()=>attempt.prepare(selection)); assert.equal(attempt.pending,null);
});
