// Reads the halt and the spending limits that model PR 90 proposes. It imports nothing from there: it reads the printed JSON.
import { closed, integer, literal, orNull, text, time } from "../plans/core.ts";
import type { Budget } from "./engine.ts";
import type { Journal } from "./journal.ts";

export interface OpsGate {
  readonly epoch: number;
  /** Null only when every single check of the report is ok. */
  readonly halted: string | null;
}

/** The output of `gefi-model ops status`. A report that is old, incomplete or not understood counts as halted. */
export function readOpsStatus(status: unknown, now: string, maxAgeSeconds: number): OpsGate {
  const report = status as { health?: { contract?: unknown; at?: unknown; mode?: unknown; checks?: unknown }; note_elsewhere?: { policy_epoch?: unknown } } | null;
  const epoch = report?.note_elsewhere?.policy_epoch;
  const health = report?.health;
  if (!Number.isSafeInteger(epoch) || health?.contract !== "gefi.model.health-report.v1" || !Array.isArray(health.checks)) return { epoch: 0, halted: "ops_status_unreadable" };
  const checks = health.checks as { name?: unknown; status?: unknown }[];
  const number = epoch as number;
  try {
    time(health.at, "at");
  } catch {
    return { epoch: number, halted: "ops_status_unreadable" };
  }
  const age = Date.parse(now) - Date.parse(health.at as string);
  if (age < 0 || age > maxAgeSeconds * 1000) return { epoch: number, halted: "ops_status_stale" };
  const halt = checks.filter((item) => item.name === "halt");
  if (halt.length !== 1) return { epoch: number, halted: "ops_status_unreadable" };
  if (halt[0]!.status !== "ok") return { epoch: number, halted: "emergency_halt" };
  if (health.mode !== "ready" || checks.some((item) => item.status !== "ok")) return { epoch: number, halted: "ops_not_ready" };
  return { epoch: number, halted: null };
}

interface OpsLimits {
  readonly hosted_microusd_per_day: number;
  readonly hosted_approval: string | null;
  readonly issued_at: string;
  readonly expires_at: string;
}
const NAMED = text(/^[A-Za-z0-9][\x21-\x7e]*$/);
const LIMITS = closed({
  contract: literal("gefi.model.ops-limits.v1"), limits_id: NAMED, max_attempts: integer(1, 3), machine_ms_per_day: integer(0, Number.MAX_SAFE_INTEGER),
  hosted_microusd_per_day: integer(0, Number.MAX_SAFE_INTEGER), hosted_approval: orNull(NAMED),
  stale_after_seconds: integer(1, 86_400), retention_days: integer(1, 3650), max_state_bytes: integer(1, Number.MAX_SAFE_INTEGER), issued_at: time, expires_at: time,
});

/**
 * Provider spending counts as hosted use, under the daily amount of the same limits. The caller has checked their signature.
 * What a job set aside stays set aside: a failed job may have cost money, and nobody has measured it.
 */
export class DailyBudget implements Budget {
  readonly #limits: OpsLimits;
  readonly #journal: Journal;
  constructor(limits: unknown, journal: Journal) {
    LIMITS(limits, "limits");
    this.#limits = limits as OpsLimits;
    this.#journal = journal;
  }
  reserve(job: string, microusd: number, now: string): string | null {
    if (now < this.#limits.issued_at || now >= this.#limits.expires_at) return "limits_expired";
    if (microusd === 0) return null;
    if (this.#limits.hosted_approval === null) return "hosted_use_not_approved";
    return this.#journal.reserve(now.slice(0, 10).replaceAll("-", ""), job, microusd, this.#limits.hosted_microusd_per_day) ? null : "daily_cap_reached";
  }
}
