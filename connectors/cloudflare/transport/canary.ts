/**
 * What one authorized canary has used. The count belongs to the authorization and not to a client, so a new client, a
 * second process or a restart continues it. Every request is reserved before it is sent and is never given back.
 *
 * The methods are synchronous, so that nothing can happen between a reservation and its request.
 */
import type { Integration } from "../contracts/v1/ports.ts";
import { ConnectorError } from "../contracts/v1/errors.ts";
import type { Reason } from "../contracts/v1/errors.ts";

/** Digests and a reference. It holds no account, no address and no credential. */
export interface CanaryKey {
  readonly ref: string;
  /** Covers the account, the zones, the operations, the limits and the time. */
  readonly config: string;
  readonly registry: string;
  /** A rehearsal must not use up a real authorization, and the other way round. */
  readonly integration: Integration;
}
export type CanaryOutcome = "answered" | "redirect_refused" | "too_large" | "interrupted" | "failed";
export interface CanaryResult {
  readonly outcome: CanaryOutcome;
  readonly status: number | null;
  readonly bytes: number;
  readonly duration_ms: number;
  /** Null when the answer did not arrive in full. */
  readonly response_digest: string | null;
  readonly rate_remaining: number | null;
}
export interface CanaryRequest extends Omit<CanaryResult, "outcome"> {
  /** Counts from 1 over all clients of the authorization. */
  readonly reservation: number;
  readonly operation: string;
  readonly at: string;
  /** `unresolved`: reserved, and nobody reported an end. It was perhaps sent, and it counts. */
  readonly outcome: CanaryOutcome | "unresolved";
}
export interface CanaryUsage {
  readonly requests: readonly CanaryRequest[];
  /** Set for good: a later client may send nothing either. */
  readonly stopped: Reason | null;
}

export interface CanaryLedger {
  /** True only if the record outlives the process. The real network is refused without that. */
  readonly durable: boolean;
  /** Throws `approval_required` for an unknown authorization and `approval_mismatch` when it was opened for something else. */
  usage(key: CanaryKey): CanaryUsage;
  /** Optional inspection without building a history receipt. Reservation still decides atomically. */
  refusal?(key: CanaryKey, limit: number, operation: string): Reason | null;
  /** Decides and counts in one step. Throws the reason when the request may not be sent. */
  reserve(key: CanaryKey, limit: number, operation: string, at: string): number;
  /** Once for each reservation. */
  settle(key: CanaryKey, reservation: number, result: CanaryResult): void;
  /** Ends the authorization. The first reason stays. */
  stop(key: CanaryKey, reason: Reason): void;
}

/** The one rule for whether another request may be sent. */
export function spent({ requests, stopped }: CanaryUsage, limit: number, operation: string): Reason | null {
  return refusalFor(stopped, limit, requests.length, () => requests.some((each) => each.operation === operation && each.status === 403));
}

export function refusalFor(stopped: Reason | null, limit: number, used: number, forbidden: () => boolean): Reason | null {
  if (stopped) return stopped;
  if (!Number.isSafeInteger(limit) || limit < 0) return "dependency_failed";
  if (forbidden()) return "provider_forbidden";
  return used >= limit ? "budget_exhausted" : null;
}
export const UNRESOLVED = { outcome: "unresolved", status: null, bytes: 0, duration_ms: 0, response_digest: null, rate_remaining: null } as const;

/** For rehearsals: it ends with its client. */
export class VolatileLedger implements CanaryLedger {
  readonly durable = false;
  readonly #requests: CanaryRequest[] = [];
  #stopped: Reason | null = null;
  usage(): CanaryUsage {
    return { requests: [...this.#requests], stopped: this.#stopped };
  }
  reserve(_: CanaryKey, limit: number, operation: string, at: string): number {
    const reason = spent({ requests: this.#requests, stopped: this.#stopped }, limit, operation);
    if (reason) throw new ConnectorError(reason);
    return this.#requests.push({ reservation: this.#requests.length + 1, operation, at, ...UNRESOLVED });
  }
  settle(_: CanaryKey, reservation: number, result: CanaryResult): void {
    this.#requests[reservation - 1] = { ...this.#requests[reservation - 1]!, ...result };
  }
  stop(_: CanaryKey, reason: Reason): void {
    this.#stopped ??= reason;
  }
}
