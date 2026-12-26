import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import test from 'node:test';

const root = join(import.meta.dirname, '..', '..');
const pages = ['README.md', 'docs/rounding.md'];

test('every relative link leads to a file', () => {
  const broken = pages.flatMap((page) => [...readFileSync(join(root, page), 'utf8').matchAll(/\]\(([^)#]+)\)/g)]
    .map((link) => link[1]).filter((target) => !/^[a-z]+:/.test(target) && !existsSync(join(root, dirname(page), target))));
  assert.deepEqual(broken, []);
});

test('the rounding rule is described as the code is meant to work', () => {
  const text = readFileSync(join(root, 'docs/rounding.md'), 'utf8');
  assert.match(text, /halves to the even neighbour/);
  assert.doesNotMatch(text, /halves up/);
});
