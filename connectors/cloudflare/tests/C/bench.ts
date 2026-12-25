/** `node --expose-gc tests/C/bench.ts` prints one JSON report. Figures are for this machine and synthetic data only. */
import { evaluate } from "./evaluate.ts";

const report = await evaluate({ walks: 1000, negatives: 1000, faultRounds: 5 });
console.log(JSON.stringify({ node: process.version, integration: "mock", rss_mib: Math.round(process.memoryUsage().rss / 1_048_576), ...report }, null, 2));
