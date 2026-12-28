/**
 * Issue #59, seen from outside: every failure control of the tool contract, sent by an MCP client through the whole connector.
 *
 * Prints the transcript that a reviewer reads. `node tests/F/contract-drill.ts > notes/F/evidence/59.json` keeps it, and
 * `contract-drill.test.ts` fails when the code no longer gives that copy. It holds codes and counts, and no content.
 * integration: mock
 */

import { fileURLToPath } from 'node:url';
import { canonical, MAX_REQUEST_BYTES, TOOL_NAMES, TOOLS, type ToolName } from '../../index.ts';
import { connectorCatalogue } from '../../mcp/connector.ts';
import { digest } from '../../plans/core.ts';
import { realStack, type Stack } from './harness/stack.ts';

const D = '1'.repeat(64);
const page = { limit: 10 };
const window = { start: '2026-01-01T00:00:00Z', end: '2026-01-02T00:00:00Z' };
const write = { planDigest: D, approvalRef: 'approval-1', idempotencyKey: 'key-0123456789abcdef' };
/** One valid input for each row of the catalogue. */
const ROWS: Readonly<Record<ToolName, Readonly<Record<string, unknown>>>> = {
  cf_capabilities: { page }, cf_verify_identity: {}, cf_list: { kind: 'worker', page }, cf_search: { kinds: ['worker'], prefix: 'wor', page },
  cf_inspect: { ref: 'ref-a', view: 'routes', page }, cf_worker_source: { ref: 'ref-a', expectedRevision: D },
  cf_metrics: { refs: ['ref-a'], metric: 'requests', window, bucketSeconds: 60, page }, cf_events: { ref: 'ref-a', category: 'log', window, page },
  cf_cost: { accountRef: 'acct-a', window, mode: 'reported', page }, cf_health: { ref: 'ref-a', checkId: 'latency', window },
  cf_assess: { snapshotDigest: D, ruleSetDigest: D, page }, cf_plan: { action: 'create', parentRef: 'acct-a', desiredDigest: D, baseDigest: D },
  cf_validate: { planDigest: D }, cf_apply: write, cf_deploy: { ...write, bundleDigest: D }, cf_rollback: { ...write, versionRef: 'version-1' },
  cf_job: { jobRef: 'job-1', action: 'status' }, cf_incident: { mode: 'draft', findingRefs: ['finding-1'], timelineDigest: D },
};
const COMMON = { requestId: '00000000-0000-4000-8000-000000000001', profile: 'demo-gefi', env: 'dev', version: 1, deadlineMs: 5000 };

interface Line { readonly control: string; readonly tool: string; readonly answer: string; readonly provider_calls: number; readonly answer_bytes: number }

/** Two sides see each input: the published schema, which a client reads, and the validator, which decides. */
function roundTrips(): { readonly tool: string; readonly same_after_json: boolean; readonly unknown_field: string; readonly missing_field: string }[] {
  const published = new Map(connectorCatalogue().map((tool) => [tool.name, tool]));
  return TOOL_NAMES.map((tool) => {
    const input = { ...COMMON, ...ROWS[tool] };
    const parse = (value: unknown) => TOOLS[tool].input.safeParse(value);
    const once = parse(input), again = parse(JSON.parse(JSON.stringify(once.data ?? null)));
    const same = once.success && again.success && canonical(once.data) === canonical(again.data) && published.has(tool);
    return {
      tool, same_after_json: same, unknown_field: parse({ ...input, accountId: 'x' }).success ? 'accepted' : 'refused',
      missing_field: Object.keys(input).some((key) => parse({ ...input, [key]: undefined }).success) ? 'accepted' : 'refused',
    };
  });
}

