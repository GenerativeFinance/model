import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { SimulatedProvider } from '../../simulator/provider.ts';
import { transcript } from './contract-drill.ts';

test('the kept transcript for issue 59 is what the code answers today, and no other invalid request reaches the provider', async () => {
  const now: any = await transcript();
  const kept: any = JSON.parse(readFileSync(new URL('../../notes/F/evidence/59.json', import.meta.url), 'utf8'));
  // Finding of 59.md: the altered token costs one read. Pull request 128 refuses it earlier. Until that is merged, both are right.
  const altered = (from: any): any => from.controls.find((line: any) => line.control === 'page token, altered');
  assert.ok([0, 1].includes(altered(now).provider_calls));
  assert.equal(altered(now).answer, 'invalid/cursor_invalid');
  const rest = ({ digest: _, ...from }: any): any => ({ ...from, controls: from.controls.filter((line: any) => line.control !== 'page token, altered') });
  assert.deepEqual(rest(now), rest(kept));
  assert.equal(now.rows.length, 18);
  for (const row of now.rows) assert.deepEqual([row.same_after_json, row.unknown_field, row.missing_field], [true, 'refused', 'refused'], row.tool);
  const reached = now.controls.filter((line: any) => line.provider_calls > 0 && line !== altered(now)).map((line: any) => line.control);
  assert.deepEqual(reached, ['valid request, for comparison', 'one approved change', 'provider answers malformed', 'provider answers wrong_type', 'provider answers missing_result']);
  for (const line of now.controls.slice(-3)) assert.match(line.answer, /^(unavailable|failed|unknown)\//, line.control);
});

test('the simulator refuses a fault or an operation that it does not know', () => {
  for (const fault of [{ kind: 'oversize', operation: '*' }, { kind: 'timeout', operation: 'workers.nothing' }]) {
    assert.throws(() => new SimulatedProvider({ name: 'x', seed: 1, faults: [fault as never] }), /the simulator has no/);
  }
});
