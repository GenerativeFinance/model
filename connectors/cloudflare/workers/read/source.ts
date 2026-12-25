/** Compares deployed Worker bytes with a repository digest. Source never enters a snapshot, a result or a log. */
import { digestOf, sha256 } from "../../inventory/canonical.ts";
import { InventoryError } from "../../inventory/errors.ts";
import type { Place, Scan } from "../../inventory/scan.ts";
import { str } from "../../inventory/text.ts";
import type { RestrictedArtifacts } from "../../inventory/ports.ts";
import type { Ref } from "../../inventory/types.ts";

export interface SourceExpectation {
  /** Module name to SHA-256 of the exact bytes the reviewed build produced. */
  readonly modules: Readonly<Record<string, string>>;
}

/**
 * One digest for a set of modules, whatever their order. A digest of the whole answer would not do: its multipart
 * boundary is chosen anew for every download, so an unchanged Worker would look changed each time.
 */
export function moduleSetDigest(modules: Readonly<Record<string, string>>): string {
  return digestOf({ contract: "gefi.cloudflare.module-set.v1", modules });
}

export const MAX_BUNDLE_BYTES = 32 * 1024 * 1024;
export const MAX_PARTS = 512;
export interface BundlePart {
  readonly name: string;
  readonly bytes: Uint8Array;
}

export async function compareWorkerSource(
  scan: Scan,
  place: Place,
  worker: { readonly ref: Ref; readonly name: string },
  expected: SourceExpectation,
  artifacts: RestrictedArtifacts,
): Promise<void> {
  const body = await scan.single("workers.source", place, { path: { script_name: worker.name }, subject: worker.ref, gateSubject: worker.name });
  if (body === null) return;
  const contentType = str(body, "content_type");
  const bytes = body["bytes"];
  if (contentType === null || !(bytes instanceof Uint8Array)) {
    scan.gap("malformed", "worker", place, "workers.source", worker.ref);
    return;
  }
  let parts: readonly BundlePart[];
  try {
    parts = parseBundle(contentType, bytes);
  } catch {
    scan.gap("malformed", "worker", place, "workers.source", worker.ref);
    return;
  }
  await artifacts.put(sha256(bytes), bytes);
  const digest = moduleSetDigest(Object.fromEntries(parts.map((part) => [part.name, sha256(part.bytes)])));
  scan.builder.extend(worker.ref, { attrs: { source_digest: digest, source_match: digest === moduleSetDigest(expected.modules) ? "match" : "differs" } });
}

/** Offline multipart reader for downloaded bundles. Strict and bounded: anything unusual is refused. */
export function parseBundle(contentType: string, bytes: Uint8Array): readonly BundlePart[] {
  if (bytes.length > MAX_BUNDLE_BYTES) throw new InventoryError("invalid", "bundle is too large");
  const [type = "", ...parameters] = contentType.split(";").map((item) => item.trim());
  if (type.toLowerCase() !== "multipart/form-data") return [{ name: "main", bytes }];
  const boundary = /^boundary="?([^"]{1,70})"?$/iu.exec(parameters.find((item) => /^boundary=/iu.test(item)) ?? "")?.[1];
  if (boundary === undefined) throw new InventoryError("invalid", "bundle has no boundary");
  const data = Buffer.from(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const marker = Buffer.from(`--${boundary}`, "latin1");
  if (!data.subarray(0, marker.length).equals(marker)) throw new InventoryError("invalid", "bundle does not start with its boundary");
  const parts: BundlePart[] = [];
  const names = new Set<string>();
  let position = marker.length;
  for (;;) {
    if (data.subarray(position, position + 2).toString("latin1") === "--") return parts;
    if (data.subarray(position, position + 2).toString("latin1") !== "\r\n") throw new InventoryError("invalid", "bundle boundary is malformed");
    const headerEnd = data.indexOf("\r\n\r\n", position);
    const end = headerEnd < 0 ? -1 : data.indexOf(Buffer.concat([Buffer.from("\r\n"), marker]), headerEnd + 2);
    if (headerEnd < 0 || end < 0 || headerEnd - position > 8192) throw new InventoryError("invalid", "bundle part is truncated");
    const headers = data.subarray(position + 2, headerEnd).toString("utf8");
    const name = /^content-disposition:[^\r\n]*?\bname="([^"\r\n]{1,256})"/imu.exec(headers)?.[1];
    if (name === undefined || names.has(name)) throw new InventoryError("invalid", "bundle part name is missing or repeated");
    if (parts.length >= MAX_PARTS) throw new InventoryError("invalid", "bundle has too many parts");
    names.add(name);
    parts.push({ name, bytes: data.subarray(Math.min(headerEnd + 4, end), end) });
    position = end + 2 + marker.length;
  }
}
