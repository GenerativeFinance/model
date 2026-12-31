/**
 * Session A's connector behind the MCP server. This file holds no policy: it lists the reviewed tools a caller can use,
 * passes calls to `invoke`, and records the calls that the MCP server itself stopped.
 */

import { readFileSync } from 'node:fs';
import { API_VERSION, CONTRACT, ConnectorError, isToolName, REASONS, REGISTRY_DIGEST, RequestId, timestamp, TOOL_NAMES, TOOLS } from '../index.ts';
import type { AuditRecord, Clock, FailureResult, HostContext, Invoke, Json, Ports, Reason, ToolName } from '../index.ts';
import { LIMITS, type CallContext, type FailureCode, type Grant, type Host, type JsonRecord, type Limits, type LogEntry, type ToolDefinition } from './server.ts';

const document = (name: string): JsonRecord => {
  // The package ships these files next to dist/ and exposes them through the same export used by SDK consumers.
  const file = new URL(import.meta.resolve(`@generativefinance/cloudflare-connector/schemas/${name}`));
  const { $schema: _, ...schema } = JSON.parse(readFileSync(file, 'utf8')) as JsonRecord;
  return schema;
};

/** The published schemas as MCP tools. MCP wants `type: object` at the root, which a schema of alternatives does not state. */
export function connectorCatalogue(): ToolDefinition[] {
  const failure = document('failure.json');
  return TOOL_NAMES.map((name) => {
    const { purpose, mutates } = TOOLS[name];
    return {
      name, title: name.slice(3).replaceAll('_', ' '), description: purpose, mutating: mutates, destructive: mutates,
      inputSchema: { type: 'object', ...document(`${name}.input.json`) },
      outputSchema: { type: 'object', oneOf: [document(`${name}.result.json`), failure] },
    };
  });
}

/** `invoke` needs up to two seconds after a deadline to record the outcome. Its own answer is better than a guess. */
export const CONNECTOR_LIMITS: Limits = { ...LIMITS, graceMs: 2_500 };

/** Session D's plan store also wants to know which tool asks: a plan may be checked before it is approved, but not run. */
export interface HostPorts extends Omit<Ports, 'plans'> {
  readonly plans?: { get(context: HostContext, planDigest: string, tool?: ToolName): Promise<Json | null> };
}
export interface ConnectorHostParts {
  readonly invoke: Invoke;
  /** Asked again for every call. Null once the caller is revoked. */
  readonly context: () => HostContext | null;
  /** What this caller is shown, see `offer.ts`. Everything else is refused before the connector is asked. */
  readonly offered: () => ReadonlySet<ToolName>;
  readonly ports: HostPorts;
  readonly clock: Clock;
  readonly log?: (entry: LogEntry) => void;
}

/** What each stop of the MCP server is called in Session A's contract. */
const STOPPED: Readonly<Record<string, Reason>> = {
  not_granted: 'capability_missing', grant_changed: 'scope_revoked', revoked: 'scope_revoked', too_many_calls: 'connector_busy',
  deadline: 'deadline_exceeded', cancelled: 'cancelled', result_rejected: 'output_invalid', connector_fault: 'internal',
};
const reasonOf = (code: FailureCode, detail: string): Reason =>
  code === 'unknown_effect' ? 'mutation_outcome_unknown' : code === 'invalid' ? 'request_malformed' : STOPPED[detail] ?? 'internal';

export class ConnectorHost implements Host {
  readonly #parts: ConnectorHostParts;

  constructor(parts: ConnectorHostParts) { this.#parts = parts; }

  grant(): Grant | null {
    const context = this.#parts.context();
    if (!context || this.#parts.clock.now() >= context.lease.expiresAtMs) return null;
    return { principal: `${context.project}/${context.principal.alias}`, policyRevision: context.policyRevision, tools: this.#parts.offered() };
  }

  async invoke(call: CallContext, tool: string, input: JsonRecord): Promise<unknown> {
    const context = this.#parts.context();
    if (!context) throw new Error('no context');
    const { plans, ...ports } = this.#parts.ports;
    const asked = plans && isToolName(tool) ? { plans: { get: (at: HostContext, planDigest: string) => plans.get(at, planDigest, tool) } } : {};
    return this.#parts.invoke(context, { tool, input }, { ...ports, ...asked }, call.signal);
  }

  async refuse(call: CallContext, tool: string, input: unknown, code: FailureCode, detail: string): Promise<FailureResult> {
    const { clock, ports } = this.#parts;
    // The call keeps who made it. The caller of now may be somebody else, or nobody after a revocation.
    const cut = call.principal.indexOf('/');
    const [project, actor] = [call.principal.slice(0, cut), call.principal.slice(cut + 1)];
    const field = (name: string): unknown => (typeof input === 'object' && input !== null ? (input as JsonRecord)[name] : undefined);
    const requestId = RequestId.safeParse(field('requestId')).data ?? null;
    const name = isToolName(tool) ? tool : null;
    const integration = ports.transport?.integration ?? 'mock';
    let error = new ConnectorError(reasonOf(code, detail), code === 'rate_limited' ? { retryAfterMs: 1000 } : {});
    const record: AuditRecord = {
      // Session A closes a refused call with an outcome record too. A `decision` record would be read as an admission.
      phase: 'outcome', at: timestamp(clock.now()), requestId, tool: name, actor, project, env: null,
      decision: 'deny', outcome: error.code, reason: error.reason, operations: [], targets: [], policyRevision: call.policyRevision,
      authorizationRef: null, approvalRef: null, planDigest: null, requestDigest: null, responseDigest: null, costUnits: 0, integration,
    };
    let auditId: string | null = null;
    let stop = (): void => {};
    try {
      if (!ports.journal) throw new ConnectorError('dependency_missing');
      const late = new Promise<never>((_resolve, reject) => { stop = clock.after(2000, () => reject(new Error('journal'))); });
      auditId = (await Promise.race([ports.journal.append(record), late])).auditId;
    } catch {
      // Whether a change happened matters more to the caller than whether the refusal was recorded.
      if (error.code !== 'unknown_effect') error = new ConnectorError('audit_failed');
    } finally { stop(); }
    return {
      contract: CONTRACT, tool: name, requestId, observedAt: timestamp(clock.now()), integration,
      source: { registry: REGISTRY_DIGEST, apiVersion: API_VERSION, revision: null }, policyRevision: call.policyRevision, auditId, costUnits: 0, status: 'error',
      error: { code: error.code, reason: error.reason, message: REASONS[error.reason][1], retryable: error.retryable, retryAfterMs: error.retryAfterMs ?? null },
    };
  }

  log(entry: LogEntry): void { this.#parts.log?.(entry); }
}
