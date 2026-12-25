import { AccessError, createApp } from "../../_lib/app.ts";
import type { Principal } from "../../_lib/app.ts";

interface ApiKey {
  id: string;
  organizationId: string;
  version: number;
  revoked: boolean;
}

export class ApiKeyController {
  readonly app = createApp({});
  private keys: Map<string, ApiKey>;

  constructor(seed: ApiKey[]) {
    this.keys = new Map(seed.map((key) => [key.id, { ...key }]));
    this.app.get("/api-keys", (c) => c.json(this.list(c.get("principal"))));
    this.app.post("/api-keys/:id/rotate", (c) => c.json(this.rotate(c.get("principal"), c.req.param("id"))));
    this.app.delete("/api-keys/:id", (c) => c.json(this.revoke(c.get("principal"), c.req.param("id"))));
  }

  list(actor: Principal) {
    return [...this.keys.values()].filter((key) => key.organizationId === actor.organizationId);
  }

  rotate(actor: Principal, id: string) {
    this.assertAdmin(actor);
    const key = this.load(actor, id);
    if (key.revoked) throw new AccessError(409, "key_revoked");
    key.version += 1;
    return key;
  }

  revoke(actor: Principal, id: string) {
    this.assertAdmin(actor);
    const key = this.load(actor, id);
    key.revoked = true;
    return key;
  }

  private load(actor: Principal, id: string) {
    const key = this.keys.get(id);
    if (key?.organizationId !== actor.organizationId) throw new AccessError(404, "key_not_found");
    return key;
  }

  private assertAdmin(actor: Principal) {
    if (actor.role !== "admin") throw new AccessError(403, "admin_required");
  }
}
