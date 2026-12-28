# TypeScript specialist

Issue #16. A read-only reviewer for the product's Next.js pages, Hono API, schemas, persistence and TypeScript
calculations. It reports findings with exact citations and proposes a regression test for each. It changes nothing.

**It is not qualified.** It reads code in two ways, and both were scored on cases whose author had not seen them:

| | Question | Blind score |
|---|---|---|
| `ts-review` | Does this file look defective? | 3 of 26 seeded defects, 6 false alarms |
| `ts-change` | Which checks does this change take away or weaken? | 14 of 26 at the line, 17 of 26 within ten lines |

Use `ts-change` when you review a pull request. Use a finding as a place to look. A quiet report means nothing: a new
handler that never had a check is outside what `ts-change` can see.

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
uv run gefi-model ts-change BASE_SHA HEAD_SHA --clone /path/to/gefi
uv run gefi-model ts-cases --changes --dir cases/ts/third-author
uv run gefi-model ts-cases --dir cases/ts/third-author
uv run gefi-model ts-cases --receipt
```

`ts-review` reads files at a commit with `git cat-file` and runs no product code. The output is
`gefi.model.typescript-review.v1`, which holds `gefi.model.finding.v1` documents: person, organization, resource,
expected rule, observed effect, layer, citation and regression plan. `not_checked` is never empty.

`review` can also ask a model about single files. The pipeline below replaces that for changes.

## Review with models

`ts-change` finds what a change takes away. It cannot see that new code lacks a check, or that a check elsewhere makes up
for one. A model may. `profiles/typescript/assisted.py` is the pipeline for that. **No real model has been through it.**

```
change -> context -> proposals -> citation check -> replay on both versions -> challenge -> report
```

| Step | What it does | What it does not trust |
|---|---|---|
| Context | Old and new code of each changed function or handler, removed checks, rule leads, guards that sibling handlers call, callers, callees and tests from the repository index (#9) | What did not fit is listed as omitted |
| Proposal | One model names a class, exact lines, a quote, an effect and a Node test | Its prose. The wrong shape, an unknown class or a wrong quote is dropped and listed |
| Replay | The test runs in the pilot's sandbox on both versions, and once more if they differ. A second result that is not the same counts as `not_run` | The test. It may import only the reviewed code and `node:assert`. The sandbox is not a qualified executor |
| Challenge | A second model tries to refute the claim. It does not see the proposer's reasons | The same weights under another name do not count as independent. Neither do real models whose weights have no digest |
| Report | `gefi.model.assisted-review.v1`. Refuted claims and the deterministic notes stay in it | Nothing in it approves a change |

A claim is `reproduced` if its test passes on the old code and fails on the new with an assertion. That shows that the
versions differ, not that the test asks for the right thing. So a model's finding never gets more than medium confidence.

```bash
uv run gefi-model ts-context BASE_SHA HEAD_SHA --clone /path/to/gefi --index INDEXED_SHA
```

This prints what a model would be shown, and the size and digest of each prompt. It sends nothing.

`recheck(report, base, head, relations=…, replay=…)` checks a stored report without a model. It compares the versions, the
context, the notes and the cited files, and runs every test again. It lists what came out differently. An empty list says that the
report can be repeated, not that a claim is right.

### To measure a real model

`assisted_evaluate.py` runs each case twice: the change that brings the defect in, and the change that takes it out.

1. A person approves the weights and what they may read: a runtime profile, a clearance and an `InferenceSession` (#10).
2. Someone who has not worked on the pipeline writes new cases. All cases here are exposed.
3. That person fills in a `gefi.model.review-evaluation-plan.v1`: cases by digest, both models, budget, author, evaluator,
   approver and end. Do this before the run. Other cases or other weights are refused.
4. `evaluate_assisted(plan, cases, Reviewers(LocalInference(...), LocalInference(...)), ...)` returns a
   `gefi.model.review-evaluation.v1`. It always lists why it qualifies nothing by itself.
5. The S-gates and an independent person decide (#6, #42).

Scripted agents tested the pipeline. One that knows the answers names the 79 seeded defects of all four sets. The replay
reproduced 78 of them, and none on the corrected twins. In the 79th the case's own test is not in the form that a proposed
test may have. This says that context, citations, replay and scoring work. It says nothing about a model.

## Cases

Each case is a seeded file, a corrected twin and a test. The test fails with an assertion on the first and passes on
the second. CI runs all of them under Node. All code is synthetic.

| Set | Author | Seeded | Clean |
|---|---|---|---|
| `cases/ts` | The rules' author | 14 | 14 |
| `cases/ts/second-author` | A separate agent that saw neither the rules nor other cases | 26 | 28 |
| `cases/ts/third-author` | Another such agent | 13 | 18 |
| `cases/ts/fourth-author` | Another such agent, asked for D1, Workers, queues and route tables | 26 | 32 |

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
| First, second and third author, exposed | v4 | 53/53 | 0 | 60/60 |
| Fourth author, **blind** | v4, commit `94980c6` | **3/26** | 6 | 28/32 |

Only the blind rows say anything about new code. A defect counts as found if the class and file are right and the line is
within two of the anchor. All sets are now exposed: the next measurement needs new cases.

Version 4 follows calls, declared types and sibling handlers. It was tuned until it found every exposed defect, and then
found 3 of 26 in new ones. More rules of this kind will not fix that: each names one shape of a defect, and a new author
uses another. Do not extend them to raise a score.

### Changes

`ts-change` compares two versions of the changed files. It lists comparisons, guard calls, SQL conditions and scope
fields that the new version lacks, exact amounts that became inexact, keys that changed and fields that a client can now
set. A check that moved to another changed file is not listed. Each case here changes the corrected twin into the
defective file.

| Set | Commit | At the line | Within ten lines | Notes | Notes when the defect is taken out again |
|---|---|---|---|---|---|
| Fourth author, **blind** | `8fc96e7` | **14/26** | **17/26** | 22 | 14 |
| First author, exposed | later | 14/14 | 14/14 | 19 | 3 |
| Second author, exposed | later | 23/26 | 25/26 | 28 | 12 |
| Third author, exposed | later | 12/13 | 13/13 | 14 | 6 |
| Fourth author, exposed | later | 21/26 | 25/26 | 32 | 15 |

The set, the tolerances and the commit were fixed before scoring. The author of the reader knew the names of the cases
and the rules' score on them, but had read none. Most of the misses were conditions inside SQL text, which the reader
skipped then and reads now. It does not name the defect class, so these numbers do not compare one to one with the rules'.

On the last 170 changes to the product's API and packages it gave a median of 1 note and no note on 71 of them. One in
ten gave 6 or more. Nobody has judged those notes.

### Blind scores of the rules by class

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

On the fourth set the rules found one each of `binary_float_money`, `client_controlled_tenant` and
`unstable_idempotency_key`, and none of the other ten classes.

### On the product

Version 4 read 980 files in 30 seconds and raised 14 findings, which nobody has judged one by one. One is a question for
the owner: `authorized-cash-review.tsx:339` makes a new idempotency key for each click, so a repeat after a lost answer
is a new request to the server.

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
| Model review | Pipeline and evaluation are ready. Not run: no approved model (#10) and no unseen cases |
| Type check and Vitest on product code | Not run. No qualified executor (#13) |
| Persisted behaviour: constraints, row-level security, concurrency | Not checked. No database was used |
| Human security review | Not done, and required |
