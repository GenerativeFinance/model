# Criteria, custody and review of a specialist

For the owner, the custodian and the reviewer of a financial specialist
([#42](https://github.com/GenerativeFinance/model/issues/42)). These are three people, or at least nobody who took part
in the specialist. Nothing here has been filled in by a person yet. The code invents no threshold and holds no question.

## The owner sets the criteria

Write one `gefi.model.scientific-criteria.v1` document for one model digest and one claim, such as "months of runway".

| Field | Rule |
| --- | --- |
| `stages` | One entry per stage, with `good` of `of`, the least number of cases and families, the digest of the frozen cases, and the controls that have to run. S2 accepts only all cases |
| `custodian` | The person who keeps the held-out cases. It cannot be the person who decides |
| `decided_by`, `decision` | A person, and where the decision is recorded |
| `expires_at` | A receipt cannot outlive it |

```bash
uv run gefi-model science criteria criteria.json
```

It lists the stages without a number. Each of them blocks with `criterion_not_set`. The 90% of #42 for S3 is a proposal: it
counts only once an owner writes it down.

## The custodian keeps the cases

1. Keep the cases, labels and answers outside of every repository. This one is public.
2. Make the name of the set with `commitment(cases, secret)`. Keep the secret. A plain digest of a short set can be guessed.
3. Write an entry for each step: `registered`, `released` to one evaluator for one model, plan and generation, then `scored`
   with the digest of the run. Each entry holds the digest of the one before.
4. If anybody else saw a case, write `exposed`. The set is then lost for every run, also for past ones.

```bash
uv run gefi-model science custody book.json
```

A set is released once. A second run on it is refused with `holdout_reused`, whatever its result is.

A chain shows a change only to somebody who knows its last digest. So give that digest (`head`) to the reviewer directly.

## The evaluator

`specialist_receipt` in `evaluation/scientific.py` brings the six stages together. These block, each with its own code:
mock parts, an exposed case, the owner as evaluator, another claim, missing controls or dependencies, other cases than the
frozen ones, a dataset whose rights nobody asked about, and a run that nobody replayed.

After a withdrawal, `after_withdrawal` names the next generation. All six stages run again, on a new held-out set.

## The reviewer

`review_package` puts everything into one `gefi.model.scientific-review-package.v1` document:

- the counts, intervals and opaque names of failed cases for each stage, next to what the owner asked for,
- the digests of the receipt, the criteria and the custodian's book,
- `not_checked`, which names what did not run,
- `may_not_review`, which names everybody who had a part, and
- `to_check`, the steps that a package cannot do for you.

Its `decision` is always `open`. Write a `gefi.model.review-receipt.v1` for exactly the digest in `receipt`. After an approval
an owner may decide about a release, which is another decision ([decisions.md](decisions.md)).
