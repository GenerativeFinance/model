/**
 * How monitoring behaves when the provider answers badly. `node tests/E/reliability.ts` prints the table. Invented worlds.
 *
 * `falseHealth` counts faulty services that were called healthy with a supported claim. It has to stay 0 at every rate.
 * `calmStillClaimed` shows the price: how often a well service can still be called healthy.
 */
import { coverageOf } from "../../metrics/coverage.ts";
import type { SignalResponse } from "../../metrics/query.ts";
import { observe, type Ports } from "../../incident/observe.ts";
import { LIMIT, REGIONS } from "./evaluate.ts";
import { World, scope, type CaseSpec, type Fault } from "./world.ts";

export const MODES = ["rate_limited", "server_error", "malformed", "rows_lost", "error_next_to_data", "sampling_hidden", "connection_lost"] as const;
export type FailureMode = (typeof MODES)[number];
export const RATES = [10, 50, 100] as const;

function rolls(seed: number): () => number {
  let x = seed || 1;
  return () => { x ^= x << 13; x ^= x >>> 17; x ^= x << 5; return (x >>> 0) % 100; };
}

export function spoil(answer: SignalResponse, mode: FailureMode, roll: () => number): SignalResponse {
  const fail = (status: number): SignalResponse => ({ status, retryAfterSeconds: 1, bytes: 10, body: null });
  if (mode === "rate_limited") return fail(429);
  if (mode === "server_error") return fail(503);
  if (mode === "malformed") return { ...answer, body: { data: { viewer: "?" }, success: true, result: "?" } };
  const body = structuredClone(answer.body) as { errors?: unknown; data?: { viewer: { accounts: Record<string, { avg?: unknown }[]>[] } } };
  if (mode === "error_next_to_data") return { ...answer, body: { ...body, errors: [{ message: "partial" }], success: false } };
  for (const account of body.data?.viewer.accounts ?? []) for (const [name, rows] of Object.entries(account)) {
    if (mode === "rows_lost") account[name] = rows.filter(() => roll() >= 50);
    if (mode === "sampling_hidden") for (const row of rows) delete row.avg;
  }
  return { ...answer, body };
}

function broken(world: World, mode: FailureMode, rate: number, seed: number): Ports {
  const roll = rolls(seed);
  const through = async (work: () => Promise<SignalResponse>): Promise<SignalResponse> => {
    const answer = await work();
    if (roll() >= rate) return answer;
    if (mode === "connection_lost") throw new Error("reset");
    return spoil(answer, mode, roll);
  };
  return {
    signals: { send: (r) => through(() => world.signals.send(r)) }, reads: { read: (...a) => through(() => world.reads.read(...a)) }, events: world.events,
    settings: (t) => world.settings(t), probe: (id) => world.probe(id), bindings: (ref) => world.bindings(ref), usage: (ref) => world.usage(ref), review: () => null,
  };
}

export interface ReliabilityRow { readonly mode: FailureMode; readonly ratePercent: number; readonly faulty: number; readonly falseHealth: number; readonly calm: number; readonly calmStillClaimed: number; readonly calmCalledSick: number }

const WORKERS = ["worker-a", "worker-b", "worker-c"] as const;
export async function reliability(each = 6): Promise<ReliabilityRow[]> {
  const out: ReliabilityRow[] = [];
  for (const mode of MODES) for (const ratePercent of RATES) {
    let faulty = 0, falseHealth = 0, calm = 0, calmStillClaimed = 0, calmCalledSick = 0;
    for (let i = 0; i < each; i += 1) {
      const ref = WORKERS[i % 3] ?? "worker-a", seed = 5_000 + i * 31, kind = (["release", "permission", "database"] as const)[i % 3] ?? "release";
      for (const faults of [[], [{ kind, ref, ago: 45, share: 2_000 }]] as Fault[][]) {
        const spec: CaseSpec = { id: "r", category: "r", seed, traffic: 20_000, sample: 1, faults }, world = new World(spec);
        const snapshot = await observe(scope(), world.specs(), broken(world, mode, ratePercent, seed + ratePercent), world.clock, { ...LIMIT, deadline: world.clock.now() + 60_000 }, REGIONS);
        for (const name of WORKERS) {
          const facts = snapshot.services.get(name);
          if (!facts) throw new Error("service lost");
          const claimed = coverageOf(facts, snapshot.timeline, snapshot.at).healthClaim === "supported";
          if (faults.length === 0) { calm += 1; calmStillClaimed += Number(claimed); calmCalledSick += Number(!["healthy", "unknown"].includes(facts.verdict.state)); }
          else if (name === ref) { faulty += 1; falseHealth += Number(claimed); }
        }
      }
    }
    out.push({ mode, ratePercent, faulty, falseHealth, calm, calmStillClaimed, calmCalledSick });
  }
  return out;
}

if (process.argv[1]?.endsWith("reliability.ts")) for (const row of await reliability(12)) process.stdout.write(`${JSON.stringify(row)}\n`);
