import { SignalError, byText, closed, count, digest, instant, label, type Window } from "../metrics/basics.ts";
import type { Scope } from "../metrics/scope.ts";
import { minus, money, scale, split, sum, text, zero, type Money } from "./money.ts";

export interface Rate {
  readonly service: string;
  readonly unit: string;
  readonly from: number;
  /** Exclusive. Null while the rate is still valid. */
  readonly to: number | null;
  readonly price: Money;
  readonly per: number;
}

export interface RateCard {
  readonly version: string;
  readonly source: string;
  readonly rates: readonly Rate[];
}

export interface UsageRow extends Window {
  readonly id: string;
  readonly service: string;
  readonly unit: string;
  readonly quantity: number;
  /** Null for usage that several projects share. */
  readonly ref: string | null;
}

export interface Item extends Window {
  readonly service: string;
  readonly unit: string;
  readonly quantity: number;
  readonly amount: Money | null;
  readonly basis: "estimated" | "reported";
  readonly attribution: "direct" | "allocated";
  readonly source: string;
  readonly confidence: "high" | "medium" | "low" | "none";
  readonly unpriced: "no_rate" | "rate_changed_inside_period" | null;
}

export interface CostReport {
  readonly project: string;
  readonly window: Window;
  readonly currency: string;
  readonly mode: "estimated" | "reported";
  readonly state: "complete" | "partial" | "unavailable";
  readonly reason: string | null;
  readonly items: readonly Item[];
  /** Null when anything is unpriced or missing. It is never a partial sum presented as a total. */
  readonly total: Money | null;
  /** Sum of the priced items, as a lower bound. */
  readonly known: Money | null;
  /** Says only that shared usage exists. Its size would disclose other projects. */
  readonly sharedUnattributed: boolean;
  readonly duplicates: number;
}

export function price(row: UsageRow, card: RateCard): { readonly amount: Money | null; readonly unpriced: Item["unpriced"] } {
  const rates = card.rates.filter((r) => r.service === row.service && r.unit === row.unit && r.from < row.to && (r.to === null || r.to > row.from));
  const [only] = rates;
  if (!only) return { amount: null, unpriced: "no_rate" };
  if (rates.length > 1 || only.from > row.from || (only.to !== null && only.to < row.to)) return { amount: null, unpriced: "rate_changed_inside_period" };
  return { amount: scale(only.price, row.quantity, only.per), unpriced: null };
}

/** How shared usage is divided. Without a rule from the account owner it stays unattributed. */
export interface AllocationRule {
  readonly id: string;
  readonly service: string;
  readonly weights: ReadonlyMap<string, number>;
}

function unique<T extends { readonly id: string }>(rows: readonly T[]): { rows: T[]; duplicates: number } {
  const seen = new Map<string, T>();
  for (const row of rows) {
    const known = seen.get(row.id);
    if (known && digest(plain(known)) !== digest(plain(row))) throw new SignalError("conflict", "row_id_reused");
    if (!known) seen.set(row.id, row);
  }
  return { rows: [...seen.values()].sort((a, b) => byText(a.id, b.id)), duplicates: rows.length - seen.size };
}

/** Amounts are big integers, which JSON has no form for. */
export function plain(value: unknown): unknown {
  return JSON.parse(JSON.stringify(value, (_, item: unknown) => (typeof item === "bigint" ? item.toString() : item))) as unknown;
}

export function estimate(scope: Scope, usage: readonly UsageRow[], card: RateCard, code: string, window: Window, rules: readonly AllocationRule[] = []): CostReport {
  if (scope.revoked) throw new SignalError("denied", "profile_revoked");
  const { rows, duplicates } = unique(usage);
  const items: Item[] = [];
  let shared = false;
  for (const row of rows) {
    count(row.quantity);
    if (row.from < window.from || row.to > window.to) throw new SignalError("invalid", "usage_outside_window");
    if (row.ref !== null && !scope.targets.has(row.ref)) continue;
    const priced = price(row, card);
    if (priced.amount && priced.amount.currency !== code) throw new SignalError("invalid", "currency_mismatch");
    const base = { from: row.from, to: row.to, service: row.service, unit: row.unit, basis: "estimated", unpriced: priced.unpriced } as const;
    if (row.ref !== null) {
      items.push({ ...base, quantity: row.quantity, amount: priced.amount, attribution: "direct", source: `rates:${card.version}`, confidence: priced.amount ? "medium" : "none" });
      continue;
    }
    const rule = rules.find((r) => r.service === row.service);
    const names = rule ? [...rule.weights.keys()].sort() : [];
    const at = names.indexOf(scope.project);
    if (!rule || at < 0) { shared = true; continue; }
    const weights = names.map((name) => rule.weights.get(name) ?? 0);
    const share = Math.round((row.quantity * (weights[at] ?? 0)) / weights.reduce((a, b) => a + b, 0));
    items.push({ ...base, quantity: share, amount: priced.amount && (split(priced.amount, weights)[at] ?? null), attribution: "allocated", source: `rates:${card.version};rule:${rule.id}`, confidence: priced.amount ? "low" : "none" });
  }
  return finish(scope, window, code, "estimated", items, shared, duplicates, rows.length === 0 ? "no_usage_reported" : null);
}

