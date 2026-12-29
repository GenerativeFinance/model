// D1 migrations: inventory, digests, meaning, and what an interrupted run left behind. It never sends SQL to a remote database.
import { DatabaseSync } from "node:sqlite";
import { digest, Refusal, sha256 } from "../../plans/core.ts";
import type { Json, JsonObject } from "../../plans/core.ts";
import type { Inventory } from "../../plans/plan.ts";
import type { Preflight } from "../../plans/validate.ts";
import { migrationDigest } from "../../release/manifest.ts";
import type { File } from "../../release/manifest.ts";

/** Only `additive` leaves older Worker code working. Every other effect needs a person to say otherwise in a new plan. */
export type Effect = "additive" | "tightening" | "data_change" | "breaking" | "destructive";
export interface Statement {
  readonly effect: Effect;
  readonly what: string;
}
export interface Migration {
  readonly name: string;
  readonly digest: string;
  readonly effect: Effect;
  readonly statements: readonly Statement[];
}
export interface MigrationJournal {
  readonly digest: string;
  readonly migrations: readonly Migration[];
  /** Digest of the first n files, so a position always names exact bytes. Index 0 is null. */
  readonly prefixes: readonly (string | null)[];
  readonly files: readonly File[];
}

const ORDER: readonly Effect[] = ["additive", "tightening", "data_change", "breaking", "destructive"];
const worst = (effects: readonly Effect[]): Effect => ORDER[Math.max(0, ...effects.map((effect) => ORDER.indexOf(effect)))]!;

type Token = { readonly kind: "word" | "quoted" | "text" | "mark"; readonly value: string };

/** Reads SQL as tokens, so a keyword in a comment, a string or a quoted name is never taken for a statement. */
function tokens(sql: string): Token[] {
  const found: Token[] = [];
  if (/[\0-\x08\x0b\x0e-\x1f\x7f]/.test(sql)) throw new Refusal("migration_unreadable", "a control character can end the text early for one reader and not for another");
  const pattern = /--[^\n]*|\/\*[^]*?\*\/|'(?:[^']|'')*'|"(?:[^"]|"")*"|`(?:[^`]|``)*`|\[[^\]]*\]|[A-Za-z_][A-Za-z0-9_$]*|\s+|[^]/gy;
  for (const [part] of sql.matchAll(pattern)) {
    if (part.startsWith("--") || part.startsWith("/*") || part.trim() === "") continue;
    if (part.startsWith("'")) {
      if (part.length < 2) throw new Refusal("migration_unreadable", "a string does not end");
      found.push({ kind: "text", value: part });
    } else if (/^["`[]/.test(part)) {
      if (part.length < 2) throw new Refusal("migration_unreadable", "a quoted name does not end");
      found.push({ kind: "quoted", value: part.slice(1, -1).toLowerCase() });
    } else if (/[^\0-\x7f]/.test(part)) throw new Refusal("migration_unreadable", "a name outside quotes uses letters that are not ASCII");
    else if (/^[A-Za-z_]/.test(part)) found.push({ kind: "word", value: part.toUpperCase() });
    else found.push({ kind: "mark", value: part });
  }
  if (found.some((token, index) => token.value === "/" && found[index + 1]?.value === "*")) throw new Refusal("migration_unreadable", "a comment does not end");
  return found;
}

const isTrigger = (words: readonly Token[]): boolean => {
  const [first, second, third] = words.map((item) => (item.kind === "word" ? item.value : ""));
  return first === "CREATE" && (second === "TRIGGER" || ((second === "TEMP" || second === "TEMPORARY") && third === "TRIGGER"));
};

/** One list of tokens per statement. A semicolon inside a trigger body does not end the trigger. */
function statements(sql: string): Token[][] {
  const result: Token[][] = [];
  let current: Token[] = [];
  let depth = 0;
  for (const token of tokens(sql)) {
    // Only here do BEGIN and END mean anything. As names they are allowed too, and then the body below has no clear shape.
    if (token.kind === "word" && isTrigger(current)) {
      if (token.value === "BEGIN" || token.value === "CASE") depth++;
      if (token.value === "END") depth--;
    }
    if (token.value === ";" && token.kind === "mark" && depth === 0) {
      if (current.length > 0) result.push(current);
      current = [];
    } else current.push(token);
  }
  if (depth !== 0) throw new Refusal("migration_unreadable", "a trigger does not end");
  if (current.length > 0) result.push(current);
  return result;
}

const REFUSED = new Set(["ATTACH", "DETACH", "VACUUM", "BEGIN", "COMMIT", "END", "ROLLBACK", "SAVEPOINT", "RELEASE", "SELECT", "EXPLAIN", "ANALYZE", "WITH", "VALUES"]);

