# Release dossier of GF-M38, disabled

For Session F and for the people who decide. The machine-readable dossier is
[`evidence/gf-m38-dossier.v1.json`](evidence/gf-m38-dossier.v1.json). It replays from the product at
`a81d26931d59006789e1157a0260df00c39da205`:

```bash
GEFI_MODEL_PRODUCT_REPO=/path/to/gefi uv run gefi-model eval studies dossier --at 2026-12-27T00:00:00Z
```

The command ends with 1, because the dossier is `disabled`. No input can change that. No code here can switch a
specialist on.

GF-M38 is deterministic code of the product. A language model that explains its answers would be a second subject with
its own receipts. None is named here.

| | Calculation | Explanation |
|---|---|---|
| Subject | GF-M38 `runway-1.0.0` of the product | A model revision with a prompt revision. None exists |
| Judged against | Hand values and two independent calculations | The receipt of the calculation and authorized sources |
| Replay | The command above | `uv run gefi-model eval explanation`, synthetic examples |
| Failures | 44 refused inputs, seeded faults | The list in [EXPLANATIONS.md](EXPLANATIONS.md) |
| When it fails | The specialist stays off | The engine's answer is shown alone |

## What it holds

| Part | Content |
|---|---|
| Identity | Product commit, declared version and protocol of GF-M31, GF-M32 and GF-M38, digest of each kernel file |
| Prerequisites | The ten of the release manifest. All are `unavailable`, each with who has to supply what |
| Sources | The product's register of evidence, kernels and release gates, by full commit |
| Calculation | The bound evidence, the composed company and a counterexample of one cent |
| Rejected cases | 44 inputs that GF-M38 has to refuse, each with its code. Faults put into the kernels were all seen |
| Unresolved | Everything open, by its origin |
| Monitoring | Four signals and seven rules to stop |
| Rollback | Seven steps, and the digest of a simulated rehearsal |

## What is right, and what that does not say

The amounts of GF-M31, GF-M32 and GF-M38 agree with two calculations that do not use the product's code, and with hand
values. AI agents wrote all of these, so they can share a wrong reading of a document. All companies are invented.

## What is missing

| Open | Who |
|---|---|
| The dependency declaration of GF-M38 is incomplete in the product's register | The owner of the product |
| Review of the expected values | A person who wrote none of them |
| Receipt of S0 to S5 on blinded cases, with approved thresholds | Session F and a custodian |
| Rights to every real record | Counsel |
| 20 release gates are `not_run` | The owner of the product |
| Three output fields of GF-M31 have no published meaning | The owner of the product. See [ADAPTERS.md](ADAPTERS.md) |
| Decision to approve, and decision to deploy | Two different people |
| Current signals, somebody on call, a rehearsal with the real release | Session E and an operator |

## Monitoring

`specialist.dossier.watch` compares what a monitor read with the dossier. Six rules are exact comparisons and need no
tuned limit. The seventh is the age of a signal. Its limit of one hour is proposed and not approved. What a monitor did
not read counts as a reason to stop.

## Rollback

There is no previous generation, so going back means that the specialist stays off. The product's standard calculations do
not depend on it. The rehearsal ran in the simulator only. It proves the steps, not a real rollback.

## When something changes

Another product commit, register, case or oracle gives another dossier. Make it again and do not edit it by hand. A test
with the product checkout compares the file with a fresh one. CI has no such checkout and checks only that the file is
whole and disabled.
