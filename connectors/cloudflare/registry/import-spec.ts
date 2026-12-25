/**
 * Write the reviewed snapshot from a local clone of github.com/cloudflare/api-schemas. Makes no network request.
 *
 *   node registry/import-spec.ts <clone> <review date>
 */
import { execFileSync } from "node:child_process";
import { writeFileSync } from "node:fs";
import { SpecReader } from "./spec.ts";

const [clone, reviewedOn] = process.argv.slice(2);
if (!clone || !/^\d{4}-\d{2}-\d{2}$/.test(reviewedOn ?? "")) throw new Error("usage: import-spec.ts <clone> <YYYY-MM-DD>");
const git = (...args: string[]) => execFileSync("git", ["-C", clone, ...args], { maxBuffer: 256 * 1024 * 1024 });
const commit = git("rev-parse", "HEAD").toString().trim();
const blob = git("rev-parse", `${commit}:openapi.json`).toString().trim();
const { snapshot, missing } = new SpecReader(JSON.parse(git("cat-file", "blob", blob).toString("utf8"))).snapshot({
  repository: "https://github.com/cloudflare/api-schemas",
  commit,
  blob,
  reviewedOn: String(reviewedOn),
});
if (missing.length) throw new Error(`not in the schema: ${missing.join(", ")}`);
const operations = snapshot.operations.map((operation) => `    ${JSON.stringify(operation)}`).join(",\n");
const head = JSON.stringify({ contract: snapshot.contract, source: snapshot.source }, null, 2).replace(/\n\}$/, "");
writeFileSync(new URL("operations/snapshot.v1.json", import.meta.url), `${head},\n  "operations": [\n${operations}\n  ]\n}\n`);
console.log(`${snapshot.operations.length} operations from ${commit}`);
