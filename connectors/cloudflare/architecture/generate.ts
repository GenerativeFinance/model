/** Write the reference in `architecture/reference/` from the code: `node architecture/generate.ts [--check]`. */
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { z } from "zod";
import { API_VERSION, CanaryConfig, ELIGIBLE, OPERATIONS, REASONS, REGISTRY_DIGEST, TOOL_NAMES, TOOLS } from "../index.ts";
import { ChangePlan, StepPlan } from "../contracts/v1/change.ts";
import { snapshot } from "../registry/registry.ts";
import { PROPOSALS } from "../registry/proposals.ts";
import { UNREGISTERED } from "../registry/unregistered.ts";

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");
const pack = JSON.parse(read("../package.json")) as { version: string; engines: { node: string }; dependencies: Record<string, string>; devDependencies: Record<string, string> };
const json = (value: unknown) => `${JSON.stringify(value, null, 1)}\n`;
const schema = (type: z.ZodType) => z.toJSONSchema(type, { io: "input", target: "draft-2020-12" });
const table = (head: readonly string[], rows: readonly (readonly string[])[]) =>
  [head, head.map(() => "---"), ...rows].map((row) => `| ${row.map((cell) => cell.replaceAll("|", "\\|")).join(" | ")} |`).join("\n");
const note = "<!-- Written by `npm run generate`. Do not edit. -->\n\n";
const reviewed = new Map(snapshot.operations.map((each) => [each.id as string, each]));
const eligible = new Set(ELIGIBLE);
const operations = [...OPERATIONS.values()];

const remarks = (id: string): string => {
  const operation = OPERATIONS.get(id)!;
  return [
    operation.stateReason, reviewed.get(id)?.availability === "deprecated" ? "Cloudflare marks it as legacy; a newer endpoint exists." : null,
    operation.envelope === "v4" ? null : `Short answer (\`${operation.envelope}\`).`, operation.blindSpot && `List leaves out: \`${operation.blindSpot}\`.`,
  ].filter(Boolean).join(" ");
};
const count = (state: string) => operations.filter((each) => each.state === state).length;

const files: Readonly<Record<string, string>> = {
  "compatibility.md": `${note}# Operation compatibility

${operations.length} operations: ${count("supported")} supported, ${count("gated")} gated, ${count("unavailable")} unavailable. Compared with the
published schema \`${snapshot.source.commit.slice(0, 12)}\` and SDK ${pack.dependencies["cloudflare"]}. None has been confirmed by a live call.
"Canary" marks what an authorized read-only canary may use.

${table(["Operation", "Request", "Permission", "SDK method", "State", "Canary", "Remarks"], operations.map((each) => [
  `\`${each.id}\``, `\`${each.method} ${each.path}\``, each.permission ?? "not confirmed", each.sdkMethod ? `\`${each.sdkMethod}\`` : "none", each.state, eligible.has(each.id) ? "yes" : "no", remarks(each.id),
]))}

## Not registered

These stay unavailable until a person adds a reviewed row.

${table(["Request", "Asked for", "Why not"], UNREGISTERED.map((each) => [each.request.includes("`") ? each.request : `\`${each.request}\``, each.need, each.reason]))}

## Prepared for a review

Not registered and not callable. Each has a recorded schema, a reader for its answer and a test with an offline answer.

${table(["Proposed operation", "Permission in the schema", "Internal scope", "To settle first"], PROPOSALS.map((each) => [
  `\`${each.id}\``, each.permission ?? "none named", each.scope ? `\`${each.scope}\`` : "none named", each.open.join(" "),
]))}
`,
  "catalogue.json": json({
    contract: "gefi.cloudflare.catalogue.v1", registry: REGISTRY_DIGEST, api_version: API_VERSION, qualified: false,
    tools: TOOL_NAMES.map((name) => {
      const { purpose, privileges, paged, mutates, input } = TOOLS[name];
      return { name, description: purpose, privileges, paged, mutates, remote: mutates ? "never" : "canary_only", inputSchema: schema(input) };
    }),
    documents: Object.fromEntries([["plan.v1", ChangePlan], ["plan.v2", StepPlan], ["canary.v1", CanaryConfig]].map(([name, type]) => [name, schema(type as z.ZodType)])),
    reasons: Object.keys(REASONS),
  }),
  "versions.md": `${note}# Versions that belong together

${table(["Part", "Version", "Where it is pinned"], [
  ["Package", pack.version, "`package.json`"], ["Node", pack.engines.node, "`package.json`"], ["TypeScript", pack.devDependencies["typescript"]!, "`package-lock.json`"],
  ["zod", pack.dependencies["zod"]!, "`package-lock.json`"], ["Official Cloudflare SDK", pack.dependencies["cloudflare"]!, "`package-lock.json`"],
  ["Provider API version sent with each request", API_VERSION, "`registry/registry.ts`"], ["Published schema", `\`${snapshot.source.commit}\``, "`registry/operations/snapshot.v1.json`"],
  ["Operation registry", `\`${REGISTRY_DIGEST}\``, "Every result names it"],
])}