async function controls(s: Stack): Promise<Line[]> {
  const lines: Line[] = [];
  const note = async (control: string, tool: string, ask: () => Promise<any>): Promise<any> => {
    const before = s.provider.calls.length, answer = await ask();
    const said = answer?.error ?? answer?.structuredContent?.error;
    const text = said ? [said.code, said.reason ?? said.data?.reason].filter((x) => x !== undefined).join('/') : (answer?.status ?? 'answered');
    lines.push({ control, tool, answer: text, provider_calls: s.provider.calls.length - before, answer_bytes: Buffer.byteLength(JSON.stringify(answer)) });
    return answer;
  };
  const send = (control: string, tool: string, input: object): Promise<any> => note(control, tool, () => s.call(tool, input));
  const list = { kind: 'worker', page };

  const first = await send('valid request, for comparison', 'cf_list', { kind: 'worker', page: { limit: 1 } });
  await send('unknown field', 'cf_list', { ...list, accountId: 'x' });
  await send('unknown field, nested', 'cf_list', { ...list, page: { limit: 1, offset: 5 } });
  await send('ambiguous union: create with a target and a parent', 'cf_plan', { ...ROWS.cf_plan, ref: s.refs['worker-a'] });
  await send('ambiguous union: submit without an approval', 'cf_incident', { ...ROWS.cf_incident, mode: 'submit' });
  await send('number that is not finite', 'cf_list', { ...list, deadlineMs: Number.NaN });
  await send('number that is infinite', 'cf_list', { ...list, page: { limit: Number.POSITIVE_INFINITY } });
  await send('protocol version of the contract', 'cf_list', { ...list, version: 2 });
  await send('oversize request', 'cf_list', { ...list, page: { limit: 1, cursor: 'a'.repeat(MAX_REQUEST_BYTES) } });
  await note('unknown tool', 'cf_shell', () => s.ask('tools/call', { name: 'cf_shell', arguments: { ...COMMON } }));
  await note('unknown method', '-', () => s.ask('tools/execute', {}));
  const cursor: string = first.coverage?.nextCursor ?? '';
  if (cursor === '') throw new Error('the first answer had no page token to try');
  const swapped = cursor[10] === 'A' ? 'B' : 'A';
  await send('page token, altered', 'cf_list', { kind: 'worker', page: { limit: 1, cursor: `${cursor.slice(0, 10)}${swapped}${cursor.slice(11)}` } });
  await send('page token, of another question', 'cf_list', { kind: 'queue', page: { limit: 1, cursor } });
  // One key names one change. The same key with another change is refused, and the same change again is not sent twice.
  const parts = [5, 6].map((delay) => s.publish(s.setting('queue-a', { name: 'queue-a', retentionSeconds: 691_200, deliveryDelaySeconds: delay }))[0]!);
  const key = 'contract-drill-key-0001';
  const approvals = parts.map((part) => s.approve(part));
  await send('one approved change', 'cf_apply', { planDigest: parts[0]!.planDigest, approvalRef: approvals[0], idempotencyKey: key });
  const effects = s.effects().length;
  await send('the same change again', 'cf_apply', { planDigest: parts[0]!.planDigest, approvalRef: approvals[0], idempotencyKey: key });
  await send('the same key for another change', 'cf_apply', { planDigest: parts[1]!.planDigest, approvalRef: approvals[1], idempotencyKey: key });
  if (effects !== 1 || s.effects().length !== 1) throw new Error('a repeated request had an effect of its own');
  return lines;
}

/** The provider answers with half of a document, or with a page instead of a document. */
async function badAnswers(): Promise<Line[]> {
  const out: Line[] = [];
  for (const kind of ['malformed', 'wrong_type', 'missing_result'] as const) {
    const s = await realStack({ faults: [{ kind, operation: '*', times: 1000 }] });
    try {
      const before = s.provider.calls.length;
      const answer = await s.call('cf_list', { kind: 'worker', page });
      out.push({ control: `provider answers ${kind}`, tool: 'cf_list', answer: answer.error ? `${answer.error.code}/${answer.error.reason}` : answer.status, provider_calls: s.provider.calls.length - before, answer_bytes: Buffer.byteLength(JSON.stringify(answer)) });
    } finally { s.close(); }
  }
  return out;
}

export async function transcript(): Promise<object> {
  const s = await realStack();
  try {
    const body = { contract: 'gefi.cloudflare.contract-drill.v1', integration: 'mock', issue: 59, rows: roundTrips(), controls: [...(await controls(s)), ...(await badAnswers())] };
    return { ...body, digest: digest(body) };
  } finally { s.close(); }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) console.log(JSON.stringify(await transcript(), null, 1));
