import { SignalError, closed, count, instant, record, stamp, type Window } from "./basics.ts";
import { authorize, type Scope } from "./scope.ts";
import type { SignalResponse } from "./query.ts";

/** Reads that are not GraphQL. Each names one fixed operation of the provider register (issue 60). */
export type ReadOperation = "queue_metrics" | "worker_deployments";

export interface ReadPort {
  read(operation: ReadOperation, parentId: string, targetId: string): Promise<SignalResponse>;
}

export interface QueueReading {
  readonly ref: string;
  readonly observedAt: number;
  readonly backlogMessages: number;
  readonly backlogBytes: number;
  /** Null when the queue is empty. */
  readonly oldestAgeMs: number | null;
}

export interface Unavailable {
  readonly ref: string;
  readonly observedAt: number;
  readonly unavailable: string;
}

function result(response: SignalResponse): unknown {
  if (response.status === 401 || response.status === 403) throw new SignalError("denied", "provider_denied");
  if (response.status === 429) throw new SignalError("rate_limited", "provider_rate_limit");
  if (response.status !== 200) throw new SignalError("unavailable", "provider_error");
  const body = record(response.body);
  if (body["success"] !== true) throw new SignalError("unavailable", "provider_error");
  return body["result"];
}

async function attempt<T>(ref: string, now: number, work: () => Promise<T>): Promise<T | Unavailable> {
  try {
    return await work();
  } catch (error) {
    const reason = error instanceof SignalError ? (error.code === "invalid" ? "malformed_response" : error.reason) : "provider_error";
    return { ref, observedAt: now, unavailable: reason };
  }
}

export function isAvailable<T extends object>(reading: T | Unavailable): reading is T {
  return !("unavailable" in reading);
}

export async function queueReading(scope: Scope, ref: string, port: ReadPort, now: number): Promise<QueueReading | Unavailable> {
  const target = authorize(scope, ref, "queues");
  if (target.kind !== "queue") throw new SignalError("invalid", "target_kind_mismatch");
  return attempt(ref, now, async () => {
    const found = record(result(await port.read("queue_metrics", target.parentId, target.providerId)));
    const backlogMessages = count(found["backlog_count"]);
    const oldest = found["oldest_message_timestamp_ms"];
    const age = oldest === null || oldest === undefined || oldest === 0 ? null : now - count(oldest);
    if (age !== null && age < -60_000) throw new SignalError("invalid", "clock_skew");
    if (age === null && backlogMessages > 0) throw new SignalError("unavailable", "queue_age_not_reported");
    return { ref, observedAt: now, backlogMessages, backlogBytes: count(found["backlog_bytes"]), oldestAgeMs: age === null ? null : Math.max(0, age) };
  });
}

export interface Deployment {
  readonly at: number;
  /** Share of traffic in basis points, by version alias. */
  readonly versions: readonly { readonly version: string; readonly shareBps: number }[];
}

export interface DeploymentReading {
  readonly ref: string;
  readonly observedAt: number;
  /** Newest first. The first entry is what the provider says is active. */
  readonly deployments: readonly Deployment[];
}

const VERSION = /^[a-z0-9][a-z0-9-]{0,63}$/;

export async function deploymentReading(scope: Scope, ref: string, port: ReadPort, now: number): Promise<DeploymentReading | Unavailable> {
  const target = authorize(scope, ref, "deployments");
  if (target.kind !== "worker") throw new SignalError("invalid", "target_kind_mismatch");
  return attempt(ref, now, async () => {
    const listed = record(result(await port.read("worker_deployments", target.parentId, target.providerId)))["deployments"];
    if (!Array.isArray(listed)) throw new SignalError("invalid", "malformed_response");
    const deployments = listed.map((raw): Deployment => {
      const row = record(raw);
      const versions = row["versions"];
      if (!Array.isArray(versions) || versions.length === 0) throw new SignalError("invalid", "malformed_response");
      const shares = versions.map((item) => {
        const entry = record(item);
        const { version_id: version, percentage } = entry;
        if (typeof version !== "string" || !VERSION.test(version)) throw new SignalError("invalid", "malformed_response");
        if (typeof percentage !== "number" || percentage < 0 || percentage > 100) throw new SignalError("invalid", "malformed_response");
        return { version, shareBps: Math.round(percentage * 100) };
      });
      if (shares.reduce((sum, share) => sum + share.shareBps, 0) !== 10_000) throw new SignalError("invalid", "malformed_response");
      return { at: instant(row["created_on"]), versions: shares };
    });
    return { ref, observedAt: now, deployments: deployments.sort((a, b) => b.at - a.at) };
  });
}

/**
 * The part of `gefi.model.release-review.v1` (model pull request 89) that health needs. That review compares records and
 * never sees a live system, so the best it can give here is "recorded".
 */
export interface ReleaseStatus {
  readonly evidenceDigest: string;
  readonly deployment: "nothing_recorded" | "defined_only" | "planned_only" | "apply_recorded" | "readback_recorded";
  readonly statement: "no_positive_statement" | "complete_for_review";
  readonly findings: readonly string[];
  readonly integration: "mock" | "integrated";
}

const RELEASE_KEYS = [
  "contract", "evidence_id", "evidence_digest", "statement", "deployment", "supported_claims", "findings", "missing",
  "proposals", "not_established", "integration", "qualifies",
];

export function releaseStatus(document: unknown): ReleaseStatus {
  const found = closed(document, RELEASE_KEYS);
  const oneOf = <T extends string>(value: unknown, allowed: readonly T[]): T => {
    if (!allowed.includes(value as T)) throw new SignalError("invalid", "release_review_malformed");
    return value as T;
  };
  if (found["contract"] !== "gefi.model.release-review.v1" || found["qualifies"] !== false) throw new SignalError("invalid", "release_review_malformed");
  const evidence = found["evidence_digest"];
  if (typeof evidence !== "string" || !/^[0-9a-f]{64}$/.test(evidence) || !Array.isArray(found["findings"])) throw new SignalError("invalid", "release_review_malformed");
  return {
    evidenceDigest: evidence,
    deployment: oneOf(found["deployment"], ["nothing_recorded", "defined_only", "planned_only", "apply_recorded", "readback_recorded"]),
    statement: oneOf(found["statement"], ["no_positive_statement", "complete_for_review"]),
    findings: found["findings"].map((raw) => {
      const code = record(raw)["code"];
      if (typeof code !== "string" || !/^[a-z][a-z0-9_]{2,63}$/.test(code)) throw new SignalError("invalid", "release_review_malformed");
      return code;
    }),
    integration: oneOf(found["integration"], ["mock", "integrated"]),
  };
}

export function windowText(window: Window): string {
  return `${stamp(window.from)}/${stamp(window.to)}`;
}
