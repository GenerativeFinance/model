// How the product can read the marketplace's documents. A worked example for its API and frontend teams: it is not used
// here, and the product decides what it takes. It needs only `zod`, which both of its applications already have.
//
// Two rules carry the rest. An answer that does not parse is no answer. And a screen offers a run only if the document
// says so, never because a model has a name, a price or a good number.
import { z } from "zod";

const Id = z.string().regex(/^[A-Za-z0-9][A-Za-z0-9._:/@+#-]{0,127}$/);
const Digest = z.string().regex(/^[0-9a-f]{64}$/);
const Code = z.string().regex(/^[a-z][a-z0-9_]{0,63}$/);
const Text = z.string().min(1).max(500);
const Time = z.iso.datetime();
const Count = z.number().int().nonnegative();

export const Explanation = z.strictObject({
  code: z.string().min(1), text: Text,
  resolved_by: z.enum(["you", "provider", "evaluator", "reviewer", "owner", "platform", "nobody"]),
});
const DatasetField = z.strictObject({ name: Id, type: z.enum(["number", "string", "boolean", "timestamp"]), unit: z.string().min(1) });
const DatasetNeed = z.strictObject({
  need_id: Id, contract: Id, fields: z.array(DatasetField).min(1), point_in_time: z.boolean(), max_age_days: Count.nullable(),
});
const Fit = z.strictObject({ need_id: Id, snapshot_id: Id.nullable(), compatible: z.boolean(), problems: z.array(Explanation) })
  .refine((x) => x.compatible === (x.problems.length === 0), "a dataset fits exactly when there is no problem");
const Metric = z.strictObject({ name: Id, numerator: Count, denominator: Count });
const after = (later: string, earlier: string) => Date.parse(later) > Date.parse(earlier);
const Integration = z.enum(["mock", "integrated"]);

export const Listing = z.strictObject({
  contract: z.literal("gefi.model.specialist-listing.v1"),
  model_id: Id, version: Id, release_digest: Digest, title: Text, tasks: z.array(Text).min(1), limitations: z.array(Text).min(1),
  purpose: Id, revision: Digest, asked_at: Time, availability: z.enum(["available", "unavailable", "withdrawn"]),
  decisions: z.strictObject({ engineering: Code, connector: Code, financial_validity: Code, independent_review: Code, release: Code }),
  explanations: z.array(Explanation), datasets: z.array(DatasetNeed), fits: z.array(Fit),
  licence: z.strictObject({ purpose: Id, valid_until: Time.nullable(), restrictions: z.array(Text) }),
  evaluation: z.strictObject({
    suite_id: Id, suite_digest: Digest, receipt_digest: Digest, outcome: z.enum(["qualified", "not_qualified", "inconclusive"]),
    metrics: z.array(Metric), limits: z.array(Text), valid_until: Time,
  }).nullable(),
  successor: Id.nullable(), actions: z.array(z.enum(["read_evidence", "request_supervised_run", "read_reasons", "appeal"])),
  integration: Integration,
}).refine((x) => (x.availability === "available") === x.actions.includes("request_supervised_run"), "a run needs an available version")
  .refine((x) => x.availability !== "available" || (x.integration === "integrated" && x.explanations.length === 0
    && x.licence.valid_until !== null && after(x.licence.valid_until, x.asked_at)
    && x.evaluation?.outcome === "qualified" && after(x.evaluation.valid_until, x.asked_at)), "this version cannot be available")
  .refine((x) => (x.availability === "available") === (x.explanations.length === 0), "a closed version has a reason")
  .refine((x) => x.fits.length === 0 || (x.fits.length === x.datasets.length && x.fits.every((f, i) => f.need_id === x.datasets[i]!.need_id)),
    "either every input was compared with a dataset or none")
  .refine((x) => x.licence.purpose === x.purpose, "the licence is for another purpose");
export type Listing = z.infer<typeof Listing>;

export const Shelf = z.strictObject({
  contract: z.literal("gefi.model.specialist-shelf.v1"), project_id: Id, purpose: Id, revision: Digest, asked_at: Time,
  state: z.enum(["listed", "empty", "unavailable"]), complete: z.boolean(), listings: z.array(Listing), integration: Integration,
}).refine((x) => (x.state === "listed") === (x.listings.length > 0) && x.listings.every((l) => l.availability === "available"
  && l.purpose === x.purpose && l.revision === x.revision), "a shelf holds available versions only")
  .refine((x) => x.state === "listed" || x.complete === (x.state === "empty"), "only a complete answer can say that nothing is listed");
export type Shelf = z.infer<typeof Shelf>;

export const Admission = z.strictObject({
  contract: z.literal("gefi.model.specialist-admission.v1"), run_id: Id, state: z.enum(["awaiting_person", "refused"]),
  explanations: z.array(Explanation), look_again: z.boolean(), repeated: z.boolean(), record: Digest.nullable(), executed: z.literal(false),
}).refine((x) => (x.state === "refused") === (x.explanations.length > 0), "a refusal has a reason")
  .refine((x) => x.state === "refused" || x.record !== null, "an admitted run has a record");

export const Comparison = z.strictObject({
  contract: z.literal("gefi.model.specialist-comparison.v1"), first: z.tuple([Id, Id]), second: z.tuple([Id, Id]),
  comparable: z.boolean(), explanations: z.array(Explanation), suite_digest: Digest.nullable(), metrics: z.record(Id, z.tuple([Metric, Metric])),
}).refine((x) => x.comparable === (x.explanations.length === 0) && x.comparable === (x.suite_digest !== null)
  && (x.comparable || Object.keys(x.metrics).length === 0), "only a comparison over one suite shows numbers");
export type Comparison = z.infer<typeof Comparison>;

export const AppealView = z.strictObject({
  contract: z.literal("gefi.model.specialist-appeal-view.v1"), appeal_id: Id, state: z.enum(["received", "refused", "upheld", "rejected"]),
  explanations: z.array(Explanation), still_open: z.array(Explanation), look_again: z.boolean(), repeated: z.boolean(),
  record: Digest.nullable(), decided_at: Time.nullable(), changes_eligibility: z.literal(false),
}).refine((x) => (x.state === "refused") === (x.explanations.length > 0) && (x.state === "refused") === (x.record === null), "only a refused appeal has no record")
  .refine((x) => (x.decided_at !== null) === (x.state === "upheld" || x.state === "rejected"), "exactly a decided appeal has a time");
export type AppealView = z.infer<typeof AppealView>;

// ---- For the frontend -------------------------------------------------------------------------------------------------

/** The failures that `project-model-registry.ts` of the product already knows, so that a page words them once. */
export type Failure = "signed_out" | "denied" | "not_found" | "unavailable" | "malformed";
export type Read<T> = { kind: "ok"; data: T } | { kind: Failure };

export function read<T>(status: number, body: unknown, schema: z.ZodType<T>): Read<T> {
  if (status === 401) return { kind: "signed_out" };
  if (status === 403) return { kind: "denied" };
  if (status === 404) return { kind: "not_found" };
  if (status !== 200) return { kind: "unavailable" };
  const parsed = schema.safeParse(body);
  return parsed.success ? { kind: "ok", data: parsed.data } : { kind: "malformed" };
}

export interface Panel { title: string; lines: string[]; canRequest: boolean; retry: boolean }

const closed = (title: string, retry: boolean, ...lines: string[]): Panel => ({ title, lines, canRequest: false, retry });
const FAILED: Record<Failure, Panel> = {
  signed_out: closed("Sign in to see this project's specialists", false),
  denied: closed("This session may not read specialists here", false),
  not_found: closed("Not found in this project", false, "It may not exist, or this project has no licence for it."),
  unavailable: closed("The marketplace gives no answer now", true, "This does not mean that it is empty."),
  malformed: closed("The marketplace answered with data that this page cannot check", true, "So nothing is shown."),
};

/** Four different screens that look alike if one is careless: nothing qualifies, no answer, not allowed, broken. */
export function shelfPanel(answer: Read<Shelf>): Panel {
  if (answer.kind !== "ok") return FAILED[answer.kind];
  if (answer.data.state === "unavailable") return FAILED.unavailable;
  if (answer.data.state === "empty") {
    return closed("No specialist is available for this purpose", false, "A version appears here once its evaluation, review and release are complete.");
  }
  const titles = answer.data.listings.map((l) => `${l.title} ${l.version}`);
  return answer.data.complete ? closed("Available for supervised use", false, ...titles)
    : closed("Available for supervised use", true, ...titles, "Some versions gave no answer now, so this list may be incomplete.");
}

/** `now` is the time of the click or the drawing, not the time of the answer: a page can stay open longer than a licence. */
export function listingPanel(answer: Read<Listing>, now: string): Panel {
  if (answer.kind !== "ok") return FAILED[answer.kind];
  const it = answer.data;
  // Both numbers, never a bare percentage. A result of nothing out of nothing is no result.
  const measured = (it.evaluation?.metrics ?? []).map((m) => m.denominator ? `${m.name}: ${m.numerator} of ${m.denominator}` : `${m.name}: not measured`);
  const why = it.explanations.map((e) => e.text);
  const next = it.successor ? [`Version ${it.successor} took its place.`] : [];
  if (it.availability === "withdrawn") return closed(`${it.title} ${it.version} was withdrawn`, false, ...why, ...next, "Earlier runs keep their record.");
  if (it.availability === "unavailable") return closed(`${it.title} ${it.version} is not available`, false, ...why, ...next);
  if (![it.licence.valid_until!, it.evaluation!.valid_until].every((end) => after(end, now))) {
    return closed(`${it.title} ${it.version} has to be looked up again`, true, "Its licence or its evaluation ended since this page was drawn.");
  }
  const misfit = it.fits.flatMap((f) => f.problems.map((p) => p.text));
  return {
    title: `${it.title} ${it.version}`, retry: false, canRequest: misfit.length === 0 && it.fits.length === it.datasets.length,
    lines: [...measured, ...it.limitations, ...it.licence.restrictions, ...misfit, "A person decides about each run."],
  };
}

export function comparisonPanel(answer: Read<Comparison>): Panel {
  if (answer.kind !== "ok") return FAILED[answer.kind];
  const it = answer.data;
  if (!it.comparable) return closed("These two versions cannot be compared", false, ...it.explanations.map((e) => e.text));
  const shown = (m: { numerator: number; denominator: number }) => m.denominator ? `${m.numerator} of ${m.denominator}` : "not measured";
  return closed("On the same questions", false, ...Object.entries(it.metrics).map(([name, [a, b]]) => `${name}: ${shown(a)} and ${shown(b)}`));
}

const APPEAL = { received: "The appeal waits for a decision", refused: "The appeal was not taken", upheld: "The appeal was upheld", rejected: "The appeal was rejected" };
export function appealPanel(answer: Read<AppealView>): Panel {
  if (answer.kind !== "ok") return FAILED[answer.kind];
  const it = answer.data;
  const open = it.still_open.map((e) => `Still open: ${e.text}`);
  return closed(APPEAL[it.state], it.look_again, ...it.explanations.map((e) => e.text), ...open, "An appeal does not make a version available.");
}

// ---- For the API ------------------------------------------------------------------------------------------------------

/** The part of the product's `principal` and project admission that this needs. */
export interface Caller { organizationId: string; subject: string; projects: readonly string[] }
export interface Marketplace {
  shelf(tenant: string, project: string, purpose: string): Promise<unknown>;
  listing(tenant: string, model: string, version: string, purpose: string): Promise<unknown>;
  request(tenant: string, asked: unknown): Promise<unknown>;
  appeal(tenant: string, asked: unknown): Promise<unknown>;
}
export interface Reply { status: 200 | 202 | 400 | 401 | 404 | 409 | 503; body: unknown; headers: { "Cache-Control": "private, no-store" } }
const reply = (status: Reply["status"], body: unknown): Reply => ({ status, body, headers: { "Cache-Control": "private, no-store" } });

/** Body of a run request from a browser. It cannot name a tenant, a person or the content of a dataset. */
export const BrowserRunRequest = z.strictObject({
  run_id: z.uuid(), purpose: Id, shown_revision: Digest, snapshots: z.record(Id, Id),
});

/** The API keeps the statement in the product and sends only its digest on. */
export const BrowserAppeal = z.strictObject({
  appeal_id: z.uuid(), purpose: Id, shown_revision: Digest, about: z.array(Code).min(1).max(50), statement: z.string().min(1).max(5000),
});

export function routes(market: Marketplace, resolveSnapshot: (caller: Caller, project: string, id: string) => Promise<object | null>,
  keepStatement: (caller: Caller, project: string, appeal: string, text: string) => Promise<string>) {
  // A project that the caller may not see and one that does not exist give the same answer.
  const inside = (caller: Caller | undefined, project: string): Reply | null =>
    !caller ? reply(401, { error: "unauthorized" }) : caller.projects.includes(project) ? null : reply(404, { error: "not_found" });
  async function answer<T>(ask: () => Promise<unknown>, schema: z.ZodType<T>, good: (value: T) => Reply): Promise<Reply> {
    try {
      const raw = await ask();
      if (raw === null) return reply(404, { error: "not_found" });
      return good(schema.parse(raw));
    } catch {
      return reply(503, { error: "marketplace_unavailable" });
    }
  }
  return {
    /** GET /v1/projects/:projectId/specialists?purpose= */
    async shelf(caller: Caller | undefined, project: string, purpose: string): Promise<Reply> {
      const no = inside(caller, project);
      if (no) return no;
      if (!Id.safeParse(purpose).success) return reply(400, { error: "invalid_specialist_query" });
      return answer(() => market.shelf(caller!.organizationId, project, purpose), Shelf,
        (x) => x.project_id === project && x.purpose === purpose ? reply(200, x) : reply(503, { error: "marketplace_unavailable" }));
    },
    /** GET /v1/projects/:projectId/specialists/:modelId/versions/:version?purpose= */
    async listing(caller: Caller | undefined, project: string, model: string, version: string, purpose: string): Promise<Reply> {
      const no = inside(caller, project);
      if (no) return no;
      if (![model, version, purpose].every((x) => Id.safeParse(x).success)) return reply(400, { error: "invalid_specialist_query" });
      return answer(() => market.listing(caller!.organizationId, model, version, purpose), Listing,
        (x) => x.model_id === model && x.version === version && x.purpose === purpose ? reply(200, x) : reply(503, { error: "marketplace_unavailable" }));
    },
    /** POST /v1/projects/:projectId/specialists/:modelId/versions/:version/runs. 202: a person decides next. */
    async request(caller: Caller | undefined, project: string, model: string, version: string, body: unknown): Promise<Reply> {
      const no = inside(caller, project);
      if (no) return no;
      const asked = BrowserRunRequest.safeParse(body);
      if (!asked.success || ![model, version].every((x) => Id.safeParse(x).success)) return reply(400, { error: "invalid_specialist_run" });
      return answer(async () => {
        const datasets: Record<string, unknown> = {};
        for (const [need, id] of Object.entries(asked.data.snapshots)) {
          const found = await resolveSnapshot(caller!, project, id);
          if (found === null) return null;  // Not in this project, or nowhere. The answer is the same.
          datasets[need] = found;
        }
        return market.request(caller!.organizationId, {
          contract: "gefi.model.specialist-run-request.v1", run_id: asked.data.run_id, project_id: project, model_id: model, version,
          purpose: asked.data.purpose, shown_revision: asked.data.shown_revision, datasets,
          requested_by: { kind: "human", id: caller!.subject },
        });
      }, Admission, (x) => x.run_id !== asked.data.run_id ? reply(503, { error: "marketplace_unavailable" }) : reply(x.state === "refused" ? 409 : 202, x));
    },
    /** POST /v1/projects/:projectId/specialists/:modelId/versions/:version/appeals. 202: somebody else decides. */
    async appeal(caller: Caller | undefined, project: string, model: string, version: string, body: unknown): Promise<Reply> {
      const no = inside(caller, project);
      if (no) return no;
      const asked = BrowserAppeal.safeParse(body);
      if (!asked.success || ![model, version].every((x) => Id.safeParse(x).success)) return reply(400, { error: "invalid_specialist_appeal" });
      const { statement, ...rest } = asked.data;
      return answer(async () => market.appeal(caller!.organizationId, {
        contract: "gefi.model.specialist-appeal.v1", ...rest, project_id: project, model_id: model, version,
        statement_digest: await keepStatement(caller!, project, rest.appeal_id, statement), filed_by: { kind: "human", id: caller!.subject },
      }), AppealView, (x) => x.appeal_id !== rest.appeal_id ? reply(503, { error: "marketplace_unavailable" }) : reply(x.state === "refused" ? 409 : 202, x));
    },
  };
}
