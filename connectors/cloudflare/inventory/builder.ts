import { ATTRIBUTES } from "./attributes.ts";
import { compareText } from "./canonical.ts";
import { InventoryError } from "./errors.ts";
import { edgeKey, fingerprint, refFor } from "./identity.ts";
import { cleanText } from "./text.ts";
import {
  EDGE_RULES,
  type Attrs,
  type AttrValue,
  type CoverageCell,
  type EdgeKind,
  type Gap,
  type Provenance,
  type Ref,
  type ResourceEdge,
  type ResourceKind,
  type ResourceNode,
  type UnresolvedReference,
} from "./types.ts";

export interface NodeInput {
  readonly kind: ResourceKind;
  readonly env: string;
  /** Environment used in the handle, when a resource is shown under one environment but shared by several. */
  readonly identityEnv?: string;
  readonly account: string;
  readonly zone?: string | null;
  readonly identity: ResourceNode["identity"];
  readonly id: string;
  readonly label: string;
  /** Other names a reference may use, such as a queue name when the id is a UUID. Never serialized. */
  readonly names?: readonly string[];
  readonly attrs?: Attrs;
  readonly facts?: Attrs;
  readonly cell: string;
  readonly provenance: Provenance;
}

export interface Reference {
  readonly from: Ref;
  readonly edge: EdgeKind;
  readonly attrs?: Attrs;
  readonly target: {
    readonly kind: ResourceKind;
    readonly account: string;
    readonly by: "id" | "name";
    readonly value: string;
    /** Zone of the reference. A target of another zone is never taken. */
    readonly zone?: string | null;
  };
  readonly provenance: Provenance;
  /** The source names more than one possible target. Reported as `ambiguous`, never drawn as an edge. */
  readonly uncertain?: boolean;
  /** Set when the enumeration cannot contain every valid target, so not finding one proves nothing. */
  readonly ifNotFound?: "unknown";
}

/** Tells a reference that found nothing whether the target is gone, hidden or simply not known. */
export type AbsenceRule = (kind: ResourceKind, account: string, value: string) => "missing" | "hidden" | "unknown";

export interface BuiltGraph {
  readonly nodes: readonly ResourceNode[];
  readonly edges: readonly ResourceEdge[];
  readonly unresolved: readonly UnresolvedReference[];
  readonly gaps: readonly Gap[];
}

/** Collects nodes and edges for one project. References are linked at the end, so adapter order does not matter. */
export class GraphBuilder {
  readonly project: string;
  readonly #nodes = new Map<Ref, ResourceNode>();
  readonly #edges = new Map<string, ResourceEdge>();
  readonly #byId = new Map<string, Ref[]>();
  readonly #byName = new Map<string, Set<Ref>>();
  readonly #references: Reference[] = [];
  readonly #conflicts: Gap[] = [];
  #owned: Map<string, Ref[]> | null = null;

  constructor(project: string) {
    this.project = project;
  }

  addNode(input: NodeInput): Ref {
    const zone = input.zone ?? null;
    const { kind, env, account, identity } = input;
    const ref = refFor({ project: this.project, env: input.identityEnv ?? env, account, zone, kind, identity, id: input.id });
    const label = cleanText(input.label);
    const attrs = projectAttributes(kind, "attrs", input.attrs ?? {});
    const node: ResourceNode = {
      ref,
      kind,
      label,
      env,
      account,
      zone,
      identity,
      attrs,
      facts: projectAttributes(kind, "facts", input.facts ?? {}),
      revision: fingerprint(kind, label, attrs),
      cell: input.cell,
      provenance: input.provenance,
    };
    const existing = this.#nodes.get(ref);
    if (existing !== undefined) {
      // The first record wins and the disagreement is reported. Merging would invent a configuration nobody has.
      if (existing.revision !== node.revision) {
        this.#conflicts.push({ code: "conflict", kind, account, zone, subject: ref, operation: input.provenance.operation });
      }
      return ref;
    }
    this.#nodes.set(ref, node);
    this.#owned = null;
    const idKey = indexKey(account, kind, input.id);
    this.#byId.set(idKey, [...(this.#byId.get(idKey) ?? []), ref]);
    for (const name of new Set([input.label, ...(input.names ?? [])])) {
      const key = indexKey(account, kind, name);
      const refs = this.#byName.get(key);
      if (refs === undefined) this.#byName.set(key, new Set([ref]));
      else refs.add(ref);
    }
    return ref;
  }

  node(ref: Ref): ResourceNode | undefined {
    return this.#nodes.get(ref);
  }

  find(account: string, kind: ResourceKind, id: string): Ref | undefined {
    return this.#byId.get(indexKey(account, kind, id))?.[0];
  }

  /** Refs of one kind under one owner. Indexed on first use after a change, since a scan asks for every kind. */
  ofKind(kind: ResourceKind, account: string, zone: string | null): readonly Ref[] {
    if (this.#owned === null) {
      this.#owned = new Map();
      for (const node of this.#nodes.values()) {
        const key = `${node.kind}|${node.account}|${node.zone ?? "-"}`;
        const refs = this.#owned.get(key);
        if (refs === undefined) this.#owned.set(key, [node.ref]);
        else refs.push(node.ref);
      }
    }
    return this.#owned.get(`${kind}|${account}|${zone ?? "-"}`) ?? [];
  }

