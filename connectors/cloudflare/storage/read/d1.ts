/** D1 schema description through one fixed statement, compared with reviewed migrations. */
import { compareText, digestOf, sha256 } from "../../inventory/canonical.ts";
import type { Place, Scan } from "../../inventory/scan.ts";
import { isRecord, list, str } from "../../inventory/text.ts";
import type { Attrs, Ref } from "../../inventory/types.ts";

/**
 * The only SQL discovery can cause to run. The provider request names this template by id and carries no SQL, so
 * there is nothing for a caller to change. It reads names and definitions of schema objects and no table rows.
 */
export const SCHEMA_STATEMENT = {
  id: "sqlite_schema/2",
  // Unescaped, `_` stands for any character, and a table such as `sqlitedata` would be left out.
  sql: "SELECT type, name, tbl_name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY type, name",
} as const;

export interface Migration {
  readonly name: string;
  /** SHA-256 of the reviewed file. */
  readonly sha256: string;
}

export interface SchemaBaseline {
  /** Reviewed migrations in order. */
  readonly migrations: readonly Migration[];
  /** Permitted ledger export: what was applied, with the digest recorded at that time if there is one. */
  readonly ledger?: readonly { readonly name: string; readonly sha256?: string }[];
  /** Digest of the schema the reviewed migrations produce, from `schemaDigest`. */
  readonly schemaDigest?: string;
}

export type MigrationStatus = "unknown" | "current" | "pending" | "diverged";

const OBJECT_TYPES = ["table", "index", "view", "trigger"];

export async function describeSchema(scan: Scan, place: Place, database: Ref, id: string, baseline: SchemaBaseline | undefined): Promise<void> {
  const attrs: Record<string, Attrs[string]> = {};
  const { status, applied, pending } = compareMigrations(baseline);
  attrs["migration_status"] = status;
  if (applied !== null) attrs["migrations_applied"] = applied;
  if (pending !== null) attrs["migrations_pending"] = pending;
  if (status === "unknown") scan.gap("ledger_missing", "d1_database", place, null, database);

  let checked = baseline?.schemaDigest === undefined;
  if (!scan.gateOpen("d1.schema", place, id)) scan.gap("approval_required", "d1_database", place, "d1.schema", database);
  else {
    const result = await scan.single("d1.schema", place, {
      path: { database_id: id },
      query: { template: SCHEMA_STATEMENT.id },
      subject: database,
      gateSubject: id,
      onlyOf: "array",
    });
    const objects = result === null ? null : schemaObjects(result);
    if (result !== null && objects === null) scan.gap("malformed", "d1_database", place, "d1.schema", database);
    if (objects !== null) {
      const digest = digestOf(objects);
      attrs["schema_digest"] = digest;
      attrs["schema_objects"] = objects.map(([type, name]) => `${type}:${name}`);
      checked = true;
      if (baseline?.schemaDigest !== undefined && baseline.schemaDigest !== digest) attrs["migration_status"] = "diverged";
    }
  }
  // The ledger may be in order while the schema is not. With a reviewed schema that was not compared, that stays open.
  if (!checked && attrs["migration_status"] !== "diverged") attrs["migration_status"] = "unknown";
  scan.builder.extend(database, { attrs });
}

/** Status is known only from a ledger. Matching file names in Git say nothing about a database. */
export function compareMigrations(baseline: SchemaBaseline | undefined): { status: MigrationStatus; applied: number | null; pending: readonly string[] | null } {
  if (baseline?.ledger === undefined) return { status: "unknown", applied: null, pending: null };
  const { migrations, ledger } = baseline;
  // Applied migrations must be an unbroken prefix of the reviewed ones, with equal bytes where bytes were recorded.
  const diverged =
    ledger.length > migrations.length ||
    ledger.some((entry, index) => {
      const reviewed = migrations[index] as Migration;
      return entry.name !== reviewed.name || (entry.sha256 !== undefined && entry.sha256 !== reviewed.sha256);
    });
  if (diverged) return { status: "diverged", applied: ledger.length, pending: null };
  const pending = migrations.slice(ledger.length).map((item) => item.name);
  return { status: pending.length === 0 ? "current" : "pending", applied: ledger.length, pending };
}

export function schemaDigest(objects: readonly { readonly type: string; readonly name: string; readonly table: string; readonly sql: string | null }[]): string {
  return digestOf(normalize(objects.map((item) => [item.type, item.name, item.table, item.sql])));
}

function schemaObjects(result: Record<string, unknown>): readonly (readonly string[])[] | null {
  // An answer without a result list is a failed read, not an empty database.
  if (!Array.isArray(result["results"]) || result["success"] === false) return null;
  const rows: (readonly [string, string, string, string | null])[] = [];
  for (const row of list(result, "results")) {
    if (!isRecord(row)) return null;
    const type = str(row, "type");
    const name = str(row, "name");
    // Any other column or type means the statement that ran was not the template.
    if (type === null || name === null || !OBJECT_TYPES.includes(type)) return null;
    if (Object.keys(row).some((key) => !["type", "name", "tbl_name", "sql"].includes(key))) return null;
    rows.push([type, name, str(row, "tbl_name") ?? name, str(row, "sql")]);
  }
  return normalize(rows);
}

/** Definitions become digests: a default value or a check can contain data, so the text itself stays out. */
function normalize(rows: readonly (readonly [string, string, string, string | null])[]): readonly (readonly string[])[] {
  return rows
    .map(([type, name, table, sql]) => [type, name, table, sql === null ? "" : sha256(sql.replace(/\s+/gu, " ").trim())])
    .sort((a, b) => compareText(a.join("\u0000"), b.join("\u0000")));
}
