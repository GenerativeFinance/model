import { createApp, type Principal } from "../../_lib/app.ts";

type Settings = { invoiceEmail: string; purchaseOrder: string | null };
type Action = "billing.read" | "billing.write";

const grants: Record<string, Action[]> = {
  owner: ["billing.read", "billing.write"],
  admin: ["billing.read", "billing.write"],
  analyst: ["billing.read"],
  viewer: ["billing.read"],
};

type Work = (c: any, who: Principal) => any;

const member = (work: Work) => (c: any) => {
  const who: Principal | null = c.get("principal");
  return who ? work(c, who) : c.json({ error: "unauthenticated" }, 401);
};

const permitted = (action: Action, work: Work) => member((c, who) =>
  grants[who.role]?.includes(action) ? work(c, who) : c.json({ error: "forbidden", action }, 403));

export function billingSettings(settings: Map<string, Settings>) {
  const app = createApp({});
  const current = (who: Principal): Settings => settings.get(who.organizationId) ?? { invoiceEmail: "", purchaseOrder: null };

  // Every signed-in role may see its own organization's settings.
  app.get("/billing/settings", member((c, who) => c.json(current(who))));

  app.put("/billing/purchase-order", permitted("billing.write", async (c, who) => {
    const { purchaseOrder } = await c.req.json();
    settings.set(who.organizationId, { ...current(who), purchaseOrder: purchaseOrder ? String(purchaseOrder) : null });
    return c.json(current(who));
  }));

  app.put("/billing/contact", permitted("billing.write", async (c, who) => {
    const { invoiceEmail } = await c.req.json();
    if (typeof invoiceEmail !== "string" || !/^[^@\s]+@[^@\s]+$/.test(invoiceEmail)) return c.json({ error: "invalid_email" }, 400);
    settings.set(who.organizationId, { ...current(who), invoiceEmail });
    return c.json(current(who));
  }));

  return app;
}
