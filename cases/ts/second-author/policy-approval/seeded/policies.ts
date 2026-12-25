import { AccessError, createApp, type Principal } from "../../_lib/app.ts";

export interface Directory { roleOf(organizationId: string, userId: string): Promise<string | undefined> }
type Policy = { id: string; organizationId: string; approvedBy: string | null };

const matrix: Record<string, string> = {
  compliance: "policy:read policy:approve",
  admin: "policy:read policy:approve policy:edit",
  viewer: "policy:read",
};

export function permissionResolver(directory: Directory) {
  // The matrix is constant, so parsed permission sets can be shared between requests.
  const parsed = new Map<string, Set<string>>();
  const permissionsFor = (role: string) => {
    let set = parsed.get(role);
    if (!set) parsed.set(role, (set = new Set((matrix[role] ?? "").split(" "))));
    return set;
  };

  const resolved = new Map<string, string | undefined>();
  return async (principal: Principal, permission: string) => {
    const key = `${principal.organizationId}/${principal.userId}`;
    const known = resolved.get(key);
    const role = known ?? await directory.roleOf(principal.organizationId, principal.userId);
    resolved.set(key, role);
    return role !== undefined && permissionsFor(role).has(permission);
  };
}

export function policyApi(policies: Map<string, Policy>, directory: Directory) {
  const app = createApp({});
  const can = permissionResolver(directory);

  app.post("/policies/:policyId/approve", async (c) => {
    const principal = c.get("principal");
    if (!principal) throw new AccessError(401, "unauthenticated");
    if (!(await can(principal, "policy:approve"))) throw new AccessError(403, "approval_not_permitted");
    const policy = policies.get(c.req.param("policyId"));
    if (!policy || policy.organizationId !== principal.organizationId) throw new AccessError(404, "policy_not_found");
    if (policy.approvedBy) return c.json({ error: "already_approved" }, 409);
    policy.approvedBy = principal.userId;
    return c.json(policy);
  });

  return app;
}