/** What a trigger does when it fires. Its first row can come from the very next line of the same file. */
function bodyEffect(statement: readonly Token[], fresh: Set<string>, known: Set<string>): Effect {
  const begin = statement.findIndex((token) => token.kind === "word" && token.value === "BEGIN");
  const effects: Effect[] = [];
  let current: Token[] = [];
  for (const token of statement.slice(begin + 1, -1)) {
    if (token.kind !== "mark" || token.value !== ";") {
      current.push(token);
      continue;
    }
    // Reading, or refusing a row with RAISE, changes nothing that is already there.
    if (current[0]?.kind !== "word" || current[0].value !== "SELECT") effects.push(describe(current, fresh, known).effect);
    current = [];
  }
  if (begin === -1 || current.length > 0 || statement.at(-1)!.value !== "END") throw new Refusal("migration_unreadable", "a trigger has no clear body");
  return worst(effects);
}

/** `fresh` holds the tables that this file makes, `known` those that can already hold rows. Renames move a name between them. */
function describe(statement: readonly Token[], fresh: Set<string>, known: Set<string>): Statement {
  const words = statement.map((token) => (token.kind === "word" ? token.value : ""));
  const placeAt = (index: number): number => {
    let at = index;
    if (words[at] === "IF" && words[at + 1] === "NOT" && words[at + 2] === "EXISTS") at += 3;
    else if (words[at] === "IF" && words[at + 1] === "EXISTS") at += 2;
    if (statement[at + 1]?.value === ".") {
      if (statement[at]!.value.toLowerCase() !== "main") throw new Refusal("migration_statement_refused", "only the main schema outlives a migration");
      at += 2;
    }
    // SQLite also takes a string for a name. Then nobody can tell the two apart here.
    if (statement[at]?.kind !== "word" && statement[at]?.kind !== "quoted") throw new Refusal("migration_statement_unknown", "a statement names no table that can be read");
    return at;
  };
  const nameAt = (index: number): string => statement[placeAt(index)]!.value.toLowerCase();
  const first = words[0] ?? "";
  if (words.includes("LOAD_EXTENSION") || REFUSED.has(first)) throw new Refusal("migration_statement_refused", `${first || "this"} has no place in a migration`);
  if (first === "PRAGMA") {
    if (words[1] === "DEFER_FOREIGN_KEYS") return { effect: "additive", what: "pragma" };
    throw new Refusal("migration_statement_refused", "only PRAGMA defer_foreign_keys is allowed");
  }
  if (first === "CREATE") {
    const skip = ["TEMP", "TEMPORARY", "UNIQUE"].includes(words[1] ?? "") ? 2 : 1;
    if (skip === 2 && words[1] !== "UNIQUE") throw new Refusal("migration_statement_refused", "a temporary object does not outlive its migration");
    const what = words[skip] ?? "";
    if (what === "TABLE") {
      // With IF NOT EXISTS this can be a table that already holds rows.
      if (!known.has(nameAt(skip + 1))) fresh.add(nameAt(skip + 1));
      return { effect: "additive", what: "create_table" };
    }
    if (what === "VIEW") return { effect: "additive", what: "create_view" };
    const table = nameAt(words.indexOf("ON") + 1);
    if (what === "INDEX") return { effect: words[1] === "UNIQUE" && !fresh.has(table) ? "tightening" : "additive", what: "create_index" };
    // A trigger on a table from this same file cannot surprise older code, which does not know the table.
    if (what === "TRIGGER") return { effect: worst([fresh.has(table) ? "additive" : "tightening", bodyEffect(statement, fresh, known)]), what: "create_trigger" };
  }
  if (first === "ALTER" && words[1] === "TABLE") {
    const at = placeAt(2);
    const verb = words[at + 1];
    if (verb === "ADD") return { effect: words.includes("NOT") && words.includes("NULL") && !words.includes("DEFAULT") ? "breaking" : "additive", what: "add_column" };
    if (verb === "DROP") return { effect: "destructive", what: "drop_column" };
    if (verb === "RENAME") {
      if (words[at + 2] === "TO") {
        const [old, name] = [nameAt(2), nameAt(at + 3)];
        const isNew = fresh.delete(old);
        (isNew ? fresh : known).add(name);
        if (!isNew) fresh.delete(name);
      }
      return { effect: "breaking", what: "rename" };
    }
  }
  if (first === "DROP") {
    if (words[1] === "TABLE") return { effect: "destructive", what: "drop_table" };
    if (words[1] === "INDEX") return { effect: "additive", what: "drop_index" };
    if (words[1] === "VIEW" || words[1] === "TRIGGER") return { effect: "breaking", what: `drop_${words[1].toLowerCase()}` };
  }
  if (first === "INSERT" || first === "REPLACE") return { effect: fresh.has(nameAt(words.indexOf("INTO") + 1)) ? "additive" : "data_change", what: "insert" };
  if (first === "UPDATE") return { effect: "data_change", what: "update" };
  if (first === "DELETE") return { effect: "destructive", what: "delete" };
  throw new Refusal("migration_statement_unknown", "a statement has no known meaning, so nobody can judge its effect");
}

