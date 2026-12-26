/** What the ledger itself refuses, asked directly. Later checks would stop most of this as well. integration: mock */
import assert from "node:assert/strict";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { test, type TestContext } from "node:test";
import { stamp } from "../../policy/shape.ts";
import { sign, World } from "./world.ts";

function world(t: TestContext): World {
  const w = new World();
  t.after(() => w.close());
  return w;
}
const release = (halt_seq: number) => sign("operator", { contract: "gefi.cloudflare.halt-release.v1", halt_seq });

test("an approval is stored only when it fits the live profile and its own time", (t) => {
  const w = world(t);
  const good = w.approval(w.plan());
  const record = (edit: object) => () => w.ledger.recordApproval(sign("reviewer", { ...good, ...edit }));
  assert.throws(record({ principal: { ...good.principal, id: "reviewer-one" } }), { code: "reviewer_denied" }, "for the reviewer's own work");
  assert.throws(record({ profile_digest: "0".repeat(64) }), { code: "approval_mismatch" }, "of another profile");
  assert.throws(record({ issued_at: stamp(w.now + 1) }), { code: "approval_expired" }, "from the future");
  record({})();
});

test("the release of a halt works once, and an earlier one never ends a later halt", (t) => {
  const w = world(t);
  const first = w.ledger.engageHalt();
  w.ledger.releaseHalt(release(first));
  const { epoch } = w.ledger.status();
  assert.throws(() => w.ledger.releaseHalt(release(first)), { code: "halt_release_invalid" }, "nothing is halted");
  assert.equal(w.ledger.status().epoch, epoch, "and every approval keeps its epoch");
  assert.notEqual(w.ledger.engageHalt(), first);
  assert.throws(() => w.ledger.releaseHalt(release(first)), { code: "halt_release_invalid" });
  assert.equal(w.ledger.status().halted, true);
});

test("a profile that is not there, or that was edited in the file, authorizes nothing", (t) => {
  const w = world(t);
  const good = w.approval(w.plan());
  assert.throws(() => w.ledger.recordApproval(sign("reviewer", { ...good, environment: "staging" })), { code: "profile_unknown" });
  const file = new DatabaseSync(join(w.dir, "authority.sqlite"));
  file.exec("UPDATE profiles SET body = replace(body, '\"calls_per_day\":1000000', '\"calls_per_day\":999999')");
  file.close();
  assert.throws(() => w.ledger.recordApproval(sign("reviewer", good)), { code: "integrity_failed" });
});
