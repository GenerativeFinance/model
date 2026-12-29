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

Three slot lists specify the claims reviewers must check for the exact engine version. They cover purpose, formulas,
inputs, units, timing, limitations, applicable scenarios, deterministic tools, dependencies and evidence requirements.

| Specialist | Engine version | Routed version | Product file evidence |
|---|---|---|---|
| GF-M38 startup runway | `runway-1.0.0` | `runway-1_0_0` | Incomplete, declaration lacks `gefi_quant/__init__.py`. [Slot list](../experiments/adaptation/gf-m38-slots.v1.json) · [Declaration](https://github.com/GenerativeFinance/gefi/blob/860957cc4dfe6597f7fe4d20c45cb365e927f9ab/platform/services/quant-engine/declarations/runway-1.0.0.json) |
| GF-M31 startup financial planning | `startup-1.0.0` | `startup-1_0_0` | Complete for this version. [Slot list](../experiments/adaptation/gf-m31-slots.v1.json) · [Declaration](https://github.com/GenerativeFinance/gefi/blob/860957cc4dfe6597f7fe4d20c45cb365e927f9ab/platform/services/quant-engine/declarations/startup-1.0.0.json) |
| GF-M32 VC-method valuation | `vc-valuation-1.0.0` | `vc-valuation-1_0_0` | Complete for this version. The catalogue records `1.1.0` separately. [Slot list](../experiments/adaptation/gf-m32-slots.v1.json) · [Declaration](https://github.com/GenerativeFinance/gefi/blob/860957cc4dfe6597f7fe4d20c45cb365e927f9ab/platform/services/quant-engine/declarations/vc-valuation-1.0.0.json) |

File evidence was checked at GeFi commit `860957cc4dfe6597f7fe4d20c45cb365e927f9ab`. It establishes provenance for
the listed deterministic calculation tools. Admitted research, calculation validation and real package review remain
pending. [Model evidence register](https://github.com/GenerativeFinance/gefi/blob/860957cc4dfe6597f7fe4d20c45cb365e927f9ab/platform/docs/financial/model-evidence-register.json) · [Producer routes](https://github.com/GenerativeFinance/gefi/blob/860957cc4dfe6597f7fe4d20c45cb365e927f9ab/platform/apps/api/src/valuation-producer.ts)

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

### Pinning dependency and vintage evidence

`knowledge.comparison` reads the draft `gefi-model compatibility` report. The verifier matches the model, engine version,
entry point, declaration, kernel and full import set against the independent product index for that commit. Missing or
inconsistent file evidence blocks use. To detect a change while a package is in memory, supply `Compiler` with a
`dependency_reader(model_id, engine_version, integration)` that reads the current verified evidence for the main tool
and every model named in its slots. Passing a `Dependencies` value directly gives the compiler a fixed comparison.
The store, grant and dependency readers must reflect current records for a revocation to take effect on reuse.

Where an evaluation has dated inputs and targets, use the same verified `PairDecision` for compilation and reuse.
`Pairing` checks observation identity across approved aliases, shared inputs and derivations. The decision pins the two
views, roles, cutoffs, purposes, rights, lineage and corrections. Claims learned after the input cutoff cannot fill a
bound package. The package retains the decision digest and checks the decision again when its evidence changes.

```python
vintage = Pairing(data).decide(access, input_view, target_view)
package = compiler.package(assembly, slots, access, purpose, vintage=vintage)
held = Held(compiler, package, assembly, slots, access, vintage=vintage)
problems = held.problems("evaluation")
```

A loaded source also has to match its imported revision and tenant. An unimported revision cannot use the older import's
permissions. A rights expiry, withdrawal, change to a dependency digest or correction to a bound view can retire the
held package on its next access. Operators must compile again from current evidence after restarting a process.

[`package-cases.v1.json`](../experiments/adaptation/package-cases.v1.json) contains synthetic complete and refused
packages and their specialist bindings. An incomplete package gives a binding with status `withdrawn`.

### Catalogue completeness

Use a product map and crosswalk built for the same commit from a read-only checkout. Set `GEFI_MODEL_STATE_DIR` to a
private directory outside any worktree. The commands print aggregates and keep per-definition rows in private state.

```bash
uv run gefi-model specialist-coverage --repo "$GEFI_REPO" --map "$PRODUCT_MAP" \
  --slots experiments/adaptation/gf-m38-slots.v1.json \
  --slots experiments/adaptation/gf-m31-slots.v1.json \
  --slots experiments/adaptation/gf-m32-slots.v1.json
uv run gefi-model specialist-versions --repo "$GEFI_REPO" --map "$PRODUCT_MAP" --crosswalk "$CROSSWALK"
```

The audited revision has 92 definitions and 192 declared engine records. It has 18 definitions with a routed version,
21 definitions without an engine declaration, 31 without admitted evidence and 89 without a slot list. Three definitions
have an exact-version slot list. There are zero review-ready or qualified packages. The historical research-ID map still
needs an approved register and owners to reconcile candidates with implemented definitions.
[Public coverage counts](../experiments/adaptation/specialist-coverage.json)

### Synthetic performance

`uv run python tests/knowledge/benchmark_package.py` compiles packages with 13 synthetic slots, repeats status
checks, then revokes one shared source. Baseline `ba8182486fbc04d1fcf0ba896c5049e3fc1bb476` and this change ran
sequentially on the same host. The benchmark uses a fixed synthetic dependency comparison and no live provider.

| Packages | Total cold compile, baseline → candidate | Median repeat check each, baseline → candidate | First check across set after withdrawal, baseline → candidate | Retired |
|---|---:|---:|---:|---:|
| 1 | 54.0 → 29.6 ms | 192 → 117 µs | 8.0 → 12.8 ms | 1/1 |
| 15 | 798.2 → 597.8 ms | 332 → 154 µs | 110.0 → 94.3 ms | 15/15 |
| 92 | 4,957.3 → 4,547.6 ms | 263 → 281 µs | 616.5 → 709.7 ms | 92/92 |

`uv run pytest -q -s tests/knowledge/test_pairing.py::test_the_work_grows_with_the_rows_and_not_with_their_product`
measured 0.183 s for 1,000 observations and 3.36 s for 10,000 observations per side, with 2,000 and 20,000 indexed
identity lookups respectively. These measurements exercise synthetic evidence on the shared Linux host.

To undo the package changes, revert the implementation. Packages remain process-local and require no storage migration.

When a model is chosen, this card must also state its intended use, languages, known failures, licence and data sources.
