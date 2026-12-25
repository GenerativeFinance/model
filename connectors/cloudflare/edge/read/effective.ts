import type { ResourceGraph } from "../../inventory/graph.ts";
import type { CoverageCell, Gap, Ref } from "../../inventory/types.ts";
import { ORDERED_PHASES } from "./rulesets.ts";

export interface EffectivePolicy {
  /** `known` only when every input that takes part in precedence was read. */
  readonly status: "known" | "undetermined";
  /** Entry-point rulesets in evaluation order: phase first, account before zone within a phase. */
  readonly rulesets: readonly { readonly ref: Ref; readonly phase: string; readonly level: "account" | "zone"; readonly executes: readonly Ref[] }[];
  /** Rulesets in phases whose place in the order is not documented, such as response phases. */
  readonly unordered: readonly Ref[];
  readonly missing: readonly string[];
}

const RELEVANT = ["rulesets.zone_list", "rulesets.account_list"] as const;
const DETAILS: ReadonlySet<string> = new Set(["rulesets.zone_list", "rulesets.account_list", "rulesets.zone_get", "rulesets.account_get"]);

/** Ordered rulesets that apply to a zone. Says `undetermined` rather than showing a partial order as the policy. */
export function effectivePolicy(graph: ResourceGraph, zone: Ref): EffectivePolicy {
  const node = graph.node(zone);
  if (node === undefined || node.kind !== "zone") return { status: "undetermined", rulesets: [], unordered: [], missing: ["zone"] };
  const { cells, gaps } = graph.snapshot;
  const missing = new Set<string>();
  for (const operation of RELEVANT) {
    const cell = cells.find((item: CoverageCell) => item.operation === operation && item.account === node.account && (operation === "rulesets.account_list" || item.zone === node.zone));
    if (cell?.state !== "complete") missing.add(operation);
  }
  const relevantGap = (gap: Gap): boolean =>
    gap.account === node.account && (gap.zone === null || gap.zone === node.zone) && gap.operation !== null && DETAILS.has(gap.operation);
  for (const gap of gaps) if (relevantGap(gap)) missing.add(`${gap.operation}:${gap.code}`);

  const [account] = graph.neighbours(zone, "in", "owns").filter((item) => item.kind === "account");
  if (account === undefined) missing.add("account");
  const levels = [
    ["account", account?.ref],
    ["zone", zone],
  ] as const;
  const rulesets = levels.flatMap(([level, ref]) =>
    (ref === undefined ? [] : graph.neighbours(ref, "out", "protected_by"))
      .filter((item) => item.attrs["policy_type"] === "ruleset")
      .map((item) => ({ ref: item.ref, phase: String(item.attrs["phase"] ?? "unknown"), level, executes: graph.neighbours(item.ref, "out", "executes").map((target) => target.ref) })),
  );
  // An unknown phase could sit anywhere, so nothing after it can be trusted.
  if (rulesets.some(({ phase }) => phase === "unknown")) missing.add("phase:unknown");
  const known = missing.size === 0;
  const ordered = rulesets.filter(({ phase }) => order(phase) >= 0);
  ordered.sort((a, b) => order(a.phase) - order(b.phase) || (a.level === b.level ? 0 : a.level === "account" ? -1 : 1));
  return {
    status: known ? "known" : "undetermined",
    rulesets: known ? ordered : [],
    unordered: known ? rulesets.filter(({ phase }) => order(phase) < 0).map(({ ref }) => ref) : [],
    missing: [...missing].sort(),
  };
}

function order(phase: string): number {
  return (ORDERED_PHASES as readonly string[]).indexOf(phase);
}
