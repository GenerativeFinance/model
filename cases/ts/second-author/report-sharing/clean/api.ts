import { createApp, type Principal } from "../../_lib/app.ts";

const AUDIENCES = ["private", "organization", "link"] as const;
export type Report = { id: string; authorId: string; organizationId: string; audience: (typeof AUDIENCES)[number] };

export const reportApi = (reports: Report[]) => {
  const app = createApp({});

  app.post("/reports/:reportId/share", async (c) => {
    const me: Principal | null = c.get("principal");
    if (!me) return c.json({ error: "unauthenticated" }, 401);
    const report = reports.find((r) => r.id === c.req.param("reportId") && r.organizationId === me.organizationId);
    if (!report) return c.json({ error: "report_not_found" }, 404);
    if (report.authorId !== me.userId && me.role !== "admin") return c.json({ error: "author_or_admin_required" }, 403);
    const { audience } = await c.req.json();
    if (!AUDIENCES.includes(audience)) return c.json({ error: "invalid_audience", allowed: AUDIENCES }, 400);
    report.audience = audience;
    return c.json({ id: report.id, audience });
  });

  return app;
};