function finish(scope: Scope, window: Window, code: string, mode: CostReport["mode"], items: readonly Item[], shared: boolean, duplicates: number, reason: string | null): CostReport {
  const amounts = items.flatMap((item) => (item.amount ? [item.amount] : []));
  const complete = reason === null && amounts.length === items.length;
  return {
    project: scope.project, window, currency: code, mode, items, sharedUnattributed: shared, duplicates,
    state: reason !== null && items.length === 0 ? "unavailable" : complete ? "complete" : "partial",
    reason: reason ?? (complete ? null : "unpriced_usage"),
    total: complete ? sum(amounts, code) : null,
    known: amounts.length ? sum(amounts, code) : null,
  };
}

/** A billing source exists only when the account owner has authorized one. There is no such source in this programme yet. */
export type BillingSource =
  | { readonly state: "not_authorized" | "not_entitled" | "failed" }
  | { readonly state: "authorized"; readonly approval: string; readonly sourceId: string; readonly completeTo: number; readonly rows: readonly unknown[] };

interface Charge extends Window {
  readonly id: string;
  readonly service: string;
  readonly unit: string;
  readonly quantity: number;
  readonly amount: Money;
  readonly kind: "charge" | "credit";
  readonly ref: string | null;
}

function charge(raw: unknown): Charge {
  const row = closed(raw, ["id", "service", "unit", "quantity", "amount", "currency", "kind", "from", "to", "ref"]);
  const { id, kind, ref } = row;
  if (typeof id !== "string" || !/^[A-Za-z0-9._:-]{1,128}$/.test(id) || (kind !== "charge" && kind !== "credit")) throw new SignalError("invalid", "charge_malformed");
  const amount = money(row["amount"], row["currency"]);
  if (amount.pico < 0n) throw new SignalError("invalid", "charge_malformed");
  const from = instant(row["from"]), to = instant(row["to"]);
  if (from >= to) throw new SignalError("invalid", "charge_malformed");
  return { id, kind, amount, from, to, service: label(row["service"]), unit: label(row["unit"]), quantity: count(row["quantity"]), ref: ref === null ? null : label(ref) };
}

/** Reported charges. Without the grant, the entitlement or an authorized source the answer is "unavailable", never zero. */
export function reported(scope: Scope, source: BillingSource, code: string, window: Window): CostReport {
  if (scope.revoked) throw new SignalError("denied", "profile_revoked");
  const none = (reason: string): CostReport => finish(scope, window, code, "reported", [], false, 0, reason);
  if (!scope.grants.has("billing")) return none("billing_grant_missing");
  if (source.state !== "authorized") return none(`billing_${source.state}`);
  const { rows, duplicates } = unique(source.rows.map(charge));
  const items: Item[] = [];
  let shared = false;
  for (const row of rows) {
    if (row.to <= window.from || row.from >= window.to) continue;
    if (row.from < window.from || row.to > window.to) throw new SignalError("invalid", "charge_crosses_window");
    if (row.ref === null) { shared = true; continue; }
    if (!scope.targets.has(row.ref)) continue;
    if (row.amount.currency !== code) throw new SignalError("invalid", "currency_mismatch");
    items.push({
      from: row.from, to: row.to, service: row.service, unit: row.unit, quantity: row.kind === "credit" ? 0 : row.quantity,
      amount: row.kind === "credit" ? minus(zero(code), row.amount) : row.amount,
      basis: "reported", attribution: "direct", source: `billing:${source.sourceId}`, confidence: "high", unpriced: null,
    });
  }
  // Charges and credits arrive late, so a period that is still open has no total.
  return finish(scope, window, code, "reported", items, shared, duplicates, source.completeTo < window.to ? "reporting_delay" : null);
}

/** Total of an account. It covers other projects, so it needs its own grant. */
export function accountTotal(scope: Scope, source: BillingSource, code: string, window: Window): Money | null {
  if (!scope.grants.has("account_totals") || !scope.grants.has("billing")) throw new SignalError("denied", "grant_missing");
  if (source.state !== "authorized" || source.completeTo < window.to) return null;
  const { rows } = unique(source.rows.map(charge));
  return sum(rows.filter((r) => r.from >= window.from && r.to <= window.to).map((r) => (r.kind === "credit" ? minus(zero(code), r.amount) : r.amount)), code);
}

export function view(report: CostReport): Record<string, unknown> {
  return {
    ...report,
    total: report.total && text(report.total),
    known: report.known && text(report.known),
    items: report.items.map((item) => ({ ...item, amount: item.amount && text(item.amount) })),
  };
}
