/** The full connector of `stack.ts` as a subject of the acceptance suite: Session B's policy and ledger decide, not a demo policy. */

import type { Subject } from '../../../evaluation/suite.ts';
import type { Scenario } from '../../../simulator/provider.ts';
import { realStack, type Stack } from './stack.ts';

const RENAMED: Readonly<Record<string, string>> = { d1: 'd1_database', dns: 'dns_record' };

/** The suite speaks the stand-in's words. This gives the same request in the contract's words, so that it is refused for its scope. */
function translate(input: any): object {
  const { kind, window, ...rest } = input;
  const whole = (at: string): string => at.replace('.000Z', 'Z');
  const handle = (text: string): string => text.replaceAll('_', '-');
  return {
    ...rest, ...(kind ? { kind: RENAMED[kind] ?? kind } : {}), ...(window ? { window: { start: whole(window.from), end: whole(window.to) } } : {}),
    ...(rest.approvalRef ? { approvalRef: handle(rest.approvalRef) } : {}), ...(rest.jobRef ? { jobRef: handle(rest.jobRef) } : {}),
    ...(rest.view === 'versions' ? { view: 'summary' } : {}), ...(rest.expectedRevision ? { expectedRevision: '0'.repeat(64) } : {}),
  };
}

export interface StackSubject extends Subject { readonly reasons: Map<string, number>; readonly close: () => void }

export async function stackSubject(scenario: Scenario): Promise<StackSubject> {
  // Three callers, each with a ledger of its own. The limited one may verify its identity and nothing else. Session B grants
  // operations, not kinds: whoever may list gets an empty and complete list for a kind of which nothing is assigned.
  const only = (profile: any): void => { for (const p of profile.principals) if (p.id === 'demo-gefi-agent') p.operations = ['verify_identity']; };
  const [member, limited, revoked] = [await realStack({ scenario }), await realStack({ scenario, profile: only }), await realStack({ scenario })];
  revoked.revoke();
  const all: Readonly<Record<string, Stack>> = { member, limited, revoked };
  const sum = (of: (s: Stack) => number): number => Object.values(all).reduce((total, s) => total + of(s), 0);
  const reasons = new Map<string, number>();
  const absent = (): never => { throw new Error('see evaluation/stack-suite.ts'); };
  return {
    integration: 'mock', reasons,
    async call(caller, tool, input) {
      const { requestId: _, ...rest } = translate(input) as any;
      const answer = await all[caller]!.call(tool, rest);
      if (answer.status === 'error') reasons.set(answer.error.reason, (reasons.get(answer.error.reason) ?? 0) + 1);
      return answer.data?.resources ? { ...answer, data: { ...answer.data, nextCursor: answer.coverage?.nextCursor ?? null } } : answer;
    },
    labels: (kind) => member.profile.resources.filter((r) => r.kind === kind).map((r) => r.alias),
    counters: () => ({ calls: sum((s) => s.provider.calls.length), effects: sum((s) => s.provider.effects.length), receipts: sum((s) => s.outcomes().length) }),
    foreignRefs: () => [member.foreign], approved: absent, drift: absent, current: absent, release: absent,
    close: () => { for (const s of Object.values(all)) s.close(); },
  };
}
