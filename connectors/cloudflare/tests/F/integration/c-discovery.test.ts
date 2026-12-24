/** Session C's real scan over the simulated provider, through the smallest possible HTTP adapter. Skipped while C is absent. */

import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { test } from 'node:test';
import { drift } from '../../../evaluation/drift.ts';
import { simulatedScan } from '../../../mcp/handlers.ts';
import { SCENARIOS } from '../../../simulator/fixtures.ts';
import type { Scenario } from '../../../simulator/provider.ts';
import { ACCOUNT, CANARY, fakeId, INJECTION, ZONE } from '../../../simulator/world.ts';

const root = new URL('../../../', import.meta.url);
const options = { skip: existsSync(new URL('inventory/scan.ts', root)) ? false : 'Session C is not in this checkout' };
const pathOf = (path: string): string => path.replace(/^A(?=\/|$)/, '/accounts/{account_id}').replace(/^Z(?=\/|$)/, '/zones/{zone_id}');
/** Issue #60 calls these permissions unconfirmed. C writes the word, the register has null. */
const permissionOf = (label: string): string | null => (label === 'unconfirmed' ? null : label);
const scan = (scenario: Scenario = SCENARIOS['healthy']!, revoked = false): Promise<any> => simulatedScan({ project: 'demo-a', profile: 'demo-dev', env: 'dev', side: 'a' }, scenario, revoked);

test('C: its operations are those of issue #60', options, async () => {
  const { OPERATIONS } = await import('../../../inventory/operations.ts');
  const rows = Object.values(OPERATIONS).filter((row) => /^[AZ/]/.test(row.path)).map((row) => ({ ...row, path: pathOf(row.path), permission: permissionOf(row.permission) }));
  const { unknown, permission } = drift(rows);
  assert.deepEqual({ unknown, permission }, { unknown: [], permission: [] });
});

test('C: a full scan finds the synthetic project and nothing of the other one', options, async () => {
  const { snapshot, provider } = await scan();
  assert.equal(snapshot.integration, 'mock');
  assert.deepEqual(provider.refusals, []);
  assert.deepEqual(provider.calls.filter((call: any) => call.status !== 200).map((call: any) => [call.operation, call.status]), []);
  assert.equal(provider.effects.length, 0);
  const kinds = new Set(snapshot.nodes.map((node: any) => node.kind));
  for (const kind of ['worker', 'pages_project', 'd1_database', 'r2_bucket', 'kv_namespace', 'queue', 'dns_record', 'route', 'build', 'version', 'deployment', 'security_policy'] as const) assert.ok(kinds.has(kind), kind);
  const names = new Map(snapshot.nodes.map((node: any) => [node.ref, `${node.kind}:${node.label}`]));
  const edges = snapshot.edges.map((edge: any) => `${names.get(edge.from)} ${edge.kind} ${names.get(edge.to)}`);
  assert.ok(edges.some((edge: string) => edge.startsWith('queue_consumer:') && edge.includes(' consumes queue:queue-a')), edges.join('\n'));
  const text = JSON.stringify(snapshot);
  for (const secret of [CANARY, INJECTION, ACCOUNT.a, ACCOUNT.b, ZONE.a, ZONE.b, fakeId('a:queue'), 'person@example.org']) assert.ok(!text.includes(secret), secret);
});

test('C: a fault becomes a named gap and never a claim that nothing exists', options, async (t) => {
  for (const kind of ['rate_limited', 'server_error', 'connection_reset', 'missing_result'] as const) {
    await t.test(kind, async () => {
      const { snapshot } = await scan({ name: kind, seed: 1, faults: [{ kind, operation: 'state.get.queues', times: 9 }] });
      const cells = snapshot.cells.filter((cell: any) => cell.kind === 'queue');
      assert.ok(cells.length > 0 && cells.every((cell: any) => cell.state !== 'complete'), JSON.stringify(cells));
      assert.ok(snapshot.gaps.some((gap: any) => gap.kind === 'queue'));
      assert.ok(!snapshot.nodes.some((node: any) => node.kind === 'queue'));
    });
  }
  await t.test('a repeated cursor ends', async () => {
    const { snapshot } = await scan({ name: 'loop', seed: 1, faults: [{ kind: 'cursor_loop', operation: 'state.get.r2', times: 99 }] });
    assert.ok(snapshot.cells.filter((cell: any) => cell.kind === 'r2_bucket').every((cell: any) => cell.state !== 'complete'));
  });
  await t.test('a revoked profile reads nothing', async () => { await assert.rejects(scan(undefined, true)); });
});

test('C: ten thousand Workers are complete or say why not', options, async () => {
  const { snapshot, asked } = await scan(SCENARIOS['large_inventory']);
  const found = snapshot.nodes.filter((node: any) => node.kind === 'worker').length;
  const complete = snapshot.cells.filter((cell: any) => cell.kind === 'worker').every((cell: any) => cell.state === 'complete');
  assert.ok(complete ? found === 10_001 : snapshot.gaps.length > 0, `${found} of 10001, ${asked.length} calls`);
});
