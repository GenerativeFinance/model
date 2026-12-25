import test from "node:test";
import assert from "node:assert/strict";

const variant = process.env.VARIANT;
const { createTrackingProjection } = await import(`./${variant}/tracking.ts`);

const scan = (scan_id, status, hour, location) =>
  ({ scan_id, parcel_id: "p1", status, scanned_at: `2031-03-04T${hour}:00:00Z`, location });

test("the parcel view shows the most recent scan", () => {
  const feed = createTrackingProjection();
  feed.apply(scan("a", "label_created", "08", "Depot"));
  feed.apply(scan("c", "delivered", "15", "Door"));
  feed.apply(scan("b", "in_transit", "11", "Hub"));
  const view = feed.view("p1");
  assert.deepEqual(view.history, ["label_created", "in_transit", "delivered"]);
  assert.equal(view.status, "delivered");
  assert.equal(view.location, "Door");
});
