/** The digest a human approval is bound to. The issuer and the connector compute it from the same fields. */
import { digest } from "./canonical.ts";
import type { Approval, ApprovalSubject } from "./ports.ts";
import type { Privilege } from "./tools.ts";

const RANK: Readonly<Record<Privilege, number>> = { R: 0, P: 0, S: 1, D: 2, H: 3, X: 4 };
export const stricter = (a: Privilege, b: Privilege): Privilege => (RANK[a] >= RANK[b] ? a : b);
export const covers = (held: Privilege, needed: Privilege): boolean =>
  held === needed || (RANK[held] >= RANK[needed] && RANK[needed] >= RANK.D);

export const approvalSubjectDigest = (
  subject: ApprovalSubject,
  operations: readonly string[],
  terms: Pick<Approval, "nonce" | "expiresAtMs" | "maxCostUnits" | "privilege">,
): string =>
  digest({
    contract: "gefi.cloudflare.approval-subject.v1",
    subject: { ...subject },
    operations: [...operations].sort(),
    nonce: terms.nonce,
    expiresAtMs: terms.expiresAtMs,
    maxCostUnits: terms.maxCostUnits,
    privilege: terms.privilege,
  });
