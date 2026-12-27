type Next = () => Promise<void>;
type Handler = (c: Context, next: Next) => Promise<Response | void> | Response | void;
type Entry = { method: string; pattern: string; handler: Handler };

export class Context {
  env: any;
  private vars = new Map<string, unknown>();
  private raw: Request;
  params: Record<string, string> = {};

  constructor(raw: Request, env: unknown) {
    this.raw = raw;
    this.env = env;
  }

  get req() {
    const url = new URL(this.raw.url);
    return {
      raw: this.raw,
      param: (name: string) => this.params[name],
      query: (name: string) => url.searchParams.get(name) ?? undefined,
      header: (name: string) => this.raw.headers.get(name) ?? undefined,
      json: () => this.raw.json(),
      text: () => this.raw.text(),
    };
  }

  set(key: string, value: unknown) {
    this.vars.set(key, value);
  }

  get(key: string): any {
    return this.vars.get(key);
  }

  json(body: unknown, status = 200) {
    return Response.json(body, { status });
  }
}

function match(pattern: string, path: string): Record<string, string> | null {
  if (pattern === '*') return {};
  if (pattern.endsWith('/*')) return path.startsWith(pattern.slice(0, -1)) ? {} : null;
  const a = pattern.split('/');
  const b = path.split('/');
  if (a.length !== b.length) return null;
  const params: Record<string, string> = {};
  for (let i = 0; i < a.length; i++) {
    if (a[i].startsWith(':')) params[a[i].slice(1)] = decodeURIComponent(b[i]);
    else if (a[i] !== b[i]) return null;
  }
  return params;
}

export class Hono<E = unknown> {
  entries: Entry[] = [];
  declare readonly types: E;

  use(pattern: string, handler: Handler) {
    this.entries.push({ method: '*', pattern, handler });
    return this;
  }
  private on(method: string, pattern: string, handlers: Handler[]) {
    for (const handler of handlers) this.entries.push({ method, pattern, handler });
    return this;
  }
  get(pattern: string, ...handlers: Handler[]) {
    return this.on('GET', pattern, handlers);
  }
  post(pattern: string, ...handlers: Handler[]) {
    return this.on('POST', pattern, handlers);
  }
  put(pattern: string, ...handlers: Handler[]) {
    return this.on('PUT', pattern, handlers);
  }
  delete(pattern: string, ...handlers: Handler[]) {
    return this.on('DELETE', pattern, handlers);
  }
  route(prefix: string, sub: Hono<any>) {
    for (const e of sub.entries) {
      this.entries.push({ ...e, pattern: e.pattern === '*' ? `${prefix}/*` : prefix + e.pattern });
    }
    return this;
  }

  async fetch(request: Request, env: unknown): Promise<Response> {
    const path = new URL(request.url).pathname;
    const c = new Context(request, env);
    const chain = this.entries.filter((e) => e.method === '*' || e.method === request.method);
    let result: Response | undefined;
    const step = async (i: number): Promise<void> => {
      for (; i < chain.length; i++) {
        const params = match(chain[i].pattern, path);
        if (!params) continue;
        c.params = params;
        const at = i;
        const out = await chain[i].handler(c, () => step(at + 1));
        if (out) result = out;
        return;
      }
    };
    await step(0);
    return result ?? Response.json({ error: 'not_found' }, { status: 404 });
  }

  request(path: string, init: RequestInit, env: unknown) {
    return this.fetch(new Request(`https://app.example.com${path}`, init), env);
  }
}
