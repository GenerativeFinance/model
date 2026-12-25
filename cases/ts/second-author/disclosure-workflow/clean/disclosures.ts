import { createApp } from "../../_lib/app.ts";

const flow: Record<string, readonly string[]> = {
  draft: ["in_review"],
  in_review: ["draft", "signed"],
  signed: ["filed"],
  filed: [],
};

export type Disclosure = { id: string; organization_id: string; status: string; revision: number };
export type Repo = {
  findDisclosure(id: string, organizationId: string): Promise<Disclosure | null>;
  updateDisclosure(id: string, expectedRevision: number, patch: Partial<Disclosure>): Promise<boolean>;
};

export const disclosureApi = (repo: Repo) => {
  const app = createApp({});

  app.put("/disclosures/:id/status", async (c) => {
    const officer = c.get("principal");
    if (!officer) return c.json({ error: "unauthenticated" }, 401);
    if (officer.role !== "admin" && officer.role !== "compliance") return c.json({ error: "forbidden" }, 403);

    const disclosure = await repo.findDisclosure(c.req.param("id"), officer.organizationId);
    if (!disclosure) return c.json({ error: "disclosure_not_found" }, 404);

    const target = String((await c.req.json()).status);
    if (!flow[disclosure.status].includes(target)) {
      return c.json({ error: "invalid_status", status: target }, 409);
    }

    const saved = await repo.updateDisclosure(disclosure.id, disclosure.revision, {
      status: target,
      revision: disclosure.revision + 1,
    });
    if (!saved) return c.json({ error: "revision_conflict" }, 409);
    return c.json({ id: disclosure.id, status: target, next: flow[target] });
  });

  return app;
};
