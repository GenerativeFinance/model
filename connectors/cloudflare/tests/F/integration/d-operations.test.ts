/**
 * Session D's change catalogue against the operation tables of issue #60 and Session A. Skipped while D is absent.
 * D has its own provider model and does not send HTTP, so its release engine cannot run over the simulator yet.
 */

import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { test } from 'node:test';
import { drift } from '../../../evaluation/drift.ts';
import { OPERATIONS } from '../../../simulator/operations.ts';

const root = new URL('../../../', import.meta.url);
const has = (path: string): boolean => existsSync(new URL(path, root));
const expand = (operation: string): { method: string; path: string } => {
  const [method = '', path = ''] = operation.split(' ');
  return { method, path: path.replace(/^A(?=\/)/, '/accounts/{account_id}').replace(/^Z(?=\/)/, '/zones/{zone_id}') };
};

test('D: every change names an operation of issue #60, with its confirmed state', { skip: has('plans/catalogue.ts') ? false : 'Session D is not in this checkout' }, async () => {
  const { CATALOGUE, capabilityFor } = await import('../../../plans/catalogue.ts');
  const rows = CATALOGUE.map((entry) => {
    const place = expand(entry.operation);
    const known = OPERATIONS.filter((row) => row.method === place.method && row.path === place.path);
    const confirmed = known.some((row) => row.permission !== null);
    assert.equal(entry.status, confirmed ? 'supported' : 'unconfirmed', entry.operation);
    return { ...place, permission: known.at(-1)?.permission ?? null };
  });
  assert.deepEqual(drift(rows).unknown, []);
  for (const entry of CATALOGUE) for (const environment of ['staging', 'prod'] as const) assert.notEqual(capabilityFor(entry, environment), 'D', `${entry.kind}.${entry.action}`);
  assert.ok(CATALOGUE.filter((entry) => entry.operation.startsWith('DELETE')).every((entry) => capabilityFor(entry, 'dev') === 'X'));
});

test('D: its capabilities are not weaker than the privileges of Session A', { skip: has('plans/catalogue.ts') && has('registry/registry.ts') ? false : 'Sessions A and D are not both in this checkout' }, async () => {
  const [{ CATALOGUE, capabilityFor }, core] = await Promise.all([import('../../../plans/catalogue.ts'), import('../../../index.ts')]);
  const weaker = CATALOGUE.filter((entry) => {
    const { method, path } = expand(entry.operation);
    const rows = [...core.OPERATIONS.values()].filter((row) => row.method === method && row.path === path && row.mutates);
    assert.equal(rows.length, 1, entry.operation);
    return !core.covers(capabilityFor(entry, 'dev'), rows[0]!.privilege);
  }).map((entry) => `${entry.kind}.${entry.action}`);
  assert.deepEqual(weaker, []);
  // Open finding: these kinds have no name in Session A's contract, so `cf_plan` cannot point at them.
  const kinds = new Set<string>(core.KINDS);
  assert.deepEqual([...new Set(CATALOGUE.map((entry) => entry.kind))].filter((kind) => !kinds.has(kind)).sort(), ['queue_consumer', 'ruleset', 'worker_secret', 'zone_setting']);
});
