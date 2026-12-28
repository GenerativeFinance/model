/** D1, R2, KV, Queues and Durable Objects (#67). Metadata only: no rows, bodies, values or messages. */
import type { Place, Scan } from "../../inventory/scan.ts";
import { bool, num, oneOf, rec, str } from "../../inventory/text.ts";
import type { Ref } from "../../inventory/types.ts";
import { describeSchema, type SchemaBaseline } from "./d1.ts";
import { readExposure } from "./exposure.ts";
import { summarizeKeys, summarizeObjects } from "./keys.ts";

export { compareMigrations, SCHEMA_STATEMENT, type Migration, type SchemaBaseline } from "./d1.ts";
export { groupOf, prefixContains } from "./keys.ts";

export interface StorageReadOptions {
  /** Reviewed schema and migrations by D1 database id. Without one, migration status is `unknown`. */
  readonly baselines?: Readonly<Record<string, SchemaBaseline>>;
}

export const JURISDICTIONS = ["default", "eu", "us", "fedramp", "fedramp-high"] as const;
const LOCATIONS = ["apac", "eeur", "enam", "weur", "wnam", "oc"] as const;

export function storageAdapter(options: StorageReadOptions = {}): (scan: Scan) => Promise<void> {
  return async (scan) => {
    for (const account of scan.scope.accounts) {
      const place: Place = { account };
      await readD1(scan, place, options);
      await readR2(scan, place);
      await readKv(scan, place);
      await readQueues(scan, place);
      await readDurableObjects(scan, place);
    }
  };
}

function jurisdiction(item: Record<string, unknown>): string | null {
  return oneOf(str(item, "jurisdiction"), JURISDICTIONS);
}

function locate(scan: Scan, owner: Ref, place: Place, value: string | null, id: Parameters<Scan["placement"]>[4]): void {
  // `default` states that no jurisdiction was chosen. It is not a location.
  scan.placement(owner, place, "jurisdiction", value === "default" ? null : value, id);
}

async function readD1(scan: Scan, place: Place, options: StorageReadOptions): Promise<void> {
  const databases = await scan.enumerate({
    operation: "d1.list",
    place,
    idOf: (item) => str(item, "uuid"),
    targeted: { operation: "d1.get", param: "database_id" },
  });
  for (const item of databases.items) {
    const id = str(item, "uuid") as string;
    const region = jurisdiction(item);
    const database = scan.add(place, "d1.list", databases.cell, {
      kind: "d1_database",
      id,
      label: str(item, "name") ?? "unnamed",
      attrs: {
        jurisdiction: region,
        engine_version: str(item, "version"),
        read_replication: oneOf(str(rec(item, "read_replication"), "mode"), ["auto", "disabled"]),
      },
      facts: { file_size: num(item, "file_size"), num_tables: num(item, "num_tables") },
    }, item);
    locate(scan, database, place, region, "d1.list");
    await describeSchema(scan, place, database, id, options.baselines?.[id]);
  }
}

async function readR2(scan: Scan, place: Place): Promise<void> {
  const buckets = await scan.enumerate({
    operation: "r2.list",
    place,
    itemsIn: "buckets",
    idOf: (item) => str(item, "name"),
    targeted: { operation: "r2.get", param: "bucket_name" },
  });
  for (const item of buckets.items) {
    const name = str(item, "name") as string;
    const region = jurisdiction(item);
    const bucket = scan.add(place, "r2.list", buckets.cell, {
      kind: "r2_bucket",
      id: name,
      label: name,
      attrs: {
        jurisdiction: region,
        location: oneOf(str(item, "location")?.toLowerCase() ?? null, LOCATIONS),
        storage_class: oneOf(str(item, "storage_class"), ["Standard", "InfrequentAccess"]),
      },
    }, item);
    locate(scan, bucket, place, region, "r2.list");
    await readExposure(scan, place, bucket, name, region);
    await summarizeObjects(scan, place, bucket, name);
  }
}

