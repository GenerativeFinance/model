import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { test } from "node:test";
import { evaluate, load } from "./evaluate.ts";
import { generate } from "./generate.ts";

const CATEGORIES = [
  "failed_release", "queue_congestion", "dependency_outage", "configuration_mismatch", "permission_failure", "delayed_telemetry",
  "sampled_analytics", "cost_anomaly", "false_alarm", "concurrent_incidents", "missing_evidence",
];

/** These are regression limits for invented worlds. Passing them says nothing about a live service. */
for (const window of ["1", "2"]) {
  test(`shadow window ${window}`, { skip: existsSync(new URL(`./cases/window-${window}.cases.json`, import.meta.url)) ? false : "not generated yet" }, async () => {
    const { cases, labels } = load(window);
    assert.deepEqual({ cases, labels }, JSON.parse(JSON.stringify(generate(window))));
    assert.ok(cases.length >= 50);
    for (const category of CATEGORIES) assert.ok(cases.filter((c) => c.category === category).length >= 5, category);
    const { report, results } = await evaluate(window);
    assert.deepEqual([report["status"], report["qualifies"]], ["simulated", false]);
    const wrong = results.filter((r) => {
      const label = labels.find((l) => l.id === r.id)!;
      return r.falseCases > 0 || r.wrong > 0 || r.covered < label.truth.length || JSON.stringify(r.named) !== JSON.stringify(label.nameable)
        || r.recovery.some((x) => x.afterNothing === "recovered" || (!r.unreadable && x.afterRepair !== "recovered") || (x.proposed !== null && x.afterChange !== "simulated_recovery"));
    });
    assert.deepEqual(wrong.map((r) => r.id), []);
    const again = await evaluate(window);
    assert.equal(again.report["results"], report["results"]);
  });
}
