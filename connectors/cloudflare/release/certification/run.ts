// node connectors/cloudflare/release/certification/run.ts [--full]
import { certify } from "./certify.ts";

const started = performance.now();
const evidence = certify();
const text = JSON.stringify(evidence, null, 1);
const failed = evidence.scenarios.filter((item) => !item.passed);
const { scenarios: _scenarios, ...summary } = evidence;
process.stdout.write(`${process.argv.includes("--full") ? text : JSON.stringify({ ...summary, failed }, null, 1)}\n`);
// Time and size differ between machines, so they stay out of the evidence.
process.stderr.write(`${evidence.scenarios.length} rehearsals, ${Math.round(performance.now() - started)} ms, ${text.length} bytes of evidence\n`);
process.exitCode = evidence.statement === "rehearsals_passed" ? 0 : 1;
