# Walkthrough of one specialist

For [#116](https://github.com/GenerativeFinance/model/issues/116). One invented question, "How long is our runway?", goes
through the code of every session. No model answers and no product engine calculates. `integration: mock`

```bash
uv run pytest tests/integration/test_platform_trace.py tests/integration/test_peers.py
```

```bash
cd connectors/cloudflare && node --no-warnings --test tests/F/integration/walkthrough.test.ts
```

## What a complete run records

| Step | Real code | Evidence, all as digests | State |
|---|---|---|---|
| Identity | E, `knowledge/catalogue.py` | Register entry, specialist profile | held |
| Data rights | E, `knowledge/datasets.py` and `offer.py` | Revision of the rights, dated input view, its rows | held |
| Proposal | A, `routing/finance.py` | Question, route | held |
| Calculation | D, `evaluation/venture`, if it is in the tree. A double otherwise | Engine, input, output, receipt, known result, and the receipts of GF-M31 and GF-M32 | open: `engine_not_the_product` |
| Scientific status | F, `evaluation/scientific.py` | Case set, run, qualification receipt | open: `criteria_not_approved_by_owner`, five stages `not_run`, one `mock` |
| Standing | F, `evaluation/marketplace.py` | Revision, decision | open: 13 reasons, and nothing is listed |

The outcome is `simulated`. Two runs from fresh state give the same bytes. The rule router stands where a model would vote.

## What is refused

| Case | Stops at | Model and engine calls |
|---|---|---|
| Incomplete import closure of GF-M38 | Identity | 0 |
| Older version of the model, or an unknown model | Identity | 0 |
| Second tenant, another purpose, another time | Data rights | 0 |
| Principal without a grant | Proposal | 0 |
| A view that ends after the question | Data rights | 0 |
| One cent more in one month, although every receipt fits | Calculation | Not relevant |
| Rights withdrawn after the listing was shown | Data rights. The listing is empty, admission fails, and the earlier trace is unchanged | 0 more |
| A component that answers for another tenant, at each of the six steps | That step | Not relevant |

A later observation that arrives in two different versions changes neither the input view nor its digest. Given to the
connector in the place of an approval, a trace is refused and no effect is sent.

## From the shelf to the withdrawal

```bash
uv run pytest tests/integration/test_platform_lifecycle.py tests/integration/test_outcome_lineage.py
```

The same question then goes on: the marketplace shows the version with its open points, A's runtime answers about it with a
scripted model, D's release rehearsal starts and replaces a generation, a monitor asks again, and a changed input or a
withdrawn source ends the release or brings the older one back. The record is the same in three fresh runs and in two
processes with another hash seed.

| Case | What happens |
|---|---|
| Stale version, incomplete closure, other tenant, denied right, altered figure | No release starts |
| One kind of evidence is missing, for each kind | The release does not start, or does not go on |
| A stop at every write of the release journal | The next process goes on, and nothing happens twice |
| The shelf at any moment | Never offers the version, because the parts are mocks |
| A later outcome as the judge of the answer | Only with a lineage that a second person approved, and never the input itself. Skipped until session E's #141 is in the tree |

One link is missing between real parts: no document says which binding of A's runtime belongs to which profile of E's catalogue. So
the shelf answers `runtime_lacks_this_version`.

## Not run

| What | Why | Tracked in |
|---|---|---|
| The product's GF-M38, GF-M31 and GF-M32 | The product register states an incomplete import closure for GF-M38, and a gate needs a run of the product's own engine | [#34](https://github.com/GenerativeFinance/model/issues/34) |
| A real specialist model | No weights and no qualified machine | [#42](https://github.com/GenerativeFinance/model/issues/42) |
| Any Cloudflare account | None is permitted | [#48](https://github.com/GenerativeFinance/model/issues/48) |
| Scientific stages S0, S1, S3, S4 and S5 | They need approved criteria, blind cases and people | [#42](https://github.com/GenerativeFinance/model/issues/42) |
