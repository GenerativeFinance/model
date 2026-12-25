import { AccessError, createApp } from "../../_lib/app.ts";

export type Grant = {
  organizationId: string;
  datasetId: string;
  grantedAt: string;
  expiresAt: string | null;
  revokedAt: string | null;
};

export function datasetApi(datasets: Record<string, { title: string; rows: unknown[] }>, grants: Grant[], now: () => Date) {
  const app = createApp({});

  function entitled(organizationId: string, datasetId: string) {
    const at = now().getTime();
    return grants.some((grant) =>
      grant.organizationId === organizationId &&
      grant.datasetId === datasetId &&
      grant.revokedAt === null &&
      (grant.expiresAt === null || Date.parse(grant.expiresAt) > at));
  }

  app.get("/datasets/:datasetId/rows", (c) => {
    const principal = c.get("principal");
    if (!principal) throw new AccessError(401, "unauthenticated");
    const datasetId = c.req.param("datasetId");
    if (!entitled(principal.organizationId, datasetId)) throw new AccessError(403, "dataset_not_licensed");
    const dataset = datasets[datasetId];
    if (!dataset) return c.json({ error: "dataset_not_found" }, 404);
    return c.json({ title: dataset.title, rows: dataset.rows, servedAt: now().toISOString() });
  });

  return app;
}