/** The whole journal: numbered 0001, 0002 and so on without a gap, each file read, classified and tied to its bytes. */
export function readJournal(files: readonly File[]): MigrationJournal {
  const sorted = [...files].sort((a, b) => (a.path < b.path ? -1 : 1));
  sorted.forEach((file, index) => {
    if (!/^\d{4}_[a-z0-9_]+\.sql$/.test(file.path)) throw new Refusal("migration_name_invalid", "a file is not named NNNN_lower_snake.sql");
    if (Number(file.path.slice(0, 4)) !== index + 1) throw new Refusal("migration_order_broken", "the numbers have a gap or a repeat");
  });
  const known = new Set<string>();
  const migrations = sorted.map((file) => {
    let sql: string;
    try {
      sql = new TextDecoder("utf-8", { fatal: true }).decode(file.bytes);
    } catch {
      throw new Refusal("migration_unreadable", "a file is not UTF-8");
    }
    const fresh = new Set<string>();
    const found = statements(sql).map((statement) => describe(statement, fresh, known));
    fresh.forEach((table) => known.add(table));
    if (found.length === 0) throw new Refusal("migration_empty", "a file holds no statement");
    return { name: file.path, digest: sha256(file.bytes), effect: worst(found.map((item) => item.effect)), statements: found };
  });
  const prefixes = [null, ...sorted.map((_, index) => migrationDigest(sorted.slice(0, index + 1)))];
  return { digest: migrationDigest(sorted), migrations, prefixes, files: sorted };
}

/** The desired state of a `d1_database.migrate` change. The plan names exact files; the bytes stay in the journal. */
export function migrationTarget(journal: MigrationJournal, from: number, to = journal.migrations.length): JsonObject {
  if (from >= to || to > journal.migrations.length) throw new Refusal("migration_nothing_pending", "no file lies between these positions");
  return { from, to, journalDigest: journal.prefixes[to]!, pending: journal.migrations.slice(from, to).map(({ name, digest: bytes }) => ({ name, digest: bytes })) };
}

/** Can code built for position `code` run on a database at position `actual`? */
export function schemaFit(journal: MigrationJournal, code: number, actual: number): "fits" | "schema_behind" | "schema_incompatible" {
  if (![code, actual].every((position) => Number.isSafeInteger(position) && position >= 0 && position <= journal.migrations.length)) return "schema_incompatible";
  if (actual < code) return "schema_behind";
  return journal.migrations.slice(code, actual).every((item) => item.effect === "additive") ? "fits" : "schema_incompatible";
}

export interface Reconciled {
  readonly status: "none" | "partial" | "complete" | "diverged";
  readonly position: number;
  readonly remaining: readonly string[];
}

/** Reads the history of applied names after an interruption. It decides nothing about resuming: that takes a new plan. */
export function reconcileHistory(applied: readonly string[], journal: MigrationJournal, from: number, to: number): Reconciled {
  const names = journal.migrations.map((item) => item.name);
  const prefix = applied.length >= from && applied.length <= to && applied.every((name, index) => name === names[index]);
  if (!prefix) return { status: "diverged", position: applied.length, remaining: [] };
  const status = applied.length === to ? "complete" : applied.length === from ? "none" : "partial";
  return { status, position: applied.length, remaining: names.slice(applied.length, to) };
}

export interface Rehearsal {
  readonly reached: number;
  readonly failedAt: string | null;
  /** Digest of the resulting schema. Two runs over the same files must agree. */
  readonly schemaDigest: string;
}

/** Applies the files to an empty database in memory. One file fails as a whole, as D1 documents. Real SQLite, but not D1. */
export function rehearse(journal: MigrationJournal, to = journal.migrations.length): Rehearsal {
  const database = new DatabaseSync(":memory:", { allowExtension: false });
  try {
    database.exec("PRAGMA foreign_keys = ON");
    let reached = 0;
    let failedAt: string | null = null;
    for (const file of journal.files.slice(0, to)) {
      database.exec("BEGIN");
      try {
        database.exec(new TextDecoder().decode(file.bytes));
        database.exec("COMMIT");
        reached++;
      } catch {
        if (database.isTransaction) database.exec("ROLLBACK");
        failedAt = file.path;
        break;
      }
    }
    const rows = database.prepare("SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name").all();
    return { reached, failedAt, schemaDigest: digest(rows.map((row) => ({ ...row })) as Json) };
  } finally {
    database.close();
  }
}

