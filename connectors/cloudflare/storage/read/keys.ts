/** Counts and masked groups for R2 objects and KV keys. Names stay inside this file. */
import { compareText } from "../../inventory/canonical.ts";
import type { Place, Scan } from "../../inventory/scan.ts";
import { num, oneOf, str } from "../../inventory/text.ts";
import type { Ref } from "../../inventory/types.ts";

export async function summarizeObjects(scan: Scan, place: Place, bucket: Ref, name: string): Promise<void> {
  if (!scan.gateOpen("r2.objects", place, name)) return scan.gap("approval_required", "r2_bucket", place, "r2.objects", bucket);
  const prefixes = scan.prefixes(place, name);
  let objects = 0;
  let bytes = 0;
  let undated = 0;
  let oldest = Number.POSITIVE_INFINITY;
  let newest = Number.NEGATIVE_INFINITY;
  const classes = new Map<string, number>();
  let complete = true;
  for (const prefix of prefixes) {
    if (!isSafePrefix(prefix)) {
      scan.gap("approval_required", "r2_bucket", place, "r2.objects", bucket);
      complete = false;
      continue;
    }
    const page = await readGated(scan, place, bucket, "r2.objects", { bucket_name: name }, { prefix });
    if (page === null) {
      complete = false;
      continue;
    }
    for (const item of page.items) {
      // Checked again after the read: a provider or proxy fault must not widen the approved prefix.
      if (!prefixContains(prefix, str(item, "key") as string)) {
        scan.gap("ownership_mismatch", "r2_bucket", place, "r2.objects", bucket);
        complete = false;
        continue;
      }
      objects += 1;
      bytes += num(item, "size") ?? 0;
      const time = Date.parse(str(item, "last_modified") ?? "");
      if (Number.isNaN(time)) undated += 1;
      else [oldest, newest] = [Math.min(oldest, time), Math.max(newest, time)];
      const storage = oneOf(str(item, "storage_class"), ["Standard", "InfrequentAccess"]) ?? "unknown";
      classes.set(storage, (classes.get(storage) ?? 0) + 1);
    }
    complete &&= page.complete;
  }
  scan.builder.extend(bucket, {
    facts: {
      objects_seen: objects, bytes_seen: bytes, prefixes_read: prefixes.length, objects_complete: complete,
      // When an object was written. That is not the vintage of the data in it.
      objects_oldest: undated < objects ? new Date(oldest).toISOString() : null, objects_newest: undated < objects ? new Date(newest).toISOString() : null, objects_undated: undated,
      storage_classes: [...classes].sort(([a], [b]) => compareText(a, b)).map(([name, count]) => `${name}=${count}`),
    },
  });
}

export async function summarizeKeys(scan: Scan, place: Place, namespace: Ref, id: string): Promise<void> {
  if (!scan.gateOpen("kv.keys", place, id)) return scan.gap("approval_required", "kv_namespace", place, "kv.keys", namespace);
  const page = await readGated(scan, place, namespace, "kv.keys", { namespace_id: id }, {});
  if (page === null) return;
  const known = scan.scope.approvals?.kvGroups ?? [];
  const groups = new Map<string, number>();
  for (const item of page.items) {
    const group = groupOf(str(item, "key") ?? (str(item, "name") as string), known);
    groups.set(group, (groups.get(group) ?? 0) + 1);
  }
  scan.builder.extend(namespace, {
    facts: {
      keys_seen: page.items.length,
      keys_complete: page.complete,
      key_groups: [...groups].sort(([a], [b]) => compareText(a, b)).slice(0, 50).map(([group, count]) => `${group}=${count}`),
    },
  });
}

/**
 * Masked shape of a key. The word before the first `:` or `/` is shown only if the host named it in advance. An
 * unlisted word may be a customer, so it counts as `other`.
 */
export function groupOf(key: string, known: readonly string[]): string {
  const word = /^([^:/]+)[:/]/u.exec(key)?.[1];
  return word !== undefined && known.includes(word) ? word : "other";
}

/** A prefix grants its own subtree. `reports/` does not grant `reports-private/`, and dot segments grant nothing. */
export function prefixContains(prefix: string, key: string): boolean {
  if (!isSafePrefix(prefix) || !key.startsWith(prefix)) return false;
  return !hasDotSegment(key);
}

function isSafePrefix(prefix: string): boolean {
  return prefix.endsWith("/") && prefix.length > 1 && !prefix.startsWith("/") && !hasDotSegment(prefix);
}

function hasDotSegment(value: string): boolean {
  let decoded = value;
  // Encoded separators are checked too. Two rounds catch double encoding.
  for (let round = 0; round < 3; round += 1) {
    if (/(?:^|[/\\])\.{1,2}(?:[/\\]|$)/u.test(decoded) || decoded.includes("\u0000")) return true;
    try {
      const next = decodeURIComponent(decoded);
      if (next === decoded) return false;
      decoded = next;
    } catch {
      return false;
    }
  }
  return true;
}

async function readGated(
  scan: Scan,
  place: Place,
  subject: Ref,
  operation: "r2.objects" | "kv.keys",
  path: Readonly<Record<string, string>>,
  query: Readonly<Record<string, string>>,
): Promise<{ items: readonly Record<string, unknown>[]; complete: boolean } | null> {
  const result = await scan.enumerateGated({
    operation,
    place,
    parent: subject,
    path,
    query,
    idOf: (item) => str(item, "key") ?? (operation === "kv.keys" ? str(item, "name") : null),
  });
  return result.state === "complete" || result.state === "partial" ? { items: result.items, complete: result.state === "complete" } : null;
}
