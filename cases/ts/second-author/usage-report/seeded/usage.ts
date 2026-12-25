import { AccessError, createApp } from "../../_lib/app.ts";

export type Meter = { tenant: string; month: string; meter: string; units: number };
type Scope = { tenant: string; month: string; meter?: string };

const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;

const scopeOf = (c: any): Scope => {
  const user = c.get("principal");
  if (user === null) throw new AccessError(401, "no_session");
  const month = c.req.query("month") ?? "";
  if (!MONTH.test(month)) throw new AccessError(400, "invalid_month");
  return {
    tenant: c.req.query("workspace") || user.organizationId,
    month,
    meter: c.req.query("meter"),
  };
};

const summarise = (rows: Meter[]) => {
  const totals: Record<string, number> = {};
  for (const { meter, units } of rows) totals[meter] = (totals[meter] ?? 0) + units;
  return totals;
};

export const usageApi = (meters: readonly Meter[]) => {
  const app = createApp({});
  const within = (scope: Scope) => meters.filter((row) =>
    row.tenant === scope.tenant && row.month === scope.month && (!scope.meter || row.meter === scope.meter));

  app.get("/usage/summary", (c) => {
    const scope = scopeOf(c);
    return c.json({ month: scope.month, totals: summarise(within(scope)) });
  });

  app.get("/usage/rows", (c) => c.json(within(scopeOf(c)).map(({ meter, units }) => ({ meter, units }))));

  return app;
};
