/** Time and memory of the three converters on 100 and 1,000 DNS records. `node tests/B/parity/timing.ts`. integration: mock */
import { spawnSync } from "node:child_process";
import { convert, inventoryOf, STATE, type Who, worldOf } from "./run.ts";

const [who, size] = process.argv.slice(2) as [Who | undefined, string | undefined];
if (who && size) {
  const base = worldOf("one");
  // Each record is in the profile, so that all three converters have the same work.
  const more = Array.from({ length: Number(size) - 1 }, (_, i) => ({ alias: `rec-${i}`, label: `rec-${i}`, kind: "dns_record" as const, id: `rec-${i}`, zone: "zone-a", access: "read" as const }));
  const w = { ...base, profile: { ...base.profile, resources: [...base.profile.resources, ...more] } };
  const rows = more.map((r, i) => ({ id: r.id, type: "A", name: `h${i}.{domain}`, content: `203.0.113.${i % 250}`, proxied: true }));
  const inventory = await inventoryOf(w, [{ do: "add", list: "dns.list", at: "zone", rows }]);
  const times: number[] = [];
  const before = process.memoryUsage().rss;
  for (let i = 0; i < 60; i++) {
    const start = performance.now();
    const { snapshot } = convert(who, w, w.profile, inventory);
    if (i >= 10) times.push(performance.now() - start);
    if (snapshot.sections.dns.items.length !== Number(size)) throw new Error("not all records were converted");
  }
  times.sort((a, b) => a - b);
  process.stdout.write(`${who.padEnd(10)} records=${size.padStart(4)} runs=50 p50_ms=${times[25]!.toFixed(1)} p95_ms=${times[47]!.toFixed(1)} peak_rss_mb=${Math.round(process.resourceUsage().maxRSS / 1024)} rss_before_mb=${Math.round(before / 2 ** 20)}\n`);
} else {
  const others = (["inventory", "mcp"] as const).filter((name) => {
    if (STATE[name] !== "absent") return true;
    console.log(`${name} benchmark=not_run converter_absent`);
    return false;
  });
  for (const n of ["100", "1000"]) for (const one of ["canonical", ...others]) {
    const { stdout, stderr, status } = spawnSync(process.execPath, ["--no-warnings", import.meta.filename, one, n], { encoding: "utf8" });
    if (status !== 0) throw new Error(stderr);
    process.stdout.write(stdout);
  }
}
