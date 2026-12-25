import { AccessError, createApp, type Principal } from "../../_lib/app.ts";

type ProjectInput = { name: string; organizationId?: string; currency: string };
type Project = { id: string; organizationId: string; name: string; currency: string; createdBy: string };

function parseInput(raw: any): ProjectInput {
  const name = typeof raw?.name === "string" ? raw.name.trim() : "";
  if (!name || name.length > 200) throw new AccessError(400, "invalid_name");
  if (raw.organizationId !== undefined && typeof raw.organizationId !== "string") throw new AccessError(400, "invalid_organization");
  return { name, organizationId: raw.organizationId, currency: raw.currency === "EUR" ? "EUR" : "USD" };
}

export class ProjectStore {
  rows: Project[] = [];
  insert(row: Omit<Project, "id">): Project {
    const saved = { id: `prj_${this.rows.length + 1}`, ...row };
    this.rows.push(saved);
    return saved;
  }
}

export function createProjectApp(store: ProjectStore) {
  const app = createApp({ store });

  app.post("/projects", async (c) => {
    const principal = c.get("principal") as Principal | null;
    if (!principal) throw new AccessError(401, "unauthenticated");
    if (principal.role !== "admin" && principal.role !== "analyst") throw new AccessError(403, "forbidden");
    const input = parseInput(await c.req.json());
    // Older clients still send organizationId.
    if (input.organizationId && input.organizationId !== principal.organizationId) throw new AccessError(403, "organization_mismatch");
    const owner = principal.organizationId;
    const project = store.insert({
      organizationId: owner,
      name: input.name,
      currency: input.currency,
      createdBy: principal.userId,
    });
    return c.json(project, 201);
  });

  return app;
}
