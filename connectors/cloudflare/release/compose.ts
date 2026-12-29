// Turns a verified offline build into the Worker changes of one release. It reads bytes; it runs no build and no Wrangler.
import { Refusal } from "../plans/core.ts";
import type { Json } from "../plans/core.ts";
import { readWranglerConfig } from "../plans/imports.ts";
import type { ChangeRequest } from "../plans/plan.ts";
import type { MigrationJournal } from "../changes/state/migrations.ts";
import { verifyManifest } from "./manifest.ts";
import type { Built, File, Manifest, ReleaseProfile } from "./manifest.ts";

/** The `--env` that the build used, or null for the top level of the configuration. Regional siblings share a file, so it can differ by component. */
export type Target = string | null | Readonly<Record<string, string | null>>;
export function targetOf(target: Target, component: string): string | null {
  if (target === null || typeof target === "string") return target;
  if (!Object.hasOwn(target, component)) throw new Refusal("environment_missing", "a component has no build target");
  return target[component]!;
}

export interface ReleaseInput {
  readonly manifest: Manifest;
  readonly expected: { readonly source_sha: string; readonly run_id: string; readonly run_attempt: number; readonly environment: string };
  readonly built: readonly Built[];
  readonly migrations: Readonly<Record<string, readonly File[]>>;
  readonly profile: ReleaseProfile;
  readonly target: Target;
  /** Worker name to its reference in the inventory. */
  readonly refs: Readonly<Record<string, string>>;
  /** Database name to its reference and its reviewed migration files. */
  readonly databases: Readonly<Record<string, { readonly ref: string; readonly journal: MigrationJournal; /** The provider's ID, where the host knows it. */ readonly id?: string }>>;
  readonly traffic: readonly number[];
}

/** One deploy per component, in the order of the manifest. Every value comes from bytes that the manifest covers. */
export function composeRelease(input: ReleaseInput): readonly Pick<ChangeRequest, "ref" | "kind" | "action" | "desired" | "dependsOn">[] {
  const { manifest, expected, built, migrations, profile, target, refs, databases, traffic } = input;
  verifyManifest(manifest, expected, built, migrations, profile);
  const refOf = (worker: string): string => {
    if (!Object.hasOwn(refs, worker)) throw new Refusal("target_missing", "a Worker of this release has no reference");
    return refs[worker]!;
  };
  return manifest.components.map((part, index) => {
    const config = readWranglerConfig(new TextDecoder().decode(built.find((item) => item.component === part.component)!.config), targetOf(target, part.component));
    if (config.worker !== part.worker) throw new Refusal("artifact_other_worker", "a configuration names another Worker than the manifest");
    const needs = config.databases.map(({ name, id: configured }) => {
      if (!Object.hasOwn(databases, name)) throw new Refusal("migration_files_missing", "a bound database has no reviewed migration files");
      const { ref, journal, id } = databases[name]!;
      if (id !== undefined && configured !== null && configured !== id) throw new Refusal("binding_differs", "a configuration names one database and carries the ID of another");
      return { ref, position: journal.migrations.length, journalDigest: journal.digest };
    });
    const own = manifest.d1_migrations[`${part.worker}/DB`];
    if (own !== undefined && !needs.some((item) => item.journalDigest === own)) throw new Refusal("manifest_digest_mismatch", "the reviewed migration files are not those of the manifest");
    return {
      ref: refOf(part.worker), kind: "worker", action: "deploy", dependsOn: index === 0 ? [] : [refOf(manifest.components[index - 1]!.worker)],
      desired: {
        worker: part.worker, sourceSha: manifest.source_sha, bundleDigest: part.bundle_sha256, configDigest: part.config_sha256, bindings: config.bindings,
        lifecycleDigest: config.lifecycleDigest, databases: needs, traffic,
      } as unknown as Json,
    };
  });
}
