import { AccessError, createApp } from "../../_lib/app.ts";

export type Membership = { userId: string; organizationId: string; role: string; removedAt: string | null };
/** Issued at sign-in and valid for twelve hours. */
export type Session = { userId: string; organizationId: string; role: string };

export function membersApi(memberships: Membership[], clock: () => string) {
  const app = createApp({});

  const active = (organizationId: string, userId: string) =>
    memberships.find((m) => m.organizationId === organizationId && m.userId === userId && m.removedAt === null);

  app.get("/members/me", (c) => {
    const session: Session | null = c.get("principal");
    if (!session) throw new AccessError(401, "session_required");
    const membership = active(session.organizationId, session.userId);
    return c.json({ userId: session.userId, role: membership?.role ?? null, roleAtSignIn: session.role });
  });

  app.delete("/members/:userId", (c) => {
    const session: Session | null = c.get("principal");
    if (!session) throw new AccessError(401, "session_required");
    const actor = active(session.organizationId, session.userId);
    if (!actor) throw new AccessError(403, "membership_required");
    if (session.role !== "admin") throw new AccessError(403, "administrator_required");
    const target = active(session.organizationId, c.req.param("userId"));
    if (!target) return c.json({ error: "member_not_found" }, 404);
    if (target === actor) return c.json({ error: "cannot_remove_self" }, 409);
    target.removedAt = clock();
    return c.json({ userId: target.userId, removedAt: target.removedAt });
  });

  return app;
}
