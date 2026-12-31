/** Compare with a local OpenAPI revision. Exit 1 when drift blocks a reviewed operation. */
import { execFileSync } from "node:child_process";
import snapshot from "./operations/snapshot.v1.json" with { type: "json" };
import { findDrift, quarantined } from "./drift.ts";
import { proposalSnapshot } from "./proposals.ts";
import { SpecReader } from "./spec.ts";
import type { Snapshot } from "./spec.ts";

const [, , clone, revision = "HEAD"] = process.argv;
if (!clone) throw new Error("usage: drift-cli.ts <clone> [revision]");
const git = (...args: string[]) => execFileSync("git", ["-C", clone, ...args], { maxBuffer: 256 * 1024 * 1024 });
const commit = git("rev-parse", "--verify", "--end-of-options", `${revision}^{commit}`).toString().trim();
const blob = git("rev-parse", "--verify", `${commit}:openapi.json`).toString().trim();
const document: unknown = JSON.parse(git("cat-file", "blob", blob).toString("utf8"));
const reader = new SpecReader(document);
const now = reader.snapshot({ ...snapshot.source, commit, blob }).snapshot;
const drift = findDrift(snapshot as Snapshot, now);
// A proposal blocks nothing. Its reviewer has to know what changed, above all a permission that is now published.
const prepared = findDrift(proposalSnapshot, {
  ...proposalSnapshot, operations: proposalSnapshot.operations.flatMap(({ id, method, path }) => reader.operation(id, method, path) ?? []),
});
console.log(JSON.stringify({
  reviewed: snapshot.source.commit, reviewedBlob: snapshot.source.blob, compared: commit, comparedBlob: blob, drift, proposals: prepared,
}, null, 2));
process.exitCode = quarantined(drift).size ? 1 : 0;