  named(account: string, kind: ResourceKind, name: string): readonly Ref[] {
    return this.#lookup({ kind, account, by: "name", value: name });
  }

  /** Add configuration read by a later operation, such as zone TLS settings. */
  extend(ref: Ref, extra: { readonly attrs?: Attrs; readonly facts?: Attrs }): void {
    const node = this.#nodes.get(ref);
    if (node === undefined) throw new InventoryError("internal", "cannot extend an unknown node");
    const attrs = projectAttributes(node.kind, "attrs", { ...node.attrs, ...extra.attrs });
    const facts = projectAttributes(node.kind, "facts", { ...node.facts, ...extra.facts });
    this.#nodes.set(ref, { ...node, attrs, facts, revision: fingerprint(node.kind, node.label, attrs) });
  }

  addEdge(from: Ref, kind: EdgeKind, to: Ref, provenance: Provenance, attrs: Attrs = {}): void {
    const source = this.#nodes.get(from);
    const target = this.#nodes.get(to);
    if (source === undefined || target === undefined) throw new InventoryError("internal", "edge endpoint is unknown");
    const rule = EDGE_RULES[kind];
    if (!(rule.from as readonly ResourceKind[]).includes(source.kind) || !(rule.to as readonly ResourceKind[]).includes(target.kind)) {
      throw new InventoryError("internal", `edge ${kind} cannot join ${source.kind} to ${target.kind}`);
    }
    const edge: ResourceEdge = { from, kind, to, attrs: cleanAttrs(attrs), provenance };
    const key = edgeKey(edge);
    if (!this.#edges.has(key)) this.#edges.set(key, edge);
  }

  refer(reference: Reference): void {
    this.#references.push(reference);
  }

  build(absence: AbsenceRule): BuiltGraph {
    const unresolved: UnresolvedReference[] = [];
    const gaps: Gap[] = [...this.#conflicts];
    for (const reference of this.#references) {
      const { from, edge, target, provenance } = reference;
      const found = this.#lookup(target);
      if (found.length === 1 && reference.uncertain !== true) {
        this.addEdge(from, edge, found[0] as Ref, provenance, reference.attrs);
        continue;
      }
      const status = found.length > 1 || reference.uncertain === true ? "ambiguous" : this.#elsewhere(target) ? "unknown" : (reference.ifNotFound ?? absence(target.kind, target.account, target.value));
      unresolved.push({ from, edge, targetKind: target.kind, status });
      const source = this.#nodes.get(from);
      gaps.push({
        code: GAP_FOR_STATUS[status],
        kind: target.kind,
        account: target.account,
        zone: source?.zone ?? null,
        subject: from,
        operation: provenance.operation,
      });
    }
    unresolved.sort((a, b) => compareText(JSON.stringify(a), JSON.stringify(b)));
    return {
      nodes: [...this.#nodes.values()].sort((a, b) => compareText(a.ref, b.ref)),
      edges: [...this.#edges.values()].sort((a, b) => compareText(edgeKey(a), edgeKey(b))),
      unresolved,
      gaps,
    };
  }

  /** Seen under another zone only, so neither "missing" nor a link would be true. */
  #elsewhere(target: Reference["target"]): boolean {
    return target.by === "id" && this.#byId.has(indexKey(target.account, target.kind, target.value));
  }

  #lookup(target: Reference["target"]): readonly Ref[] {
    const key = indexKey(target.account, target.kind, target.value);
    if (target.by === "id") {
      // Managed rulesets have one id in every zone. The same zone wins, then the account, and never another zone.
      const refs = this.#byId.get(key) ?? [];
      const at = (zone: string | null): Ref | undefined => refs.find((ref) => this.#nodes.get(ref)?.zone === zone);
      const ref = at(target.zone ?? null) ?? at(null);
      return ref === undefined ? [] : [ref];
    }
    return [...(this.#byName.get(key) ?? [])];
  }
}

export const GAP_FOR_STATUS = {
  ambiguous: "ambiguous_name",
  missing: "dangling_reference",
  hidden: "target_hidden",
  unknown: "unresolved_reference",
} as const;

export function cellId(cell: Pick<CoverageCell, "kind" | "account" | "zone" | "parent" | "operation">): string {
  return [cell.kind, cell.account, cell.zone ?? "-", cell.parent ?? "-", cell.operation].join("|");
}

function indexKey(account: string, kind: ResourceKind, value: string): string {
  return `${account}\u0000${kind}\u0000${value}`;
}

function projectAttributes(kind: ResourceKind, part: "attrs" | "facts", values: Attrs): Attrs {
  const allowed = ATTRIBUTES[kind][part];
  for (const name of Object.keys(values)) {
    if (!allowed.includes(name)) throw new InventoryError("internal", `attribute ${kind}.${name} is not declared`);
  }
  return cleanAttrs(values);
}

/** Drops nulls so that an absent field and an explicit null fingerprint the same. */
function cleanAttrs(values: Attrs): Attrs {
  const cleaned: Record<string, AttrValue> = {};
  for (const name of Object.keys(values).sort(compareText)) {
    const value = values[name];
    if (value === null || value === undefined) continue;
    if (typeof value === "string") cleaned[name] = cleanText(value);
    else if (typeof value === "number" || typeof value === "boolean") cleaned[name] = value;
    else cleaned[name] = value.map(cleanText);
  }
  return cleaned;
}
