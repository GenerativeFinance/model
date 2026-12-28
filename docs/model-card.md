# Model card: adaptation decision

Issue [#26](https://github.com/GenerativeFinance/model/issues/26) · 2026-12-24 · Decision `84b1e081c9717038f8f270f4422bc4636ecdb8e7e82f9a0280dd334e3cc84cd5`

**No-go.** There is no adapted model, and there is no basis yet for proposing one. Nothing was trained, no weights were
acquired and no paid computation was run.

| Item | State |
|---|---|
| Base model, tokenizer, runtime | Not chosen. Issue #10 selects them |
| Training data | None. No lesson is admitted, and no source has a verified training right |
| Adapter or tuned weights | None |
| Evaluation | `not_run` |
| Calibration | `not_run` |
| Cost | `unavailable` |
| Rollback | Tested on synthetic routes only |

## What is missing

| Prerequisite | Finding |
|---|---|
| `no_real_evidence` | There are no results from real runs. |
| `untrained_arms_not_measured` | Not every untrained arm was measured. |
| `evaluation_not_independent` | No receipt from an independent evaluator. |
| `plan_not_registered` | No experiment plan was fixed in advance. |
| `untrained_results_missing` | No paired results compare the untrained arms. |
| `residuals_not_measured` | The remaining errors have not been explained. |
| `dataset_not_admitted` | There is no dataset in which every record is verified and cleared for training. |
| `splits_not_disjoint` | The splits are not shown to be separate. |
| `licence_not_cleared` | The model licence is not cleared for derivative weights. |
| `cost_unknown` | There is no cost estimate. |

**Next useful measurement:** Run the untrained arms on real tasks with a pinned local model and an independent evaluator.

The decision is in [`experiments/adaptation/no-go.json`](../experiments/adaptation/no-go.json) and its evidence in
[`current-evidence.json`](../experiments/adaptation/current-evidence.json). A test checks that the gate still gives the
same answer for this evidence. [adaptation.md](adaptation.md) explains the gate.

## Specialist definitions

The product defines 92 financial models. `gefi-model specialist-library` writes a private page for each, with what is open
at the top. These pages describe definitions. **None is a qualified financial model**, and none has decided source rights.
Counts are in [`specialist-library.json`](../experiments/adaptation/specialist-library.json), and
[data-policy.md](data-policy.md#specialist-library) explains the run.

### What a specialist may know

A knowledge package lists what one specialist must know, for one tenant and purpose. Each entry is called a slot. It names
the admitted claims that fill it, with their exact sources, rights and end, or the reason why it is empty. A package holds
no text. **It is always disabled.** `complete` only means that a person can review it.

The pilot is GF-M38, startup runway. Its 13 slots are in
[`gf-m38-slots.v1.json`](../experiments/adaptation/gf-m38-slots.v1.json): method, cash basis, what the runway figures mean,
units, timing, burn assumptions, inputs, missing inputs, how long values hold, limitations, the tool, the models it leans on
and counterexamples. **No real package exists.** No claim about GF-M38 is admitted, and the product's declaration of its
files is incomplete.

| Permission | Right that the source needs | Also needed |
|---|---|---|
| `retrieval` | storage, index, rag | |
| `display` | redistribution | |
| `evaluation` | storage, index, rag | A grant that names evaluation, because the product has no such right |
| `calculation` | commercial | A sound engine with all its files declared |
| `adaptation` | training | Never open here: `training_not_authorized` |

Each permission also needs proof that the tenant may use every source behind a claim. That is either the tenant's own
admitted data, or a `project-grant.v1` from a rights officer that fits the tenant, purpose, permission and time. That a
source has no owner proves nothing. This is stricter than the general library, which still lets every tenant use a source
that nobody loaded as data. Knowledge of another tenant reads `no_claim_available`, the same as knowledge that does not
exist.

To use a package more than once, keep it in `Held` and ask `problems(permission)` before every retrieval, explanation or
reuse:

```python
held = Held(compiler, package, assembly, slots, access)
held.problems("retrieval")  # []
research.revoke("claim:about-units", actor="reviewer", reason="withdrawn")
held.problems("display")  # ["package_changed"], and so for every permission from now on
```

It ends for good. A right that is granted again, a corrected engine or an older copy of a store needs a new package. A
new process has to compile again, because it cannot know what an earlier one saw.

What is known about the engine's files comes from session C's `gefi-model compatibility` (issue #170, still a draft
format). `knowledge/comparison.py` reads its output:

```python
known = dependencies(read_comparison(raw), library, "GF-M38", "runway-1.0.0", assembly.integration)
```

`complete` needs C's verdict and, for every file, the digest that the declaration states. Another commit, version or model
gives `unavailable`, and so does an invented comparison for a real package. The evidence digest covers the whole entry, so
a changed import changes it. At product commit `1d9fd970`, GF-M31 and GF-M32 are `complete` and **GF-M38 is `incomplete`**:
its declaration does not state `gefi_quant/__init__.py`.

[`package-cases.v1.json`](../experiments/adaptation/package-cases.v1.json) has an invented complete package and a refused
one, each with the binding for session A's format. An incomplete package gives a binding with the status `withdrawn`.

For the whole catalogue, this command says what is missing. It writes the rows to the private state directory and prints
counts:

```bash
uv run gefi-model specialist-coverage --map models.json --slots experiments/adaptation/gf-m38-slots.v1.json
```

At product commit `1d9fd970` it found 92 definitions and none ready for review: 91 have no list of slots, 31 no admitted
evidence and 21 no engine. The counts are in
[`specialist-coverage.json`](../experiments/adaptation/specialist-coverage.json).

Measured on 2026-12-28 with invented records and 13 claims in each package: compiling takes 59 ms for each package, so
5.4 s for 92. Asking a kept package again takes 0.4 ms, and compiles it again only after something was written.

To undo it, revert the change. A package is never stored, so no data has to be changed back.

When a model is chosen, this card must also state its intended use, languages, known failures, licence and data sources.
