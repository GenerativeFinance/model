// GeFi's release manifest, read and checked with the same rules as platform/ci/cloudflare_release.py at the pinned commit.
// The rules live here. The component lists live in a profile that the caller passes in, because they belong to a product.
import { lstatSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { byCodePoint, digest, DIGEST, Refusal, sha256 } from "../plans/core.ts";

export interface ReleaseProfile {
  readonly schema: string;
  /** Components per environment, in deployment order. */
  readonly components: Readonly<Record<string, readonly string[]>>;
  /** Component to the source folder whose migrations its database takes. */
  readonly databases: Readonly<Record<string, string>>;
}
export interface Component {
  readonly component: string;
  readonly worker: string;
  readonly bundle_sha256: string;
  readonly config_sha256: string;
}
export interface Manifest {
  readonly schema: string;
  readonly source_sha: string;
  readonly run_id: string;
  readonly run_attempt: number;
  readonly environment: string;
  readonly wrangler: string;
  readonly components: readonly Component[];
  readonly d1_migrations: Readonly<Record<string, string>>;
  readonly manifest_digest: string;
}
export interface File {
  readonly path: string;
  readonly bytes: Uint8Array;
}
export interface Built {
  readonly component: string;
  readonly worker: string;
  readonly bundle: readonly File[];
  readonly config: Uint8Array;
}

const COMMIT = /^[0-9a-f]{40}$/;

/** Python orders paths folder by folder, not as one string. */
function byPath(a: File, b: File): number {
  const [left, right] = [a.path.split("/"), b.path.split("/")];
  for (let i = 0; i < Math.min(left.length, right.length); i++) {
    const order = byCodePoint(left[i]!, right[i]!);
    if (order !== 0) return order;
  }
  return left.length - right.length;
}

const lines = (files: readonly File[]): string => files.map((file) => `${file.path}\0${sha256(file.bytes)}\n`).join("");

export function treeDigest(files: readonly File[]): string {
  if (files.length === 0) throw new Refusal("bundle_missing", "the bundle is empty");
  if (new Set(files.map((file) => file.path)).size !== files.length) throw new Refusal("bundle_invalid", "a path appears twice");
  return sha256(lines([...files].sort(byPath)));
}

export function migrationDigest(files: readonly File[]): string {
  const sql = files.filter((file) => file.path.endsWith(".sql")).sort(byPath);
  if (sql.length === 0) throw new Refusal("migrations_missing", "no migration files");
  return sha256(lines(sql));
}

export function readBundle(root: string, inside = ""): File[] {
  return readdirSync(join(root, inside)).flatMap((entry) => {
    const path = inside === "" ? entry : `${inside}/${entry}`;
    const kind = lstatSync(join(root, path));
    if (kind.isDirectory()) return readBundle(root, path);
    if (!kind.isFile()) throw new Refusal("bundle_invalid", "a bundle holds only regular files");
    return [{ path, bytes: readFileSync(join(root, path)) }];
  });
}

export function manifestDigest(manifest: Omit<Manifest, "manifest_digest"> | Manifest): string {
  return digest(Object.fromEntries(Object.entries(manifest).filter(([key]) => key !== "manifest_digest")));
}

const ownedDatabases = (components: readonly { component: string; worker: string }[], profile: ReleaseProfile): Record<string, string> =>
  Object.fromEntries(components.filter((item) => Object.hasOwn(profile.databases, item.component)).map((item) => [`${item.worker}/DB`, profile.databases[item.component]!]));

const equalSets = (a: readonly string[], b: readonly string[]): boolean => [...a].sort().join("\n") === [...b].sort().join("\n");

export function buildManifest(
  about: { source_sha: string; run_id: string; run_attempt: number; environment: string; wrangler: string },
  built: readonly Built[],
  migrations: Readonly<Record<string, readonly File[]>>,
  profile: ReleaseProfile,
): Manifest {
  if (!COMMIT.test(about.source_sha)) throw new Refusal("candidate_sha_invalid", "not a full commit SHA");
  const order = Object.hasOwn(profile.components, about.environment) ? profile.components[about.environment]! : null;
  if (order === null) throw new Refusal("environment_invalid", "the profile has no such environment");
  if (built.map((item) => item.component).join("\n") !== order.join("\n")) throw new Refusal("components_invalid", "not the components of this environment in their order");
  if (!equalSets(Object.keys(migrations), Object.keys(ownedDatabases(built, profile)))) throw new Refusal("databases_invalid", "not the databases these components own");
  const body = {
    schema: profile.schema, ...about,
    components: built.map((item) => ({ component: item.component, worker: item.worker, bundle_sha256: treeDigest(item.bundle), config_sha256: sha256(item.config) })),
    d1_migrations: Object.fromEntries(Object.entries(migrations).map(([name, files]) => [name, migrationDigest(files)])),
  };
  return { ...body, manifest_digest: manifestDigest(body) };
}

/** The manifest is intact, names the expected build, and every byte that would be sent is a byte it records. */
export function verifyManifest(
  manifest: Manifest,
  expected: { source_sha: string; run_id: string; run_attempt: number; environment: string },
  built: readonly Built[],
  migrations: Readonly<Record<string, readonly File[]>>,
  profile: ReleaseProfile,
): string {
  if (manifest.schema !== profile.schema || !Array.isArray(manifest.components)) throw new Refusal("manifest_invalid", "not a release manifest");
  if (!DIGEST.test(String(manifest.manifest_digest)) || manifestDigest(manifest) !== manifest.manifest_digest) throw new Refusal("manifest_digest_mismatch", "the manifest was changed after it was written");
  for (const field of ["source_sha", "run_id", "run_attempt", "environment"] as const) {
    if (String(manifest[field]) !== String(expected[field])) throw new Refusal("manifest_identity_mismatch", `the manifest names another ${field}`);
  }
  if (manifest.components.map((item) => item.component).join("\n") !== (profile.components[manifest.environment] ?? []).join("\n")) throw new Refusal("components_invalid", "not the components of this environment in their order");
  const owned = Object.keys(ownedDatabases(manifest.components, profile));
  if (!equalSets(Object.keys(manifest.d1_migrations), owned) || !equalSets(Object.keys(migrations), owned)) throw new Refusal("databases_invalid", "not the databases these components own");
  if (!equalSets(built.map((item) => item.component), manifest.components.map((item) => item.component))) throw new Refusal("manifest_digest_mismatch", "other components than the manifest lists");
  for (const item of manifest.components) {
    const bytes = built.find((candidate) => candidate.component === item.component)!;
    if (bytes.worker !== item.worker) throw new Refusal("manifest_digest_mismatch", "a component names another Worker");
    if (treeDigest(bytes.bundle) !== item.bundle_sha256) throw new Refusal("manifest_digest_mismatch", "bundle bytes differ from the manifest");
    if (sha256(bytes.config) !== item.config_sha256) throw new Refusal("manifest_digest_mismatch", "a configuration differs from the manifest");
  }
  for (const [name, files] of Object.entries(migrations)) {
    if (migrationDigest(files) !== manifest.d1_migrations[name]) throw new Refusal("manifest_digest_mismatch", "a migration list differs from the manifest");
  }
  return manifest.manifest_digest;
}

export interface Identity {
  readonly source_sha: string;
  readonly manifest_digest: string;
}

/** The release that a `/health` body names, or null unless it answers `ok: true` with a complete identity. */
export function identityOf(health: unknown): Identity | null {
  const body = health as { ok?: unknown; release?: { source_sha?: unknown; manifest_digest?: unknown } } | null;
  if (body === null || typeof body !== "object" || body.ok !== true || typeof body.release !== "object" || body.release === null) return null;
  const { source_sha, manifest_digest } = body.release;
  if (typeof source_sha !== "string" || !COMMIT.test(source_sha) || typeof manifest_digest !== "string" || !DIGEST.test(manifest_digest)) return null;
  return { source_sha, manifest_digest };
}

export function checkReadback(health: unknown, wanted: Identity): "match" | "readback_missing" | "readback_not_ok" | "version_mismatch" {
  if (health === null || typeof health !== "object") return "readback_missing";
  if ((health as { ok?: unknown }).ok !== true) return "readback_not_ok";
  const found = identityOf(health);
  return found !== null && found.source_sha === wanted.source_sha && found.manifest_digest === wanted.manifest_digest ? "match" : "version_mismatch";
}
