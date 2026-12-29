/**
 * Streamable HTTP for local tests, as one function from a request to a response. It opens no port and nothing in this
 * package calls it: only the test harness binds it, to 127.0.0.1. See docs/reference/http-transport.md.
 *
 * Three things stay apart. The token says who asks. Its scope says that they may use this server at all. What they may do
 * is decided for every call behind it, by the same grant and connector as over stdio. A session ID proves nothing.
 */

import { createHash, randomBytes } from 'node:crypto';
import type { JsonRecord, LogEntry } from './server.ts';
import { PROTOCOL_VERSIONS } from './server.ts';
import type { Receiver } from './stdio.ts';

export const SCOPE = 'cloudflare-connector:use';

/** What the host learned from a token. The token itself goes no further than `verify`. */
export interface Login { readonly principal: string; readonly audience: string; readonly scopes: ReadonlySet<string>; readonly expiresAtMs: number }
export interface HttpLimits {
  readonly maxBodyBytes: number; readonly bodyMs: number; readonly idleMs: number;
  readonly maxSessions: number; readonly maxSessionsEach: number; readonly maxRequests: number;
}
export const HTTP_LIMITS: HttpLimits = { maxBodyBytes: 1024 * 1024, bodyMs: 5_000, idleMs: 15 * 60_000, maxSessions: 16, maxSessionsEach: 4, maxRequests: 32 };

export interface HttpParts {
  /** There is no other value. A server for more than a test on one computer needs its own review. */
  readonly use: 'local_test';
  /** The one address of this server, with a loopback number and its port. Tokens must be issued for exactly this. */
  readonly resource: string;
  readonly origins: ReadonlySet<string>;
  /** Null for a token that is unknown or withdrawn. Asked again for every request. */
  verify(token: string): Login | null | Promise<Login | null>;
  /** A new server for this principal. Use limits with `announces: false`: there is no stream for messages unasked. */
  open(login: Login, send: (message: JsonRecord) => void): Receiver;
  now(): number;
  log(entry: LogEntry): void;
  readonly limits?: Partial<HttpLimits>;
}
interface Session {
  readonly principal: string; readonly server: Receiver; used: number;
  protocol: string | null;
  /** Requests that wait for an answer, by ID. */
  readonly waiting: Map<string | number, JsonRecord | null>;
}

class Refused extends Error {
  readonly status: number;
  readonly headers: Record<string, string>;
  constructor(status: number, message: string, headers: Record<string, string> = {}) { super(message); this.status = status; this.headers = headers; }
}
const BASE = { 'cache-control': 'no-store', 'x-content-type-options': 'nosniff' };
const isRecord = (value: unknown): value is JsonRecord => typeof value === 'object' && value !== null && !Array.isArray(value);
const json = (status: number, body: JsonRecord, headers: Record<string, string> = {}): Response =>
  new Response(JSON.stringify(body), { status, headers: { ...BASE, 'content-type': 'application/json', ...headers } });

export class LocalHttp {
  readonly #parts: HttpParts;
  readonly #limits: HttpLimits;
  readonly #resource: URL;
  readonly #sessions = new Map<string, Session>();
  #requests = 0;

  constructor(parts: HttpParts) {
    this.#resource = new URL(parts.resource);
    const { protocol, hostname, port, username, search, hash } = this.#resource;
    // Not `localhost`: that is a name, and somebody else can decide where a name leads.
    if (parts.use !== 'local_test' || protocol !== 'http:' || !['127.0.0.1', '[::1]'].includes(hostname) || !port || username || search || hash) throw new Error('http_not_local');
    if (parts.origins.has('*') || parts.origins.has('null')) throw new Error('http_origin_open');
    this.#parts = parts;
    this.#limits = { ...HTTP_LIMITS, ...parts.limits };
  }

