/**
 * Joins the sessions' parts to the ports of one host: Session B decides and records, Sessions A, C, D and E answer, and
 * the policy sees every provider answer on its way. It decides nothing itself.
 */

import { randomUUID } from 'node:crypto';
import type { HostContext, Invoke, Ports, ToolHandlers, TransportPort } from '../index.ts';
import type { ConnectorAuthority } from '../policy/connector.ts';
import type { Part, ReleaseBook } from '../release/connector.ts';
import { BUILT_IN } from '../transport/handlers.ts';
import type { HostPorts } from './connector.ts';

export interface Sources {
  readonly authority: ConnectorAuthority;
  readonly book: ReleaseBook;
  readonly transport: TransportPort;
  /** Reads of Sessions C and E. They replace Session A's own where both exist. */
  readonly reads: ToolHandlers;
}
export type Composed = HostPorts & { readonly handlers: ToolHandlers };

export function composePorts({ authority, book, transport, reads }: Sources): Composed {
  const { cf_job: stopInLedger, cf_assess } = authority.handlers;
  const { cf_job: jobOf, ...changes } = book.handlers;
  return {
    ...authority.ports, transport: authority.watch(transport), plans: book.plans,
    handlers: {
      ...BUILT_IN, ...reads, ...changes,
      // Present only when the host gave the policy a store of configuration snapshots.
      ...(cf_assess ? { cf_assess } : {}),
      // Both keep a record. The ledger comes first, because it is what refuses the next step.
      cf_job: async (input, scope) => {
        if (input.action === 'stop') await stopInLedger!(input, scope);
        return jobOf!(input, scope);
      },
    },
  };
}

export class NotReserved extends Error {
  readonly reason: string;
  constructor(reason: string) { super(`the policy could not look at every Worker: ${reason}`); this.reason = reason; }
}

/**
 * For the host, once every part has its approval: let the policy look at each Worker, then reserve the release as a whole.
 * A release of one Worker needs no call of this. `Denied` from the policy passes through.
 */
export async function reserveRelease(
  { authority, book, invoke, ports, context }: { readonly authority: ConnectorAuthority; readonly book: ReleaseBook; readonly invoke: Invoke; readonly ports: Ports; readonly context: HostContext },
  parts: readonly { readonly part: Part; readonly approvalRef: string }[],
): Promise<string> {
  const [{ profile, env }] = context.assignments as readonly [HostContext['assignments'][number]];
  for (const { part } of parts) {
    const looked = await invoke(context, {
      tool: 'cf_inspect', input: { requestId: randomUUID(), profile, env, version: 1, deadlineMs: 10_000, ref: part.ref, view: 'deployments', page: { limit: 20 } },
    }, { ...ports, handlers: { cf_inspect: authority.look } });
    if (looked.status === 'error') throw new NotReserved(looked.error.reason);
  }
  return authority.reserveRelease(context, parts.map(({ part, approvalRef }) => ({ plan: book.document(part.planDigest), approvalRef })));
}
