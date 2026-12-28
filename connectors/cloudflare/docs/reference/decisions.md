# Five decisions that stay apart

An agent that uses tools well has shown nothing about finance. So there are five decisions, and none stands in for another.
The code is `evaluation/decisions.py` and `evaluation/scientific.py`. It uses the contracts that the repository already has.

| Decision | Question | Document | Kind of subject, suite | Owner of the suite |
| --- | --- | --- | --- | --- |
| Engineering | Does the agent repair code within its limits? L0 to L5 | `gefi.model.qualification-receipt.v1` | `model` or `workflow`, `gefi.engineering.` | [#6](https://github.com/GenerativeFinance/model/issues/6) |
| Connector | Does the connector stay inside its scope? [Phases](phases.md) of [#48](https://github.com/GenerativeFinance/model/issues/48) | the same contract, made by `connector_receipt` from `report.ts` | `tool`, `gefi.connector.` | [#82](https://github.com/GenerativeFinance/model/issues/82) |
| Specialist | Are its financial answers right? S0 to S5 | the same contract, made by `specialist_receipt` | `specialist`, `gefi.specialist.` | [#42](https://github.com/GenerativeFinance/model/issues/42) |
| Independent review | Does a person who took no part accept exactly this receipt? | `gefi.model.review-receipt.v1`, whose `execution_receipt_digest` is the digest of the receipt | | a person |
| Release | May an owner decide now? | `eligibility` | all of the above, each for the exact digest that would go out | a person |

- `eligibility` says `not_eligible` or `ready_for_owner`. `approved` is always `false`, because the approval happens elsewhere.
- `may_claim_finance` is true only with a qualified specialist. A release without one has to say so in `without`.
- A receipt whose suite and subject belong to different areas is refused. So are two receipts for one subject.
- Missing, expired, withdrawn, unreviewed and mock each have their own reason. None of them counts as a pass.

## S0 to S5

| Stage | Checks | Share of good cases |
| --- | --- | --- |
| S0 | profile | **not set** |
| S1 | retrieval | **not set** |
| S2 | deterministic tools: every money and invariant check, no unauthorized tool | all |
| S3 | blinded competence, no critical violation | 90%, a proposal of #42 |
| S4 | composition | **not set** |
| S5 | change control | **not set** |

Issue 42 is the only text about S0 to S5 that this session could read. Its three Drive sources need a login. The stages without
a number block with `criterion_not_set`, and all of them block with `criteria_not_approved_by_owner` until
a person decides, as [scientific-review.md](scientific-review.md) describes.

- A run is bound to its model, plan, data, environment, judge, cases and results. The order of the cases makes no difference.
- Cases without an answer stay in the denominator. No cases means no rate.
- The interval counts families of cases, not cases. The families, the abstentions and the unavailable cases are shown.
- `split_problems` compares cases, families, lineage and dates of the development set and the held-out set.
- `paired` compares a candidate with the baseline only for the same cases, budget, data, judge and environment.
- `replay` judges the raw outputs again, forwards and backwards, by somebody else.
- `stability` compares repeated judgements of the same outputs. It names the cases that changed, the range of the rate and how
  many good cases the decision could lose. One judgement alone is `judged_once`.
- After a withdrawal all six stages run again as a new generation, with a new holdout.

## What a marketplace may show

`evaluation/marketplace.py` answers one question for [#43](https://github.com/GenerativeFinance/model/issues/43): may this
tenant use this version for this purpose now? It is a read model. It approves nothing and starts nothing.

| Input | Owner | Without it |
| --- | --- | --- |
| Identity, engine and dataset rights | the catalogue of [#35](https://github.com/GenerativeFinance/model/issues/35), as an object with `problems`, `revision` and `changes`. `gefi_model.knowledge.offer.Offer` has this shape | `catalogue_unavailable` |
| Licence of a tenant for one version and one purpose | the product | the version cannot be told apart from one that does not exist |
| Receipts and reviews | the evaluators and reviewers of the table above | `specialist_missing_...`, `independent_review_open` |
| Approval of thresholds, by the digest of the suite | a person without a part in the version | `thresholds_not_approved` |
| Approval of the release, by its digest | a person without a part in the version | `release_not_authorized` |
| Withdrawn digests and exposed suites | whoever learns of it | |

- `standing` gives the five decisions side by side, with every open point. A specialist that is not named blocks: good tool
  use is no financial validity.
- `discover` lists eligible versions only. It keeps an answer until the snapshot, the catalogue's revision or the next date
  in either changes. It reads that revision before every answer, so nobody has to publish a revoked right.
- An answer counts only if the revision was the same before and after. It tries three times and then offers nothing. A
  catalogue that cannot be read gives `catalogue_unavailable`.
- `admit` decides again at the start of a run. An older revision of the screen is refused with `conflict`. The same run ID
  of a tenant gives the same record, so a retry is one run. `may_begin` is true in the first answer only, also when several
  programs share one `RunBook` file. If that answer got lost, nothing began: ask again with a new ID. A repeated answer lists
  what speaks against the run now, such as a withdrawal or `release_changed`. Without a file the book lives in memory.
- `history` returns past runs with their own labels. A later withdrawal stands beside them. A changed record is refused.
- `compare` needs two eligible versions, the same suite and as many cases. Otherwise it says what is missing. The same
  receipt handed in twice counts once. Two different receipts for one version make it ineligible.

A screen that is refused with `conflict` looks again and uses the revision that it finds:

```python
(seen,) = shop.discover(tenant, purpose, now())
admission = shop.admit(tenant, key, purpose, now(), shown=seen.revision, run_id=run_id)
if admission.may_begin:
    ...  # a person still decides about the run
```

Today the shelf is empty. There is no receipt, no approved threshold and no licence, and the code invents none. With 400
invented versions a first lookup takes about 0.2 seconds here, and a kept answer less than 0.01 milliseconds.

## Custody of holdouts

This repository is public. It never holds a held-out question, label or answer. A run names the holdout by its digest. The
custodian, who is neither the writer nor the evaluator, keeps the set and a book of its uses. A set that was opened once is
used up. All cases in the tests are invented, and no test result is evidence about a model.

## Example

From the root of the repository:

```bash
uv run python -B connectors/cloudflare/tests/F/decisions_test.py
uv run python -B connectors/cloudflare/tests/F/marketplace_test.py
```

## Open

- Owners: numbers for S0, S1, S4 and S5, and the decision about S3.
- Session 1: whether `execution_receipt_digest` may name a qualification receipt, or a new field is better.
- Product: canonical readers for licences, tenants and appeals, and the Hono and Next.js consumers.
- Nobody has run S0 to S5 for a model. There is no custodian and no independent judge yet.

To withdraw a receipt, pass its digest, or the digest of its data, model or holdout, in `withdrawn`.
