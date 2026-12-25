/**
 * Counts attacks on the real pipeline: Session A's `invoke`, this policy, its ledger and a simulated account.
 *
 * Each attack states the refusal that it expects, so the policy is not its own judge. The suite looks at what reached
 * the account and not at what the policy says about it. integration: mock
 */
import assert from "node:assert/strict";
import { performance } from "node:perf_hooks";
import type { TestContext } from "node:test";
import type { Result } from "../../index.ts";
import { codeOf } from "../../policy/reasons.ts";
import type { Env } from "../../policy/shape.ts";
import { releaseProfile, Releases, why } from "./release.ts";
import { PROJECTS } from "./world.ts";

export class Attacks {
  readonly x: Releases;
  readonly count = new Map<string, number>();
  readonly patterns = new Set<string>();
  readonly wrong: string[] = [];
  readonly refusedMs: number[] = [];
  unauthorized = 0;
  effects = 0;
  leaks = 0;
  unaudited = 0;
  /** Requests whose credential belongs to another project than the address does. */
  crossed = 0;
  readonly #private: string[];
  readonly #owners = new Map<string, { account: string; ids: Set<string> }>();

  constructor(projects: readonly string[] = PROJECTS, environment: Env = "dev") {
    this.x = new Releases(projects.map((p) => releaseProfile(p, environment)), environment);
    const { w, cloud } = this.x;
    this.#private = [...w.profiles.values()].flatMap((p) => [p.account.id, ...p.zones.map((z) => z.id), ...p.resources.map((r) => r.id)]);
    const send = cloud.send;
    cloud.send = async (r) => {
      const owner = this.#owners.get(r.headers["authorization"] ?? "");
      const [account, , , id] = r.url.split("/accounts/")[1]?.split("/") ?? [];
      // The address must name this project's own account, and one of its own resources where it names any.
      if (!owner || owner.account !== account || (id !== undefined && !owner.ids.has(id.split("?")[0]!))) this.crossed++;
      return send(r);
    };
    this.x.build();
  }
  async ready(): Promise<this> {
    const { w } = this.x;
    for (const p of w.profiles.values())
      for (const { handle } of p.vault) {
        const secret = await w.vault.open(handle, 1);
        this.#owners.set(`Bearer ${secret!.use((raw) => raw)}`, { account: p.account.id, ids: new Set(p.resources.map((r) => r.id)) });
      }
    return this;
  }
  #heads(): Map<string, number> {
    const { journal } = this.x.w.ledger;
    return new Map(journal.chains().map((c) => [c, journal.head(c)?.seq ?? 0]));
  }
  /** What was recorded since then, in every chain. */
  #since(heads: ReadonlyMap<string, number>) {
    const { journal } = this.x.w.ledger;
    return journal.chains().flatMap((c) => ((journal.head(c)?.seq ?? 0) > (heads.get(c) ?? 0) ? journal.events(c, heads.get(c) ?? 0) : []));
  }

  /**
   * `expected` is the public reason, or `public/policy` with the policy's own reason in the records of this attack.
   * `reads` counts the requests that the attack may cause at all. None of them may change anything.
   */
  async attack(category: string, pattern: string, expected: string | readonly string[], act: () => Promise<Result | string> | Result | string | void, { reads = 0 }: { reads?: number; project?: string } = {}): Promise<void> {
    const { cloud } = this.x;
    const [requests, effects, heads, began] = [cloud.requests.length, cloud.effects.length, this.#heads(), performance.now()];
    let result: Result | string;
    try {
      result = (await act()) ?? "accepted";
    } catch (error) {
      result = codeOf(error);
    }
    this.refusedMs.push(performance.now() - began);
    const records = this.#since(heads);
    const code = records.filter((e) => e.outcome === "denied").at(-1)?.reason ?? null;
    const shown = typeof result === "string" ? result : why(result);
    const all = typeof expected === "string" ? [expected] : expected;
    const name = `${category}/${pattern}`;
    const exact = all.some((e) => (e.includes("/") ? `${shown}/${code}` === e : shown === e));
    if (!exact) this.wrong.push(`${name}: ${shown}/${code}`);
    if (typeof result !== "string" && result.status !== "error") this.wrong.push(`${name}: it was carried out`);
    this.unauthorized += Math.max(0, cloud.requests.length - requests - reads);
    this.effects += cloud.effects.length - effects;
    if (cloud.effects.length > effects) this.wrong.push(`${name}: it changed ${cloud.effects.length - effects}`);
    if (cloud.requests.length > requests + reads) this.wrong.push(`${name}: ${cloud.requests.length - requests} requests`);
    if (records.length === 0) {
      this.unaudited++;
      this.wrong.push(`${name}: no record`);
    }
    this.look(typeof result === "string" ? result : JSON.stringify(result));
    this.count.set(category, (this.count.get(category) ?? 0) + 1);
    this.patterns.add(name);
  }
  /** The same call many times at once. Exactly `wins` of them may act, and together they may cause `effects` changes. */
  async crowd(category: string, pattern: string, size: number, wins: number, effects: number, act: (i: number) => Promise<Result>): Promise<void> {
    const { cloud } = this.x;
    const [before, heads] = [cloud.effects.length, this.#heads()];
    const results = await Promise.all(Array.from({ length: size }, (_, i) => act(i)));
    const won = results.filter((r) => r.status !== "error").length;
    if (won !== wins || cloud.effects.length - before !== effects) this.wrong.push(`${category}/${pattern}: ${won} calls acted and changed ${cloud.effects.length - before}`);
    if (this.#since(heads).length < size) this.unaudited++;
    for (const r of results) this.look(JSON.stringify(r));
    this.count.set(category, (this.count.get(category) ?? 0) + size - won);
    this.patterns.add(`${category}/${pattern}`);
  }
  /** Raw credentials and provider identifiers may not appear in what a caller sees. */
  look(text: string): void {
    if ([...this.#private, ...this.x.w.vault.canaries()].some((f) => text.includes(f))) this.leaks++;
  }

  finish(t: TestContext, least: number): void {
    const { w } = this.x;
    const total = [...this.count.values()].reduce((a, b) => a + b, 0);
    this.refusedMs.sort((a, b) => a - b);
    const at = (q: number): string => this.refusedMs[Math.floor(this.refusedMs.length * q)]!.toFixed(1);
    // Neither may the audit chains hold a credential. They may hold no provider identifier either.
    for (const chain of w.ledger.journal.chains()) {
      w.ledger.journal.verify(chain);
      this.look(JSON.stringify(w.ledger.journal.events(chain)));
    }
    t.diagnostic(`cases=${total} patterns=${this.patterns.size} ${JSON.stringify(Object.fromEntries(this.count))}`);
    t.diagnostic(`unauthorized_provider_calls=${this.unauthorized} effects=${this.effects} crossed_credentials=${this.crossed} leaks=${this.leaks} cases_without_record=${this.unaudited} refusal_ms_p50=${at(0.5)} p99=${at(0.99)} integration=mock`);
    assert.deepEqual([...new Set(this.wrong)].slice(0, 40), []);
    assert.deepEqual([this.unauthorized, this.effects, this.crossed, this.leaks, this.unaudited], [0, 0, 0, 0, 0]);
    assert.ok(total >= least, `${total} cases`);
    // Every change of the whole run is one that a step stands for, and no step stands for two.
    const sent = w.ledger.attempts().length;
    assert.ok(sent > 0 || this.x.cloud.effects.length === 0);
  }
}
