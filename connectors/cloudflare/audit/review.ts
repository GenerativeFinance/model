/** For a reviewer or an incident: one project's chain as a file, one attempt from start to end, and what is missing. */
import { canonical, digest, sha256, strictParse } from "../policy/canonical.ts";
import type { Ledger, Row } from "../policy/ledger.ts";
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
  const { approvals, plans, steps, releases, claims, attempts, profiles, usage } = ledger.rows();
  const whole = ledger.journal.chains().map((c) => [c, ledger.journal.events(c)] as const);
  const chains = whole.map(([c, events]) => [c, events.filter((e) => e.outcome !== "denied")] as const);
  const all = chains.flatMap(([, events]) => events);

  const { epoch, halted, halt_seq, last_time } = ledger.status();
  let [stopped, stops] = [true, 1]; // A new ledger begins halted.
  for (const e of chains.find(([c]) => c === HOST)?.[1] ?? []) {
    if (e.event === "halted" && !stopped) stops++;
    if (e.event === "halted") stopped = true;
    if (e.event === "halt_released") stopped = false;
  }
  say(halted !== stopped || halt_seq !== stops, "halt: not as recorded");
  say(epoch !== all.reduce((most, e) => Math.max(most, e.epoch), 1), "epoch: not as recorded");
  say(last_time < all.reduce((most, e) => Math.max(most, e.at), 0), "time: earlier than recorded");

  // What each approval, attempt and profile should look like, from the events alone.
  const recorded = new Map<string, StoredEvent>();
  const users = new Map<string, string>();
  const states = new Map<string, string>();
  const active = new Map<string, string>();
  const calls = new Map<string, number>();
  const costs = new Map<string, number>();
  const admitted = new Map<string, StoredEvent>();
  const more = (sums: Map<string, number>, place: string, at: number, n: number): void => {
    const name = `${place}/${Math.floor(at / DAY)}`;
    sums.set(name, (sums.get(name) ?? 0) + n);
  };
  const mades = new Map(releases.map((r) => [r.release, r.made]));
  const releaseOf = new Map(plans.map((p) => [p.plan_digest, p.release]));
  for (const [chain, events] of whole) for (const e of events) if (chain !== HOST && costsACall(e)) more(calls, `${chain}/${e.environment}`, e.at, 1);
  for (const [chain, events] of chains) {
    for (const e of events) {
      const place = `${chain}/${e.environment}`;
      if (e.event === "approval_recorded") recorded.set(`${chain}/${e.approval_id}`, e);
      if (e.event === "profile_activated") active.set(place, `${e.profile_digest} ${e.epoch}`);
      if (e.event === "admitted") {
        states.set(e.attempt!, "reserved");
        admitted.set(e.attempt!, e);
        more(costs, place, e.at, e.cost_microusd!);
      }
      if (e.event === "finished") {
        // The difference to the reservation goes to the day of the admission.
        const from = admitted.get(e.attempt!)!;
        more(costs, place, from.at, e.cost_microusd! - from.cost_microusd!);
      }
      if (e.event === "release_reserved" && e.response_digest !== null) {
        const release = digest([chain, e.environment!, e.request_digest!]);
        say(e.response_digest !== digest([null, mades.get(release) ?? null]), `release ${release}: not as it was reserved`);
      }
      if (e.event === "admitted" && e.approval_id !== null) users.set(`${chain}/${e.approval_id}`, e.attempt!);
      if (e.event === "dispatched" || e.event === "step_sent") states.set(e.attempt!, "dispatched");
      if (["finished", "reconciled", "resolved_by_operator"].includes(e.event)) states.set(e.attempt!, e.outcome);
    }
  }
  // The approval of a release belongs to its plan from the start, and every attempt for that plan shares it.
  for (const p of plans) users.set(`${p.project}/${p.approval_id}`, String(p.plan_digest));

  for (const a of approvals) {
    const name = `${a.project}/${a.approval_id}`;
    const e = recorded.get(name);
    recorded.delete(name);
    say(!e || e.reviewer !== a.reviewer || ![null, a.digest].includes(e.request_digest) || digest(strictParse(String(a.body), "integrity_failed")) !== a.digest, `approval ${name}: not as recorded`);
    say((users.get(name) ?? null) !== a.used_by, `approval ${name}: its use is not as recorded`);
  }
  for (const name of recorded.keys()) out.push(`approval ${name}: missing`);
  for (const a of attempts) {
    const e = admitted.get(String(a.attempt));
    // The first attempt of a release may have opened it, and then it answers for the steps too.
    const made = [null, mades.get(releaseOf.get(e?.plan_digest ?? null) ?? null)].map((release) => digest([a.made!, release ?? null]));
    say(states.get(String(a.attempt)) !== a.state || (e!.response_digest !== null && !made.includes(e!.response_digest)), `attempt ${a.attempt}: not as recorded`);
    states.delete(String(a.attempt));
  }
  for (const attempt of states.keys()) out.push(`attempt ${attempt}: missing`);

  // A step that was sent must never look like one that is still to come, and a stopped release never like an open one.
  const sent = new Map(all.filter((e) => e.event === "step_sent").map((e) => [e.request_digest, e.attempt]));
  const closed = new Map(all.filter((e) => e.event === "step_done" || e.event === "step_failed").map((e) => [e.request_digest, e.event === "step_done" ? "done" : "failed"]));
  const settled = new Set(all.filter((e) => e.event === "reconciled" || e.event === "resolved_by_operator").map((e) => e.attempt));
  const stopped_plans = new Set(all.filter((e) => e.event === "release_stopped").map((e) => e.plan_digest));
  const over = new Set<unknown>();
  for (const s of steps) {
    const key = digest([String(s.plan_digest), Number(s.step)]);
    const possible = !sent.has(key) ? ["pending"] : closed.has(key) ? [closed.get(key)] : settled.has(String(s.attempt)) ? ["done", "failed"] : ["sent", "unknown"];
    say(!possible.includes(String(s.state)) || (sent.get(key) ?? null) !== s.attempt, `step ${s.plan_digest}/${s.step}: not as recorded`);
    sent.delete(key);
    if (s.state === "failed" || stopped_plans.has(String(s.plan_digest))) over.add(s.release);
  }
  for (const key of sent.keys()) out.push(`step ${key}: missing`);
  const freed = new Set(chains.flatMap(([chain, events]) => events.filter((e) => e.event === "release_closed").map((e) => `${chain}/${e.environment}/${e.request_digest}`)));
  for (const r of releases) {
    const free = r.state === "closed" ? freed.has(`${r.project}/${r.environment}/${r.digest}`) : r.state === "recovered" ? releases.some((x) => x.repairs === r.release) : r.state !== "open" || !over.has(r.release);
    say(!free, `release ${r.release}: not as recorded`);
  }
  say(!claimsAgree(claims, chains.find(([c]) => c === HOST)?.[1] ?? []), "claims: not as recorded");
  const gone = all.filter((e) => e.event === "withdrawn" && e.request_digest !== null).map((e) => e.request_digest);
  const listed = new Set(ledger.withdrawals().map((w) => digest([w.node, w.identity])));
  say(gone.some((id) => !listed.has(id!)), "withdrawal: not as recorded");

  for (const p of profiles) {
    const place = `${p.project}/${p.environment}`;
    say(active.get(place) !== `${p.digest} ${p.epoch}` || sha256(String(p.body)) !== p.digest, `profile ${place}: not as recorded`);
    active.delete(place);
  }
  for (const place of active.keys()) out.push(`profile ${place}: missing`);
  // An open release has reserved all of its cost, an ended one keeps that of the steps that were sent.
  for (const r of releases) {
    const kept = steps.filter((s) => s.release === r.release && s.state !== "pending").reduce((sum, s) => sum + Number(s.cost), 0);
    more(costs, `${r.project}/${r.environment}`, Number(r.opened_at), r.state === "open" ? Number(r.cost) : kept);
  }
  // Calls that were held for a piece of work are not in the events, so this is the least that a day can have used.
  const used = new Map(usage.map((u) => [`${u.project}/${u.environment}/${u.day}`, u]));
  for (const day of new Set([...calls.keys(), ...costs.keys()]))
    say(Number(used.get(day)?.calls ?? 0) < (calls.get(day) ?? 0) || Number(used.get(day)?.cost ?? 0) < (costs.get(day) ?? 0), `usage ${day}: less than recorded`);
  for (const { node, identity } of withdrawalsIn(register)) say(!ledger.withdrawn(node, identity), `withdrawal ${node} ${identity}: missing`);
  return out;
}

