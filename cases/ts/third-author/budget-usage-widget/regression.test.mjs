import test from "node:test";
import assert from "node:assert/strict";

const variant = process.env.VARIANT;
const { allocateEvenly, budgetWidget } = await import(`./${variant}/budget-widget.ts`);

test("the widget reports exact amounts", () => {
  assert.deepEqual(allocateEvenly(1000, 3), [334, 333, 333]);
  const widget = budgetWidget({ name: "Travel", limitCents: 30000, spentCents: [1999, 8001, 5] });
  assert.equal(widget.spent, "100.05");
  assert.equal(widget.remaining, "199.95");
  assert.equal(widget.barStyle, "width: 33.4%");
  const over = budgetWidget({ name: "Food", limitCents: 100, spentCents: [105] });
  assert.equal(over.remaining, "-0.05");
  assert.equal(over.overLimit, true);
});
