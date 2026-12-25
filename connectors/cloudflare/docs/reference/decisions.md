# Five decisions that stay apart

An agent that uses tools well has shown nothing about finance. So there are five decisions, and none stands in for another.
The code is `evaluation/decisions.py` and `evaluation/scientific.py`. It uses the contracts that the repository already has.

| Decision | Question | Document | Kind of subject, suite | Owner of the suite |
| --- | --- | --- | --- | --- |
| Engineering | Does the agent repair code within its limits? L0 to L5 | `gefi.model.qualification-receipt.v1` | `model` or `workflow`, `gefi.engineering.` | [#6](https://github.com/GenerativeFinance/model/issues/6) |
| Connector | Does the connector stay inside its scope? Gates of [#48](https://github.com/GenerativeFinance/model/issues/48) | the same contract, made by `connector_receipt` from `report.ts` | `tool`, `gefi.connector.` | [#82](https://github.com/GenerativeFinance/model/issues/82) |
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
a number block with `criterion_not_set`, and all of them block with `criteria_not_approved_by_owner` until a person decides.

- A run is bound to its model, plan, data, environment, judge, cases and results. The order of the cases makes no difference.
- Cases without an answer stay in the denominator. No cases means no rate.
- The interval counts families of cases, not cases. The families, the abstentions and the unavailable cases are shown.
- `split_problems` compares cases, families, lineage and dates of the development set and the held-out set.
- `paired` compares a candidate with the baseline only for the same cases, budget, data, judge and environment.
- `replay` judges the raw outputs again, forwards and backwards, by somebody else.
- After a withdrawal all six stages run again as a new generation, with a new holdout.

## Custody of holdouts

This repository is public. It never holds a held-out question, label or answer. A run names the holdout by its digest. The
custodian, who is neither the writer nor the evaluator, keeps the set and a book of its uses. A set that was opened once is
used up. All cases in the tests are invented, and no test result is evidence about a model.

## Example

From the root of the repository:

```bash
uv run python -B connectors/cloudflare/tests/F/decisions_test.py
```

## Open

- Owners: numbers for S0, S1, S4 and S5, and the decision about S3.
- Session 1: whether `execution_receipt_digest` may name a qualification receipt, or a new field is better.
- Nobody has run S0 to S5 for a model. There is no custodian and no independent judge yet.

To withdraw a receipt, pass its digest, or the digest of its data, model or holdout, in `withdrawn`.
