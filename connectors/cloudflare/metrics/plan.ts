import { SignalError, requireWindow, stamp, type Window } from "./basics.ts";
import type { Target } from "./scope.ts";
import { LONGEST_REQUEST, requiredFields, type DatasetSettings, type Template } from "./templates.ts";

export type GapReason =
  | "not_reported" | "expired_retention" | "not_yet_ingested" | "row_limit" | "conflicting_rows"
  | "provider_error" | "rate_limited" | "timeout" | "budget_exhausted" | "malformed_response";

export interface Gap extends Window {
  readonly reason: GapReason;
}

/** What goes to the transport: a template identity and checked variables. It has no URL and no query text. */
export interface SignalRequest {
  readonly template: Template["id"];
  readonly digest: string;
  readonly variables: Readonly<{ parent: string; target: string | null; from: string; to: string; limit: number }>;
}

export interface QueryPlan {
  readonly template: Template;
  readonly window: Window;
  readonly parts: readonly Window[];
  readonly gaps: readonly Gap[];
  readonly limit: number;
}

/** Refuses a dataset that the provider's own settings do not confirm for this principal. */
export function checkSettings(shape: Template, settings: DatasetSettings | undefined): DatasetSettings {
  if (settings === undefined) throw new SignalError("unavailable", "dataset_settings_unknown");
  if (!settings.enabled) throw new SignalError("unavailable", "dataset_not_enabled");
  const needed = requiredFields(shape);
  if (needed.some((field) => !settings.availableFields.includes(field))) throw new SignalError("unavailable", "field_not_available");
  if (needed.length > settings.maxNumberOfFields) throw new SignalError("unavailable", "too_many_fields");
  if (settings.maxPageSize < 1 || settings.maxDurationSeconds * 1000 < shape.bucketMs) throw new SignalError("invalid", "settings_malformed");
  return settings;
}

/** Splits an aligned window into provider-sized parts. Time outside retention becomes a gap, not a query. */
export function plan(shape: Template, window: Window, settings: DatasetSettings, now: number): QueryPlan {
  requireWindow(window, LONGEST_REQUEST);
  checkSettings(shape, settings);
  const size = shape.bucketMs;
  if (window.from % size || window.to % size) throw new SignalError("invalid", "window_not_aligned");
  const gaps: Gap[] = [];
  const oldest = Math.ceil((now - settings.notOlderThanSeconds * 1000) / size) * size;
  const newest = Math.max(window.from, Math.min(window.to, Math.floor(now / size) * size));
  const from = Math.min(Math.max(window.from, oldest), newest);
  if (from > window.from) gaps.push({ from: window.from, to: from, reason: "expired_retention" });
  if (newest < window.to) gaps.push({ from: newest, to: window.to, reason: "not_yet_ingested" });
  const step = Math.max(size, Math.floor((settings.maxDurationSeconds * 1000) / size) * size);
  const parts: Window[] = [];
  for (let at = from; at < newest; at += step) parts.push({ from: at, to: Math.min(at + step, newest) });
  return { template: shape, window, parts, gaps, limit: settings.maxPageSize };
}

const PROVIDER_ID = /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/;

export function request(shape: Template, target: Target, part: Window, limit: number): SignalRequest {
  if (target.kind !== shape.kind) throw new SignalError("invalid", "target_kind_mismatch");
  if (!PROVIDER_ID.test(target.providerId) || !PROVIDER_ID.test(target.parentId)) throw new SignalError("invalid", "provider_id_malformed");
  const zone = shape.kind === "zone";
  return {
    template: shape.id,
    digest: shape.digest,
    variables: {
      parent: zone ? target.providerId : target.parentId,
      target: zone ? null : target.providerId,
      from: stamp(part.from),
      to: stamp(part.to),
      limit,
    },
  };
}
