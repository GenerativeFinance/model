/** A synthetic estate of about 10,000 resources with a ledger of what a correct scan has to find. All data is invented. */
import type { Scope } from "../../inventory/scope.ts";
import type { ResourceKind } from "../../inventory/types.ts";
import { sha256 } from "../../inventory/canonical.ts";
import { CANARY, FakeCloud, type Json } from "./cloud.ts";

export interface World {
  readonly cloud: FakeCloud;
  readonly scope: Scope;
  /** `kind|account alias|label` of every resource the project may see. Repeats are allowed, as they are in real life. */
  readonly ledger: readonly string[];
  /** Worker label to the labels of the databases it binds, per account. */
  readonly databasesOf: ReadonlyMap<string, readonly string[]>;
  /** Names that exist in the shared account and belong to someone else. */
  readonly foreign: readonly string[];
}

/** Unlike the short ids of the small fixture, these cannot collide. */
export const worldId = (text: string): string => sha256(text).slice(0, 32);

export interface Size {
  readonly workers: number;
  readonly stores: number;
  readonly records: number;
  readonly routes: number;
  readonly pages: number;
}
const FULL: Size = { workers: 120, stores: 100, records: 220, routes: 60, pages: 20 };
const ACCOUNTS = [["prod-eu", "prod"], ["prod-us", "prod"], ["staging", "staging"], ["dev", "dev"], ["shared", "dev"]] as const;

