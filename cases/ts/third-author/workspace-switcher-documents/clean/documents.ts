import { AccessError, createApp } from "../../_lib/app.ts";

type Grant = { user: string; workspace: string; role: "editor" | "reader" };
type Doc = { id: string; workspace: string; title: string };

export function documentsApp(db: { grants: Grant[]; docs: Map<string, Doc> }) {
  const app = createApp({ db });

  function enter(c: { get(name: string): any; req: { query(name: string): string | undefined } }) {
    const principal = c.get("principal");
    if (!principal) throw new AccessError(401, "sign_in");
    const requested = c.req.query("workspace") ?? principal.organizationId;
    const grant = db.grants.find((g) => g.user === principal.userId && g.workspace === requested);
    if (!grant) throw new AccessError(403, "no_workspace_access");
    return grant;
  }

  function open(grant: Grant, id: string) {
    const doc = db.docs.get(id);
    if (!doc) throw new AccessError(404, "document_not_found");
    if (doc.workspace !== grant.workspace) throw new AccessError(404, "document_not_found");
    return doc;
  }

  app.get("/documents", (c) => {
    const { workspace } = enter(c);
    return c.json([...db.docs.values()].filter((doc) => doc.workspace === workspace));
  });

  app.put("/documents/:id/title", async (c) => {
    const grant = enter(c);
    const doc = open(grant, c.req.param("id"));
    if (grant.role === "reader") throw new AccessError(403, "read_only");
    const { title } = await c.req.json();
    if (typeof title !== "string" || !title.trim()) throw new AccessError(422, "title_required");
    db.docs.set(doc.id, { ...doc, title: title.trim() });
    return c.json({ id: doc.id, title: title.trim() });
  });

  return app;
}
