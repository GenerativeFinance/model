// Turns one built Worker into the body of a version upload. It reads nothing but the bytes it is given.
import type { Json } from "../index.ts";
import { Refusal, same } from "../plans/core.ts";
import type { JsonObject } from "../plans/core.ts";
import { parseJsonc, readWranglerConfig } from "../plans/imports.ts";
import type { Built } from "./manifest.ts";

const MODULE: Readonly<Record<string, string>> = {
  js: "application/javascript+module", mjs: "application/javascript+module", wasm: "application/wasm", txt: "text/plain", html: "text/plain",
  sql: "text/plain", bin: "application/octet-stream", map: "application/source-map",
};

/** Settings that belong to the Worker and not to a version. A change of them needs a `worker.configure` of its own. */
export interface Kept {
  readonly observability: boolean;
  readonly logpush: boolean;
}

/** The upload for one built Worker. Its bindings are inherited: `publish` has checked that they do not change. */
export function uploadBody(files: Built, target: string | null, planned: Json, now: Kept): Json {
  const source = new TextDecoder().decode(files.config);
  const config = readWranglerConfig(source, target);
  if (config.worker !== files.worker || !same(config.bindings as unknown as Json, planned)) throw new Refusal("artifact_differs", "the configuration is not that of the plan");
  const root = parseJsonc(source) as JsonObject;
  const own = target === null ? root : ((root["env"] as JsonObject)[target] as JsonObject);
  const setting = (key: string): Json | undefined => own[key] ?? root[key];
  // The version endpoint takes none of these, so the new version would silently run without them.
  for (const key of ["placement", "limits", "assets"]) if (setting(key) !== undefined) throw new Refusal("upload_setting_unsupported", `${key} cannot be sent with a version`);
  if (config.consumers > 0) throw new Refusal("upload_setting_unsupported", "a queue consumer is a change of its own");
  const wants: Record<string, Json | undefined> = { observability: setting("observability"), logpush: setting("logpush") };
  if (wants["observability"] !== undefined) {
    const { enabled, ...rest } = wants["observability"] as JsonObject;
    if (typeof enabled !== "boolean" || Object.keys(rest).length > 0) throw new Refusal("upload_setting_unsupported", "observability has more settings than this connector can compare");
    wants["observability"] = enabled;
  }
  for (const key of ["observability", "logpush"] as const) {
    if (wants[key] !== undefined && wants[key] !== now[key]) throw new Refusal("upload_setting_unsupported", `${key} differs from the Worker as it is, and a version does not carry it`);
  }
  const main = String(setting("main") ?? "").split("/").at(-1)!.replace(/\.[cm]?tsx?$/, ".js");
  if (!files.bundle.some((file) => file.path === main)) throw new Refusal("main_module_missing", "the bundle does not hold the main module");
  const date = setting("compatibility_date");
  if (typeof date !== "string") throw new Refusal("compatibility_date_missing", "without a date the provider falls back to its oldest behaviour");
  const vars = Object.entries((own["vars"] ?? {}) as JsonObject).map(([name, value]) =>
    typeof value === "string" ? { type: "plain_text", name, text: value } : { type: "json", name, json: value });
  return {
    metadata: {
      main_module: main, compatibility_date: date, compatibility_flags: setting("compatibility_flags") ?? [],
      bindings: [...config.bindings.map(({ name }) => ({ type: "inherit", name })), ...vars], keep_bindings: ["secret_text", "secret_key"],
    },
    files: files.bundle.filter((file) => file.path !== "README.md").map((file) => { // Wrangler writes one next to its output.
      const type = MODULE[file.path.split(".").at(-1)!];
      if (type === undefined) throw new Refusal("module_type_unknown", "a file of the bundle has no known module type");
      return { name: file.path, type, base64: Buffer.from(file.bytes).toString("base64") };
    }),
  };
}
