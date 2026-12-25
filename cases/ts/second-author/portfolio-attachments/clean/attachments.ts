import { AccessError, createApp } from "../../_lib/app.ts";

type Row = Record<string, string | number | null>;
export interface Database {
  selectOne(table: string, where: Row): Promise<Row | undefined>;
  select(table: string, where: Row): Promise<Row[]>;
}

export const attachmentRoutes = (db: Database) => {
  const app = createApp({ db });

  const portfolioFor = async (c: any) => {
    const principal = c.get("principal");
    if (!principal) throw new AccessError(401, "sign_in_required");
    const portfolio = await db.selectOne("portfolios", {
      id: c.req.param("portfolioId"),
      organization_id: principal.organizationId,
    });
    if (!portfolio) throw new AccessError(404, "portfolio_not_found");
    return portfolio;
  };

  app.get("/portfolios/:portfolioId/attachments", async (c) => {
    const portfolio = await portfolioFor(c);
    const rows = await db.select("attachments", { portfolio_id: portfolio.id });
    return c.json(rows.map(({ id, file_name }) => ({ id, fileName: file_name })));
  });

  app.get("/portfolios/:portfolioId/attachments/:attachmentId", async (c) => {
    const portfolio = await portfolioFor(c);
    const attachment = await db.selectOne("attachments", { id: c.req.param("attachmentId"), portfolio_id: portfolio.id });
    if (!attachment) return c.json({ error: "attachment_not_found" }, 404);
    return c.json({
      id: attachment.id,
      portfolioId: portfolio.id,
      fileName: attachment.file_name,
      contents: attachment.contents,
    });
  });

  return app;
};
