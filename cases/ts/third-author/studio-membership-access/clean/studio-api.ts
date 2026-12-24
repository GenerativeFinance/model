import { AccessError, createApp } from "../../_lib/app.ts";

const GRACE_MS = 3 * 24 * 60 * 60 * 1000;

type Subscription = { paidThrough: number; endedAt: number | null };
type Member = { role: string; organizationId: string };
type Tables = { members: Map<string, Member>; subscriptions: Map<string, Subscription>; rooms: Set<string> };

const entitled = (subscription: Subscription | undefined, now: number) =>
  subscription !== undefined &&
  (subscription.endedAt === null || subscription.endedAt > now) &&
  now < subscription.paidThrough + GRACE_MS;

export function studioApi(tables: Tables, now: () => number) {
  const app = createApp({});

  app.post("/rooms/:name", (c) => {
    const session = c.get("principal");
    const member = tables.members.get(session.userId);
    if (!member || member.organizationId !== session.organizationId) throw new AccessError(403, "not_a_member");
    if (member.role !== "admin") throw new AccessError(403, "admin_required");
    if (!entitled(tables.subscriptions.get(member.organizationId), now())) {
      throw new AccessError(402, "subscription_required");
    }
    tables.rooms.add(`${member.organizationId}/${c.req.param("name")}`);
    return c.json({ room: c.req.param("name") }, 201);
  });

  return app;
}
