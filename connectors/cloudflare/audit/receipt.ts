/**
 * Authorization receipts: what was asked, by whom, under which approval, what was decided and what became of it.
 *
 * A receipt is signed by the host and holds names, references and digests, never a body, a secret or provider text. A
 * reviewer checks it with a public key, and against an exported chain when they have one. It proves what this host
 * recorded. It does not prove what the provider did.
 */
import { canonical, digest, type Json } from "../policy/canonical.ts";
import type { Ledger } from "../policy/ledger.ts";
import { Denied } from "../policy/reasons.ts";
import { closed, DIGEST, ENV, int, list, NAME, nullable, type Of, oneOf, text } from "../policy/shape.ts";
import type { HostKeys, HostSigner, Statement } from "../policy/signer.ts";
import type { StoredEvent } from "./journal.ts";
import { verifyExport } from "./review.ts";

const COUNT = int(0, Number.MAX_SAFE_INTEGER);
const WORD = text(/^[A-Za-z0-9_@./:#-]{1,200}$/);
const OUTCOME = oneOf("allowed", "denied", "succeeded", "failed", "unknown", "cancelled", "withheld");
const EVENT = closed({
  seq: int(1, Number.MAX_SAFE_INTEGER), digest: DIGEST, at: COUNT, event: WORD, outcome: OUTCOME, reason: nullable(WORD), operation: nullable(WORD),
  request_digest: nullable(DIGEST), response_digest: nullable(DIGEST), credential_generation: nullable(COUNT),
}); // prettier-ignore
const RECEIPT = closed({
  contract: oneOf("gefi.cloudflare.authorization-receipt.v1"), integration: oneOf("mock", "sandbox"),
  project: NAME, environment: ENV, attempt: text(/^[0-9a-f-]{36}$/), actor: nullable(WORD), task: nullable(WORD), operation: nullable(WORD), target: nullable(WORD),
  profile_digest: nullable(DIGEST), plan_digest: nullable(DIGEST),
  approval: nullable(closed({ approval_id: WORD, digest: DIGEST, reviewer: WORD })),
  epoch: COUNT, state: oneOf("reserved", "dispatched", "unknown", "succeeded", "failed", "cancelled", "withheld"),
  events: list(EVENT, 1000, 1),
  /** The chain as it was when the receipt was made. */
  head: closed({ seq: int(1, Number.MAX_SAFE_INTEGER), digest: DIGEST }),
  issued_at: COUNT,
}); // prettier-ignore
export type Receipt = Of<typeof RECEIPT>;

const short = (e: StoredEvent): Of<typeof EVENT> => ({
  seq: e.seq, digest: digest(e), at: e.at, event: e.event, outcome: e.outcome, reason: e.reason, operation: e.operation,
  request_digest: e.request_digest, response_digest: e.response_digest, credential_generation: e.credential_generation,
}); // prettier-ignore

/** One attempt, from its admission to now. The integration is that of the transport, as the host set it up. */
export function receiptFor(ledger: Ledger, project: string, attempt: string, signer: HostSigner, integration: Receipt["integration"], now: number): Statement {
  ledger.journal.verify(project);
  const events = ledger.journal.events(project).filter((e) => e.attempt === attempt);
  const first = events.find((e) => e.event === "admitted" && e.outcome === "allowed");
  if (!first) throw new Denied("attempt_unknown");
  const { approval_id, approval_digest, reviewer } = ledger.boundOf(attempt);
  const receipt = RECEIPT({
    contract: "gefi.cloudflare.authorization-receipt.v1", integration, project, environment: first.environment, attempt, actor: first.actor, task: first.task, operation: first.operation, target: first.target,
    profile_digest: first.profile_digest, plan_digest: first.plan_digest, approval: approval_id === null ? null : { approval_id, digest: approval_digest, reviewer },
    epoch: first.epoch, state: ledger.stateOf(attempt), events: events.map(short), head: ledger.journal.head(project), issued_at: now,
  }); // prettier-ignore
  return signer.sign(receipt as unknown as Json);
}

/** The signature, and that the receipt does not contradict itself. */
export function readReceipt(statement: unknown, keys: HostKeys): Receipt {
  const receipt = RECEIPT(keys.verify(statement));
  const bad = (): never => {
    throw new Denied("integrity_failed");
  };
  const { events, head, state } = receipt;
  if (events.some((e, i) => i > 0 && e.seq <= events[i - 1]!.seq) || events.at(-1)!.seq > head.seq) bad();
  if (events[0]!.event !== "admitted" || events[0]!.outcome !== "allowed") bad();
  const sent = events.some((e) => (e.event === "dispatched" || e.event === "step_sent") && e.outcome === "allowed");
  if (!sent && !["reserved", "cancelled"].includes(state)) bad();
  if (state === "succeeded" && !events.some((e) => e.outcome === "succeeded")) bad();
  if ((receipt.plan_digest === null) !== (receipt.approval === null)) bad();
  return receipt;
}

/** The receipt against an exported chain: the same events, all of them, and the same head at that time. */
export function checkReceipt(statement: unknown, keys: HostKeys, lines: string, exportHead: string): Receipt {
  const receipt = readReceipt(statement, keys);
  const chain = verifyExport(lines, exportHead);
  const at = chain[receipt.head.seq - 1];
  const mine = chain.slice(0, receipt.head.seq).filter((e) => e.attempt === receipt.attempt);
  const first = mine[0];
  const same =
    at !== undefined && at.chain === receipt.project && digest(at) === receipt.head.digest && canonical(mine.map(short)) === canonical(receipt.events) &&
    first !== undefined && (["environment", "actor", "task", "operation", "target", "profile_digest", "plan_digest", "epoch"] as const).every((k) => first[k] === receipt[k]) &&
    (receipt.approval === null || mine.some((e) => e.approval_id === receipt.approval!.approval_id && e.reviewer === receipt.approval!.reviewer)); // prettier-ignore
  if (!same) throw new Denied("integrity_failed");
  return receipt;
}
