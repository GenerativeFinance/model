/** One process that uses a canary ledger until it is refused. `canary.test.ts` starts several of them at once. */
import { SqliteCanaryLedger } from "../../transport/canary-store.ts";
import { ConnectorError } from "../../contracts/v1/errors.ts";
import type { CanaryKey } from "../../transport/canary.ts";

const [path, key, limit, tries, crash] = process.argv.slice(2) as [string, string, string, string, string];
const at = JSON.parse(key) as CanaryKey;
let sent = 0;
/**
 * Two loops without a pause can keep each other from the file for longer than the ledger waits. It then refuses and has
 * written nothing, so the same step may be tried again.
 */
function patiently<T>(step: () => T, onRetry?: () => void): T {
  for (let left = 20; ; left -= 1) {
    try {
      return step();
    } catch (error) {
      if (left === 0 || !(error instanceof ConnectorError) || error.reason !== "dependency_failed") throw error;
      onRetry?.();
    }
  }
}
// Opening runs schema statements and can hit the same SQLite lock as reserve.
const ledger = patiently(() => new SqliteCanaryLedger(path), () => process.send?.("open_retried"));
let reason = "";
for (let i = 0; i < Number(tries); i += 1) {
  try {
    const reservation = patiently(() => ledger.reserve(at, Number(limit), "workers.settings.get", "2026-01-01T00:00:01Z"));
    sent += 1;
    if (crash === "crash") process.kill(process.pid, "SIGKILL");
    patiently(() => ledger.settle(at, reservation, { outcome: "answered", status: 200, bytes: 1, duration_ms: 1, response_digest: null, rate_remaining: null }));
  } catch (error) {
    reason = error instanceof ConnectorError ? error.reason : "other";
    break;
  }
}
ledger.close();
process.stdout.write(JSON.stringify({ sent, reason }));
