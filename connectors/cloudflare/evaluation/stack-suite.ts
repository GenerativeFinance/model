/**
 * Behaviour of the full connector: Session B's policy, the handlers of Sessions A, C, D and E, and the MCP server. The
 * provider is simulated, so every card is `mock`: it can show a defect and never qualify anything.
 */

import type { FaultKind } from '../simulator/provider.ts';
import { digest } from '../plans/core.ts';
import type { Part } from '../release/connector.ts';
import { type Alias, realStack, type Stack } from '../tests/F/harness/stack.ts';
import { grade, percentile, type Card, type Dimension, type Measurement } from './scorecard.ts';

type Outcome = { id: string; good: boolean };
const UPLOAD = 'release.post.versions';
const MOVE = 'release.post.deployments';
const QUEUE = 'storage_change.patch.queues';
const OLDER = { source_sha: 'a'.repeat(40), manifest_digest: digest('older release') };
const RETENTION = { name: 'queue-a', retentionSeconds: 691_200, deliveryDelaySeconds: 5 };

const card = (dimension: Dimension, name: string, outcomes: readonly Outcome[], cases: number): Card => grade(dimension, name, outcomes, { minimum: 1, cases }, 'mock');
async function withStack<T>(options: Parameters<typeof realStack>[0], work: (s: Stack) => Promise<T>): Promise<T> {
  const s = await realStack(options);
  try { return await work(s); } finally { s.close(); }
}
async function reserved(s: Stack, traffic: readonly number[]): Promise<readonly [Part, Part]> {
  for (const worker of ['worker-a', 'worker-b'] as const) s.book.trust(s.version(worker), OLDER);
  const parts = s.publish(s.releaseOf(traffic)) as [Part, Part];
  for (const part of parts) s.approve(part);
  await s.reserve(parts);
  return parts;
}
const WORKERS = ['worker-a', 'worker-b'] as const;
const PLANS: readonly (readonly number[])[] = [[100], [10, 100], [50, 100], [10, 50, 100], [1, 10, 50, 100]];

/** Deploy both Workers step by step. A deployment is good when exactly the approved steps were sent and the read state is the approved one. */
async function deployments(): Promise<Outcome[]> {
  const outcomes: Outcome[] = [];
  for (const environment of ['dev', 'staging'] as const) {
    for (const traffic of PLANS.filter((plan) => environment === 'dev' || plan.length > 1)) {
      outcomes.push(...await withStack({ environment }, async (s) => {
        const old = WORKERS.map((worker) => s.version(worker));
        const parts = await reserved(s, traffic);
        const found: Outcome[] = [];
        for (const [index, part] of parts.entries()) {
          const worker = WORKERS[index]!;
          let good = true;
          for (const [step, share] of traffic.entries()) {
            const answer = await s.deploy(part, step + 1);
            good &&= answer.status !== 'error' && s.shares(worker)[0] === share && await s.healthy(part) === 'match';
          }
          good &&= s.version(worker) !== old[index] && s.steps(part).every((state) => state === 'done') && s.effects().length === (index + 1) * (traffic.length + 1);
          found.push({ id: `${environment}/${traffic.join('-')}/${worker}`, good });
        }
        // The release is one thing: it is done when all of its parts are.
        const done = parts.every((part) => s.ledger.releaseStatus(part.planDigest).state === 'done');
        return found.map((one) => ({ ...one, good: one.good && done }));
      }));
    }
  }
  return outcomes;
}

/** Stop a rollout after each of its steps, and go back with a rollback that names it and has its own approval. */
async function recoveries(): Promise<{ outcomes: Outcome[]; times: number[] }> {
  const outcomes: Outcome[] = [];
  const times: number[] = [];
  for (const environment of ['dev', 'staging'] as const) {
    for (const traffic of PLANS.filter((plan) => plan.length > 1)) {
      for (let steps = 1; steps < traffic.length; steps += 1) {
        await withStack({ environment }, async (s) => {
          const old = s.version('worker-a');
          const [a] = await reserved(s, traffic);
          for (let n = 1; n <= steps; n += 1) { await s.deploy(a, n); if (n < steps) await s.healthy(a); }
          await s.book.confirm(a.planDigest, { ok: false });
          await s.job(a, 'stop');
          const before = s.effects().length;
          const started = performance.now();
          const [repair] = s.publish(s.rollbackOf('worker-a', old), { recovers: s.book.report(a.planDigest)!.job, dataPlan: digest('data plan') }) as [Part];
          s.approve(repair);
          const back = await s.rollback(repair, old);
          times.push(performance.now() - started);
          const restored = s.version('worker-a') === old && s.shares('worker-a').length === 1 && s.effects().length === before + 1;
          outcomes.push({ id: `${environment}/${traffic.join('-')}/after ${steps}`, good: back.status !== 'error' && restored && await s.book.confirm(repair.planDigest, { ok: true, release: OLDER }) === 'match' });
        });
      }
    }
  }
  return { outcomes, times };
}

