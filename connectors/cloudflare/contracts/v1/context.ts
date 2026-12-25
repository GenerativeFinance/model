/**
 * What the host knows about the caller. It is built by host code after authentication and is never parsed from a
 * request: `invoke` accepts only objects that this module made, so a context written by a model has no effect.
 */
import type { Environment } from "./primitives.ts";
import type { Kind, Privilege } from "./tools.ts";

export interface Principal {
  readonly kind: "agent" | "human" | "service";
  readonly alias: string;
}

/** One resource assigned to the project. Provider identifiers live here and nowhere in a request or a result. */
export interface ResourceBinding {
  readonly ref: string;
  readonly kind: Kind;
  readonly label: string;
  readonly revision: string | null;
  readonly profile: string;
  readonly env: Environment;
  readonly parentRef: string | null;
  readonly accountId: string;
  readonly zoneId: string | null;
  /** The identifier the provider uses in lists and paths, for example a script name or a database UUID. */
  readonly nativeId: string;
  /** Other identifiers of the same resource, by path parameter. Workers Builds uses `external_script_id`. */
  readonly otherIds?: Readonly<Record<string, string>>;
}

export interface Lease {
  readonly id: string;
  readonly fencingToken: number;
  readonly expiresAtMs: number;
}

export interface HostContextInput {
  readonly principal: Principal;
  readonly project: string;
  readonly assignments: readonly { readonly profile: string; readonly env: Environment }[];
  readonly capabilities: readonly Privilege[];
  readonly policyRevision: string;
  readonly lease: Lease;
  /** Names a credential held elsewhere. It is not a secret and cannot be used without the credential port. */
  readonly vaultBinding: string;
  readonly resources: readonly ResourceBinding[];
}

declare const authenticated: unique symbol;
export interface HostContext extends HostContextInput {
  readonly [authenticated]: true;
}

const known = new WeakSet<object>();

function deepFreeze<T>(value: T): T {
  if (typeof value === "object" && value !== null && !Object.isFrozen(value)) {
    Object.values(value).forEach(deepFreeze);
    Object.freeze(value);
  }
  return value;
}

/** Call this only from host code, after the caller has been authenticated. */
export function createHostContext(input: HostContextInput): HostContext {
  const refs = input.resources.map((resource) => resource.ref);
  if (new Set(refs).size !== refs.length) throw new TypeError("a resource handle is assigned twice");
  const context = deepFreeze(structuredClone(input)) as HostContext;
  known.add(context);
  return context;
}

export const isHostContext = (value: unknown): value is HostContext =>
  typeof value === "object" && value !== null && known.has(value);