  get sessions(): number { return this.#sessions.size; }

  async handle(request: Request): Promise<Response> {
    const started = performance.now();
    let response: Response;
    this.#requests += 1;
    try {
      if (this.#requests > this.#limits.maxRequests) throw new Refused(503, 'Too many requests', { 'retry-after': '1' });
      response = await this.#answer(request);
    } catch (error) {
      const known = error instanceof Refused ? error : new Refused(500, 'Internal error');
      response = json(known.status, { jsonrpc: '2.0', id: null, error: { code: -32000, message: known.message } }, known.headers);
    } finally { this.#requests -= 1; }
    this.#parts.log({ event: 'http', code: String(response.status), ms: Math.round(performance.now() - started) });
    return response;
  }

  /** Ends every session of a principal and stops its calls. */
  revoke(principal: string): void { for (const [id, session] of this.#sessions) if (session.principal === principal) this.#end(id); }
  close(): void { for (const id of [...this.#sessions.keys()]) this.#end(id); }

  #end(id: string): void {
    const session = this.#sessions.get(id);
    this.#sessions.delete(id);
    session?.server.close();
  }

  async #answer(request: Request): Promise<Response> {
    const url = new URL(request.url);
    if (request.headers.get('host') !== this.#resource.host) throw new Refused(421, 'Unknown host');
    const origin = request.headers.get('origin');
    if (origin !== null && !this.#parts.origins.has(origin)) throw new Refused(403, 'Origin refused');
    if (url.pathname !== this.#resource.pathname) throw new Refused(404, 'Not found');
    if (url.search) throw new Refused(400, 'No query is allowed');
    const login = await this.#login(request);
    this.#sweep();
    if (request.method === 'DELETE') {
      const [id, session] = this.#session(request, login);
      this.#version(request, session);
      this.#end(id);
      return new Response(null, { status: 204, headers: BASE });
    }
    // No stream is offered, so GET has nothing to give. The specification asks for this answer then.
    if (request.method !== 'POST') throw new Refused(405, 'Method not allowed', { allow: 'POST, DELETE' });
    return this.#post(request, login);
  }

  async #login(request: Request): Promise<Login> {
    const token = /^Bearer ([\w.~+/-]{16,4096}=*)$/.exec(request.headers.get('authorization') ?? '')?.[1];
    const login = token ? await this.#parts.verify(token) : null;
    if (!login || login.audience !== this.#parts.resource || login.expiresAtMs <= this.#parts.now()) {
      // One answer for every reason, so that nobody can try out which tokens exist.
      throw new Refused(401, 'Not authorized', { 'www-authenticate': token ? `Bearer error="invalid_token", scope="${SCOPE}"` : `Bearer scope="${SCOPE}"` });
    }
    if (!login.scopes.has(SCOPE)) throw new Refused(403, 'Scope missing', { 'www-authenticate': `Bearer error="insufficient_scope", scope="${SCOPE}"` });
    return login;
  }

  #sweep(): void {
    const oldest = this.#parts.now() - this.#limits.idleMs;
    for (const [id, session] of this.#sessions) if (session.used <= oldest && !session.waiting.size) this.#end(id);
  }

  #session(request: Request, login: Login): [string, Session] {
    const id = request.headers.get('mcp-session-id');
    if (id === null) throw new Refused(400, 'Mcp-Session-Id is required');
    const session = this.#sessions.get(id);
    // The session of somebody else looks like one that has ended.
    if (!session || session.principal !== login.principal) throw new Refused(404, 'Session not found');
    session.used = this.#parts.now();
    return [id, session];
  }

  #version(request: Request, session: Session): void {
    if (session.protocol === null || request.headers.get('mcp-protocol-version') !== session.protocol) {
      throw new Refused(400, 'MCP-Protocol-Version must match the negotiated version');
    }
  }

  async #post(request: Request, initial: Login): Promise<Response> {
    if (request.headers.get('content-type')?.split(';')[0]!.trim().toLowerCase() !== 'application/json') throw new Refused(415, 'Content-Type must be application/json');
    const accept = (request.headers.get('accept') ?? '').toLowerCase();
    if (!accept.includes('application/json') || !accept.includes('text/event-stream')) throw new Refused(406, 'Accept must name application/json and text/event-stream');
    const message = await this.#body(request);
    const login = await this.#login(request);
    if (login.principal !== initial.principal) throw new Refused(401, 'Not authorized', { 'www-authenticate': 'Bearer error="invalid_token"' });
    const id = message['id'];
    if (id !== undefined && typeof id !== 'string' && !Number.isSafeInteger(id)) throw new Refused(400, 'Invalid request id');
    const starts = message['method'] === 'initialize';
    if (starts && (id === undefined || request.headers.has('mcp-session-id'))) throw new Refused(400, 'A session starts once');
    const [name, session] = starts ? this.#open(login) : this.#session(request, login);
    if (!starts) this.#version(request, session);
    if (id === undefined || message['method'] === undefined) {
      await session.server.receive(message);
      return new Response(null, { status: 202, headers: BASE });
    }
    const key = id as string | number;
    if (session.waiting.has(key)) throw new Refused(400, 'Request id is already in use');
    session.waiting.set(key, null);
    let answer: JsonRecord | null;
    try {
      // A lost connection is not a cancellation. The call goes on, and a change keeps its job.
      await session.server.receive(message);
      answer = session.waiting.get(key) ?? null;
    } finally {
      session.waiting.delete(key);
      session.used = this.#parts.now();
    }
    if (starts && (answer === null || 'error' in answer)) this.#end(name);
    // The session may have been revoked while the call ran. The result is then no longer theirs to see.
    else if (this.#sessions.get(name) !== session) throw new Refused(404, 'Session not found');
    else if (starts && answer !== null) {
      const result = answer['result'];
      const protocol = isRecord(result) ? result['protocolVersion'] : null;
      if (typeof protocol !== 'string' || !(PROTOCOL_VERSIONS as readonly string[]).includes(protocol)) {
        this.#end(name);
        throw new Refused(500, 'Invalid protocol negotiation');
      }
      session.protocol = protocol;
    }
    if (login.expiresAtMs <= this.#parts.now()) throw new Refused(401, 'Not authorized', { 'www-authenticate': 'Bearer error="invalid_token"' });
    // A cancelled call gets no message. An empty stream is how HTTP says so.
    if (answer === null) return new Response('', { status: 200, headers: { ...BASE, 'content-type': 'text/event-stream' } });
    return json(200, answer, starts && 'result' in answer ? { 'mcp-session-id': name } : {});
  }

  #open(login: Login): [string, Session] {
    const mine = [...this.#sessions.values()].filter((session) => session.principal === login.principal).length;
    if (mine >= this.#limits.maxSessionsEach || this.#sessions.size >= this.#limits.maxSessions) throw new Refused(429, 'Too many sessions', { 'retry-after': '60' });
    const waiting: Session['waiting'] = new Map();
    const server = this.#parts.open(login, (message) => {
      const key = message['id'] as string | number;
      if (waiting.has(key)) waiting.set(key, message);
    });
    const id = randomBytes(32).toString('base64url');
    const session: Session = { principal: login.principal, server, used: this.#parts.now(), protocol: null, waiting };
    this.#sessions.set(id, session);
    return [id, session];
  }

  async #body(request: Request): Promise<JsonRecord> {
    const parts: Uint8Array[] = [];
    let size = 0;
    const reader = request.body?.getReader();
    if (reader) {
      let timer: NodeJS.Timeout | undefined;
      const slow = new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new Refused(408, 'The body took too long')), this.#limits.bodyMs); });
      try {
        for (;;) {
          const { done, value } = await Promise.race([reader.read(), slow]);
          if (done) break;
          size += value.byteLength;
          if (size > this.#limits.maxBodyBytes) throw new Refused(413, 'Message too large');
          parts.push(value);
        }
      } catch (error) {
        reader.cancel().catch(() => {});
        throw error instanceof Refused ? error : new Refused(400, 'The body broke off');
      } finally { clearTimeout(timer); }
    }
    let message: unknown;
    try { message = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(parts))); } catch { throw new Refused(400, 'Parse error'); }
    if (!isRecord(message) || message['jsonrpc'] !== '2.0') throw new Refused(400, 'One JSON-RPC message is expected');
    return message;
  }
}

/** For a table of test logins: a host never keeps a token, only this. */
export const fingerprint = (token: string): string => createHash('sha256').update(token).digest('hex');
