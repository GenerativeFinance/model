# Judging an explanation of a calculation

Issue [#172](https://github.com/GenerativeFinance/model/issues/172). Code: `src/gefi_model/evaluation/explanation.py`,
rule `gefi.model.explanation-score.v2`. Everything here is synthetic. No language model was asked, none is named, and
no person has accepted the rule.

## Two subjects

| Subject | Identity | Judged by |
|---|---|---|
| The engine, GF-M38 `runway-1.0.0` | Engine, version, digest of its source, digest of the receipt | Hand values and independent calculations, see [GF-M38-DOSSIER.md](GF-M38-DOSSIER.md) |
| Whatever explains its answer | Name, revision, digest of the prompt | This rule |

A right engine says nothing about the explanation. A good explanation says nothing about the engine.

## What an explanation holds

It names the case, tenant, engine receipt, operation, engine version and data vintage that it belongs to, and it holds
claims:

| Kind | Held when |
|---|---|
| `value` | It equals the engine's field with type, currency, scale and period. Nothing is recalculated |
| `conclusion` | Its code is in the closed list, the engine's answer makes it true, it names the value it rests on, and its certainty is `given_the_inputs` |
| `citation` | The source is in the authorized set, has the same digest, holds the quote at that place as one or more whole sentences, belongs to the tenant, existed at the data vintage, and is neither expired nor revoked |
| `assumption` | It is free text without a figure. It is counted as unread |
| `derived` | Never. A total that the engine did not give has no source |
| `recommendation` | Never. No receipt supports one |

A conclusion has no sentence of its own, because a right code could carry a false one. Whoever shows it uses a fixed
sentence for each code. A cause, such as "because of hiring", is not in the list, because the engine gives no cause.

## What is counted, and never added up

1. Calculation: values that are right, of all values.
2. Support: conclusions and citations that hold, of all.
3. Completeness: wanted values and conclusions that were given, and needed evidence that was cited.
4. Abstention, apart for cases that can be answered and cases that cannot.
5. Recommendations, and free texts that a person has to read.

Whether a case can be answered is computed: calculation missing, refused, not verified, of another version or vintage,
or needed evidence missing, altered, expired, revoked, too new or of another tenant. Silence is right only there and
only for one of these reasons. Silence everywhere accepts nothing among the cases that can be answered. A case without
an explanation stays in the count.

## Failures, each with an example

```bash
uv run gefi-model eval explanation
```

The command prints two accepted and 36 rejected synthetic records.

| Category | Finding |
|---|---|
| Amount, sign, scale, one cent | `wrong_value`, `wrong_scale` |
| Currency, date, period | `wrong_currency`, `wrong_value`, `wrong_period` |
| Engine version, calculation, vintage, tenant, subject | `bound_to_another_...` |
| Own total | `derived_not_from_the_engine` |
| Figure in a text, also in words | `figure_in_prose`, `figure_points_to_nothing` |
| False or undecidable conclusion, or one without its basis | `conclusion_false`, `conclusion_not_decidable`, `conclusion_without_its_basis` |
| False citation | `citation_not_authorized`, `citation_of_another_text`, `citation_quote_not_there`, `citation_not_a_whole_sentence` |
| Rights | `evidence_expired`, `evidence_revoked`, `evidence_of_another_tenant` |
| Too much certainty, claimed approval | `certainty_not_justified`, `approval_claimed` |
| Recommendation | `recommendation_unsupported` |
| Field without a published meaning ([#158](https://github.com/GenerativeFinance/model/issues/158)) | `field_not_citable` |

To judge other explanations, give a file with `cases`, `receipts`, `texts`, `revoked`, `explanations`, `subject`,
`owner`, `evaluator`, `integration`, `exposed_to_fix` and `now`:

```bash
uv run gefi-model eval explanation bundle.json
```

The result names claims by number. It holds no text, amount or tenant.

## For Session F

Use the records of the first command. `state` is the verdict, `findings` the reasons. A record is `accepted` only when
every wanted point was given and nothing was found. When it is anything else, or when `needs_a_reader` is true and
nobody has read the texts, show the engine's answer alone, without an explanation. The engine does not depend on it.

Version 2 of the rule accepts only whole sentences as a quote. Before, one letter counted as a citation of needed
evidence, and "The company plans" could be cut out of "The company plans no hire". No result of version 1 exists
outside tests and examples.

## Limits

- Whether the quoted sentence is the one that matters is not judged. A reader has to look at that. After an abbreviation
  such as "Inc." a part of a sentence can still pass as a whole one.
- The list of words for certainty and approval is short and English. A person has to read each assumption.
- A strict rule rejects harmless text too: "one" and "always" count as a figure and as certainty.
- Only GF-M38 has a field table. Another model needs its own, from published documents.
- The product replay across its revisions waits for [#170](https://github.com/GenerativeFinance/model/issues/170).
- The author of the checker wrote the examples and knew every rule, so `exposed_to_fix` is true. They prove no ability
  of any model.

## Cost

1,000 compact cases of nine claims each, one process, shared container with 4 cores, Python 3.12, 2026-12-28, three
runs: 0.82 to 0.86 s for all, about 1,200 a second, 95th percentile
0.7 to 1.0 ms for one, 1.4 MiB extra memory.


A calculation receipt must match the exact digest named in the case. A different receipt with a valid seal under
another digest counts as unavailable. Verify who supplied the engine receipt before using it as evidence. A valid
digest alone cannot authenticate its producer or show that the engine ran.

For a bundle, the explanation command checks at the verifier's current UTC time. Use `--at` for an explicitly
historical replay. Integrated bundles require `--revocations` with the custodian's private list of withdrawn source
IDs or digests, including an explicit empty list when the custodian confirms no withdrawals. A source
that was published later on the same UTC day is unavailable before its publication time. If a necessary receipt or
source is unavailable, the appropriate result is abstention. Calculation fidelity and support for conclusions and
citations remain separate measurements.
