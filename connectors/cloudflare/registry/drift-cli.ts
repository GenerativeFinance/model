/** Compare the reviewed snapshot with a newer local clone: `node registry/drift-cli.ts <clone>`. Exit 1 on a block. */
import { execFileSync } from "node:child_process";
import snapshot from "./operations/snapshot.v1.json" with { type: "json" };
import { findDrift, quarantined } from "./drift.ts";
import { SpecReader } from "./spec.ts";
import type { Snapshot } from "./spec.ts";

const clone = process.argv[2];
if (!clone) throw new Error("usage: drift-cli.ts <clone>");
const git = (...args: string[]) => execFileSync("git", ["-C", clone, ...args], { maxBuffer: 256 * 1024 * 1024 });
const commit = git("rev-parse", "HEAD").toString().trim();
const document: unknown = JSON.parse(git("cat-file", "blob", `${commit}:openapi.json`).toString("utf8"));
const now = new SpecReader(document).snapshot({ ...snapshot.source, commit }).snapshot;
const drift = findDrift(snapshot as Snapshot, now);
console.log(JSON.stringify({ reviewed: snapshot.source.commit, compared: commit, drift }, null, 2));
process.exitCode = quarantined(drift).size ? 1 : 0;
