// A dependency-free stand-in for the small part of Hono that these synthetic cases use. Not product code.
export type Principal = { userId: string; organizationId: string; role: string };
type Reply = { status: number; body: unknown };
type Context = {
  req: { param(name: string): string; json(): Promise<any>; query(name: string): string | undefined };
  get(name: string): any;
  json(body: unknown, status?: number): Reply;
};
type Handler = (c: Context) => Reply | Promise<Reply>;

export class AccessError extends Error {
  status: number;
  constructor(status: number, code: string) { super(code); this.status = status; }
}

export function createApp(values: Record<string, unknown>) {
  const routes: { method: string; parts: string[]; handler: Handler }[] = [];
  const add = (method: string) => (path: string, handler: Handler) => {
    routes.push({ method, parts: path.split("/"), handler });
  };
  async function request(method: string, url: string, principal: Principal | null, body?: unknown): Promise<Reply> {
    const [path, search = ""] = url.split("?");
    const parts = path.split("/");
    const route = routes.find((r) => r.method === method && r.parts.length === parts.length &&
      r.parts.every((part, i) => part.startsWith(":") || part === parts[i]));
    if (!route) return { status: 404, body: { error: "not_found" } };
    const query = new URLSearchParams(search);
    const context: Context = {
      req: {
        param: (name) => parts[route.parts.indexOf(`:${name}`)],
        json: async () => structuredClone(body ?? {}),
        query: (name) => query.get(name) ?? undefined,
      },
      get: (name) => (name === "principal" ? principal : values[name]),
      json: (value, status = 200) => ({ status, body: structuredClone(value) }),
    };
    try {
      return await route.handler(context);
    } catch (error) {
      if (error instanceof AccessError) return { status: error.status, body: { error: error.message } };
      throw error;
    }
  }
  return { get: add("GET"), post: add("POST"), put: add("PUT"), delete: add("DELETE"), request };
}

export const alice: Principal = { userId: "alice", organizationId: "org-north", role: "admin" };
export const bruno: Principal = { userId: "bruno", organizationId: "org-south", role: "admin" };
export const vera: Principal = { userId: "vera", organizationId: "org-north", role: "viewer" };
