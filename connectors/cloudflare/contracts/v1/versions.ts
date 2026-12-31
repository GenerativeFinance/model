/**
 * Which stored documents this version reads, and what changed between two versions of the tools. A host calls these before
 * it upgrades, instead of finding out from a refused call.
 */

/** Every document with a `contract` field that Session A defines, and the versions that are still read. */
export const READS: Readonly<Record<string, readonly number[]>> = {
  "gefi.cloudflare.tools": [1],
  "gefi.cloudflare.result": [1],
  "gefi.cloudflare.plan": [1, 2],
  "gefi.cloudflare.canary": [1],
  "gefi.cloudflare.canary-evidence": [1],
  "gefi.cloudflare.operations": [1],
  "gefi.cloudflare.catalogue": [1],
  "gefi.cloudflare.source-revision": [1],
  "gefi.cloudflare.inventory-coverage": [1],
  "gefi.cloudflare.deployment-evidence": [1],
};
export type Readable = "read" | "newer" | "retired" | "unknown";

/** Looks at the name only. A document that is `read` still has to pass its schema. */
export function readable(document: unknown): Readable {
  const contract = typeof document === "object" && document !== null ? (document as { contract?: unknown }).contract : undefined;
  const match = typeof contract === "string" ? /^(gefi\.cloudflare\.[a-z-]{1,64})\.v([1-9][0-9]{0,3})$/.exec(contract) : null;
  const versions = match && Object.hasOwn(READS, match[1]!) ? READS[match[1]!]! : null;
  if (!match || !versions) return "unknown";
  const version = Number(match[2]);
  return versions.includes(version) ? "read" : version > Math.max(...versions) ? "newer" : "retired";
}

/** `contracts/v1/generated/manifest.json`, as far as it is compared. */
export interface ToolManifest {
  readonly contract: string;
  readonly registry: string;
  readonly apiVersion: string;
  readonly tools: readonly {
    readonly name: string; readonly privileges: readonly string[]; readonly mutates: boolean; readonly paged?: boolean;
    readonly inputDigest: string; readonly resultDigest: string;
  }[];
}
export interface ManifestChange {
  readonly tool: string | null;
  readonly change: "contract" | "registry" | "api_version" | "added" | "removed" | "input" | "result" | "privileges" | "mutates" | "paged";
  /** A caller of the older version may fail or be allowed something else. The others need a look, or nothing. */
  readonly breaks: boolean;
}
/**
 * A digest cannot say whether a schema became wider or narrower, so every changed input or result counts as breaking.
 * A tool that may do more than before counts as breaking too: its approvals were made for less.
 */
export function compareManifests(before: ToolManifest, after: ToolManifest): ManifestChange[] {
  const found: ManifestChange[] = [];
  const add = (tool: string | null, change: ManifestChange["change"], breaks: boolean) => found.push({ tool, change, breaks });
  if (before.contract !== after.contract) add(null, "contract", true);
  if (before.apiVersion !== after.apiVersion) add(null, "api_version", false);
  if (before.registry !== after.registry) add(null, "registry", false);
  const now = new Map(after.tools.map((tool) => [tool.name, tool]));
  for (const tool of before.tools) {
    const next = now.get(tool.name);
    now.delete(tool.name);
    if (!next) {
      add(tool.name, "removed", true);
      continue;
    }
    if (tool.inputDigest !== next.inputDigest) add(tool.name, "input", true);
    if (tool.resultDigest !== next.resultDigest) add(tool.name, "result", true);
    if ([...tool.privileges].sort().join() !== [...next.privileges].sort().join()) add(tool.name, "privileges", true);
    if (tool.mutates !== next.mutates) add(tool.name, "mutates", true);
    if (tool.paged !== next.paged) add(tool.name, "paged", true);
  }
  for (const name of now.keys()) add(name, "added", false);
  return found;
}
