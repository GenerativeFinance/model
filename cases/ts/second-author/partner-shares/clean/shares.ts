import { AccessError, createApp, type Principal } from "../../_lib/app.ts";

type Model = { id: string; organizationId: string; name: string; formula: string };
type Share = { modelId: string; recipientOrganizationId: string; until: number; withdrawn: boolean };
type Member = { organizationId: string; userId: string; role: string };

export type State = { models: Map<string, Model>; shares: Share[]; members: Member[]; organizations: Set<string> };

export function shareApi(state: State, now: () => number) {
  const app = createApp({ state });

  const session = (c: any): Principal => {
    const principal = c.get("principal");
    if (!principal) throw new AccessError(401, "unauthenticated");
    return principal;
  };

  const currentRole = ({ organizationId, userId }: Principal) =>
    state.members.find((m) => m.organizationId === organizationId && m.userId === userId)?.role;

  const ownedModel = (principal: Principal, id: string) => {
    const model = state.models.get(id);
    if (!model || model.organizationId !== principal.organizationId) throw new AccessError(404, "model_not_found");
    if (currentRole(principal) !== "admin") throw new AccessError(403, "admin_required");
    return model;
  };

  const live = (modelId: string, organizationId: string) => state.shares.find((s) =>
    s.modelId === modelId && s.recipientOrganizationId === organizationId && !s.withdrawn && s.until > now());

  app.get("/models/:modelId", (c) => {
    const principal = session(c);
    if (!currentRole(principal)) throw new AccessError(403, "membership_required");
    const model = state.models.get(c.req.param("modelId"));
    if (!model) throw new AccessError(404, "model_not_found");
    if (model.organizationId === principal.organizationId) return c.json(model);
    if (!live(model.id, principal.organizationId)) throw new AccessError(404, "model_not_found");
    return c.json({ id: model.id, name: model.name, sharedBy: model.organizationId });
  });

  app.post("/models/:modelId/shares", async (c) => {
    const model = ownedModel(session(c), c.req.param("modelId"));
    const { organizationId, days } = await c.req.json();
    if (!state.organizations.has(organizationId) || organizationId === model.organizationId) return c.json({ error: "invalid_recipient" }, 400);
    if (!Number.isInteger(days) || days < 1 || days > 90) return c.json({ error: "invalid_duration" }, 400);
    if (live(model.id, organizationId)) return c.json({ error: "already_shared" }, 409);
    const share: Share = { modelId: model.id, recipientOrganizationId: organizationId, until: now() + days * 86_400_000, withdrawn: false };
    state.shares.push(share);
    return c.json({ modelId: share.modelId, recipient: organizationId, until: new Date(share.until).toISOString() }, 201);
  });

  app.delete("/models/:modelId/shares/:organizationId", (c) => {
    const model = ownedModel(session(c), c.req.param("modelId"));
    const share = live(model.id, c.req.param("organizationId"));
    if (!share) return c.json({ error: "share_not_found" }, 404);
    share.withdrawn = true;
    return c.json({ modelId: model.id, withdrawn: true });
  });

  return app;
}