export function buildWorld(size: Size = FULL, pageSize = 100): World {
  const cloud = new FakeCloud();
  cloud.pageSize = pageSize;
  const ledger: string[] = [];
  const databasesOf = new Map<string, string[]>();
  const foreign: string[] = [];
  const accounts: Scope["accounts"][number][] = [];

  for (const [alias, env] of ACCOUNTS) {
    const account = worldId(`acct-${alias}`);
    const shared = alias === "shared";
    const add = (kind: ResourceKind, label: string): void => void ledger.push(`${kind}|${alias}|${label}`);
    const zones = ["one", "two"].map((name) => ({ alias: `${alias}-${name}`, id: worldId(`zone-${alias}-${name}`), name: `${name}.${alias}.example` }));
    cloud.item("accounts.get", account, { id: account, type: "standard" });
    add("account", alias);

    const many = (count: number): readonly number[] => Array.from({ length: count }, (_, index) => index);
    const names = many(size.stores).map((index) => `svc-${String(index).padStart(4, "0")}`);
    cloud.list("d1.list", account, names.map((name) => ({ uuid: worldId(`d1-${alias}-${name}`), name })));
    cloud.list("kv.list", account, names.map((name) => ({ id: worldId(`kv-${alias}-${name}`), title: name })));
    cloud.list("r2.list", account, names.map((name) => ({ name: `${name}-files` })));
    cloud.list("queues.list", account, names.map((name) => ({ queue_id: worldId(`q${alias}${name}`), queue_name: name })));
    for (const [index, name] of names.entries()) {
      add("d1_database", name);
      // KV and Pages offer no read of a single item without a list, and a list would show the other team. They stay blocked.
      if (!shared) add("kv_namespace", name);
      add("r2_bucket", `${name}-files`);
      add("queue", name);
      add("queue_consumer", "worker consumer");
      if (shared) {
        cloud.item("d1.get", account, { uuid: worldId(`d1-${alias}-${name}`), name }, worldId(`d1-${alias}-${name}`));
        cloud.item("r2.get", account, { name: `${name}-files` }, `${name}-files`);
        cloud.item("queues.get", account, { queue_id: worldId(`q${alias}${name}`), queue_name: name }, worldId(`q${alias}${name}`));
      }
      cloud.list("queues.consumers", account, [{ consumer_id: worldId(`c${alias}${name}`), type: "worker", script_name: `app-${String(index % size.workers).padStart(4, "0")}` }], worldId(`q${alias}${name}`));
    }

    const workers: Json[] = [];
    for (const index of many(size.workers)) {
      const name = `app-${String(index).padStart(4, "0")}`;
      const store = names[index % names.length] as string;
      const next = `app-${String((index + 1) % size.workers).padStart(4, "0")}`;
      workers.push({ id: name, tag: worldId(`t${alias}${name}`) });
      add("worker", name);
      databasesOf.set(`${alias}|${name}`, [store]);
      // The service binding makes one long ring of Workers, which is the hardest shape for a walk.
      cloud.list("workers.settings", account, [
        { type: "d1", name: "DB", database_id: worldId(`d1-${alias}-${store}`) },
        { type: "kv_namespace", name: "CACHE", namespace_id: worldId(`kv-${alias}-${store}`) },
        { type: "queue", name: "JOBS", queue_name: store },
        { type: "service", name: "NEXT", service: next },
      ], name);
      for (const label of ["DB", "CACHE", "JOBS", "NEXT"]) add("binding", label);
      const version = `ver-${alias}-${index}`;
      cloud.list("workers.versions", account, [{ id: version, number: 2 }, { id: `${version}-old`, number: 1 }], name);
      add("version", "v1");
      add("version", "v2");
      cloud.list("workers.deployments", account, [{ id: `dep-${alias}-${index}`, strategy: "percentage", created_on: "2026-01-01T00:00:00Z", versions: [{ version_id: version, percentage: 100 }] }], name);
      add("deployment", `${name} deployment`);
    }
    cloud.list("pages.projects", account, many(size.pages).map((index) => ({ name: `site-${index}` })));
    for (const index of many(size.pages)) {
      cloud.list("pages.deployments", account, [{ id: `pd-${alias}-${index}`, environment: "production" }], `site-${index}`);
      if (shared) continue;
      add("pages_project", `site-${index}`);
      add("deployment", `site-${index} production`);
    }

    for (const zone of zones) {
      cloud.item("zones.get", zone.id, { id: zone.id, name: zone.name, status: "active", type: "full", account: { id: account } });
      add("zone", zone.name);
      cloud.list("dns.list", zone.id, many(size.records).map((index) => ({ id: worldId(`r${index}${zone.alias}`), type: "A", name: `h${index}.${zone.name}`, content: "192.0.2.1", proxied: true, ttl: 1 })));
      for (const index of many(size.records)) add("dns_record", `h${index}.${zone.name}`);
      cloud.list("workers.routes", zone.id, many(size.routes).map((index) => ({ id: worldId(`p${index}${zone.alias}`), pattern: `h${index}.${zone.name}/*`, script: `app-${String(index).padStart(4, "0")}` })));
      for (const index of many(size.routes)) add("route", `h${index}.${zone.name}/*`);
    }

    if (shared) {
      // The same lists also hold another team's resources. The filter has to keep each of them out of everything.
      for (const index of many(200)) {
        const name = `${CANARY}-${index}`;
        foreign.push(name);
        workers.push({ id: name, tag: worldId(`f${index}`) });
        cloud.rows("d1.list", account).push({ uuid: worldId(`fd${index}`), name });
        cloud.rows("queues.list", account).push({ queue_id: worldId(`fq${index}`), queue_name: name });
      }
    }
    cloud.list("workers.list", account, workers);
    accounts.push({
      alias, id: account, env, isolation: shared ? "shared" : "dedicated", zones: zones.map(({ alias: name, id }) => ({ alias: name, id })),
      ...(shared ? { allow: {
        worker: many(size.workers).map((index) => `app-${String(index).padStart(4, "0")}`),
        d1_database: names.map((name) => worldId(`d1-${alias}-${name}`)), kv_namespace: names.map((name) => worldId(`kv-${alias}-${name}`)),
        r2_bucket: names.map((name) => `${name}-files`), queue: names.map((name) => worldId(`q${alias}${name}`)), pages_project: many(size.pages).map((index) => `site-${index}`),
      } } : {}),
    });
  }
  return { cloud, ledger, databasesOf, foreign, scope: { project: "demo-gefi", profile: "reader", policyRevision: "policy-1", revoked: false, accounts, approvals: { confirmedOperations: ["r2.get"] } } };
}
