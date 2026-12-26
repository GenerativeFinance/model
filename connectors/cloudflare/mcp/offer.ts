/**
 * Which tools one caller is shown. A tool is listed only when all of this holds: a handler is installed, Session B's port
 * can admit the tool, the caller's profile grants it for some kind of resource, and its operations are turned on here.
 *
 * The list grants nothing. The policy decides again on every call, whatever a client was shown.
 */

import { covers } from '../contracts/v1/approval.ts';
import { OPERATIONS, TOOL_NAMES, TOOLS } from '../index.ts';
import type { HostContext, ToolHandlers, ToolName } from '../index.ts';
import { isChange, type Rule } from '../policy/operations.ts';
import { CHANGES } from '../policy/state.ts';
import { FAMILIES } from '../release/families.ts';
import { BUILT_IN } from '../transport/handlers.ts';

/** `operation:kind`, or `operation` for any kind. One of them is enough. */
const READS: Readonly<Partial<Record<ToolName, readonly string[]>>> = {
  cf_verify_identity: ['verify_identity'], cf_list: ['list'], cf_inspect: ['inspect', 'inspect_schema', 'inspect_keys'], cf_worker_source: ['read_source'],
  cf_metrics: ['metrics', 'read_events:zone'], cf_events: ['read_events'], cf_cost: ['read_cost'], cf_health: ['health'],
};
/** Without these the tool cannot answer at all. */
const NEEDS: Readonly<Partial<Record<ToolName, readonly string[]>>> = { cf_worker_source: ['workers.scripts.content'] };
/** Session E's handler refuses every request for costs: a bill covers the whole account, and no source for it is authorized. */
const NEVER_ANSWERS: ReadonlySet<ToolName> = new Set(['cf_cost']);
/** The changes that Session D's handlers carry out. The policy knows more of them, such as deletions. */
export const CARRIED_OUT: ReadonlySet<string> = new Set(['deploy:worker', 'rollback:worker', ...Object.values(FAMILIES).map((family) => `${family.operation}:${family.kind}`)]);

export interface Offer {
  readonly handlers: ToolHandlers;
  /** `ConnectorAuthority.tools`. */
  readonly admitted: ReadonlySet<ToolName>;
  /** What the profile grants this caller, from `Ledger.permitted`. */
  readonly rules: readonly Rule[];
  /** Whether the profile lets this caller see sensitive data. */
  readonly sensitive: boolean;
  /** The same list that `createConnector` gets. */
  readonly enabledOperations: readonly string[];
}

export function offeredTools({ handlers, admitted, rules, sensitive, enabledOperations }: Offer): ReadonlySet<ToolName> {
  const enabled = new Set(enabledOperations);
  const usable = (id: string): boolean => { const state = OPERATIONS.get(id)?.state; return state === 'supported' || (state === 'gated' && enabled.has(id)); };
  const held = new Set(rules.flatMap((rule) => [rule.operation, `${rule.operation}:${rule.kind}`]));
  const change = (tool: ToolName): boolean => Object.entries(CHANGES[tool] ?? {}).some(([key, operations]) => CARRIED_OUT.has(key) && held.has(key) && operations.every(usable));
  const someChange = (['cf_apply', 'cf_deploy', 'cf_rollback'] as const).some(change);
  return new Set(TOOL_NAMES.filter((name) => {
    if (handlers[name] === undefined || !admitted.has(name) || NEVER_ANSWERS.has(name)) return false;
    if (CHANGES[name]) return change(name);
    switch (name) {
      case 'cf_plan': case 'cf_validate': return someChange;
      case 'cf_incident': return rules.some(isChange);
      case 'cf_assess': return sensitive;
      case 'cf_capabilities': case 'cf_search': case 'cf_job': return true;
      default: return (READS[name] ?? []).some((key) => held.has(key)) && (NEEDS[name] ?? []).every(usable);
    }
  }));
}

/** For hosts with Session A's demo policy, which has no profile: what is installed and covered by the caller's capabilities. */
export function offeredWithoutProfile(context: HostContext, handlers: ToolHandlers = {}): ReadonlySet<ToolName> {
  const installed: ToolHandlers = { ...BUILT_IN, ...handlers };
  return new Set(TOOL_NAMES.filter((name) => installed[name] !== undefined && !NEVER_ANSWERS.has(name)
    && TOOLS[name].privileges.some((needed) => context.capabilities.some((held) => covers(held, needed)))));
}
