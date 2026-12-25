/** `node --expose-gc tests/C/bench-history.ts` prints one JSON report on more than 50,000 synthetic resources. */
import { evaluateHistory } from "./evaluate-history.ts";

const report = await evaluateHistory({ size: { workers: 600, stores: 500, records: 1100, routes: 300, pages: 100 }, increments: 8, queries: 3000 });
console.log(JSON.stringify({ node: process.version, integration: "mock", rss_mib: Math.round(process.memoryUsage().rss / 1_048_576), ...report }, null, 1));
