/**
 * The connector and the model repository must read the same bytes the same way.
 *
 * The fixed vectors always run. The live comparison needs prepared checkouts of the model repository in
 * GEFI_MODEL_TREES, separated by a colon. Without them it is skipped, which means not_run.
 */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createHmac, generateKeyPairSync, sign as signRaw } from "node:crypto";
import { join } from "node:path";
import { test } from "node:test";
import { exportChain } from "../../audit/review.ts";
import { canonical, digest, strictParse } from "../../policy/canonical.ts";
import { Keyring, signedBytes } from "../../policy/keyring.ts";
import { KEYS, sign, World } from "./world.ts";

const DOCUMENTS = [
  { b: 1, a: [true, null, "x"], "é": "\u0007\u2028/\\\"" },
  { "\u{1f600}": 1, "\uffee": 2, z: { y: -9007199254740991 } }, // Code point order differs from UTF-16 order here.
  [],
  "\u007f\u0080\b\f\n\r\t",
];

test("fixed vectors made by gefi_model.canonical and policy.signing at d6f4068", () => {
  assert.deepEqual(DOCUMENTS.map((d) => digest(d)), VECTORS.digests);
  const key = Buffer.alloc(32, 7); // Not a secret: 32 equal bytes.
  const mac = createHmac("sha256", key).update(signedBytes("vector-key", DOCUMENTS[1])).digest("hex");
  assert.equal(mac, VECTORS.mac);
  const ring = new Keyring({ "vector-key": { actor: "vector", kind: "human", role: "operator", alg: "hmac-sha256", secret: key } });
  assert.equal(ring.verify({ body: DOCUMENTS[1], key_id: "vector-key", mac }, "operator").actor, "vector");
});
const VECTORS = { digests: ["1730bed22c41c4dd20a507230ba837f5dd8df0dfc8e3f864796f6d865875a1d1", "5a8c8739704f0654a4408a69e74e8b7d86459f2b1e3774f6de2be49f03710ba4", "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945", "24804f0e7972ded2cd87aa483785f1f4cac84c3a52c440bd02cae544f2695a8f"], mac: "d2190597a6b2e1fec0dbf6170f5f45958f9189005dc03c710c4d46ee91cf4c3b" };

test("documents without one canonical form are refused", () => {
  for (const raw of ['{"a":1,"a":2}', '{"a":1,"\\u0061":2}', "1.0", "1e3", "-0", "9007199254740992", '"\\ud800"', '{"__proto__":{}}', "[".repeat(70) + "]".repeat(70), '{"a":1} x', "\ufeff{}", "NaN", ""])
    assert.throws(() => strictParse(raw), { code: "document_malformed" }, raw.slice(0, 20));
  for (const value of [1.5, NaN, undefined, new Date(0), "\udc00", 2 ** 53, [undefined], [, 1], new Map()]) assert.throws(() => canonical(value), { code: "document_malformed" });
  for (const d of DOCUMENTS) assert.deepEqual(strictParse(canonical(d)), d);
});

test("roles, keys and algorithms cannot be mixed", () => {
  const pair = generateKeyPairSync("ed25519");
  const publicKey = pair.publicKey.export({ type: "spki", format: "pem" }).toString();
  const person = { actor: "reviewer-one", kind: "human", role: "reviewer", alg: "ed25519", publicKey } as const;
  const ring = new Keyring({ k: person });
  const body = { x: 1 };
  const mac = signRaw(null, signedBytes("k", body), pair.privateKey).toString("hex");
  assert.equal(ring.verify({ body, key_id: "k", mac }, "reviewer").actor, "reviewer-one");
  assert.throws(() => ring.verify({ body: { x: 2 }, key_id: "k", mac }, "reviewer"), { code: "signature_invalid" });
  // The public key must not work as an HMAC secret.
  const confused = createHmac("sha256", publicKey).update(signedBytes("k", body)).digest("hex");
  assert.throws(() => ring.verify({ body, key_id: "k", mac: confused }, "reviewer"), { code: "signature_invalid" });
  for (const keys of [
    { a: person, b: { ...person, role: "issuer" } },
    { a: person, b: { ...person, actor: "reviewer-two" } },
    { a: { ...person, kind: "agent" } },
    { a: { ...person, kind: "service" } },
  ] as const)
    assert.throws(() => new Keyring(keys as never), { code: "role_separation_violated" });
});

const trees = (process.env.GEFI_MODEL_TREES ?? "").split(":").filter(Boolean);
test("live comparison with checkouts of the model repository", { skip: trees.length === 0 && "not_run: GEFI_MODEL_TREES is not set" }, async (t) => {
  const w = new World();
  t.after(() => w.close());
  const plan = w.plan();
  await w.send(w.change(plan, w.approve(plan)));
  const audit = exportChain(w.ledger.journal, "demo-gefi");
  const release = sign("operator", { contract: "gefi.cloudflare.halt-release.v1", halt_seq: 1 });
  const approval = sign("reviewer", w.approval(plan));
  const keys = Object.fromEntries(Object.entries(KEYS).map(([id, k]) => [id, { actor: k.actor, role: k.role, secret: k.alg === "hmac-sha256" ? Buffer.from(k.secret).toString("hex") : "" }]));
  const input = canonical({ keys, documents: [...DOCUMENTS, plan, w.profile()], envelopes: [{ envelope: release, role: "operator" }, { envelope: approval, role: "reviewer" }], audit: audit.lines, release, approval, now: w.now } as never);
  for (const tree of trees) {
    const raw = execFileSync(join(tree, ".venv/bin/python"), [join(import.meta.dirname, "compat/peer.py")], { input, cwd: tree });
    const peer = JSON.parse(raw.toString()) as Record<string, unknown>;
    assert.deepEqual(peer.canonical, [...DOCUMENTS, plan, w.profile()].map((d) => canonical(d)));
    assert.deepEqual(peer.digests, [...DOCUMENTS, plan, w.profile()].map((d) => digest(d)));
    assert.deepEqual(peer.verified, ["operator-one", "reviewer-one"]);
    assert.equal(peer.audit_head, audit.head);
    assert.equal(w.keyring.verify(peer.signed, "operator").actor, "operator-one");
    // The same keys and rules, but a document for one ledger does nothing in the other.
    assert.equal(peer.halted_at_first, true);
    assert.notEqual(peer.connector_release_refused, null);
    assert.notEqual(peer.connector_approval_refused, null);
    assert.equal(peer.model_release_accepted, null);
    w.ledger.engageHalt();
    assert.throws(() => w.ledger.releaseHalt(peer.model_release), { code: "halt_release_invalid" });
    w.release();
    // Epochs move alike: a release adds one, and a halt can raise it to a noted minimum.
    const fresh = new World([]);
    try {
      assert.equal(fresh.ledger.status().epoch, peer.epoch_after_release);
      fresh.ledger.engageHalt(9);
      assert.equal(fresh.ledger.status().epoch, peer.epoch_after_halt);
    } finally {
      fresh.close();
    }
    t.diagnostic(`${tree.split("/").at(-1)}: register_knows_connector=${String(peer.register_knows_connector)}`);
  }
});
