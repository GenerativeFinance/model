/**
 * Requests built by the official TypeScript SDK, pinned in `package.json`.
 *
 * The SDK only builds requests here. Its typed methods return `result` alone, so an HTTP 200 with `success: false`
 * would look like an empty answer, and on an error status it reads the whole body into memory. The connector therefore
 * takes the finished request, compares it with its own REST map, and sends and reads it itself. Retries, automatic
 * paging, environment variables and the SDK's date-dependent API version have no effect.
 *
 * Every call below is checked by the compiler against the SDK's own types, which is how a changed signature shows up.
 */
import type Cloudflare from "cloudflare";
import type { PhaseParam } from "cloudflare/resources/rulesets/rulesets";
import { ConnectorError } from "../../contracts/v1/errors.ts";
import type { ProviderRequest } from "../../contracts/v1/ports.ts";
import { API_BASE, API_VERSION } from "../../registry/registry.ts";
import { MULTIPART, multipartBody } from "./multipart.ts";
import { pathOf, queryOf, readRest } from "./rest.ts";
import type { BuildInput, ProviderAdapter } from "./types.ts";

interface CallInput {
  readonly path: Readonly<Record<string, string>>;
  readonly query: object;
  readonly body: object;
}
interface CallOptions {
  readonly maxRetries: 0;
}
interface Pending {
  asResponse(): Promise<Response>;
}
type Call = (client: Cloudflare, input: CallInput, options: CallOptions) => Pending;

