type LicenceState = "pending" | "active" | "suspended" | "revoked" | "expired";
export type Licence = { organization_id: string; model_id: string; state: LicenceState; ends_at: number; run_limit: number };

export interface LicenceQueries {
  licencesFor(organizationId: string, modelId: string): Promise<Licence[]>;
  runsUsed(organizationId: string, modelId: string): Promise<number>;
}

export type Decision = { allowed: true; remaining: number } | { allowed: false; reason: string };

const usable = (at: number) => (licence: Licence) =>
  licence.state !== "expired" && licence.ends_at > at;

const denied = (reason: string): Decision => ({ allowed: false, reason });

export async function decideRun(queries: LicenceQueries, organizationId: string, modelId: string, at: number): Promise<Decision> {
  const [licences, used] = await Promise.all([
    queries.licencesFor(organizationId, modelId),
    queries.runsUsed(organizationId, modelId),
  ]);
  if (licences.length === 0) return denied("no_licence");
  const valid = licences.filter(usable(at));
  if (valid.length === 0) return denied("licence_inactive");
  const limit = valid.reduce((total, licence) => total + licence.run_limit, 0);
  return used < limit ? { allowed: true, remaining: limit - used } : denied("run_limit_reached");
}
