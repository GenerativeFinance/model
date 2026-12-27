import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';

const root = join(import.meta.dirname, '..', '..');
const manifest = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8'));
const lock = readFileSync(join(root, 'pnpm-lock.yaml'), 'utf8');
const locked = Object.fromEntries([...lock.matchAll(/^ {6}(\S+):\n {8}specifier: (\S+)\n {8}version: (\S+)$/gm)].map(([, name, specifier, version]) => [name, { specifier, version }]));
const packages = [...lock.matchAll(/^ {2}(\S+@\S+):\n {4}resolution: \{integrity: (sha512-\S+)\}$/gm)].map(([, id]) => id);

test('manifest and lock file name the same exact versions', () => {
  const wanted = Object.fromEntries(Object.entries(manifest.dependencies).map(([name, version]) => [name, { specifier: version, version }]));
  assert.deepEqual(locked, wanted);
});

test('every locked package has an integrity value and none is left over', () => {
  assert.deepEqual(packages.toSorted(), Object.entries(manifest.dependencies).map(([name, version]) => `${name}@${version}`).toSorted());
});

test('the decimal package is at least 2.2', () => {
  const [major, minor] = manifest.dependencies['invented-decimal'].split('.').map(Number);
  assert.ok(major === 2 && minor >= 2, manifest.dependencies['invented-decimal']);
});

test('no other dependency moved and no script was added', () => {
  assert.equal(manifest.dependencies['invented-dates'], '4.0.3');
  assert.deepEqual(Object.keys(manifest).toSorted(), ['dependencies', 'name', 'private']);
});
