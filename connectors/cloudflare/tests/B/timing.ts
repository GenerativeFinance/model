/**
 * How long the decisions of the authority take on this machine: node tests/B/timing.ts
 *
 * Everything outside is a fake that answers at once, so these are the costs of the checks and of the durable records
 * alone. They say nothing about a real provider. No test depends on them. integration: mock
 */
import { performance } from "node:perf_hooks";
import { generateKeyPairSync, randomBytes } from "node:crypto";
import { cpus } from "node:os";
import { References } from "../../identity/profile.ts";
import { shortfalls } from "../../inventory/coverage.ts";
import { refFor } from "../../inventory/identity.ts";
import { verifySnapshot } from "../../inventory/snapshot.ts";
import { problems } from "../../posture/review.ts";
import { assessInventory } from "../../posture/from-inventory.ts";
import { HostKeys, HostSigner } from "../../policy/signer.ts";
import { fixedClock, FakeCloud, scan } from "../C/cloud.ts";
import { expectation } from "./posture.cases.ts";
import { NOW, profileOf, sign, World } from "./world.ts";

const rows: { what: string; runs: number; p50_ms: string; p95_ms: string; per_second: number }[] = [];
async function time(what: string, runs: number, once: (i: number) => unknown): Promise<void> {
  for (let i = 0; i < Math.min(20, runs); i++) await once(-1 - i);
  const took: number[] = [];
  for (let i = 0; i < runs; i++) {
    const start = performance.now();
    await once(i);
    took.push(performance.now() - start);
  }
  const sorted = took.toSorted((a, b) => a - b);
  const at = (q: number): string => sorted[Math.min(runs - 1, Math.floor(q * runs))]!.toFixed(3);
  const row = { what, runs, p50_ms: at(0.5), p95_ms: at(0.95), per_second: Math.round((1000 * runs) / took.reduce((a, b) => a + b, 0)) };
  rows.push(row);
  if (process.env["PROGRESS"]) console.error(row);
}
const expect = (ok: boolean): void => { if (!ok) throw new Error("the measured call did not do what it should"); };

const w = new World();
try {
  await time("allowed read", 1000, async () => expect((await w.send(w.read())).status === "ok"));
  await time("refused read of another project's resource", 1000, async () => expect((await w.send(w.read({ ref: w.ref("worker-a", "demo-two") }))).status !== "ok"));
  await time("record one approval", 500, () => { w.approve(w.plan()); });
  await time("whole change: approval, reservation, fake effect, record", 300, async () => {
    w.provider.state.clear();
    const plan = w.plan({}, "worker-a");
    expect((await w.send(w.change(plan, w.approve(plan)))).status === "ok");
  });
  const signer = new HostSigner("host", generateKeyPairSync("ed25519").privateKey.export({ type: "pkcs8", format: "pem" }).toString());
  const keys = new HostKeys({ host: signer.publicKey });
  const statement = signer.sign({ demo: "x".repeat(500) });
  const envelope = sign("reviewer", w.approval(w.plan()));
  await time("check a shared-secret signature", 2000, () => w.keyring.verify(envelope, "reviewer"));
  await time("check a public-key signature", 1000, () => keys.verify(statement));
} finally {
  w.close();
}

const profile = profileOf("demo-gefi");
const references = new References(randomBytes(32));
const refs = Object.fromEntries(references.all(profile).map((t) => [t.type === "scope" ? t.alias : t.resource.alias, t.ref]));
for (const records of [100, 1000]) {
  const zone = profile.zones[0]!.id;
  const cloud = new FakeCloud().item("zones.get", zone, { id: zone, name: "example.com", account: { id: profile.account.id } });
  cloud.list("dns.list", zone, Array.from({ length: records }, (_, i) => ({ id: `rec-${i}`, type: "A", name: `h${i}.example.com`, content: `203.0.113.${i % 250}`, proxied: i % 2 === 0 })));
  const scope = { project: "demo-gefi", profile: "reader", policyRevision: "p1", revoked: false, accounts: [{ alias: "main", id: profile.account.id, env: "dev", isolation: "dedicated" as const, zones: [{ alias: "shop", id: zone }] }] };
  const { snapshot } = await scan({ cloud, scope, clock: fixedClock(NOW * 1000) });
  await time(`posture of ${records} DNS records from an inventory`, 20, () => expect(problems(assessInventory(profile, references, { account: "main", zones: { "zone-a": "shop" } }, snapshot, { verifySnapshot, shortfalls, refFor }, expectation(refs), NOW + 60).assessment).length > 0));
}
console.log(`Node ${process.version}, ${cpus().length} x ${cpus()[0]?.model ?? "unknown"}, integration: mock`);
console.table(rows);
