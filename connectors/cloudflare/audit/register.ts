/**
 * What was withdrawn, and which policy epochs were in use. It lies outside the ledger and outside every backup,
 * because a backup cannot know what was withdrawn after it was made.
 *
 * It has the role of the trust register of PR 90. Its list of systems is closed and does not name this connector, so
 * the entries are kept here in a file of their own until Session 04 adds one. Note the head somewhere else.
 */
import { existsSync, readFileSync } from "node:fs";
import { canonical, digest, strictParse } from "../policy/canonical.ts";
import { type Ledger, type Node, NODES } from "../policy/ledger.ts";
import { Denied } from "../policy/reasons.ts";
import { closed, DIGEST, int, nullable, type Of, oneOf, text } from "../policy/shape.ts";
import { alone } from "./lines.ts";

const COUNT = int(1, Number.MAX_SAFE_INTEGER);
const ITEM = closed({ node: oneOf(...NODES, "epoch"), identity: text(/^[a-z0-9:/#._-]{1,256}$/) });
const ENTRY = closed({ contract: oneOf("gefi.cloudflare.register-entry.v1"), seq: COUNT, previous: nullable(DIGEST), at: COUNT, item: ITEM });
export type Entry = Of<typeof ENTRY>;

/** All entries, only if the chain is whole and still holds the head that was noted elsewhere. `undefined`: nothing is known yet. */
export function readRegister(path: string, notedHead: string | null | undefined): Entry[] {
  const lines = existsSync(path) ? readFileSync(path, "utf8").split("\n") : [""];
  if (lines.pop() !== "") throw new Denied("integrity_failed"); // The last write was cut short.
  let previous: string | null = null;
  let seen = notedHead === undefined || (notedHead === null && lines.length === 0);
  const out = lines.map((line, i) => {
    const entry = ENTRY(strictParse(line, "integrity_failed"));
    if (entry.seq !== i + 1 || entry.previous !== previous || canonical(entry) !== line) throw new Denied("integrity_failed");
    previous = digest(entry);
    seen ||= previous === notedHead;
    return entry;
  });
  if (!seen) throw new Denied("register_required");
  return out;
}

export class Register {
  readonly path: string;
  readonly #clock: () => number;
  head: string | null = null;
  #entries: Entry[] = [];

  constructor(path: string, notedHead: string | null, clock: () => number) {
    this.path = path;
    this.#clock = clock;
    this.#load(readRegister(path, notedHead));
  }
  #load(entries: Entry[]): void {
    this.#entries = entries;
    const last = entries.at(-1);
    this.head = last ? digest(last) : null;
  }

  entries(): readonly Entry[] {
    return this.#entries;
  }

  /** Add one item and return the new head, which the operator notes elsewhere. A known item adds nothing. */
  note(node: Node | "epoch", identity: string): string {
    if (this.head !== null && this.#entries.some((e) => e.item.node === node && e.item.identity === identity)) return this.head;
    return alone(this.path, (append) => {
      // Another process may have added something since. Its entries count, and this one goes behind them.
      this.#load(readRegister(this.path, this.head ?? undefined));
      if (this.head !== null && this.#entries.some((e) => e.item.node === node && e.item.identity === identity)) return this.head;
      const entry = ENTRY({ contract: "gefi.cloudflare.register-entry.v1", seq: this.#entries.length + 1, previous: this.head, at: this.#clock(), item: { node, identity } });
      append(canonical(entry));
      this.#load([...this.#entries, entry]);
      return this.head!;
    });
  }
}

const NODE_SET: ReadonlySet<string> = new Set(NODES);
export const withdrawalsIn = (entries: readonly Entry[]): { node: Node; identity: string }[] =>
  entries.filter((e) => NODE_SET.has(e.item.node)).map((e) => e.item as { node: Node; identity: string });
export const highestEpoch = (entries: readonly Entry[]): number =>
  entries.reduce((top, e) => (e.item.node === "epoch" ? Math.max(top, Number(e.item.identity)) : top), 1);

/**
 * The operator's actions, register first. After a crash in between, the register names something that the ledger does
 * not know yet, and `reapply` closes the gap. The other order could lose a withdrawal in a restore.
 */
export class OperatorActions {
  readonly #ledger: Ledger;
  readonly #register: Register;
  constructor(ledger: Ledger, register: Register) {
    this.#ledger = ledger;
    this.#register = register;
  }
  withdraw(envelope: { readonly body: unknown; readonly key_id: string; readonly mac: string }): string {
    const { node, identity } = envelope.body as { node: Node; identity: string };
    // The ledger checks the signature. An unsigned entry in the register could only take permission away.
    this.#ledger.checkWithdrawal(envelope);
    const head = this.#register.note(node, identity);
    this.#ledger.withdraw(envelope);
    return head;
  }
  release(envelope: unknown): { epoch: number; head: string } {
    const head = this.#register.note("epoch", String(this.#ledger.status().epoch + 1));
    return { epoch: this.#ledger.releaseHalt(envelope), head };
  }
  reapply(): number {
    return this.#ledger.block(withdrawalsIn(this.#register.entries()));
  }
  /** What the ledger withdrew without the register. A restore would bring these back. */
  unregistered(): { node: Node; identity: string }[] {
    const known = new Set(withdrawalsIn(this.#register.entries()).map((w) => `${w.node} ${w.identity}`));
    return this.#ledger.withdrawals().filter((w) => !known.has(`${w.node} ${w.identity}`));
  }
}
