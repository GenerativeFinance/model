/**
 * How the cost of the audit grows with its length: node tests/B/audit-timing.ts [events …]
 *
 * It fills one chain with refusals and measures what a reviewer and an operator do with it. Twice the events should take
 * about twice the time. Another growth is a fault. No test depends on it. integration: mock
 */
import { generateKeyPairSync } from "node:crypto";
import { statSync } from "node:fs";
import { join } from "node:path";
import { performance } from "node:perf_hooks";
import { checkArchive, makeArchive } from "../../audit/archive.ts";
import { Checkpoints, examine, readCheckpoints } from "../../audit/checkpoint.ts";
import { backUp } from "../../audit/recovery.ts";
import { exportChain, gaps, verifyExport } from "../../audit/review.ts";
import { Ledger } from "../../policy/ledger.ts";
import { HostKeys, HostSigner } from "../../policy/signer.ts";
import { World } from "./world.ts";

const sizes = process.argv.slice(2).map(Number).filter((n) => n > 0);
const rows: Record<string, string | number>[] = [];
for (const events of sizes.length ? sizes : [2_000, 4_000, 8_000]) {
  const w = new World();
  try {
    const signer = new HostSigner("host", generateKeyPairSync("ed25519").privateKey.export({ type: "pkcs8", format: "pem" }).toString());
    const keys = new HostKeys({ host: signer.publicKey });
    const path = join(w.dir, "points.jsonl");
    const points = new Checkpoints(path, signer, keys, null, w.clock);
    const row: Record<string, string | number> = { events };
    const time = <T>(what: string, work: () => T): T => {
      const start = performance.now();
      const made = work();
      row[`${what}_ms`] = +(performance.now() - start).toFixed(1);
      return made;
    };
    time("write_all", () => { for (let i = 0; i < events; i++) w.ledger.refuse("demo-gefi-agent", "request_malformed"); });
    const noted = time("checkpoint", () => points.record(w.ledger, null));
    const chain = w.ledger.journal.chains().toSorted((a, b) => (w.ledger.journal.head(b)?.seq ?? 0) - (w.ledger.journal.head(a)?.seq ?? 0))[0]!;
    const { lines, head } = time("export", () => exportChain(w.ledger.journal, chain));
    time("check_export", () => verifyExport(lines, head!));
    time("find_gaps", () => gaps(w.ledger));
    time("examine", () => examine(w.ledger.path, readCheckpoints(path, keys, noted)));
    const folder = join(w.dir, "archive");
    time("make_archive", () => makeArchive(w.ledger, { path, keys, noted }, signer, folder, null, "mock", w.now));
    if (time("check_archive", () => checkArchive(folder, keys)).problems.length > 0) throw new Error("the archive is not sound");
    time("back_up", () => backUp(w.ledger, join(w.dir, "backup"), [], w.now));
    w.ledger.close();
    w.adopt(time("open_again", () => new Ledger(join(w.dir, "authority.sqlite"), w.keyring, w.clock)));
    row["file_kib"] = Math.round(statSync(join(w.dir, "authority.sqlite")).size / 1024);
    rows.push(row);
  } finally {
    w.close();
  }
}
console.table(Object.keys(rows[0]!).map((what) => ({ what, ...Object.fromEntries(rows.map((r) => [String(r["events"]), r[what]])) })));
