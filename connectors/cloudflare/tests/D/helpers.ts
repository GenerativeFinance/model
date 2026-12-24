import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { Refusal } from "../../plans/core.ts";

export const fixture = (name: string): any => JSON.parse(readFileSync(new URL(`fixtures/${name}`, import.meta.url), "utf8"));
export const copy = <T>(value: T): any => JSON.parse(JSON.stringify(value));

export function refuses(code: string, action: () => unknown): void {
  assert.throws(action, (error: unknown) => {
    assert.ok(error instanceof Refusal, `expected a refusal, got ${String(error)}`);
    assert.equal(error.code, code);
    return true;
  });
}
