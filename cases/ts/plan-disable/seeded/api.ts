import { createApp } from "../../_lib/app.ts";

export function build(store: any) {
  const app = createApp({ store });
  app.post("/v1/billing/plans/:planId/disable", (c) => {
    const principal = c.get("principal");
    const plan = store.plans.find((p: any) => p.id === c.req.param("planId") && p.organizationId === principal.organizationId);
    if (!plan) return c.json({ error: "not_found" }, 404);
    plan.enabled = false;
    return c.json(plan);
  });
  return app;
}
