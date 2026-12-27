/** The rules that make a profile, a key, a plan and an approval usable at all, one at a time. integration: mock */
import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { test } from "node:test";
import { assertDisjoint, parseProfile, References } from "../../identity/profile.ts";
import { Cursors } from "../../policy/cursor.ts";
import { parseApproval, parsePlan } from "../../policy/documents.ts";
import { Keyring } from "../../policy/keyring.ts";
import { stamp } from "../../policy/shape.ts";
import { type Draft, hex, KEYS, NOW, profileOf, World } from "./world.ts";

const parse = (edit: (p: Draft) => void, issuer?: string) => () => parseProfile(profileOf("demo-gefi", "dev", edit), issuer);

test("a profile that is contradictory in one place is no profile", () => {
  assert.doesNotThrow(parse(() => undefined, "issuer-one"));
  assert.doesNotThrow(parse((p) => { p.expires_at = stamp(NOW - 3600 + 90 * 86_400); }, "issuer-one"), "it lasts as long as it may");
  const resource = (p: Draft, alias: string) => p.resources.find((r) => r.alias === alias)!;
  const cases: [string, string, (p: Draft) => void][] = [
    ["it ends when it begins", "document_malformed", (p) => { p.expires_at = p.not_before; }],
    ["it ends before it begins", "document_malformed", (p) => { p.expires_at = stamp(NOW - 7200); }],
    ["it lasts too long", "document_malformed", (p) => { p.expires_at = stamp(NOW - 3600 + 90 * 86_400 + 1); }],
    ["one alias for the account and a resource", "document_malformed", (p) => { resource(p, "worker-a").alias = p.account.alias; }],
    ["one alias for two resources", "document_malformed", (p) => { resource(p, "queue-a").alias = "worker-a"; }],
    ["one zone under two names", "document_malformed", (p) => { p.zones.push({ alias: "zone-b", id: p.zones[0]!.id }); }],
    ["one caller with two sets of rights", "document_malformed", (p) => { p.principals.push({ ...p.principals[0]!, sensitive: true }); }],
    ["one caller as an agent and as a person", "document_malformed", (p) => { p.principals.push({ ...p.principals[0]!, kind: "human" }); }],
    ["two credentials for one role", "document_malformed", (p) => { p.vault[1] = { role: "reader", handle: "vault://demo-gefi/dev/other" }; }],
    ["one credential for two roles", "document_malformed", (p) => { p.vault[1] = { ...p.vault[1]!, handle: p.vault[0]!.handle }; }],
    ["an operation twice", "document_malformed", (p) => { p.operations.push({ ...p.operations[0]! }); }],
    ["the credential of another project", "credential_mismatch", (p) => { p.vault[0]!.handle = "vault://demo-two/dev/reader"; }],
    ["the credential of another environment", "credential_mismatch", (p) => { p.vault[0]!.handle = "vault://demo-gefi/prod/reader"; }],
    ["an identifier of the wrong form", "identifier_malformed", (p) => { resource(p, "d1-a").id = "../d1"; }],
    ["a record without its zone", "document_malformed", (p) => { resource(p, "dns-a").zone = null; }],
    ["a queue in a zone", "document_malformed", (p) => { resource(p, "queue-a").zone = "zone-a"; }],
    ["a zone that the profile does not have", "document_malformed", (p) => { resource(p, "dns-a").zone = "zone-x"; }],
    ["the account as its own resource", "document_malformed", (p) => { p.resources.push({ ...resource(p, "queue-a"), alias: "all", kind: "account", id: p.account.id }); }],
    ["a zone with the identifier of another one", "document_malformed", (p) => { p.resources.push({ ...resource(p, "dns-a"), alias: "mine", kind: "zone", id: hex("elsewhere") }); }],
    ["one resource under two names", "document_malformed", (p) => { p.resources.push({ ...resource(p, "worker-a"), alias: "again", access: "read" }); }],
    ["a caller who reviews", "role_separation_violated", (p) => { p.reviewers.push("demo-gefi-agent"); }],
    ["a caller who signed the profile", "role_separation_violated", (p) => { p.principals[0]!.id = "issuer-one"; }],
    ["a reviewer who signed the profile", "role_separation_violated", (p) => { p.reviewers.push("issuer-one"); }],
  ];
  for (const [name, code, edit] of cases) assert.throws(parse(edit, "issuer-one"), { code }, name);
});

test("two projects share neither a resource nor a caller", () => {
  const [one, two] = [profileOf("demo-gefi"), profileOf("demo-two")];
  assert.doesNotThrow(() => assertDisjoint(one, two));
  assert.throws(() => assertDisjoint(one, profileOf("demo-two", "dev", (p) => { p.resources[0]!.id = one.resources[0]!.id; })), { code: "profile_conflict" });
  assert.throws(() => assertDisjoint(one, profileOf("demo-two", "dev", (p) => { p.principals[0]!.id = one.principals[0]!.id; })), { code: "profile_conflict" });
  assert.throws(() => assertDisjoint(one, profileOf("demo-gefi", "staging", (p) => { p.resources[0]!.id = one.resources[0]!.id; })), { code: "profile_conflict" }, "nor two environments a resource");
  assert.doesNotThrow(() => assertDisjoint(one, profileOf("demo-gefi", "staging")), "the same caller in two environments of one project");
});

test("keys that are too short or play two roles are refused", () => {
  const key = KEYS["reviewer-key"]!;
  assert.doesNotThrow(() => new Keyring({ a: key }));
  assert.throws(() => new Keyring({ a: { ...key, secret: randomBytes(31) } as never }), { code: "signature_invalid" });
  assert.throws(() => new Keyring({ a: { ...key, kind: "agent" } as never }), { code: "role_separation_violated" });
  assert.throws(() => new Keyring({ a: { ...key, kind: "service" } as never }), { code: "role_separation_violated" });
  assert.throws(() => new Keyring({ a: key, b: { ...KEYS["issuer-key"]!, actor: key.actor } }), { code: "role_separation_violated" });
  assert.throws(() => new Keyring({ a: key, b: { ...KEYS["issuer-key"]!, secret: (key as unknown as { secret: Buffer }).secret } as never }));
  for (const size of [0, 16, 31, 33]) assert.throws(() => new Cursors(randomBytes(size)), { code: "signature_invalid" }, String(size));
  assert.throws(() => new References(randomBytes(31)), { code: "signature_invalid" });
});

test("a plan or an approval that ends before it begins is refused on sight", (t) => {
  const w = new World();
  t.after(() => w.close());
  const plan = w.plan();
  assert.doesNotThrow(() => parsePlan(plan));
  for (const end of [NOW, NOW - 1]) assert.throws(() => parsePlan({ ...plan, created_at: stamp(NOW), expires_at: stamp(end) }), { code: "plan_expired" });
  const approval = w.approval(plan);
  assert.doesNotThrow(() => parseApproval(approval as never));
  for (const end of [NOW, NOW - 1]) assert.throws(() => parseApproval({ ...approval, issued_at: stamp(NOW), expires_at: stamp(end) } as never), { code: "approval_expired" });
});
