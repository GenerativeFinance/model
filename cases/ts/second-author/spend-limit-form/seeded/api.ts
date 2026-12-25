import { AccessError, createApp } from "../../_lib/app.ts";

export type Project = { id: string; organizationId: string; spentMinor: number; spendLimit: number | null; currency: string };

const display = (minor: number, currency: string) =>
  `${currency} ${Math.trunc(minor / 100)}.${String(minor % 100).padStart(2, "0")}`;

export function spendLimitApi(projects: Map<string, Project>) {
  const app = createApp({});

  app.put("/projects/:projectId/spend-limit", async (c) => {
    const principal = c.get("principal");
    if (!principal) throw new AccessError(401, "unauthenticated");
    if (principal.role !== "admin") throw new AccessError(403, "admin_required");
    const project = projects.get(c.req.param("projectId"));
    if (project?.organizationId !== principal.organizationId) throw new AccessError(404, "project_not_found");
    const { spendLimit, currency } = await c.req.json();
    if (!Number.isSafeInteger(spendLimit) || spendLimit < 0) return c.json({ error: "spend_limit_must_be_minor_units" }, 400);
    if (currency !== project.currency) return c.json({ error: "currency_mismatch" }, 400);
    project.spendLimit = spendLimit;
    return c.json({ limit: display(spendLimit, currency), exceeded: project.spentMinor > spendLimit });
  });

  return app;
}
