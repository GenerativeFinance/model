import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { copyFileSync, cpSync, mkdtempSync, rmSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { advance, CRITERIA, ORDER } from '../../evaluation/phases.ts';
import { offlineReadiness } from '../../evaluation/readiness.ts';

const root = fileURLToPath(new URL('../../', import.meta.url));

test('compiled stdio discovers the same scoped tools and schemas outside the source checkout', (t) => {
  const stage = mkdtempSync(join(tmpdir(), 'cf-compiled-'));
  t.after(() => rmSync(stage, { recursive: true, force: true }));
  copyFileSync(join(root, 'package.json'), join(stage, 'package.json'));
  cpSync(join(root, 'contracts/v1/generated'), join(stage, 'contracts/v1/generated'), { recursive: true });
  symlinkSync(join(root, 'node_modules'), join(stage, 'node_modules'), 'dir');
  execFileSync(join(root, 'node_modules/.bin/tsc'), ['-p', 'tsconfig.build.json', '--outDir', join(stage, 'dist')], { cwd: root, timeout: 60_000 });

  const discover = (entry: string): { name: string }[] => {
    const input = [
      { jsonrpc: '2.0', id: 1, method: 'initialize', params: { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'rehearsal', version: '1' } } },
      { jsonrpc: '2.0', method: 'notifications/initialized' },
      { jsonrpc: '2.0', id: 2, method: 'tools/list', params: {} },
    ].map((row) => JSON.stringify(row)).join('\n') + '\n';
    const result = spawnSync(process.execPath, ['--no-warnings', entry], { input, encoding: 'utf8', env: {}, cwd: stage, timeout: 40_000 });
    assert.equal(result.status, 0, result.stderr);
    const listed = result.stdout.trim().split('\n').map((line) => JSON.parse(line)).find((message) => message.id === 2);
    return listed.result.tools;
  };
  const built = discover(join(stage, 'dist/mcp/offline.js'));
  assert.deepEqual(built, discover(join(root, 'mcp/offline.ts')));
  const names = new Set(built.map(({ name }) => name));
  for (const name of ['cf_list', 'cf_search', 'cf_metrics']) assert.ok(names.has(name), name);
  for (const name of ['cf_incident', 'cf_deploy', 'cf_apply', 'cf_rollback']) assert.ok(!names.has(name), name);
});

test('offline readiness separates measured and missing requirements in all five phases', () => {
  const phases = advance({ candidate: '1'.repeat(64), project: 'demo', environments: {}, criteria: CRITERIA, evaluators: [], now: '2026-01-08T12:00:00Z' }, []);
  const mock = { requirement: 'inventory', integration: 'mock', cases: 100, good: 100, source: 'fixture', producedBy: 'session-f' } as const;
  const source = { revision: '2'.repeat(40), tree: '3'.repeat(40) };
  const ready = offlineReadiness(phases, { read_only: [mock] }, source);
  assert.deepEqual(ready.source, source);
  assert.deepEqual(ready.phases.map((row) => row.gate), ORDER);
  assert.deepEqual(ready.phases.map((row) => row.predecessor), [null, ...ORDER.slice(0, -1)]);
  assert.ok(ready.phases.every((row) => !row.complete && row.review === 'none'));
  assert.equal(ready.authorizes, false);
  assert.equal(ready.ci, 'not_assessed');
  const { requirements } = ready.phases[0]!;
  const inventory = requirements.find(({ id }) => id === 'inventory')!;
  assert.deepEqual([inventory.offline_status, inventory.qualification_status, inventory.offline_measurements[0]?.cases], ['mock_only', 'not_run', 100]);
  const canary = requirements.find(({ id }) => id === 'read_only_canary')!;
  assert.deepEqual([canary.offline_status, canary.qualification_status, canary.offline_measurements], ['not_run', 'not_run', []]);
  assert.throws(() => offlineReadiness(phases, { read_only: [{ ...mock, integration: 'live' }] }), /live evidence/);
});
