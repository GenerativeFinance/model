/**
 * Handlers of the other sessions, as far as their files are in this checkout: Session C's search over a stored scan, and
 * Session E's monitoring. Session A's own handlers stay in place for the direct reads.
 *
 * Offline only. The scan runs over a second simulated provider without faults, because a stored snapshot is older than
 * the fault that a scenario is about.
 */

import type { Reason, ToolHandlers } from '../index.ts';
import type { CaseStore } from './cases.ts';
import { SimulatedProvider, type Scenario } from '../simulator/provider.ts';
import { ACCOUNT, ZONE } from '../simulator/world.ts';

/** Loaded by name, so that this file also type-checks where a session is absent. */
async function optional(path: string): Promise<any> {
  const extension = import.meta.url.endsWith('.ts') ? '.ts' : '.js';
  const url = new URL(`../${path}${extension}`, import.meta.url).href;
  try { return await import(url); } catch (error) {
    if ((error as { code?: string }).code === 'ERR_MODULE_NOT_FOUND' && (error as { url?: string }).url === url) return null;
    throw error;
  }
}

export interface Assignment { readonly project: string; readonly profile: string; readonly env: string; readonly side: 'a' | 'b' }

const pathOf = (path: string): string => path.replace(/^A(?=\/|$)/, '/accounts/{account_id}').replace(/^Z(?=\/|$)/, '/zones/{zone_id}');
const CODES: Readonly<Record<number, string>> = { 400: 'internal', 401: 'denied', 403: 'denied', 404: 'not_found', 429: 'rate_limited', 503: 'unavailable' };

/** Session C's scan through the smallest possible HTTP adapter. Null while Session C is absent. */
export async function simulatedScan({ project, profile, env, side }: Assignment, scenario: Scenario, revoked = false): Promise<any> {
  const [scanner, operations, workers, storage, compute, edge] = await Promise.all(
    ['inventory/scan', 'inventory/operations', 'workers/read/index', 'storage/read/index', 'compute/read/index', 'edge/read/index'].map(optional));
  if (!scanner) return null;
  const provider = new SimulatedProvider(scenario);
  const asked: string[] = [];
  const scope = {
    project, profile, policyRevision: 'policy-1', revoked,
    accounts: [{ alias: 'acct-a', id: ACCOUNT[side], env, isolation: 'dedicated', zones: [{ alias: 'zone-a', id: ZONE[side] }] }],
  };
  const result = await scanner.runScan({
    scope, integration: 'mock', clock: { now: () => provider.now() }, policy: { authorize: () => ({ allow: true }) }, limits: {},
    provider: {
      read: async ({ operation, path, query }: { operation: string; path: Record<string, string>; query: object }) => {
        asked.push(operation);
        const row = operations.OPERATIONS[operation];
        const url = new URL(`https://api.cloudflare.com/client/v4${pathOf(row.path).replace(/\{(\w+)\}/g, (_: string, name: string) => path[name] ?? `missing-${name}`)}`);
        for (const [name, value] of Object.entries(query)) url.searchParams.set(name, String(value));
        const token = provider.issueToken('scan', { permissions: [row.permission], accounts: [ACCOUNT[side]], zones: [ZONE[side]] });
        const answer = await provider.send({ method: row.method, url: url.href, token });
        const code = CODES[answer.status];
        if (code) return { ok: false, code };
        const body = JSON.parse(Buffer.from(answer.body).toString('utf8'));
        const info = body.result_info ?? {};
        return { ok: true, result: body.result, info: { page: info.page, perPage: info.per_page, totalCount: info.total_count, cursor: info.cursor ?? null }, bytes: answer.body.length };
      },
    },
  }, [workers.workersAdapter(), storage.storageAdapter(), compute.computeAdapter(), edge.edgeAdapter({ contentKey: new Uint8Array(32).fill(7) })]);
  return { ...result, scope, provider, asked };
}

export async function peerHandlers(assignment: Assignment, scenario: Scenario, checks: ReadonlyMap<string, object> = new Map(), cases: CaseStore | null = null): Promise<ToolHandlers> {
  const { ConnectorError } = await import('../contracts/v1/errors.ts');
  const failure = (reason: Reason): Error => new ConnectorError(reason);
  const [inventory, monitoring] = await Promise.all(['inventory/handlers', 'metrics/connector'].map(optional));
  const handlers: Record<string, unknown> = monitoring ? { ...monitoring.createHandlers({ fail: failure, checks, ...(cases ? { draft: cases.find } : {}) }) } : {};
  // Without drafts it could only refuse, so it is not offered at all.
  if (!cases) delete handlers['cf_incident'];
  if (inventory) {
    const scan = await simulatedScan(assignment, { ...scenario, faults: [] });
    const { cf_search } = inventory.inventoryHandlers({
      load: (project: string, env: string) => (project === assignment.project && env === assignment.env ? scan : null), failure, maxAgeMs: 3_600_000,
    });
    handlers['cf_search'] = cf_search;
  }
  return handlers as ToolHandlers;
}