${table(["Document", "Read by this version", "Notes"], [
  ["Tools, results", "1", "A digest per tool is in `contracts/v1/generated/manifest.json`"], ["`gefi.cloudflare.plan`", "1, 2", "Version 2 adds steps. Every other version is refused"],
  ["`gefi.cloudflare.canary`", "1", "Off in the template"],
  ["`source-revision`, `inventory-coverage`, `deployment-evidence`", "1", "What one observation proves. See `contracts/v1/evidence.ts`"],
])}

\`readable(document)\` says whether a stored document is read, newer or retired. \`compareManifests(before, after)\` lists what
changed between two versions of \`contracts/v1/generated/manifest.json\` and what breaks a caller.
`,
  "sdk.md": `${note}# TypeScript SDK

Install the package from this repository; it is private and not published. Node ${pack.engines.node}.

## Start a client

\`\`\`ts
${read("example.ts").trim().replaceAll('"../index.ts"', '"@generativefinance/cloudflare-connector"')}
\`\`\`

A call never throws for a refusal. It returns \`status\`: \`ok\`, \`partial\` (look at \`coverage.gaps\`) or \`error\` (look at
\`error.reason\`).

## Read-only canary

1. Copy \`architecture/canary.template.json\` outside the repository. It is off and names no account.
2. A person fills in the account, the zones, the operations and an authorization of at most 24 hours, and sets \`enabled\`.
3. The host passes the transport as in \`canary\` above. \`httpsNetwork()\` is the only code here that opens a connection.
4. The real network needs a ledger that outlives the process. \`SqliteCanaryLedger\` from the package path \`./canary-store\`
   keeps one in a local file:

\`\`\`ts
const ledger = new SqliteCanaryLedger(path);
ledger.open(config, "live", (authorization, configDigest) => approvals.confirms(authorization.ref, configDigest));
\`\`\`

   \`approvals\` stands for the host's own authority. A reference in a file proves nothing.
5. Run \`preflight\`. It sends nothing, and lists the operations that could be sent, those that could not, and what is left.
6. Keep \`remote.evidence\`. It holds no identifiers, and \`qualifies\` is always \`false\`.

A canary cannot change anything. It stops for good after an HTTP 401 or a redirect, and gives up an operation after a 403.

**The count belongs to the authorization.** Every request is reserved before it is sent, retries and pages too, over all
clients and processes and after a restart. A request that was interrupted stays \`unresolved\` and counts. An edited
configuration under the same reference is refused, so it needs a new authorization. If the ledger is missing, full, locked
or changed by hand, nothing is sent. \`ledger.revoke(ref)\` ends a canary early.

**A person has to decide** about the account and the operations, about every new authorization, and about what to do after
a canary stopped. Do not delete or restore the file while its authorization is valid: that would give requests back. The
file belongs to one user and serves one machine. Two machines need two authorizations.

## Changes

They stay off until a host enables single operations, and run only against a mock. A plan with steps allows exactly its
steps: see [change-contract.md](../change-contract.md).

## Find out why a call is refused

\`diagnose(config, ports)\` names the missing ports of each tool and the reason for each operation that is off.
\`explain({ kind, view }, config, ports)\` does it for one read. Both only look; they call no port and send nothing.

## Entry points

${table(["Import", "What it holds"], [
  ["`@generativefinance/cloudflare-connector`", "The connector and all contracts"], ["`…/contracts`", "Contracts only, without the Cloudflare SDK"],
  ["`…/schemas/<name>.json`", "JSON Schemas, such as `cf_list.input.json` and `manifest.json`"], ["`…/operations.json`", "The reviewed provider operations"], ["`…/testing`", "Fixtures and in-memory ports"],
])}

## Tools

${table(["Tool", "Purpose", "Privileges", "Changes"], TOOL_NAMES.map((name) => [`\`${name}\``, TOOLS[name].purpose, TOOLS[name].privileges.join(", "), TOOLS[name].mutates ? "yes" : "no"]))}

## Commands

${table(["Command", "What it does"], [
  ["`npm run check`", "Types, generated files, all tests, build. CI runs this"], ["`npm run test:clients`", "Session F's Python client tests against the build"],
  ["`npm run generate`", "Schemas and this reference"], ["`npm run registry:drift -- <clone of cloudflare/api-schemas>`", "Compare the registry with a newer schema"],
])}
`,
};

const root = new URL("reference/", import.meta.url);
if (process.argv.includes("--check")) {
  const stale = Object.entries(files).filter(([name, text]) => { try { return readFileSync(new URL(name, root), "utf8") !== text; } catch { return true; } });
  if (stale.length) {
    console.error(`out of date, run "npm run generate": ${stale.map(([name]) => name).join(", ")}`);
    process.exitCode = 1;
  }
} else {
  mkdirSync(root, { recursive: true });
  for (const [name, text] of Object.entries(files)) writeFileSync(new URL(name, root), text);
}
