# TypeScript specialist

Issue #16. A read-only reviewer for the product's Next.js pages, Hono API, schemas, persistence and TypeScript
calculations. It reports findings with exact citations and proposes a regression test for each. It changes nothing.

**It is not qualified.** The rules found 8 of 26, and then 2 of 13, seeded defects in cases whose authors had not seen
them. Use a finding as a place to look. A quiet report means nothing.

## Who owns what

Read at `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`. Paths and proof text are in
[`ownership.py`](../src/gefi_model/profiles/typescript/ownership.py), and a test checks them against a real clone.

| Area | Decides | Does not prove |
|---|---|---|
| Tenant isolation (`packages/db` row-level security, `domain-access.ts`) | Which organization's rows a transaction sees | Role or project permission |
| Authorization (`authorization.ts`, `browser-sessions.ts`) | Verified person, current membership, central route allowlist | Ownership of one row |
| Billing (`billing*.ts`, `stripe-checkout.ts`) | Checkout, provider observations, settlement, entitlement | Anything a provider has not confirmed |
| Marketplace pages | Demo screens. Billing and payouts are held | Any charge, entitlement or permission |
| Web (`apps/web`) | Rendering, input handling, browser requests | Authorization |
| Control API (`apps/api`) | Routing, validation, use cases | Page wording |
| Schemas (`packages/schemas`) | Runtime validation and shared types | Stored state |
| Persistence (`packages/db`) | Tables, constraints, transactions | Permission to call a route |
| Calculation (`packages/calc`) | Deterministic calculations in minor units | Accounting truth |

## Use

```bash
uv run gefi-model ts-review platform/apps/api/src --clone /path/to/gefi
uv run gefi-model ts-cases --dir cases/ts/third-author
uv run gefi-model ts-cases --receipt
```

`ts-review` reads files at a commit with `git cat-file` and runs no product code. The output is
`gefi.model.typescript-review.v1`, which holds `gefi.model.finding.v1` documents: person, organization, resource,
expected rule, observed effect, layer, citation and regression plan. `not_checked` is never empty.

An optional model pass goes through the `InferenceBackend` port. A model's claim is dropped unless its quoted text is
in the lines it cites. A model cannot remove a rule's finding. This was tested only with a mock.

## Cases

Each case is a seeded file, a corrected twin and a test. The test fails with an assertion on the first and passes on
the second. CI runs all of them under Node. All code is synthetic.

| Set | Author | Seeded | Clean |
|---|---|---|---|
| `cases/ts` | The rules' author | 14 | 14 |
| `cases/ts/second-author` | A separate agent that saw neither the rules nor other cases | 26 | 28 |
| `cases/ts/third-author` | Another such agent | 13 | 18 |

`cases/ts/two-tenant/trace.test.mjs` follows two organizations through sign-in, a change of organization, a marketplace
read, a revoked entitlement and a retry. `browser.mjs` checks the refund page in Chromium at 1280 and 390 pixels:
enabling the disabled button by hand still gets a 403. The browser check was run by hand and is not in CI.

## Results

| Set | Rules | Found | False alarms | Quiet clean variants |
|---|---|---|---|---|
| First author | v1, tuned on this set | 14/14 | 0 | 14/14 |
| Second author, **blind** | v1, commit `fdc7572` | **8/26** | 20 | 21/28 |
| Second author, now exposed | v2 | 16/26 | 11 | 22/28 |
| Third author, **blind** | v2, commit `83d3260` | **2/13** | 7 | 14/18 |

Only the blind rows say anything about new code. A defect counts as found if the class and file are right and the line is
within two of the anchor. Both sets are now exposed: the next measurement needs new cases. Version 3 differs from
version 2 only in that every rule finding now has low confidence.

Blind scores by class. With one or two cases each, these show where rules fail, not a rate:

| Class | Second author, found | False alarms | Third author, found | False alarms |
|---|---|---|---|---|
| `binary_float_money` | 1/2 | 0 | 0/1 | 0 |
| `client_controlled_tenant` | 0/2 | 2 | 1/1 | 1 |
| `contract_mismatch` | 0/2 | 0 | 0/1 | 0 |
| `cross_tenant_access` | 1/2 | 2 | 0/1 | 0 |
| `display_status_as_settlement` | 0/2 | 4 | 1/1 | 0 |
| `duplicate_settlement` | 0/2 | 0 | 0/1 | 1 |
| `incomplete_entitlement_check` | 1/2 | 2 | 0/1 | 2 |
| `missing_server_authorization` | 2/2 | 3 | 0/1 | 3 |
| `stale_permission` | 1/2 | 4 | 0/1 | 0 |
| `ui_only_authorization` | 0/2 | 0 | 0/1 | 0 |
| `unchecked_transition` | 1/2 | 3 | 0/1 | 0 |
| `unordered_event` | 0/2 | 0 | 0/1 | 0 |
| `unstable_idempotency_key` | 1/2 | 0 | 0/1 | 0 |

The issue asks for every seeded cross-tenant disclosure and duplicate charge. The blind sets had 3 of the first and 3 of
the second, and the rules found 1 and 0. Text rules see one shape of a defect. The misses need values followed through
helpers, repositories and middleware, which needs either a type-aware analysis or an approved model.

### On the product

Version 2 read the 911 TypeScript files under `apps/api`, `apps/web`, `calc`, `db` and `schemas` and raised 14 findings.
The author read each one in context:

- 13 were false alarms. In most, the caller had already checked the state, or the arithmetic was a percentage.
- 1 is a question for the owner: `runRunwayCalculation` (`platform/packages/calc/src/index.ts:84`) projects cash in
  binary floating point and rounds it for display. The file calls itself an engine for product screens.
- No defect was confirmed.

This was not an independent review. It also relies on two facts the tool checks by text only: roles are checked centrally
in `authorization.ts`, and each handler gets a store that holds one organization.

## Not done

| Item | State |
|---|---|
| Qualification | `inconclusive`. No independent evaluator (#6) |
| Model review | Not run. No approved model (#10) |
| Type check and Vitest on product code | Not run. No qualified executor (#13) |
| Persisted behaviour: constraints, row-level security, concurrency | Not checked. No database was used |
| Human security review | Not done, and required |
