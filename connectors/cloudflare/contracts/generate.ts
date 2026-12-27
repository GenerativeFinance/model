/**
 * Write JSON Schemas for every tool, for results, and the tool manifest: `node contracts/generate.ts [--check]`.
 * JSON Schema cannot say everything: real calendar times, the 24 hour limit and rules between fields are checked only at run time.
 */
import { mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { z } from "zod";
import { answerSchema, DeploymentEvidence, digest, FailureResult, InventoryCoverage, SourceRevision, TOOL_NAMES, TOOLS } from "./v1/index.ts";
import type { Json } from "./v1/index.ts";
import { API_VERSION, OPERATIONS, REGISTRY_DIGEST } from "../registry/registry.ts";

const root = new URL("v1/generated/", import.meta.url);
const print = (value: unknown) => `${JSON.stringify(value, null, 1)}\n`;
const schema = (type: z.ZodType) => z.toJSONSchema(type, { io: "input", target: "draft-2020-12" });

const files = new Map<string, string>();
const manifest: Json[] = [];
for (const name of TOOL_NAMES) {
  const { input, purpose, privileges, paged, mutates } = TOOLS[name];
  const [inputSchema, resultSchema] = [schema(input), schema(answerSchema(name))];
  files.set(`${name}.input.json`, print(inputSchema));
  files.set(`${name}.result.json`, print(resultSchema));
  manifest.push({
    name, purpose, privileges, paged, mutates, inputDigest: digest(plain(inputSchema)), resultDigest: digest(plain(resultSchema)),
  });
}
files.set("failure.json", print(schema(FailureResult)));
for (const [name, type] of Object.entries({ "source-revision": SourceRevision, "inventory-coverage": InventoryCoverage, "deployment-evidence": DeploymentEvidence })) {
  files.set(`${name}.json`, print(schema(type)));
}
files.set("manifest.json", print({ contract: "gefi.cloudflare.tools.v1", registry: REGISTRY_DIGEST, apiVersion: API_VERSION, tools: manifest }));
files.set(
  "operations.json",
  print([...OPERATIONS.values()].map(({ id, audience, family, privilege, method, path, permission, state, stateReason, paging, sdkMethod }) => ({
    id, audience, family, privilege, method, path, permission, state, stateReason, paging, sdkMethod,
    // What a person must find out before the operation can count as qualified, and how the mock covers it today.
    entitlementProbe: permission === null ? "find the permission first" : "one call in an approved isolated account",
    fixture: "tests/A/providers.test.ts",
  }))),
);
function plain(value: unknown): Json {
  return JSON.parse(JSON.stringify(value)) as Json;
}

const present = (() => { try { return readdirSync(root); } catch { return []; } })();
const stale = [
  ...[...files].filter(([name, text]) => !present.includes(name) || readFileSync(new URL(name, root), "utf8") !== text).map(([name]) => name),
  ...present.filter((name) => !files.has(name)),
];
if (process.argv.includes("--check")) {
  if (stale.length) {
    console.error(`out of date, run "npm run generate": ${stale.join(", ")}`);
    process.exitCode = 1;
  }
} else {
  mkdirSync(root, { recursive: true });
  for (const name of present) if (!files.has(name)) rmSync(new URL(name, root));
  for (const [name, text] of files) writeFileSync(new URL(name, root), text);
}
