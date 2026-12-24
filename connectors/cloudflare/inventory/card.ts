import type { Ref, ResourceKind, ResourceNode } from "./types.ts";

/** The short form of a resource in every answer. */
export interface Card {
  readonly ref: Ref;
  readonly kind: ResourceKind;
  readonly label: string;
  readonly env: string;
  readonly account: string;
  readonly zone: string | null;
  readonly revision: string;
}

export function card(node: ResourceNode): Card {
  const { ref, kind, label, env, account, zone, revision } = node;
  return { ref, kind, label, env, account, zone, revision };
}