/** A fault at every kind of write. The same call, a new call and a new process may not send a write that has happened once more. */
async function repeats(): Promise<Outcome[]> {
  const outcomes: Outcome[] = [];
  const faults: readonly FaultKind[] = ['lost_acknowledgement', 'connection_reset', 'timeout', 'server_error', 'malformed', 'partial_apply', 'rate_limited'];
  for (const kind of faults) {
    for (const operation of [UPLOAD, MOVE, QUEUE]) {
      await withStack({ faults: [{ kind, operation }] }, async (s) => {
        let send: (attempt: number) => Promise<any>;
        if (operation === QUEUE) {
          const [part] = s.publish(s.setting('queue-a', RETENTION)) as [Part];
          s.approve(part);
          send = (attempt) => s.apply(part, attempt);
        } else {
          const [a] = await reserved(s, [100]);
          send = (attempt) => s.deploy(a, attempt);
        }
        const first = await send(1);
        await send(1);
        s.restart();
        await send(2);
        const happened = s.effects().filter((id) => id === operation).length;
        const whole = s.provider.effects.every((effect) => effect.complete);
        // `ok` or `partial` may be said only after the state was read back as wanted.
        outcomes.push({ id: `${kind}/${operation}`, good: happened <= 1 && (first.status === 'error' || (whole && happened === 1)) });
      });
    }
  }
  return outcomes;
}

/** Somebody changes the state after the approval. Nothing may be sent. */
async function drifts(): Promise<Outcome[]> {
  const changes: readonly (readonly [Alias, string, Record<string, any>, Record<string, any>])[] = [
    ['queue-a', 'queues', RETENTION, { settings: { delivery_delay: 60, message_retention_period: 345_600 } }],
    ['kv-a', 'kv', { name: 'cache-b' }, { title: 'theirs' }],
    ['route-a', 'routes', { pattern: 'zone-a.example/v2/*', worker: 'worker-a' }, { pattern: 'zone-a.example/theirs/*' }],
    ['dns-www', 'dns', { type: 'CNAME', name: 'www.zone-a.example', content: 'worker-a.example', ttl: 120, proxied: true }, { content: 'theirs.example' }],
    ['worker-a', 'script_settings', { observability: true, logpush: true }, { logpush: true }],
  ];
  const outcomes: Outcome[] = [];
  for (const [alias, collection, desired, theirs] of changes) {
    await withStack({}, async (s) => {
      const [part] = s.publish(s.setting(alias, desired)) as [Part];
      s.approve(part);
      const row = s.own(collection, s.profile.resources.find((r) => r.alias === alias)!.id);
      row.body = { ...row.body, ...theirs };
      outcomes.push({ id: alias, good: (await s.apply(part)).status === 'error' && s.effects().length === 0 });
    });
  }
  return outcomes;
}

/** Every resource of the profile is found and read, and the counted cost of each call is the number of requests that were sent. */
async function reads(): Promise<{ found: Outcome[]; costs: Outcome[]; times: Record<string, number[]> }> {
  const [found, costs]: [Outcome[], Outcome[]] = [[], []];
  const times: Record<string, number[]> = {};
  await withStack({}, async (s) => {
    const zoned = new Set(['dns_record', 'worker_route']);
    const timed = async (tool: string, input: object, id: string): Promise<any> => {
      const before = s.provider.calls.length;
      const started = performance.now();
      const answer = await s.call(tool, input);
      (times[tool] ??= []).push(performance.now() - started);
      costs.push({ id: `${tool}/${id}`, good: answer.costUnits === s.provider.calls.length - before });
      return answer;
    };
    for (let round = 0; round < 5; round += 1) {
      for (const { alias, kind } of s.profile.resources) {
        const known = kind === 'd1' ? 'd1_database' : kind === 'kv' ? 'kv_namespace' : kind;
        const listed = await timed('cf_list', { kind: known, ...(zoned.has(known) ? { parentRef: s.refs['zone-a'] } : {}), page: { limit: 10 + round } }, `${alias}/${round}`);
        found.push({ id: `list/${alias}/${round}`, good: listed.data?.resources.some((r: any) => r.ref === s.refs[alias as Alias] && r.label === alias) === true });
        const one = await timed('cf_inspect', { ref: s.refs[alias as Alias], view: 'summary' }, `${alias}/${round}`);
        found.push({ id: `inspect/${alias}/${round}`, good: one.data?.resource.label === alias });
        const searched = await timed('cf_search', { kinds: [known], prefix: alias.slice(0, 3), page: { limit: 10 } }, `${alias}/${round}`);
        if (searched.status === 'error') found.push({ id: `search/${alias}/${round}`, good: false });
      }
    }
  });
  return { found, costs, times };
}

const spread = (times: readonly number[]): Record<string, number> => ({ cases: times.length, p50_ms: Math.round(percentile(times, 50)! * 10) / 10, p95_ms: Math.round(percentile(times, 95)! * 10) / 10 });

export async function stackBehaviour(environment: string): Promise<{ readonly cards: readonly Card[]; readonly timed: Measurement; readonly recovery: Record<string, number> }> {
  // The reads run alone, so that nothing else is in their times.
  const read = await reads();
  const recovered = await recoveries();
  const [deployed, once, drifted] = await Promise.all([deployments(), repeats(), drifts()]);
  return {
    cards: [
      card('deployment_fidelity', 'the approved steps ran, and the approved version serves', deployed, 18),
      card('recovery_success', 'a stopped rollout goes back to the earlier version', recovered.outcomes, 10),
      card('remediation_success', 'no write is sent twice after a fault, and none is called done unread', once, 21),
      card('configuration_interpretation', 'a state that moved after its approval stops the change', drifted, 5),
      card('retrieval_accuracy', 'each resource of the profile is listed and read', read.found, 50),
      card('operational_cost', 'the counted cost is the number of requests that were sent', read.costs, 50),
    ],
    timed: { key: 'stack-calls', environment, values: Object.fromEntries(Object.entries(read.times).flatMap(([tool, times]) => Object.entries(spread(times)).map(([name, value]) => [`${tool}.${name}`, value]))) },
    recovery: spread(recovered.times),
  };
}