export const SDK_CALLS: Readonly<Record<string, Call>> = {
  "accounts.list": (c, i, o) => c.accounts.list({ ...i.query }, o),
  "accounts.get": (c, i, o) => c.accounts.get({ account_id: i.path["account_id"]!, ...i.query }, o),
  "zones.list": (c, i, o) => c.zones.list({ ...i.query }, o),
  "zones.get": (c, i, o) => c.zones.get({ zone_id: i.path["zone_id"]!, ...i.query }, o),
  "registrar.registrations.list": (c, i, o) => c.registrar.registrations.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "accounts.tokens.verify": (c, i, o) => c.accounts.tokens.verify({ account_id: i.path["account_id"]!, ...i.query }, o),
  "user.tokens.verify": (c, _, o) => c.user.tokens.verify(o),
  "workers.scripts.list": (c, i, o) => c.workers.scripts.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "workers.settings.get": (c, i, o) => c.workers.scripts.scriptAndVersionSettings.get(i.path["script_name"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "workers.scripts.content": (c, i, o) => c.workers.scripts.get(i.path["script_name"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "workers.versions.list": (c, i, o) => c.workers.scripts.versions.list(i.path["script_name"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "workers.versions.get": (c, i, o) => c.workers.scripts.versions.get(i.path["version_id"]!, { account_id: i.path["account_id"]!, script_name: i.path["script_name"]!, ...i.query }, o),
  "workers.deployments.list": (c, i, o) => c.workers.scripts.deployments.list(i.path["script_name"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "workers.deployments.get": (c, i, o) => c.workers.scripts.deployments.get(i.path["deployment_id"]!, { account_id: i.path["account_id"]!, script_name: i.path["script_name"]!, ...i.query }, o),
  "workers.domains.list": (c, i, o) => c.workers.domains.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "workers.routes.list": (c, i, o) => c.workers.routes.list({ zone_id: i.path["zone_id"]!, ...i.query }, o),
  "pages.projects.list": (c, i, o) => c.pages.projects.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "pages.deployments.list": (c, i, o) => c.pages.projects.deployments.list(i.path["project_name"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "pages.deployments.get": (c, i, o) => c.pages.projects.deployments.get(i.path["deployment_id"]!, { account_id: i.path["account_id"]!, project_name: i.path["project_name"]!, ...i.query }, o),
  "d1.databases.list": (c, i, o) => c.d1.database.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "d1.databases.get": (c, i, o) => c.d1.database.get(i.path["database_id"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "d1.query.read": (c, i, o) => c.d1.database.query(i.path["database_id"]!, { account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "r2.buckets.list": (c, i, o) => c.r2.buckets.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "r2.buckets.get": (c, i, o) => c.r2.buckets.get(i.path["bucket_name"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "kv.namespaces.list": (c, i, o) => c.kv.namespaces.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "kv.keys.list": (c, i, o) => c.kv.namespaces.keys.list(i.path["namespace_id"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "queues.list": (c, i, o) => c.queues.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "queues.get": (c, i, o) => c.queues.get(i.path["queue_id"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "queues.consumers.list": (c, i, o) => c.queues.consumers.list(i.path["queue_id"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "durable_objects.namespaces.list": (c, i, o) => c.durableObjects.namespaces.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "vectorize.indexes.list": (c, i, o) => c.vectorize.indexes.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "ai.models.list": (c, i, o) => c.ai.models.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "ai_gateway.gateways.list": (c, i, o) => c.aiGateway.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "workflows.list": (c, i, o) => c.workflows.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "containers.applications.list": (c, i, o) => c.containers.applications.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "dns.records.list": (c, i, o) => c.dns.records.list({ zone_id: i.path["zone_id"]!, ...i.query }, o),
  "dns.records.get": (c, i, o) => c.dns.records.get(i.path["dns_record_id"]!, { zone_id: i.path["zone_id"]!, ...i.query }, o),
  "zones.settings.get": (c, i, o) => c.zones.settings.get(i.path["setting_id"]!, { zone_id: i.path["zone_id"]!, ...i.query }, o),
  "zones.rulesets.list": (c, i, o) => c.rulesets.list({ zone_id: i.path["zone_id"]!, ...i.query }, o),
  "zones.rulesets.entrypoint": (c, i, o) => c.rulesets.phases.get(i.path["ruleset_phase"] as PhaseParam, { zone_id: i.path["zone_id"]!, ...i.query }, o),
  "zones.rulesets.get": (c, i, o) => c.rulesets.get(i.path["ruleset_id"]!, { zone_id: i.path["zone_id"]!, ...i.query }, o),
  "accounts.rulesets.list": (c, i, o) => c.rulesets.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "accounts.rulesets.get": (c, i, o) => c.rulesets.get(i.path["ruleset_id"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "access.apps.list": (c, i, o) => c.zeroTrust.access.applications.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "access.policies.list": (c, i, o) => c.zeroTrust.access.policies.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "gateway.rules.list": (c, i, o) => c.zeroTrust.gateway.rules.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "api_gateway.configuration.get": (c, i, o) => c.apiGateway.configurations.get({ zone_id: i.path["zone_id"]!, ...i.query }, o),
  "api_gateway.operations.list": (c, i, o) => c.apiGateway.operations.list({ zone_id: i.path["zone_id"]!, ...i.query }, o),
  "accounts.audit.list": (c, i, o) => c.accounts.logs.audit.list(
    { account_id: i.path["account_id"]!, ...(i.query as { before: string; since: string }) }, o,
  ),
  "workers.telemetry.query": (c, i, o) => c.workers.observability.telemetry.query({ account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "queues.metrics.get": (c, i, o) => c.queues.getMetrics(i.path["queue_id"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "billing.history.list": (c, i, o) => c.billing.history.list({ account_id: i.path["account_id"]!, ...i.query }, o),
  "billing.subscriptions.list": (c, i, o) => c.accounts.subscriptions.get({ account_id: i.path["account_id"]!, ...i.query }, o),
  "workers.versions.create": (c, i, o) => c.workers.scripts.versions.create(i.path["script_name"]!, { account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "workers.deployments.create": (c, i, o) => c.workers.scripts.deployments.create(i.path["script_name"]!, { account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "workers.settings.edit": (c, i, o) => c.workers.scripts.scriptAndVersionSettings.edit(i.path["script_name"]!, { account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "workers.secrets.put": (c, i, o) => c.workers.scripts.secrets.update(i.path["script_name"]!, { account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "workers.routes.create": (c, i, o) => c.workers.routes.create({ zone_id: i.path["zone_id"]!, ...i.query, ...i.body } as never, o),
  "workers.routes.update": (c, i, o) => c.workers.routes.update(i.path["route_id"]!, { zone_id: i.path["zone_id"]!, ...i.query, ...i.body } as never, o),
  "workers.domains.put": (c, i, o) => c.workers.domains.update({ account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "d1.databases.create": (c, i, o) => c.d1.database.create({ account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "d1.databases.edit": (c, i, o) => c.d1.database.edit(i.path["database_id"]!, { account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "d1.query.write": (c, i, o) => c.d1.database.query(i.path["database_id"]!, { account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "r2.buckets.create": (c, i, o) => c.r2.buckets.create({ account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "r2.buckets.edit": (c, i, o) => c.r2.buckets.edit(i.path["bucket_name"]!, { account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "kv.namespaces.create": (c, i, o) => c.kv.namespaces.create({ account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "kv.namespaces.update": (c, i, o) => c.kv.namespaces.update(i.path["namespace_id"]!, { account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "queues.create": (c, i, o) => c.queues.create({ account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "queues.edit": (c, i, o) => c.queues.edit(i.path["queue_id"]!, { account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "queues.consumers.create": (c, i, o) => c.queues.consumers.create(i.path["queue_id"]!, { account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "dns.records.create": (c, i, o) => c.dns.records.create({ zone_id: i.path["zone_id"]!, ...i.query, ...i.body } as never, o),
  "dns.records.edit": (c, i, o) => c.dns.records.edit(i.path["dns_record_id"]!, { zone_id: i.path["zone_id"]!, ...i.query, ...i.body } as never, o),
  "zones.settings.edit": (c, i, o) => c.zones.settings.edit(i.path["setting_id"]!, { zone_id: i.path["zone_id"]!, ...i.query, ...i.body } as never, o),
  "zones.rulesets.update": (c, i, o) => c.rulesets.update(i.path["ruleset_id"]!, { zone_id: i.path["zone_id"]!, ...i.query, ...i.body } as never, o),
  "accounts.rulesets.update": (c, i, o) => c.rulesets.update(i.path["ruleset_id"]!, { account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "access.apps.update": (c, i, o) => c.zeroTrust.access.applications.update(i.path["app_id"]!, { account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "access.policies.update": (c, i, o) => c.zeroTrust.access.policies.update(i.path["policy_id"]!, { account_id: i.path["account_id"]!, ...i.query, ...i.body } as never, o),
  "dns.records.delete": (c, i, o) => c.dns.records.delete(i.path["dns_record_id"]!, { zone_id: i.path["zone_id"]!, ...i.query }, o),
  "workers.routes.delete": (c, i, o) => c.workers.routes.delete(i.path["route_id"]!, { zone_id: i.path["zone_id"]!, ...i.query }, o),
  "workers.scripts.delete": (c, i, o) => c.workers.scripts.delete(i.path["script_name"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "d1.databases.delete": (c, i, o) => c.d1.database.delete(i.path["database_id"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "r2.buckets.delete": (c, i, o) => c.r2.buckets.delete(i.path["bucket_name"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "kv.namespaces.delete": (c, i, o) => c.kv.namespaces.delete(i.path["namespace_id"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
  "queues.delete": (c, i, o) => c.queues.delete(i.path["queue_id"]!, { account_id: i.path["account_id"]!, ...i.query }, o),
};

interface Captured {
  readonly url: string;
  readonly method: string;
  readonly headers: Headers;
  readonly body: Buffer | null;
}

/** Loading the SDK takes most of a cold start, so it is loaded when first needed. */
let library: Promise<typeof Cloudflare> | undefined;

async function capture(call: Call, input: CallInput): Promise<Captured> {
  library ??= import("cloudflare").then((module) => module.default);
  let captured: Captured | undefined;
  const client = new (await library)({
    // Every option that has an environment fallback is set, so that no variable can redirect or authenticate a call.
    apiToken: "placeholder-not-a-credential",
    apiKey: null,
    apiEmail: null,
    userServiceKey: null,
    baseURL: API_BASE,
    apiVersion: API_VERSION,
    maxRetries: 0,
    logLevel: "off",
    fetch: async (url, init) => {
      const request = new Response((init?.body ?? null) as ConstructorParameters<typeof Response>[0]);
      const headers = new Headers(init?.headers as ConstructorParameters<typeof Headers>[0]);
      const type = request.headers.get("content-type");
      if (type && !headers.has("content-type")) headers.set("content-type", type);
      const body = init?.body ? Buffer.from(await request.arrayBuffer()) : null;
      captured = { url: String(url), method: (init?.method ?? "GET").toUpperCase(), headers, body };
      return new Response(null, { status: 204 });
    },
  });
  await call(client, input, { maxRetries: 0 }).asResponse();
  if (!captured) throw new ConnectorError("internal");
  return captured;
}

export async function buildWithSdk(input: BuildInput): Promise<ProviderRequest> {
  const { operation } = input;
  const call = Object.hasOwn(SDK_CALLS, operation.id) ? SDK_CALLS[operation.id] : undefined;
  if (!call) throw new ConnectorError("unsupported_operation");
  const path = API_BASE + pathOf(operation, input.path);
  const query = queryOf(input);
  const body = input.body ?? {};
  if (typeof body !== "object" || Array.isArray(body)) throw new ConnectorError("request_malformed");
  const form = Object.hasOwn(MULTIPART, operation.id) ? multipartBody(operation.id, body) : null;
  // For a form the SDK confirms only the address and the method.
  const captured = await capture(call, { path: input.path, query, body: form ? {} : (body as object) });
  // The SDK and the reviewed map must describe the same request. If an upgrade changes one, nothing is sent.
  const url = new URL(captured.url);
  const sent = [...url.searchParams.entries()].map(([name, value]) => `${name}=${value}`).sort();
  const expected = Object.entries(query).map(([name, value]) => `${name}=${value}`).sort();
  if (url.origin + url.pathname !== path || captured.method !== operation.method || sent.join("&") !== expected.join("&")) {
    throw new ConnectorError("provider_version_unsupported");
  }
  url.searchParams.sort();
  const type = form?.type ?? captured.headers.get("content-type");
  const bytes = form?.bytes ?? captured.body;
  return {
    operationId: operation.id,
    audience: "rest",
    method: operation.method,
    url: url.href,
    // An allowlist: the placeholder credential, telemetry and any header set through the environment stay behind.
    headers: {
      accept: operation.responseTypes.join(", "),
      "api-version": API_VERSION,
      ...(bytes && type ? { "content-type": type } : {}),
    },
    body: bytes,
  };
}

export const sdkAdapter: ProviderAdapter = { build: buildWithSdk, read: readRest };
