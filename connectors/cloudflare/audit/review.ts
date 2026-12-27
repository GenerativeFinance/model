/** For a reviewer or an incident: one project's chain as a file, one attempt from start to end, and what is missing. */
import { canonical, digest, sha256, strictParse } from "../policy/canonical.ts";
import type { Ledger } from "../policy/ledger.ts";
import { Denied } from "../policy/reasons.ts";
import { HOST, type Journal, type StoredEvent } from "./journal.ts";
import { type Entry, withdrawalsIn } from "./register.ts";

/** Events hold names, digests and references only, so nothing has to be removed. Response bodies are not included. */
export function exportChain(journal: Journal, chain: string): { lines: string; head: string | null; sha256: string } {
  const head = journal.verify(chain);
  const lines = journal.events(chain).map((e) => `${canonical(e)}\n`).join("");
  return { lines, head, sha256: sha256(lines) };
}

/** Check an exported file without the ledger. */
export function verifyExport(lines: string, head: string): StoredEvent[] {
  let previous: string | null = null;
  const events = lines.split("\n").slice(0, -1).map((line, i) => {
    const event = strictParse(line, "integrity_failed") as unknown as StoredEvent;
    if (event.seq !== i + 1 || event.previous !== previous || canonical(event) !== line) throw new Denied("integrity_failed");
    previous = digest(event);
    return event;
  });
  if (previous !== head) throw new Denied("integrity_failed");
  return events;
}

export const trace = (events: readonly StoredEvent[], attempt: string): StoredEvent[] => events.filter((e) => e.attempt === attempt);

const TERMINAL: Readonly<Record<string, string>> = { succeeded: "succeeded", failed: "failed", unknown: "unknown", cancelled: "cancelled", withheld: "withheld" };

/** Every attempt must have an admission, a dispatch if it was sent, and the outcome that its row claims. */
export function gaps(ledger: Ledger): string[] {
  const out: string[] = [];
  const events = new Map(ledger.journal.chains().map((c) => [c, Map.groupBy(ledger.journal.events(c), (e) => e.attempt)]));
  for (const { attempt, project, state } of ledger.attempts()) {
    const mine = events.get(project)?.get(attempt) ?? [];
    const has = (event: string, outcome?: string): boolean => mine.some((e) => e.event === event && (outcome === undefined || e.outcome === outcome));
    if (!has("admitted", "allowed")) out.push(`${attempt}: no admission`);
    if (!["reserved", "cancelled"].includes(state) && !has("dispatched", "allowed")) out.push(`${attempt}: no dispatch`);
    const settled = ["finished", "reconciled", "resolved_by_operator"].some((e) => has(e, TERMINAL[state]));
    if (state in TERMINAL && !settled) out.push(`${attempt}: no outcome`);
  }
  return out;
}

const DAY = 86_400;

/**
 * Where the tables of a ledger say something else than its audit chains. Every chain can be whole while somebody has
 * set an approval back to unused, ended a halt or lowered what a day has used. No version of this code does that, so
 * each line means damage, or an edit from outside. The register is the one that lies outside the ledger.
 *
 * It is a comparison inside one file. Who can write the file and sign for the host can make both sides agree.
 */
export function disagreements(ledger: Ledger, register: readonly Entry[] = []): string[] {
  const out: string[] = [];
  const say = (wrong: boolean, what: string): void => void (wrong && out.push(what));
  const { approvals, plans, attempts, profiles, usage } = ledger.rows();
  const chains = ledger.journal.chains().map((c) => [c, ledger.journal.events(c).filter((e) => e.outcome !== "denied")] as const);
  const all = chains.flatMap(([, events]) => events);

  const { epoch, halted, halt_seq } = ledger.status();
  let [stopped, stops] = [true, 1]; // A new ledger begins halted.
  for (const e of chains.find(([c]) => c === HOST)?.[1] ?? []) {
    if (e.event === "halted" && !stopped) stops++;
    if (e.event === "halted") stopped = true;
    if (e.event === "halt_released") stopped = false;
  }
  say(halted !== stopped || halt_seq !== stops, "halt: not as recorded");
  say(epoch !== all.reduce((most, e) => Math.max(most, e.epoch), 1), "epoch: not as recorded");

  // What each approval, attempt and profile should look like, from the events alone.
  const recorded = new Set<string>();
  const users = new Map<string, string>();
  const states = new Map<string, string>();
  const active = new Map<string, string>();
  const calls = new Map<string, number>();
  for (const [chain, events] of chains) {
    for (const e of events) {
      const place = `${chain}/${e.environment}`;
      if (e.event === "approval_recorded") recorded.add(`${chain}/${e.approval_id}`);
      if (e.event === "profile_activated") active.set(place, `${e.profile_digest} ${e.epoch}`);
      if (e.event === "admitted" || e.event === "release_reserved") calls.set(`${place}/${Math.floor(e.at / DAY)}`, (calls.get(`${place}/${Math.floor(e.at / DAY)}`) ?? 0) + 1);
      if (e.event === "admitted") states.set(e.attempt!, "reserved");
      if (e.event === "admitted" && e.approval_id !== null) users.set(`${chain}/${e.approval_id}`, e.attempt!);
      if (e.event === "dispatched" || e.event === "step_sent") states.set(e.attempt!, "dispatched");
      if (["finished", "reconciled", "resolved_by_operator"].includes(e.event)) states.set(e.attempt!, e.outcome);
    }
  }
  // The approval of a release belongs to its plan from the start, and every attempt for that plan shares it.
  for (const p of plans) users.set(`${p.project}/${p.approval_id}`, String(p.plan_digest));

  for (const a of approvals) {
    const name = `${a.project}/${a.approval_id}`;
    say(!recorded.delete(name) || digest(strictParse(String(a.body), "integrity_failed")) !== a.digest, `approval ${name}: not as recorded`);
    say((users.get(name) ?? null) !== a.used_by, `approval ${name}: its use is not as recorded`);
  }
  for (const name of recorded) out.push(`approval ${name}: missing`);
  for (const a of attempts) {
    say(states.get(String(a.attempt)) !== a.state, `attempt ${a.attempt}: not as recorded`);
    states.delete(String(a.attempt));
  }
  for (const attempt of states.keys()) out.push(`attempt ${attempt}: missing`);
  for (const p of profiles) {
    const place = `${p.project}/${p.environment}`;
    say(active.get(place) !== `${p.digest} ${p.epoch}` || sha256(String(p.body)) !== p.digest, `profile ${place}: not as recorded`);
    active.delete(place);
  }
  for (const place of active.keys()) out.push(`profile ${place}: missing`);
  // Refusals and reads of the policy cost a call too, so this is the least that a day can have used.
  const used = new Map(usage.map((u) => [`${u.project}/${u.environment}/${u.day}`, Number(u.calls)]));
  for (const [day, least] of calls) say((used.get(day) ?? 0) < least, `usage ${day}: less than recorded`);
  for (const { node, identity } of withdrawalsIn(register)) say(!ledger.withdrawn(node, identity), `withdrawal ${node} ${identity}: missing`);
  return out;
}
