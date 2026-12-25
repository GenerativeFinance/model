/** `node tests/C/transcript.ts` prints one success and one denied control per issue. The notes hold this output. */
import { effectivePolicy } from "../../edge/read/effective.ts";
import { InventoryError } from "../../inventory/errors.ts";
import { ResourceGraph } from "../../inventory/graph.ts";
import { compareSnapshots } from "../../inventory/drift.ts";
import { routesReaching, workersDependingOn, type Answer } from "../../inventory/impact.ts";
import { Inventory } from "../../inventory/query.ts";
import { allowAll, CANARY, demoCloud, denyWhen, fail, find, fixedClock, fullApprovals, scan, scopeA } from "./cloud.ts";

const lines: string[] = [];
const show = (title: string, value: unknown): void => void lines.push(`# ${title}`, JSON.stringify(value), "");
const brief = (answer: Answer): unknown => ({ status: answer.status, items: answer.items.map((item) => `${item.resource.kind} ${item.resource.label}: ${item.rule}`), missing: answer.missingEvidence.map((item) => `${item.kind}: ${item.reason}`) });

const scope = scopeA({ approvals: fullApprovals });
const { snapshot, stats } = await scan({ scope });
const graph = new ResourceGraph(snapshot);
const inventory = (snapshotIn = snapshot): Inventory => new Inventory({ snapshot: snapshotIn, profile: "reader", policy: allowAll, clock: fixedClock(), maxAgeMs: 3_600_000, cursorKey: Buffer.alloc(32, 1) });

const list = await inventory().list({ kind: "queue", limit: 1 });
show("65 success: one page of queues", list.status === "error" ? list : { status: list.status, data: list.data, complete: list.complete, nextCursor: list.nextCursor === null ? null : "(bound cursor)" });
const revokedCloud = demoCloud();
const revoked = await scan({ cloud: revokedCloud, scope: scopeA({ revoked: true }) }).then(() => "accepted", (error: unknown) => (error instanceof InventoryError ? error.code : "other"));
show("65 denied: revoked profile", { error: revoked, provider_calls: revokedCloud.calls.length });
const foreign = (await scan({ scope: { ...scope, project: "other-demo" } })).snapshot;
show("65 denied: handle of another project", await inventory().inspect({ ref: find(foreign, "worker").ref }));

show("66 success: route to deployment, version and build", {
  routes: brief(routesReaching(graph, find(snapshot, "version", "v2").ref)),
  split: snapshot.edges.filter((edge) => edge.kind === "activates").map((edge) => edge.attrs["percentage"]),
});
const deniedCloud = demoCloud();
const withoutSettings = (await scan({ scope, cloud: deniedCloud, policy: denyWhen(({ operation }) => operation === "workers.settings") })).snapshot;
show("66 denied: bindings may not be read", { ...(brief(workersDependingOn(new ResourceGraph(withoutSettings), find(withoutSettings, "d1_database").ref)) as object), settings_calls: deniedCloud.calls.filter((call) => call.operation === "workers.settings").length });

const bucket = find(snapshot, "r2_bucket");
show("67 success: metadata, and an unknown migration ledger", { database: find(snapshot, "d1_database").attrs, bucket: { ...bucket.attrs, ...bucket.facts } });
const closedCloud = demoCloud();
const closed = (await scan({ cloud: closedCloud })).snapshot;
show("67 denied: no approval for schema, keys or objects", {
  gaps: closed.gaps.filter((gap) => gap.code === "approval_required").map((gap) => gap.operation),
  calls: closedCloud.calls.filter((call) => ["d1.schema", "kv.keys", "r2.objects"].includes(call.operation)).length,
});

show("68 success: five families", snapshot.nodes.filter((node) => ["ai_service", "workflow", "container"].includes(node.kind)).map((node) => `${node.kind} ${String(node.attrs["service"] ?? "")} ${node.label}`));
const compute = (await scan({ policy: denyWhen(({ operation }) => operation === "ai_gateway.list") })).snapshot;
show("68 denied: gateway refused by policy, containers without a confirmed permission", compute.cells.filter((cell) => ["ai_gateway.list", "containers.list"].includes(cell.operation)).map((cell) => `${cell.operation}: ${cell.state}`));

const policy = effectivePolicy(graph, find(snapshot, "zone").ref);
show("69 success: effective policy with all inputs present", policy);
const cloud = demoCloud();
cloud.fault = ({ operation }) => (operation === "rulesets.account_list" ? fail("denied") : undefined);
const hidden = (await scan({ scope, cloud })).snapshot;
show("69 denied: account rulesets refused", effectivePolicy(new ResourceGraph(hidden), find(hidden, "zone").ref));

const drift = compareSnapshots(snapshot, hidden);
show("Drift after that refusal: nothing counts as deleted", { removed: drift.removed.length, unknown: drift.unknown.length });
show("Cost of the full scan of the fixture", stats);
const text = lines.join("\n");
if (text.includes(CANARY)) throw new Error("transcript holds a canary");
console.log(text);
