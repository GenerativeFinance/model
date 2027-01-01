/** The interface that every provider protocol implements: build a request without credentials, then read the answer. */
import type { Json } from "../../contracts/v1/canonical.ts";
import type { ResourceBinding } from "../../contracts/v1/context.ts";
import type { ProviderRequest } from "../../contracts/v1/ports.ts";
import type { Operation } from "../../registry/registry.ts";

export interface BuildInput {
  readonly operation: Operation;
  readonly target: ResourceBinding;
  /** Every variable part of the path, already checked against the caller's resources. */
  readonly path: Readonly<Record<string, string>>;
  readonly query: Readonly<Record<string, string>>;
  readonly body: Json | undefined;
  readonly page: { readonly size: number; readonly at: string | null } | null;
}
export interface Answer {
  readonly value: Json;
  /** Present for lists. */
  readonly items: readonly Json[] | null;
  /** Provider cursor of the next page. Null at the end, undefined when the provider does not say. */
  readonly next: string | null | undefined;
  readonly total: number | null;
  /** Provider-declared page count for numbered pages, when available. */
  readonly pages?: number;
  readonly revision: string | null;
  readonly gaps: readonly string[];
}
export interface ReceivedBody {
  readonly headers: Readonly<Record<string, string>>;
  readonly body: Buffer;
}
export interface ProviderAdapter {
  build(input: BuildInput): Promise<ProviderRequest> | ProviderRequest;
  /** Called only for a 2xx answer that arrived in full. */
  read(input: BuildInput, received: ReceivedBody): Answer;
}
