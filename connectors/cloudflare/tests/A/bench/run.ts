/**
 * Offline benchmark with mock transports: `npm run bench`. Numbers depend on the machine; request counts do not.
 * Network time is not part of any number.
 */
import { spawnSync } from "node:child_process";
import { cpus } from "node:os";
import { fileURLToPath } from "node:url";
import { canonical, createConnector, OPERATIONS, TOOLS } from "../../../index.ts";
import type { Json, ProviderRequest, Result } from "../../../index.ts";
import { buildRest } from "../../../transport/providers/rest.ts";
import { buildWithSdk } from "../../../transport/providers/sdk.ts";
import { ACCOUNT_ID, common, demoContext, demoPorts, MemoryBudget, MockTransport, ok, RESOURCES, WORKER_SETTINGS } from "../../../testing.ts";
import { RateAccountant } from "../../../transport/ratelimit.ts";

const lease = { id: "lease-1", fencingToken: 1, expiresAtMs: Number.MAX_SAFE_INTEGER };
const uuid = (i: number) => `00000000-0000-4000-8000-${String(i).padStart(12, "0")}`;
const databases = Array.from({ length: 500 }, (_, i) => ({ ...RESOURCES[4]!, ref: `db-x${i}`, nativeId: uuid(i), label: `database ${i}` }));
const context = demoContext({ lease, resources: [...RESOURCES, ...databases] });
const fixedClock = { now: () => Date.parse("2026-01-01T00:00:00Z"), after: () => () => {}, random: () => 0.5 };
const rates = () => new RateAccountant({ rest: Number.MAX_SAFE_INTEGER });

const reply = (request: ProviderRequest) => {
  const url = new URL(request.url);
  if (!url.pathname.endsWith("/d1/database")) return ok(WORKER_SETTINGS);
  const [page, size] = [Number(url.searchParams.get("page") ?? 1), Number(url.searchParams.get("per_page"))];
  return ok(databases.slice((page - 1) * size, page * size).map((d) => ({ uuid: d.nativeId })), { total_count: databases.length });
};
const inspect = { tool: "cf_inspect", input: { ...common(), ref: "ref-a", view: "summary" } };

async function measure(name: string, count: number, work: (i: number) => unknown): Promise<Json> {
  for (let i = 0; i < Math.min(count, 200); i += 1) await work(i);
  globalThis.gc?.();
  const heap = process.memoryUsage().heapUsed;
  const times: number[] = [];
  for (let i = 0; i < count; i += 1) {
    const start = performance.now();
    await work(i);
    times.push((performance.now() - start) * 1000);
  }
  globalThis.gc?.();
  times.sort((a, b) => a - b);
  const at = (q: number) => Math.round(times[Math.min(count - 1, Math.floor(count * q))]!);
  return { name, count, medianMicros: at(0.5), p99Micros: at(0.99), retainedKiB: Math.round((process.memoryUsage().heapUsed - heap) / 1024) };
}

const session = () => {
  const transport = new MockTransport(reply);
  const journal = { append: async () => ({ auditId: "audit-1" }) };
  const ports = demoPorts(transport, { budget: new MemoryBudget(Number.MAX_SAFE_INTEGER), journal });
  const { invoke } = createConnector({ clock: fixedClock, rates: rates() });
  return { transport, call: (request: unknown): Promise<Result> => invoke(context, request, ports) };
};
const one = session();
const listed = await one.call({ tool: "cf_list", input: { ...common(), kind: "d1_database", page: { limit: 100 } } });
if (listed.status !== "ok") throw new Error(JSON.stringify(listed));
const settings = OPERATIONS.get("workers.settings.get")!;
const build = { operation: settings, target: RESOURCES[2]!, path: { account_id: ACCOUNT_ID, script_name: "worker-a" }, query: {}, body: undefined, page: null };

const results: Json[] = [
  await measure("validate one request", 5000, () => TOOLS.cf_inspect.input.parse(inspect.input)),
  await measure("dispatch: inspect with one mock request", 2000, async () => { const r = await one.call(inspect); if (r.status !== "ok") throw new Error(); one.transport.requests.length = 0; }),
  await measure("dispatch: refused foreign handle", 2000, () => one.call({ ...inspect, input: { ...inspect.input, ref: "ref-b" } })),
  await measure("serialize 100 resources", 2000, () => canonical(listed)),
  await measure("build a read with the REST map", 2000, () => buildRest(build)),
  await measure("build a read with the official SDK", 1000, () => buildWithSdk(build)),
];

const paged = session();
const begin = performance.now();
let cursor: string | null = null;
let items = 0;
let calls = 0;
do {
  const result: Result = await paged.call({ tool: "cf_list", input: { ...common(), kind: "d1_database", page: { limit: 100, ...(cursor ? { cursor } : {}) } } });
  if (result.status !== "ok" || result.tool !== "cf_list") throw new Error(JSON.stringify(result));
  items += result.data!.resources.length;
  cursor = result.coverage.nextCursor;
  calls += 1;
} while (cursor);
const paging = { items, calls, providerRequests: paged.transport.requests.length, millis: Math.round(performance.now() - begin) };

// One page of 100 out of an account with 10,000 databases.
const many = Array.from({ length: 10_000 }, (_, i) => ({ ...RESOURCES[4]!, ref: `db-y${i}`, nativeId: uuid(i), label: `database ${i}` }));
// The provider lists them in the opposite order, so a search from the start would be at its slowest.
const reversed = many.toReversed();
const large = demoContext({ lease, resources: [...RESOURCES, ...many] });
const largePorts = demoPorts(new MockTransport((request) => {
  const query = new URL(request.url).searchParams;
  const size = Number(query.get("per_page"));
  const from = (Number(query.get("page") ?? 1) - 1) * size;
  return ok(reversed.slice(from, from + size).map((d) => ({ uuid: d.nativeId })), { total_count: many.length });
}), { budget: new MemoryBudget(Number.MAX_SAFE_INTEGER) });
const largeConnector = createConnector({ clock: fixedClock, rates: rates() });
results.push(await measure("dispatch: list 100 of 10,000", 200, async () => {
  const result = await largeConnector.invoke(large, { tool: "cf_list", input: { ...common(), kind: "d1_database", page: { limit: 100 } } }, largePorts);
  if (result.status !== "ok") throw new Error(JSON.stringify(result));
}));

const busy = session();
const start = performance.now();
await Promise.all(Array.from({ length: 1000 }, () => busy.call(inspect)));
const concurrent = { calls: 1000, providerRequests: busy.transport.requests.length, millis: Math.round(performance.now() - start) };

/** Time and memory of a fresh process that only loads the module. */
const cold = (label: string, module: string) => {
  const code = `const t=performance.now();await import(${JSON.stringify(module)});console.log(JSON.stringify([performance.now()-t,process.memoryUsage().rss]))`;
  const runs = Array.from({ length: 5 }, () => JSON.parse(spawnSync(process.execPath, ["--input-type=module", "-e", code], { cwd: fileURLToPath(new URL("../../../", import.meta.url)) }).stdout.toString()) as [number, number]);
  runs.sort((a, b) => a[0] - b[0]);
  return { label, medianMillis: Math.round(runs[2]![0]), rssMiB: Math.round(runs[2]![1] / 1024 / 1024) };
};
const dist = new URL("../../../dist/index.js", import.meta.url).href;
console.log(JSON.stringify({
  integration: "mock", node: process.version, cpu: cpus()[0]?.model ?? null, results, paging, concurrent,
  coldStart: [cold("connector (built)", dist), cold("official SDK", "cloudflare"), cold("nothing", "node:fs")],
}, null, 2));
