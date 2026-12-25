/**
 * What discovery needs from other sessions, as structural interfaces. They are provisional: Session A owns the
 * transport and contracts (#59, #61), Session B owns policy and audit (#63, #64), Session F the simulator (#81).
 * Conforming objects can be passed in without importing this file.
 */
import { createHmac } from "node:crypto";
import { canonicalJson } from "./canonical.ts";
import type { OperationId } from "./operations.ts";
import type { ResourceKind, Ref } from "./types.ts";

export interface ProviderRequest {
  readonly operation: OperationId;
  /** Path values such as `account_id`. Filled by discovery from the scope, never from agent input. */
  readonly path: Readonly<Record<string, string>>;
  readonly query: Readonly<Record<string, string | number>>;
}

export type ProviderFailureCode =
  | "denied"
  | "unavailable"
  | "unsupported"
  | "not_entitled"
  | "not_found"
  | "rate_limited"
  | "timeout"
  | "internal";

export interface PageInfo {
  readonly page?: number;
  readonly perPage?: number;
  readonly totalCount?: number;
  readonly totalPages?: number;
  /** Next cursor or page token. Empty or absent means the end. */
  readonly cursor?: string | null;
}

export type ProviderResponse =
  | { readonly ok: true; readonly result: unknown; readonly info?: PageInfo; readonly bytes: number }
  | { readonly ok: false; readonly code: ProviderFailureCode };

/** One page per call. Retries, timeouts and credentials stay inside the transport. */
export interface ProviderPort {
  read(request: ProviderRequest): Promise<ProviderResponse>;
}

export interface PolicyRequest {
  readonly project: string;
  readonly profile: string;
  readonly action: "read" | "list" | "inspect" | "search" | "traverse";
  readonly operation: OperationId | null;
  readonly kind: ResourceKind;
  readonly account: string;
  readonly zone: string | null;
  readonly ref: Ref | null;
}

export interface PolicyDecision {
  readonly allow: boolean;
}

/** Anything but an explicit `allow: true`, including an exception, is a denial. */
export interface PolicyPort {
  authorize(request: PolicyRequest): PolicyDecision | Promise<PolicyDecision>;
}

/** Host-owned store outside model context. Discovery writes to it and never reads back. */
export interface RestrictedArtifacts {
  put(digest: string, bytes: Uint8Array): void | Promise<void>;
}

export interface Keeping {
  /** Without a secret key, anyone could confirm a guessed email address or path from the digest. */
  readonly contentKey: Uint8Array;
  readonly artifacts?: RestrictedArtifacts;
}

/** Keep the exact bytes behind a keyed digest, so an authorized reviewer can replay a difference that only shows as one. */
export async function keep(value: unknown, { contentKey, artifacts }: Keeping): Promise<string> {
  const text = canonicalJson(value);
  const digest = createHmac("sha256", contentKey).update(text).digest("hex");
  if (artifacts !== undefined) await artifacts.put(digest, Buffer.from(text, "utf8"));
  return digest;
}

export interface Clock {
  now(): number;
}

export async function authorized(policy: PolicyPort, request: PolicyRequest): Promise<boolean> {
  try {
    const decision: unknown = await policy.authorize(request);
    return typeof decision === "object" && decision !== null && (decision as PolicyDecision).allow === true;
  } catch {
    return false;
  }
}
