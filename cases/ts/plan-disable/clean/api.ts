import { AccessError, createApp } from "../../_lib/app.ts";

function authorizeBilling(principal: any) {
  if (!["owner", "admin"].includes(principal.role)) throw new AccessError(403, "permission_denied");
}

export function build(store: any) {
  const app = createApp({ store });
  app.post("/v1/billing/plans/:planId/disable", (c) => {
    const principal = c.get("principal");
    authorizeBilling(principal);
    const plan = store.plans.find((p: any) => p.id === c.req.param("planId") && p.organizationId === principal.organizationId);
    if (!plan) return c.json({ error: "not_found" }, 404);
    plan.enabled = false;
    return c.json(plan);
  });
  return app;
}
