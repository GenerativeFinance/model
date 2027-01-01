/** Documentation is run: links, JSON, commands, the Python examples, the generated reference and the drill. */

import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const root = new URL('../../', import.meta.url);
const at = (path: string): URL => new URL(path, root);
const present = (...paths: string[]) => { const gone = paths.filter((p) => !existsSync(at(p))); return { skip: gone.length ? `not in this checkout: ${gone.join(', ')}` : false }; };
const pages = ['docs/reference', 'docs/runbooks', 'notes/F'].flatMap((folder) => readdirSync(at(folder)).filter((f) => f.endsWith('.md')).map((f) => `${folder}/${f}`));
const load = (path: string): Promise<any> => import(at(path).href);
const blocks = (text: string, language: string): string[] => [...text.matchAll(new RegExp(`^ *\`\`\`${language}\\n([\\s\\S]*?)^ *\`\`\``, 'gm'))].map((m) => m[1]!);

test('every local link leads to a file and a heading', () => {
  for (const page of pages) {
    const text = readFileSync(at(page), 'utf8');
    for (const [, target] of text.matchAll(/\]\(([^)]+)\)/g)) {
      if (target!.startsWith('https://')) continue;
      const [path, anchor] = target!.split('#');
      const url = path ? new URL(path, at(page)) : at(page);
      assert.ok(existsSync(url), `${page}: ${target}`);
      if (!anchor) continue;
      // GitHub makes the anchor from the heading: lower case, no punctuation, and a dash for each space.
      const headings = [...readFileSync(url, 'utf8').matchAll(/^#+ (.+)$/gm)].map((m) => m[1]!.toLowerCase().replace(/[^\p{L}\p{N} _-]/gu, '').replaceAll(' ', '-'));
      assert.ok(headings.includes(anchor), `${page}: ${target}`);
    }
  }
});

test('commands name files that exist, and no page holds an identifier or a token', () => {
  for (const page of pages) {
    const text = readFileSync(at(page), 'utf8');
    for (const command of blocks(text, 'bash')) {
      for (const [file] of command.matchAll(/\b(?:mcp|evaluation|docs|clients)\/[\w/.-]+/g)) assert.ok(existsSync(at(file)), `${page}: ${file}`);
    }
    // Provider ids have 32 hexadecimal digits. The digests in the examples have 64.
    assert.doesNotMatch(text, /\b[0-9a-f]{32}\b|Bearer |\bcfut_|\bgh[pousr]_/, page);
  }
});

test('the generated reference is up to date, and writing it again gives the same bytes', present('transport/invoke.ts', 'metrics/connector.ts'), async () => {
  const { reference } = await load('docs/reference/generate.ts');
  const text = await reference();
  assert.equal(text, readFileSync(at('docs/reference/tools.md'), 'utf8'), 'run node docs/reference/generate.ts');
  assert.equal(text, await reference());
  for (const json of blocks(text, 'json')) if (!json.includes('…')) JSON.parse(json);
});

test('the Python examples run as printed', present('transport/invoke.ts'), () => {
  const [local, direct] = blocks(readFileSync(at('docs/reference/setup.md'), 'utf8'), 'python');
  const run = (code: string) => spawnSync('python3', ['-c', code], { cwd: fileURLToPath(root), env: { PATH: process.env['PATH'] ?? '', PYTHONPATH: 'clients', PYTHONDONTWRITEBYTECODE: '1' }, encoding: 'utf8' });
  const first = run(local!);
  assert.equal(first.stdout, 'worker\n', first.stderr);
  const second = run(direct!);
  assert.equal(second.status, 0, second.stderr);
  const [discovery, answer, denied] = second.stdout.trim().split('\n');
  assert.match(discovery!, /^2025-11-25 \[.*'cf_list'/);
  assert.equal(answer, "ok ['worker']");
  assert.equal(denied, 'error resource_not_assigned');
});

test('the offline server refuses unknown options and any capability that changes something', present('transport/invoke.ts'), () => {
  for (const options of [
    ['--capabilities=D'], ['--scenario=none'], ['--scenario=constructor'], ['--token=x'],
    ['--capabilities'], ['--scenario='], ['--capabilities=R=S'], ['--capabilities=R', '--capabilities=R,S,P'],
  ]) {
    const { status, stdout } = spawnSync(process.execPath, ['--no-warnings', 'mcp/offline.ts', ...options], { cwd: fileURLToPath(root), env: {}, encoding: 'utf8', input: '' });
    assert.deepEqual([status, stdout], [2, ''], options.join(' '));
  }
});

test('every runbook is rehearsed, and nothing claims a second person', present('policy/gate.ts', 'release/certification/scenarios.ts'), async () => {
  const report = await (await load('docs/runbooks/drill.ts')).drill();
  assert.deepEqual(report.exercises.filter((e: any) => !e.passed), []);
  const written = pages.filter((p) => p.startsWith('docs/runbooks/') && !p.endsWith('README.md')).map((p) => p.slice(14, -3)).sort();
  assert.deepEqual(report.exercises.map((e: any) => e.runbook).sort(), written);
  assert.deepEqual([report.independent_operator, report.live_recovery, report.integration], ['not_run', 'not_run', 'mock']);
  for (const runbook of written) {
    const text = readFileSync(at(`docs/runbooks/${runbook}.md`), 'utf8');
    for (const part of ['**When:**', '**Who:**', '**Expected:**', '**Stop and escalate when:**', '**Escalate to:**']) assert.ok(text.includes(part), `${runbook}: ${part}`);
  }
});
