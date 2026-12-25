/**
 * The parts of a product that its repository describes, beyond what a wrangler file can say.
 *
 * Each part and each link quotes text from one commit. When the text is gone, the part is reported as `unsupported`
 * and not drawn. Nothing here was observed: a state says how far the repository goes, never whether anything runs.
 */
import { compareText, digestOf, sha256 } from "../canonical.ts";
import { InventoryError } from "../errors.ts";
import type { Snapshot } from "../snapshot.ts";
import type { Ref, ResourceKind } from "../types.ts";
import type { Evidence, RepositoryFiles } from "./declaration.ts";

/**
 * - `declared`: a deploy tool reads the file.
 * - `placeholder`: declared with an id that identifies nothing.
 * - `specified`: a plan that says itself that nothing is provisioned.
 * - `local`: runs only in a local simulation.
 * - `trial`: a research trial.
 * - `code`: code or records without a declared place to run.
 */
export type ComponentState = "declared" | "placeholder" | "specified" | "local" | "trial" | "code";

export interface Quote {
  readonly path: string;
  /** Exact text that must be in the file. */
  readonly text: string;
  /** Text that comes earlier in the file, when `text` alone occurs more than once. */
  readonly after?: string;
}
export interface ComponentRule {
  readonly id: string;
  readonly category: string;
  readonly label: string;
  readonly state: ComponentState;
  readonly quotes: readonly Quote[];
  /** The same part in the intended resource graph. */
  readonly resource?: { readonly kind: ResourceKind; readonly label: string };
}
export interface DependencyRule {
  readonly from: string;
  readonly to: string;
  readonly quotes: readonly Quote[];
}

export interface Proof extends Evidence {
  /** SHA-256 of the whole file at that commit. */
  readonly fileDigest: string;
}
export interface Component extends Omit<ComponentRule, "quotes" | "resource"> {
  readonly ref: Ref | null;
  readonly evidence: readonly Proof[];
}
export interface Dependency {
  readonly from: string;
  readonly to: string;
  readonly evidence: readonly Proof[];
}
export interface Estate {
  readonly plane: "intended";
  readonly commit: string;
  readonly components: readonly Component[];
  readonly dependencies: readonly Dependency[];
  /** Rules whose text or resource was not found at this commit. */
  readonly unsupported: readonly { readonly subject: string; readonly reason: "file_missing" | "text_missing" | "resource_missing" | "resource_ambiguous" | "endpoint_unsupported"; readonly path: string | null }[];
  readonly digest: string;
}

export function buildEstate(files: RepositoryFiles, components: readonly ComponentRule[], dependencies: readonly DependencyRule[], intended: Snapshot): Estate {
  if (intended.plane !== "intended" || intended.nodes.some((node) => node.provenance.commit !== undefined && node.provenance.commit !== files.commit)) throw new InventoryError("conflict", "the resource graph is of another commit or plane");
  const unsupported: Estate["unsupported"][number][] = [];
  const read = new Map<string, { text: string; digest: string } | null>();
  const open = (path: string): { text: string; digest: string } | null => {
    let file = read.get(path);
    if (file === undefined) {
      const text = files.read(path);
      read.set(path, (file = text === null ? null : { text, digest: sha256(text) }));
    }
    return file;
  };
  const prove = (subject: string, quotes: readonly Quote[]): readonly Proof[] | null => {
    if (quotes.length === 0) throw new InventoryError("invalid", "a rule needs a quote");
    const proofs: Proof[] = [];
    for (const { path, text, after } of quotes) {
      if (text.trim() === "" || after?.trim() === "") throw new InventoryError("invalid", "a quote without text proves nothing");
      const file = open(path);
      const anchor = file === null ? -1 : file.text.indexOf(after ?? "");
      const found = file === null || anchor < 0 ? -1 : file.text.indexOf(text, anchor + (after ?? "").length);
      if (file === null || found < 0) {
        unsupported.push({ subject, reason: file === null ? "file_missing" : "text_missing", path });
        return null;
      }
      proofs.push({ path, line: file.text.slice(0, found + text.length - text.trimStart().length).split("\n").length, fileDigest: file.digest });
    }
    return proofs;
  };

  if (new Set(components.map((item) => item.id)).size !== components.length) throw new InventoryError("conflict", "two rules have the same id");
  const drawn = new Map<string, Component>();
  for (const { quotes, resource, ...rule } of components) {
    const evidence = prove(rule.id, quotes);
    if (evidence === null) continue;
    const matches = resource === undefined ? [] : intended.nodes.filter((node) => node.kind === resource.kind && node.label === resource.label);
    if (resource !== undefined && matches.length !== 1) {
      unsupported.push({ subject: rule.id, reason: matches.length === 0 ? "resource_missing" : "resource_ambiguous", path: null });
      continue;
    }
    drawn.set(rule.id, { ...rule, ref: matches[0]?.ref ?? null, evidence });
  }
  const links: Dependency[] = [];
  for (const { from, to, quotes } of dependencies) {
    const subject = `${from} -> ${to}`;
    if (!components.some((item) => item.id === from) || !components.some((item) => item.id === to)) throw new InventoryError("invalid", "a link names an unknown part");
    if (!drawn.has(from) || !drawn.has(to)) unsupported.push({ subject, reason: "endpoint_unsupported", path: null });
    else {
      const evidence = prove(subject, quotes);
      if (evidence !== null) links.push({ from, to, evidence });
    }
  }
  const body = {
    plane: "intended" as const, commit: files.commit, unsupported: unsupported.sort((a, b) => compareText(a.subject, b.subject)),
    components: [...drawn.values()].sort((a, b) => compareText(a.id, b.id)), dependencies: links.sort((a, b) => compareText(`${a.from}|${a.to}`, `${b.from}|${b.to}`)),
  };
  return { ...body, digest: digestOf(body) };
}

/** Parts that need `id` (`in`) or that it needs (`out`), directly or not. Nearest first. */
export function reach(estate: Estate, id: string, direction: "in" | "out"): readonly { readonly component: Component; readonly depth: number }[] {
  const parts = new Map(estate.components.map((item) => [item.id, item]));
  if (!parts.has(id)) throw new InventoryError("unavailable", "no such part");
  const found = new Map([[id, 0]]);
  for (const [current, depth] of found) {
    // A Map visits entries that are added while it is walked, so this is a breadth-first search.
    for (const link of estate.dependencies) {
      const next = direction === "out" ? (link.from === current ? link.to : null) : link.to === current ? link.from : null;
      if (next !== null && !found.has(next)) found.set(next, depth + 1);
    }
  }
  found.delete(id);
  return [...found].map(([key, depth]) => ({ component: parts.get(key) as Component, depth }));
}
