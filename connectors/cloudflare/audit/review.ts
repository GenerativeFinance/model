/** For a reviewer or an incident: one project's chain as a file, one attempt from start to end, and what is missing. */
import { canonical, digest, sha256, strictParse } from "../policy/canonical.ts";
import type { Ledger } from "../policy/ledger.ts";
import { Denied } from "../policy/reasons.ts";
import type { Journal, StoredEvent } from "./journal.ts";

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
