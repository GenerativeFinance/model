export interface StatementRow {
  contractorId: string;
  period: string;
  gross_minor: number;
  withheld_minor: number;
  currency: string;
}

interface StatementSource {
  load(orgId: string, period: string): Promise<StatementRow[]>;
}

export async function getStatements(
  source: StatementSource,
  caller: { orgId: string } | null,
  period: string,
): Promise<Response> {
  if (!caller) return Response.json({ error: 'unauthenticated' }, { status: 401 });
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(period)) return Response.json({ error: 'period_invalid' }, { status: 400 });

  const rows = await source.load(caller.orgId, period);
  return Response.json({
    period,
    statements: rows.map((row) => ({
      contractorId: row.contractorId,
      grossMinor: row.gross_minor,
      withheldMinor: row.withheld_minor,
      currency: row.currency,
    })),
  });
}