async function readKv(scan: Scan, place: Place): Promise<void> {
  const namespaces = await scan.enumerate({ operation: "kv.list", place, idOf: (item) => str(item, "id") });
  for (const item of namespaces.items) {
    const id = str(item, "id") as string;
    const region = jurisdiction(item);
    const namespace = scan.add(place, "kv.list", namespaces.cell, {
      kind: "kv_namespace",
      id,
      label: str(item, "title") ?? "untitled",
      attrs: { jurisdiction: region, url_encoding: bool(item, "supports_url_encoding") },
    }, item);
    locate(scan, namespace, place, region, "kv.list");
    await summarizeKeys(scan, place, namespace, id);
  }
}

async function readQueues(scan: Scan, place: Place): Promise<void> {
  const queues = await scan.enumerate({
    operation: "queues.list",
    place,
    idOf: (item) => str(item, "queue_id"),
    targeted: { operation: "queues.get", param: "queue_id" },
  });
  for (const item of queues.items) {
    const id = str(item, "queue_id") as string;
    const settings = rec(item, "settings");
    const region = jurisdiction(item);
    const queue = scan.add(place, "queues.list", queues.cell, {
      kind: "queue",
      id,
      label: str(item, "queue_name") ?? "unnamed",
      attrs: {
        jurisdiction: region,
        delivery_delay: num(settings, "delivery_delay"),
        delivery_paused: bool(settings, "delivery_paused"),
        retention_seconds: num(settings, "message_retention_period"),
      },
      facts: { producers_total: num(item, "producers_total_count"), consumers_total: num(item, "consumers_total_count") },
    }, item);
    locate(scan, queue, place, region, "queues.list");
    await readConsumers(scan, place, queue, id);
  }
}

async function readConsumers(scan: Scan, place: Place, queue: Ref, id: string): Promise<void> {
  const consumers = await scan.enumerate({
    operation: "queues.consumers",
    place,
    parent: queue,
    path: { queue_id: id },
    idOf: (item) => str(item, "consumer_id"),
  });
  for (const item of consumers.items) {
    const settings = rec(item, "settings");
    const type = oneOf(str(item, "type"), ["worker", "http_pull"]);
    const deadLetter = str(item, "dead_letter_queue");
    const consumer = scan.add(place, "queues.consumers", consumers.cell, {
      kind: "queue_consumer",
      id: str(item, "consumer_id") as string,
      label: `${type ?? "unknown"} consumer`,
      attrs: {
        type,
        batch_size: num(settings, "batch_size"),
        max_concurrency: num(settings, "max_concurrency"),
        max_retries: num(settings, "max_retries"),
        max_wait_ms: num(settings, "max_wait_time_ms"),
        retry_delay: num(settings, "retry_delay"),
        visibility_timeout_ms: num(settings, "visibility_timeout_ms"),
        dead_letter: deadLetter !== null,
      },
    }, item);
    scan.link(queue, "owns", consumer, "queues.consumers");
    scan.link(consumer, "consumes", queue, "queues.consumers");
    // The API reference documents `script_name`; the pinned SDK also accepts the older `script`.
    const script = str(item, "script_name") ?? str(item, "script");
    if (type === "worker") {
      if (script === null) scan.gap("link_missing", "worker", place, "queues.consumers", consumer);
      else scan.refer(consumer, "handled_by", place, { kind: "worker", by: "id", value: script }, "queues.consumers");
    }
    if (deadLetter !== null) scan.refer(consumer, "dead_letters_to", place, { kind: "queue", by: "name", value: deadLetter }, "queues.consumers");
  }
}

async function readDurableObjects(scan: Scan, place: Place): Promise<void> {
  const namespaces = await scan.enumerate({ operation: "durable_objects.list", place, idOf: (item) => str(item, "id") });
  for (const item of namespaces.items) {
    const className = str(item, "class");
    const script = str(item, "script");
    const namespace = scan.add(place, "durable_objects.list", namespaces.cell, {
      kind: "durable_object_namespace",
      id: str(item, "id") as string,
      label: str(item, "name") ?? className ?? "unnamed",
      attrs: { class_name: className, sqlite: bool(item, "use_sqlite") },
    }, item);
    if (script === null) scan.gap("link_missing", "worker", place, "durable_objects.list", namespace);
    else scan.refer(namespace, "implemented_by", place, { kind: "worker", by: "id", value: script }, "durable_objects.list", { class_name: className });
  }
}
