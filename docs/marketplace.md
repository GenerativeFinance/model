# Marketplace interface for the product

This is for the teams that build the product's API and pages. It says which documents they can read and send when they
show a financial specialist (#43). Nothing here changes the product, and no service runs yet.

**State.** No specialist qualifies today. A correct page shows an empty shelf or an unavailable version. Everything that
was run here used invented versions (`integration: mock`), and a mock can never make a version available.

All product references are to `GenerativeFinance/gefi` at `a81d26931d59006789e1157a0260df00c39da205`, under `platform/`.

## What the product does now

| Place | Today | What this interface adds |
| --- | --- | --- |
| `apps/web/src/lib/m8/marketplace.ts:26` | `MARKET_LISTINGS` is a fixed list in the code | A `Shelf` for one project and one purpose |
| `apps/web/src/lib/m8/listing-publication.ts` | Versions `0.4` to `0.6` with demo evidence | A `Listing` of one exact version, with its receipts |
| `apps/web/src/lib/m8/marketplace-comparison.ts` | Compares demo versions | A `Comparison`, only over the same questions |
| `apps/web/src/app/(workspace)/models/[slug]/page.tsx:84,94` | Says that the executable version and the listing are unavailable | The reasons, and who can resolve each |
| `apps/api/src/project-model-routes.ts:24` | `GET …/model-registry/:view?` for a project's registered versions | Separate routes. A registry version is not an offer |
| `packages/schemas/src/domain/datasets.ts:97` | `admitUse` decides about a dataset | Its answer goes into `DatasetOffer.use_permitted` |

The registry keeps its job. A specialist needs both: an offer here, and an active version there before it runs.

## Documents

The schemas are in `schemas/`. The models are in `src/gefi_model/marketplace/documents.py`.

| Contract | Direction | Meaning |
| --- | --- | --- |
| `gefi.model.specialist-shelf.v1` | to the product | The versions that a project may ask for now |
| `gefi.model.specialist-listing.v1` | to the product | One version: decisions, reasons, datasets, licence, evaluation, successor |
| `gefi.model.specialist-run-request.v1` | from the product | A person asks for one supervised run |
| `gefi.model.specialist-admission.v1` | to the product | `awaiting_person` or `refused`. It never means that something ran |
| `gefi.model.specialist-comparison.v1` | to the product | Two versions on the same questions, or why not |
| `gefi.model.specialist-appeal.v1` | from the product | A person disputes reasons of a listing. The text stays in the product |
| `gefi.model.specialist-appeal-view.v1` | to the product | Where the appeal stands, and which reasons still hold |

What each part of the brief maps to:

- **Identity:** `model_id`, `version`, and `release_digest` over all configurations that run together.
- **Qualification:** five answers in `decisions`. They stay apart, because good tool use says nothing about finance.
- **Eligibility:** `explanations`. Each has a stable `code`, a sentence for a screen, and `resolved_by`.
- **Datasets:** `datasets` says what an input needs. `fits` compares one snapshot with it. Names, types and units must be
  equal. A different unit is a refusal and is never converted.
- **Withdrawal:** `availability: withdrawn`, and `successor` if there is one. Earlier runs keep their record.
- **Runtime:** an available version is one that a specialist runtime serves with exactly the evaluated configuration.
  Otherwise the reason starts with `runtime_`.
- **Appeal:** the product decides, by a person who neither filed the appeal nor made or evaluated the version. An upheld
  appeal opens nothing. The version opens when the owner of the reason has changed it.
- **Retries:** a `run_id` or `appeal_id` stands for one request: project, person, version, purpose and datasets. The same
  ID with anything else is refused, and the first record stays.
- **Evaluation:** `numerator` and `denominator` of each metric. Show both.

## For the API team

`connectors/cloudflare/evaluation/product/consumer.ts` has a worked example: `routes()`, with tests in
`connectors/cloudflare/tests/F/product.test.ts`. It uses only `zod`.

| Route | Answers |
| --- | --- |
| `GET /v1/projects/:projectId/specialists?purpose=` | 200 `Shelf`, 400, 401, 404, 503 |
| `GET /v1/projects/:projectId/specialists/:modelId/versions/:version?purpose=` | 200 `Listing`, 400, 401, 404, 503 |
| `POST /v1/projects/:projectId/specialists/:modelId/versions/:version/runs` | 202 or 409 `Admission`, 400, 401, 404, 503 |
| `POST /v1/projects/:projectId/specialists/:modelId/versions/:version/appeals` | 202 or 409 `AppealView`, 400, 401, 404, 503 |

1. Take the tenant from `principal.organizationId`, and check the project with `resolveProjectGrants`
   (`apps/api/src/project-admission.ts:32`). The browser's body has no field for a tenant, a person or dataset content.
2. A project without a grant, a version without a licence and a version that does not exist all give the same 404.
3. Resolve each snapshot from the product's own records. Set `use_permitted` from `admitUse`. If it was not asked, send
   `null`, which is a refusal.
   `DataUse` (`datasets.ts:4`) has no value for running a model on a dataset. That needs a decision of the product's
   data owner. Until then the honest value is `null`.
4. Send `Cache-Control: private, no-store`. A revoked right must reach the next read.
5. Parse the answer before you pass it on. If it does not parse, answer 503.
6. New paths need an entry in `apps/api/src/authorization.ts`. It refuses every path that it does not know (`:93` is the
   nearest pattern). Decide there which roles may request a run.

## For the frontend team

`consumer.ts` also has the schemas, `read()`, `shelfPanel()` and `listingPanel()`. The failures have the same names as in
`apps/web/src/lib/m8/project-model-registry.ts:84`, so that a page words them once.

| Answer | Show |
| --- | --- |
| `state: empty` | No specialist is available for this purpose. This is a normal state |
| `complete: false` with listings | The listings, and that some versions gave no answer, with a retry |
| `state: unavailable`, 503 or no network | No answer now, and a retry. **Never** show this as empty |
| 401, 403, 404 | The existing texts of the registry page |
| A body that does not parse | Nothing of it |
| `availability: unavailable` | Every explanation, grouped by `resolved_by` |
| `availability: withdrawn` | The reason and the successor. No run button |
| `actions` has `request_supervised_run` and every dataset fits | The run button |
| `look_again: true` | Read the listing again and show it before the person decides anew |

- Compare `licence.valid_until` and `evaluation.valid_until` with the time of the click. A page can stay open longer than a
  licence. If one ended, read the listing again.
- Make `run_id` once for each decision of the person and send the same one on a retry.
- Send back `revision` as `shown_revision`. It shows whether the page was out of date.
- 202 means that a person decides next. Do not show it as a result or as a running job.
- `MARKET_LISTINGS` and the demo versions must not fill a gap when the service gives no answer.
- A new route for `OWNER_API_READERS` (`apps/web/src/lib/m8/capability-truth.ts:26`) is due when a page reads this.

## Check your own implementation

`connectors/cloudflare/evaluation/product/conformance.ts` checks a page and an API offline. It needs nothing but the two JSON
files beside it. Copy the three files into the product and call them in a test:

```ts
assert.deepEqual(checkPages(yourPages, vectors, examples), []);
assert.deepEqual(await checkRoutes(yourRoutes, examples), []);
```

- `checkPages` runs the cases of `conformance.json`: which documents to accept, when a run is offered, and which screens must
  not look alike.
- `checkRoutes` puts a marketplace behind your routes that answers whatever a case needs. It checks the tenant, foreign
  projects and snapshots, retries, caching, broken answers and that no statement of an appeal leaves the product.
- The Python contracts run the same cases, so both sides refuse the same documents.
- `connectors/cloudflare/tests/F/conformance.test.ts` shows how to connect them, and nine careless variants that it catches.

A pass says that these cases hold. It qualifies no version, and it did not run against the product's code: that is `not_run`.

## Examples

`connectors/cloudflare/evaluation/product/examples.json` has a document for each closed state. The code makes the file, and
a test fails if it differs. It holds no available version, because a mock cannot honestly give one.

## Not decided

- Who runs the service, where, and how the product authenticates to it. It must not be public without authentication.
- The value of `DataUse` for a supervised run.
- Prices and payment. No document here has a price.
- Approved thresholds. Without them every version keeps the reason `thresholds_not_approved`.
