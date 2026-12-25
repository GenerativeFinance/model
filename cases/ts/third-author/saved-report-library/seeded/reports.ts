import { AccessError, createApp } from "../../_lib/app.ts";

export type ReportRow = { report_id: string; org_id: string; title: string; archived: boolean };

const select = (rows: ReportRow[], where: Partial<ReportRow>) =>
  rows.filter((row) => Object.entries(where).every(([column, value]) => row[column as keyof ReportRow] === value));

function requireSession(c: { get(name: string): any }) {
  const session = c.get("principal");
  if (!session) throw new AccessError(401, "sign_in_required");
  return session;
}

export const createReportLibrary = (table: ReportRow[]) => {
  const app = createApp({});

  app.get("/reports", (c) => {
    const session = requireSession(c);
    const workspace = c.req.query("workspace") ?? session.organizationId;
    const archived = c.req.query("archived") === "true";
    const search = (c.req.query("q") ?? "").toLowerCase();
    const rows = select(table, { org_id: workspace, archived });
    return c.json({
      workspace,
      reports: rows
        .filter((row) => row.title.toLowerCase().includes(search))
        .map((row) => ({ id: row.report_id, title: row.title })),
    });
  });

  app.get("/reports/:id", (c) => {
    const session = requireSession(c);
    const [row] = select(table, { report_id: c.req.param("id"), org_id: session.organizationId });
    if (!row) throw new AccessError(404, "report_not_found");
    return c.json({ id: row.report_id, title: row.title, archived: row.archived });
  });

  return app;
};
