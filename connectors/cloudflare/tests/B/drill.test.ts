/** The transcript that a reviewer gets is what this code does now, and it can be repeated. integration: mock */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { drill, kept, TOPICS, TRANSCRIPT } from "./drill.ts";

test("every failure control of the evidence does what it says, twice, and the kept transcript is current", async () => {
  const made = await drill();
  assert.deepEqual(made.lines.filter((l) => l.got !== l.expected).map((l) => [l.tried, l.expected, l.got]), []);
  assert.ok(made.repeated, "two runs from a clean state agree");
  assert.deepEqual([...new Set(made.lines.map((l) => l.topic))].sort(), [...TOPICS].sort());
  // What is denied before it runs contacts nobody who could change something.
  for (const l of made.lines) if (/^(?:denied|refused)/.test(l.got)) assert.equal(l.provider.executed, 0, l.tried);
  assert.equal(readFileSync(TRANSCRIPT, "utf8"), kept(made), "run `node tests/B/drill.ts --write` after a change that is meant");
});
