import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { SimulatedProvider } from '../../simulator/provider.ts';
import { transcript } from './contract-drill.ts';

test('the kept transcript for issue 59 is what the code answers today, and one invalid request reaches the provider', async () => {
  const now: any = await transcript();
  assert.deepEqual(now, JSON.parse(readFileSync(new URL('../../notes/F/evidence/59.json', import.meta.url), 'utf8')));
  assert.equal(now.rows.length, 18);
  for (const row of now.rows) assert.deepEqual([row.same_after_json, row.unknown_field, row.missing_field], [true, 'refused', 'refused'], row.tool);
  const reached = now.controls.filter((line: any) => line.provider_calls > 0).map((line: any) => line.control);
  // The altered token is a finding for Session A, see 59.md: the token of a list that is cut here is opened after the read.
  assert.deepEqual(reached, ['valid request, for comparison', 'page token, altered', 'one approved change', 'provider answers malformed', 'provider answers wrong_type', 'provider answers missing_result']);
  for (const line of now.controls.slice(-3)) assert.match(line.answer, /^(unavailable|failed|unknown)\//, line.control);
});

test('the simulator refuses a fault or an operation that it does not know', () => {
  for (const fault of [{ kind: 'oversize', operation: '*' }, { kind: 'timeout', operation: 'workers.nothing' }]) {
    assert.throws(() => new SimulatedProvider({ name: 'x', seed: 1, faults: [fault as never] }), /the simulator has no/);
  }
});
