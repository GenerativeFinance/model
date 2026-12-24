import type { AttrValue, ResourceKind } from "../types.ts";

/** What part a configuration file plays. Assigned by the project profile from reviewed documentation, never guessed. */
export type SourceRole = "canonical" | "product" | "legacy" | "local_only" | "tooling" | "specification";

export interface ConfigSource {
  readonly path: string;
  readonly role: SourceRole;
  /** Alias of the account the file is meant for. Repository files do not prove which account that is. */
  readonly account: string;
  /** Team or component that owns the file. */
  readonly owner: string;
  /** Folder with the Worker's source, for checks of handlers, classes and environment names. */
  readonly sourceRoot?: string;
}

export interface Evidence {
  readonly path: string;
  readonly line: number;
}

export interface DeclaredTarget {
  readonly kind: ResourceKind;
  /** Name or id as written. For a placeholder id it is the declaring place, since the text identifies nothing. */
  readonly id: string;
  readonly label: string;
  readonly attrs?: Readonly<Record<string, AttrValue>>;
  readonly placeholder?: string;
}

export interface BindingDeclaration {
  readonly type: string;
  readonly name: string;
  readonly target?: DeclaredTarget;
  readonly attrs?: Readonly<Record<string, AttrValue>>;
  readonly at: Evidence;
}

export interface RouteDeclaration {
  readonly pattern: string;
  readonly zone: string | null;
  readonly customDomain: boolean;
  readonly inherited: boolean;
  readonly at: Evidence;
}

export interface ConsumerDeclaration {
  readonly queue: string;
  readonly deadLetter: string | null;
  readonly attrs: Readonly<Record<string, AttrValue>>;
  readonly at: Evidence;
}

export interface ClassMigration {
  readonly tag: string;
  readonly created: readonly { readonly name: string; readonly sqlite: boolean }[];
  readonly removed: readonly string[];
}

/** One deployable unit: a Worker or Pages project under one environment of one file. */
export interface Declaration {
  readonly source: ConfigSource;
  readonly format: "jsonc" | "toml" | "specification";
  readonly digest: string;
  /** Null for the top level of a file. */
  readonly environment: string | null;
  readonly kind: "worker" | "pages_project";
  /** Name the resource gets when this environment is deployed. */
  readonly name: string;
  /** Name written in the file, before any environment suffix. */
  readonly baseName: string;
  readonly main: string | null;
  readonly attrs: Readonly<Record<string, AttrValue>>;
  readonly vars: ReadonlyMap<string, { readonly value: string | null; readonly at: Evidence }>;
  readonly secrets: readonly string[];
  readonly bindings: readonly BindingDeclaration[];
  readonly routes: readonly RouteDeclaration[];
  readonly consumers: readonly ConsumerDeclaration[];
  readonly migrations: readonly ClassMigration[];
  readonly crons: readonly string[];
  readonly placement: string | null;
  readonly provisioning: string | null;
  readonly at: Evidence;
}

/** Read-only view of one commit. `read` returns null for a missing file. */
export interface RepositoryFiles {
  readonly commit: string;
  readonly paths: readonly string[];
  read(path: string): string | null;
}

const PLACEHOLDER = /^(?:REPLACE_WITH_\w+|<[^>]*>|0{8}-0{4}-0{4}-0{4}-0{12}|0{32}|x{8,}|.*placeholder.*|TODO.*|your[-_ ].*)$/iu;

export function isPlaceholder(value: string): boolean {
  return PLACEHOLDER.test(value);
}
