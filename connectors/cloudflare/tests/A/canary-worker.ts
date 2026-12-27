/** One process that uses a canary ledger until it is refused. `canary.test.ts` starts several of them at once. */
import { SqliteCanaryLedger } from "../../transport/canary-store.ts";
import { ConnectorError } from "../../contracts/v1/errors.ts";
import type { CanaryKey } from "../../transport/canary.ts";

const [path, key, limit, tries, crash] = process.argv.slice(2) as [string, string, string, string, string];
const ledger = new SqliteCanaryLedger(path);
const at = JSON.parse(key) as CanaryKey;
let sent = 0;
let reason = "";
for (let i = 0; i < Number(tries); i += 1) {
  try {
    const reservation = ledger.reserve(at, Number(limit), "workers.settings.get", "2026-01-01T00:00:01Z");
    sent += 1;
    if (crash === "crash") process.kill(process.pid, "SIGKILL");
    ledger.settle(at, reservation, { outcome: "answered", status: 200, bytes: 1, duration_ms: 1, response_digest: null, rate_remaining: null });
  } catch (error) {
    reason = error instanceof ConnectorError ? error.reason : "other";
    break;
  }
}
process.stdout.write(JSON.stringify({ sent, reason }));
