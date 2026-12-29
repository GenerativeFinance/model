# Typed answers

Rule `gefi.model.typed-answers.v1`, in `src/gefi_model/evaluation/answers.py`. Issue
[#186](https://github.com/GenerativeFinance/model/issues/186). No person has accepted this rule yet.

## Why

The first version compared Python values. There `True == 1`, also inside lists and objects, so the answer `true` was
scored as right where `1` was expected. Text, amounts and abstentions had no type at all.

## A question and its answer

A question states its `form`. An answer states its own `type`. Both are JSON without floats.

| Type | The form also states | The answer holds |
|---|---|---|
| `integer`, `boolean`, `text`, `date`, `json` | nothing | `value` |
| `choice` | `of`: every allowed value | `value` |
| `decimal` | `equal`: `exact` or `value` | `value`, as text such as `"0.125"` |
| `amount` | `currency`, `minor_digits`, `period` | `minor` as text, and its own `currency`, `minor_digits`, `period` |
| `abstain` | cannot be a form | nothing |

`period` is `{"start", "end_exclusive"}` for a flow, `{"as_of"}` for a balance, or `null` where the question names none.
The subject has to state currency, scale and period itself. An amount that leaves one out is malformed.

## When two answers are the same

Their canonical bytes are the same. The order of keys does not matter, the order of a list does. `"1.50"` is not
`"1.5"`, unless the form says `"equal": "value"`. That is the only case in which two spellings count as one value.
Nothing is converted.

## How a task ends

Each task ends in exactly one outcome, and every task stays in the count.

| Outcome | Meaning | Shown for a protected set as |
|---|---|---|
| `right` | the same answer | `right` |
| `wrong_value`, `wrong_currency`, `wrong_scale`, `wrong_period` | right type, another content | `wrong` |
| `wrong_type`, `malformed` | another type, a float, a missing field | `invalid_type` |
| `missing` | no answer | `missing` |
| `abstained_rightly`, `abstained_wrongly` | the subject abstained | the same names |
| `answered_the_undecidable` | an answer where none can be given | the same name |

`right` and `abstained_rightly` are accepted. A protected result shows only these totals. It names no task.

The public plan fixes any abstention expectation that it declares. A custodian can fill the omitted
protected slots. Verification checks the private expectations against the keyed commitment made at
registration. A change to a rubric requires a fresh registration and replay.

## Records of the first version

`sealed-set.v1`, `bound-answers.v1` and `blinded-result.v1` are legacy. `custody.standing` names them, and the tools
refuse them with `custody_record_legacy`. They keep their digests, and nobody may read them as if they followed this
rule. An old score needs a new sealing and a new scoring. That is a manual step, because an old answer does not say its
type. No protected set was ever sealed with the first version. The old practice file is in the history at
`854f4a01102e62d88172525cbeb1cb688af1bf2f`.

To go back, revert the commit. Sets sealed under this rule then have to be sealed again.

## Other comparisons with the same defect

| Where | What was accepted | Now |
|---|---|---|
| `receipts.verify` | a receipt whose count of missing tasks was `false` instead of 0 | `score_mismatch` |
| `scoring.score` | an expected abstention of `0` or `"no"` | `abstention_expectation_type` |
| `schema.errors` | `[true]` for a constant `[1]` | refused |
| `derivation/portfolio.py` | a repeated `minorDigits` of `true` for 1 | `echo_minorDigits` |
| `dossier.watch` | `false` differences read as 0 | the rule to stop holds |

Units in `capability.py`, forecast scenarios, venture links and the release rehearsal use the same strict comparison now.
No recorded result changed. An `eval-receipt.v1` keeps its meaning: its counts were always checked by the schema of the
outcomes, and only the comparison with a stored score was loose. `canonical_bytes` always kept the types apart.

The certificate in `derivation/portfolio.py` is part of the evidence behind the GF-M38 dossier. The dossier was therefore
built again. Its amounts and states are the same, and three digests changed. The former file has the digest
`7a429c3ade444c9aacd63535999e81d59875b6c6c413d8f5102528642fb9394d` and is in the history.