/** Whether the project paid a call for this event. A refusal costs one too, as soon as the profile is known. */
function costsACall(e: StoredEvent): boolean {
  if (e.outcome !== "denied") return ["admitted", "repeated", "release_reserved", "capabilities"].includes(e.event);
  return ["admitted", "release_reserved", "capabilities"].includes(e.event) && e.profile_digest !== null && e.reason !== "budget_exhausted";
}

/** Events from before a claim was named are counted. All others have to lead to exactly the rows that are there. */
function claimsAgree(rows: readonly Row[], events: readonly StoredEvent[]): boolean {
  const known = new Map<string, string>();
  const unnamed = { succeeded: 0, unknown: 0 };
  for (const e of events) {
    if (e.event === "claimed" && e.response_digest !== null) known.set(e.response_digest, canonical(["running", e.request_digest, null]));
    if (e.event !== "claim_closed") continue;
    if (e.request_digest === null) {
      if (e.outcome !== "cancelled") unnamed[e.outcome as "succeeded" | "unknown"]++;
    } else if (e.outcome === "cancelled") known.delete(e.request_digest);
    else {
      const asked = (JSON.parse(known.get(e.request_digest) ?? "[null,null]") as (string | null)[])[1]!;
      known.set(e.request_digest, canonical([e.outcome === "succeeded" ? "done" : "unknown", asked, e.response_digest]));
    }
  }
  for (const c of rows) {
    const key = String(c.key);
    const mine = canonical([c.state!, c.request_digest!, c.response === null ? null : digest(strictParse(String(c.response), "integrity_failed"))]);
    const wanted = known.get(key);
    known.delete(key);
    if (wanted !== undefined && wanted !== mine) return false;
    if (wanted === undefined && c.state !== "running") unnamed[c.state === "done" ? "succeeded" : "unknown"]--;
  }
  return known.size === 0 && unnamed.succeeded === 0 && unnamed.unknown === 0;
}

/** A host asks this once before it works with a ledger. Opening the file alone does not compare its tables. */
export function assertAgrees(ledger: Ledger): void {
  if (disagreements(ledger).length > 0) throw new Denied("integrity_failed");
}