/** Blockers for a migration: exact bytes, exact history, a rehearsal, and a restore that somebody tested on this very state. */
export function migrationPreflight(journals: Readonly<Record<string, MigrationJournal>>): Preflight {
  return (change, plan, inventory, now, policy) => {
    if (change.kind !== "d1_database" || change.action !== "migrate") return [];
    const journal = journals[change.ref];
    if (journal === undefined) return ["migration_files_missing"];
    const target = change.desired as { from: number; to: number; journalDigest: string; pending: { name: string; digest: string }[] };
    const found: string[] = [];
    const wanted = target.from < target.to && target.to <= journal.migrations.length ? migrationTarget(journal, target.from, target.to) : null;
    if (wanted === null || digest(wanted) !== digest(target)) return ["migration_digest_mismatch"];
    const state = inventory.observe(change.ref)?.state ?? null;
    if (!historyKnown(state)) return ["migration_state_unknown"];
    const applied = appliedNames(state);
    const history = reconcileHistory(applied, journal, target.from, target.to);
    if (history.status !== "none") found.push(history.status === "diverged" ? "migration_history_diverged" : "migration_already_started");
    const trial = rehearse(journal, target.to);
    if (trial.failedAt !== null) found.push("migration_rehearsal_failed");
    const effect = worst(journal.migrations.slice(target.from, target.to).map((item) => item.effect));
    if (effect !== "additive" && plan.recovery.dataRecoveryPlan === null) found.push("data_recovery_plan_missing");
    found.push(...runningCodeProblems(change.ref, journal, target.to, inventory));
    return [...found, ...restoreProblems(change.restore, change.ref, applied.length, now, policy.maxProofAgeSeconds)];
  };
}

/**
 * Code that serves now was built for an earlier position. A file that removes or renames something breaks it at once, and
 * no approval changes that. There is no way around this here: a release that no longer needs the old form has to come first,
 * and the manifest has no field with which a build could say so.
 */
function runningCodeProblems(ref: string, journal: MigrationJournal, to: number, inventory: Inventory): string[] {
  return (inventory.observe(ref)?.dependents ?? []).flatMap((user) => {
    const seen = inventory.observe(user);
    if (seen === null) return ["version_evidence_missing"]; // Somebody uses it, and nobody can say who.
    if (seen.kind !== "worker") return [];
    const active = (seen.state as { active?: readonly { version: string }[] }).active ?? [];
    const versions = inventory.versions(user);
    const serving = active.map((item) => versions.find((version) => version.version === item.version));
    if (serving.length === 0 || serving.includes(undefined)) return ["version_evidence_missing"];
    // A version that binds this database without a position, or that answered as another release, does not show its needs.
    const name = (inventory.observe(ref)?.state as { name?: unknown } | null | undefined)?.name;
    const silent = serving.some((version) => version!.contradicted === true || (!version!.databases.some((need) => need.ref === ref) &&
      version!.bindings.some((item) => item.type === "d1_database" && (typeof name !== "string" || item.target === name))));
    if (silent) return ["version_evidence_missing"];
    const breaks = serving.some((version) => version!.databases.some((need) =>
      need.ref === ref && journal.migrations.slice(need.position, to).some((item) => item.effect === "breaking" || item.effect === "destructive")));
    return [...(serving.length > 1 ? ["split_in_progress"] : []), ...(breaks ? ["running_code_incompatible"] : [])];
  });
}

/** False when nobody read which migrations ran. That is not the same as none. */
export function historyKnown(state: Json): boolean {
  return Array.isArray((state as { applied?: unknown } | null)?.applied);
}

export function appliedNames(state: Json): readonly string[] {
  const applied = (state as { applied?: unknown } | null)?.applied;
  return Array.isArray(applied) ? (applied as string[]) : [];
}

/** A backup counts only when somebody restored it, the copy was equal, and it is of the state that is about to change. */
export function restoreProblems(
  proof: { database: string; position: number; backupDigest: string; restoredDigest: string; testedAt: string } | null,
  target: string, position: number, now: string, maxAge: number,
): string[] {
  if (proof === null) return ["restore_not_tested"];
  const found: string[] = [];
  if (proof.database !== target || proof.position !== position) found.push("restore_of_other_state");
  if (proof.backupDigest !== proof.restoredDigest) found.push("restore_incomplete");
  if (proof.testedAt > now || Date.parse(now) - Date.parse(proof.testedAt) > maxAge * 1000) found.push("restore_test_too_old");
  return found;
}
