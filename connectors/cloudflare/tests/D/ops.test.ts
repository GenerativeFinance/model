import assert from "node:assert/strict";
import { test } from "node:test";
import { digest } from "../../plans/core.ts";
import { World } from "../../release/certification/world.ts";
import { Journal, MemoryStore } from "../../release/journal.ts";
import { DailyBudget, readOpsStatus } from "../../release/ops.ts";
import { copy, fixture, refuses } from "./helpers.ts";

const { halted, limits } = fixture("ops-status.json");
const NOW = "2026-01-01T00:00:30Z";
const ready = copy(halted);
ready.health.mode = "ready";
ready.health.checks = ready.health.checks.map((item: any) => ({ name: item.name, status: "ok", code: null }));

test("work goes on only with a fresh report in which every check is ok", () => {
  assert.deepEqual(readOpsStatus(ready, NOW, 60), { epoch: 1, halted: null });
  assert.deepEqual(readOpsStatus(halted, NOW, 60), { epoch: 1, halted: "emergency_halt" });
  const edit = (change: (status: any) => void, now = NOW): string | null => {
    const status = copy(ready);
    change(status);
    return readOpsStatus(status, now, 60).halted;
  };
  assert.equal(edit((status) => (status.health.checks[1].status = "failed")), "ops_not_ready");
  assert.equal(edit((status) => (status.health.mode = "stopped")), "ops_not_ready");
  assert.equal(edit((status) => status.health.checks.shift()), "ops_status_unreadable");
  assert.equal(edit((status) => (status.health.contract = "v2")), "ops_status_unreadable");
  assert.equal(edit((status) => (status.health.checks = null)), "ops_status_unreadable");
  assert.equal(edit((status) => (status.health.at = "now")), "ops_status_unreadable");
  assert.equal(edit((status) => delete status.note_elsewhere), "ops_status_unreadable");
  assert.equal(edit(() => undefined, "2026-01-01T00:02:00Z"), "ops_status_stale");
  assert.equal(edit(() => undefined, "2025-12-31T23:59:00Z"), "ops_status_stale");
  for (const nothing of [null, {}, "ok", []]) assert.equal(readOpsStatus(nothing, NOW, 60).halted, "ops_status_unreadable");
});

test("the daily amount is shared by all jobs, reserved once per job, and never given back", () => {
  const journal = new Journal(new MemoryStore());
  const budget = new DailyBudget(limits, journal);
  const [a, b, c] = ["a", "b", "c"].map((name) => digest(name)) as [string, string, string];
  assert.equal(budget.reserve(a, 2000, NOW), null);
  assert.equal(budget.reserve(a, 2000, NOW), null);
  assert.equal(budget.reserve(b, 501, NOW), "daily_cap_reached");
  assert.equal(new DailyBudget(limits, journal).reserve(c, 500, NOW), null);
  assert.equal(budget.reserve(b, 1, NOW), "daily_cap_reached");
  assert.equal(budget.reserve(b, 0, NOW), null);
  assert.equal(budget.reserve(b, 2500, "2026-01-02T00:00:00Z"), null);
  assert.equal(budget.reserve(b, 1, "2026-01-03T00:00:00Z"), "limits_expired");
  assert.equal(budget.reserve(b, 1, "2025-12-31T23:59:59Z"), "limits_expired");
  assert.equal(new DailyBudget({ ...limits, hosted_approval: null }, journal).reserve(b, 0, NOW), null);
  assert.equal(new DailyBudget({ ...limits, hosted_approval: null }, journal).reserve(b, 1, NOW), "hosted_use_not_approved");
  refuses("invalid", () => new DailyBudget({ ...limits, hosted_microusd_per_day: "2500" }, journal));
});

test("the engine stops for the halt and the budget of the operations module", () => {
  const change = { ref: "ref-new-kv", kind: "kv_namespace", action: "create", desired: { name: "fresh" } };
  const stopped = new World();
  stopped.authority.stop = readOpsStatus(halted, NOW, 60).halted;
  assert.deepEqual([stopped.approved([change]).report.reason, stopped.cloud.commands], ["emergency_halt", 0]);
  const poor = new World();
  poor.budget = new DailyBudget({ ...limits, hosted_microusd_per_day: 999 }, poor.journal);
  assert.deepEqual([poor.approved([change]).report.waiting, poor.cloud.commands], ["daily_cap_reached", 0]);
});
