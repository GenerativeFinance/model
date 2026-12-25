import { AccessError, createApp } from "../../_lib/app.ts";
import type { Principal } from "../../_lib/app.ts";

type Membership = { userId: string; organizationId: string; role: string; active: boolean };
type Expense = { id: string; organizationId: string; submittedBy: string; approvedBy: string | null };

const APPROVER_ROLES = new Set(["admin", "finance"]);

export function createDirectory(members: Membership[]) {
  return {
    async lookup(userId: string, organizationId: string) {
      return members.find((m) => m.userId === userId && m.organizationId === organizationId && m.active);
    },
  };
}

export function approvalDesk(directory: ReturnType<typeof createDirectory>, expenses: Expense[]) {
  const app = createApp({ directory });

  const signedIn = async (session: Principal | null) => {
    if (!session) throw new AccessError(401, "unauthenticated");
    const member = await directory.lookup(session.userId, session.organizationId);
    if (!member) throw new AccessError(403, "not_a_member");
    return { session, member };
  };

  app.post("/expenses/:id/approve", async (c) => {
    const { session, member } = await signedIn(c.get("principal"));
    if (!APPROVER_ROLES.has(session.role)) throw new AccessError(403, "approver_required");
    const expense = expenses.find(
      (e) => e.id === c.req.param("id") && e.organizationId === member.organizationId,
    );
    if (!expense) throw new AccessError(404, "expense_not_found");
    if (expense.submittedBy === session.userId) throw new AccessError(409, "own_expense");
    if (expense.approvedBy) throw new AccessError(409, "already_approved");
    expense.approvedBy = session.userId;
    return c.json(expense);
  });

  return app;
}
