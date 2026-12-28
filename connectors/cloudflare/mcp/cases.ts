/**
 * Session E's incident drafts by project, findings and timeline, for `cf_incident`. The host puts a draft here after its
 * own review of a case. The tool only names it by digest: no text of it goes to the agent, and nothing is submitted.
 */

import type { IssueDraft } from '../incident/draft.ts';
import { digest } from '../plans/core.ts';

export class CaseStore {
  readonly #drafts = new Map<string, IssueDraft>();
  readonly #limit: number;
  constructor(limit = 100) { this.#limit = limit; }

  static #key(project: string, findings: readonly string[], timeline: string): string { return digest({ project, timeline, findings: [...findings].sort() }); }

  put(project: string, findings: readonly string[], timeline: string, draft: IssueDraft): void {
    const { digest: claimed, ...content } = draft;
    if (digest(content) !== claimed) throw new Error('draft_changed');
    const key = CaseStore.#key(project, findings, timeline);
    this.#drafts.delete(key);
    this.#drafts.set(key, structuredClone(draft));
    for (const old of this.#drafts.keys()) { if (this.#drafts.size <= this.#limit) break; this.#drafts.delete(old); }
  }

  /** The same answer for another project, other findings and a case that never existed. */
  readonly find = async (project: string, findings: readonly string[], timeline: string): Promise<IssueDraft | null> => this.#drafts.get(CaseStore.#key(project, findings, timeline)) ?? null;
}
