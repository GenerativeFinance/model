import assert from "node:assert/strict";
import { test } from "node:test";
import { cacheKey } from "./subject.ts";

test("the same report has one key", () => {
  assert.equal(cacheKey("a", "r"), cacheKey("a", "r"));
});

test("two tenants never share a key", () => {
  assert.notEqual(cacheKey("a:b", "c"), cacheKey("a", "b:c"));
});
