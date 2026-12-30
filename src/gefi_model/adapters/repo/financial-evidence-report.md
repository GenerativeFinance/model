# Financial evidence and affected validation

## Per-version reconciliation · #256, #121 and #170

Read-only comparison of the product lock `a81d26931d59006789e1157a0260df00c39da205` and observed
GeFi main `b33af93f54c95eb91eff0b4eaa6e0db10d071dce`. The library reference is
`61d787a315a1883012273075efe56de12951be94`. All 92 definition IDs agree across the required catalogue sources.
The historical #121 comparison still reproduces 113 to 151 declared versions and 28 changed register rows.
The latest comparison finds 113 to 212 declared versions, 10 to 54 models with recorded API versions, and
83 changed register rows. It includes 99 version additions, 59 changed version fields and 44 route additions.
Its changes digest is `a042051226e8e55284ee03712c5e727b31775a3064ddd52f0020c3ff7abd4f03`.
[Locked register](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/docs/financial/model-evidence-register.json#L1-L32)
· [Observed register](https://github.com/GenerativeFinance/gefi/blob/b33af93f54c95eb91eff0b4eaa6e0db10d071dce/platform/docs/financial/model-evidence-register.json#L17-L37)

| Ownership count | Lock, reconstructed from exact records | Observed main, reconstructed from exact records |
|---|---:|---:|
| Assigned versions | 5 | 5 |
| Unassigned versions | 108 | 207 |
| Conflicting versions | 0 | 0 |
| Stale versions | 0 | 0 |
| Models with the same verified owner on every version | 3 | 2 |
| Models with at least one assigned version and no common owner on every version | 2 | 3 |

The lock's `ownersAssigned: 0` is a historical count of model-level statements. The sidecars at that commit
already support five **version** assignments. Observed main states all six per-version totals and each matches the
independent count. A sidecar must match the exact declaration bytes and raw version. The report retains the owner record
path and digest, marks the register claim `confirmed`, `differs` or `not_stated`, and distinguishes a missing
declaration (`unknown`) from an intact declaration without a named owner (`unassigned`). A stale companion takes
precedence over a current one. Conflicting current records give no owner. Missing published totals have
`agrees: null`. A contradictory total never changes a reconstructed assignment.
[Product ownership algorithm](https://github.com/GenerativeFinance/gefi/blob/b33af93f54c95eb91eff0b4eaa6e0db10d071dce/platform/ci/model-evidence-register.mts#L43-L74)

- **GF-M38.** `runway-1.0.0` has a matching companion and is the only declared version for the model. The exact
  declaration omits `gefi_quant/__init__.py`. All three compatibility positions deny combined replay for that same
  import-closure gap. The receipt-timing study has a verified protocol blob. Its reported outcome does not satisfy the
  missing import pin. [Declaration](https://github.com/GenerativeFinance/gefi/blob/b33af93f54c95eb91eff0b4eaa6e0db10d071dce/platform/services/quant-engine/declarations/runway-1.0.0.json#L7-L30)
  · [Accountability record](https://github.com/GenerativeFinance/gefi/blob/b33af93f54c95eb91eff0b4eaa6e0db10d071dce/platform/services/quant-engine/declarations/accountability/runway-1.0.0.json#L1-L12)
- **GF-M31 and GF-M32.** The routed declarations are unchanged by selection and the selected provenance chains are
  complete at the observed commit. Neither model is fully owned. In particular, `vc-valuation-1.1.0` is alongside
  the routed `vc-valuation-1_0_0` and has its own unassigned record. [GF-M31 and GF-M32](https://github.com/GenerativeFinance/gefi/blob/b33af93f54c95eb91eff0b4eaa6e0db10d071dce/platform/docs/financial/model-evidence-register.json#L2854-L3000)
- **Other gaps.** On observed main, the declared closure labels include 17 incomplete and eight not-pinned versions.
  Static import inspection shows that `carve-out-1.0.0` also omits `gefi_quant/__init__.py`. The
  `lp-treasury-1.0.0` declaration omits that initializer, `cash.py` and `reference_common.py`.
  [Carve-out declaration](https://github.com/GenerativeFinance/gefi/blob/b33af93f54c95eb91eff0b4eaa6e0db10d071dce/platform/services/quant-engine/declarations/carve-out-1.0.0.json#L7-L32)
  · [LP treasury declaration](https://github.com/GenerativeFinance/gefi/blob/b33af93f54c95eb91eff0b4eaa6e0db10d071dce/platform/services/quant-engine/declarations/lp-treasury-1.0.0.json#L7-L32)

The comparison verified 72 registered study protocol references from Git objects. Of 61 declarations marked as an
admitted version with experiment protocol evidence, 47 bind the stated experiment protocol to the exact declaration.
That binding checks the protocol bytes. A reported outcome remains a separate statement. All versions retain
`qualified: no_record`. JSON preserves individual source states and actual import digests. Normalized route aliases
that collide cannot establish availability. Changes in a study protocol file or a companion record appear even when
the published register bytes stay the same.

Reproduce with a local read-only mirror that contains the product Git objects.

```bash
revision=b33af93f54c95eb91eff0b4eaa6e0db10d071dce
library=61d787a315a1883012273075efe56de12951be94
report_dir="$(mktemp -d)"
uv run gefi-model register --repo "$product" --new "$revision" > "$report_dir/register-diff.json"
uv run gefi-model register --repo "$product" --old "$revision" > "$report_dir/observed-register.json"
uv run gefi-model compatibility --repo "$product" --at "library=$library" --at "observed=$revision" \
  > "$report_dir/compatibility.json"
uv run gefi-model compatibility --repo "$product" --at "observed=$revision" --propose-lock observed \
  > "$report_dir/lock-preview.json"
```

The compatibility command returns exit 1 for the replay denial. Repeating it with `--previous` pointing to its own
local report reproduced identical bytes. The local lock preview reports 113 changed paths. Its validation list is a
preview and does not attest execution. The tracked lock stays at its current commit. To roll back the reader, revert
its commit and regenerate reports from the same Git objects. Review must cover the product's exact imports, authority
and affected validation before any pin refresh.

The synthetic GF-M38 handoff carries `integration: mock` and freezes an assigned version with an incomplete
closure. Its canonical SHA-256 is `e5cb1d7c585bc70518e1c5532357612f35a6495595a1c4a9896d23d5f2b2a7a6`.
The original crosswalk format stays usable by existing consumers.
[Ownership fixture](../../../../tests/repo/data/register-ownership.mock.json)

### Register read benchmark

Five timed reads per case of product `b33af93f54c95eb91eff0b4eaa6e0db10d071dce` on shared Linux
workers. Cold creates a new Git reader. Warm reuses its commit and tree information and rechecks the register
evidence. The benchmark traces allocations in a separate run. The two revisions return different reports
because the new reader checks more sources and adds ownership reconciliation.

| Case | Base median / slowest | Candidate median / slowest | Base → candidate peak traced bytes |
|---|---:|---:|---:|
| Cold | 9.508 / 11.698 s | 2.356 / 2.607 s | 116,706,680 → 104,013,395 |
| Warm | 4.523 / 5.535 s | 3.217 / 3.486 s | 112,247,674 → 99,595,473 |

The base requested 1,070 Git blobs per scan and the candidate 1,133. Batching Git reads and retaining hashes
instead of evidence-only bytes reduce overhead. The benchmark uses local objects with the filesystem cache
in its normal operating state. These times measure retrieval and validation of repository records.

```bash
uv run python tests/repo/bench_register.py --repo "$product" --commit "$revision" --rounds 5
```

## Earlier reconciliation snapshot

The model base is `ba8182486fbc04d1fcf0ba896c5049e3fc1bb476` and the implementation is
`d6f33711c52f45b3a414ec2262c262c89c016a4d`. The table compares read-only Git objects at the product lock, the
library reference and observed GeFi main. The product pin stays at the lock.

| Product revision | Definitions | Declared versions | Definitions with routed API versions | Changed register rows vs lock |
|---|---:|---:|---:|---:|
| Lock `a81d26931d59006789e1157a0260df00c39da205` | 92 | 113 | 10 | 0 |
| Library `61d787a315a1883012273075efe56de12951be94` | 92 | 151 | 10 | 28 |
| Current `860957cc4dfe6597f7fe4d20c45cb365e927f9ab` | 92 | 192 | 18 | 71 |

Current product has 79 more declared versions than the lock, 26 ambiguous version records and five registered study
disagreement pairs. Both definition catalogues still agree on the identities. The current register omits the stated
owner total. Two assigned owners were counted from its rows. These totals describe repository records, with model and
study qualification left to their own evidence. [Current register](https://github.com/GenerativeFinance/gefi/blob/860957cc4dfe6597f7fe4d20c45cb365e927f9ab/platform/docs/financial/model-evidence-register.json#L1-L40)

## GF-M31, GF-M32 and GF-M38

| Component | Selected route on current main | Result from lock | Affected checks |
|---|---|---|---|
| GF-M31 | `startup-1_0_0` | Register metadata changed. The chosen kernel, import closure and protocol agree. | Register join |
| GF-M32 | `vc-valuation-1_0_0` | A later declaration was added beside the routed version. | Register join |
| GF-M38 | `runway-1_0_0` | Incomplete. The declaration pins the runway and cash kernels and omits the package initializer. Its receipt-timing study and protocol do not fill that gap. | Register join and import closure |

The compatibility command follows static imports through root and nested package initializers. A missing digest on the
producer or a named dependency blocks availability. When bytes change behind a producer tag, the report lists every
dependent version it can resolve and the validation to repeat. A changed registered-study record requests study review
even when its ID stays the same. Routes are read by exact identity, including when a later version exists.
[GF-M31 and GF-M32 routes](https://github.com/GenerativeFinance/gefi/blob/860957cc4dfe6597f7fe4d20c45cb365e927f9ab/platform/apps/api/src/valuation-producer.ts#L126-L139)
[GF-M38 declaration](https://github.com/GenerativeFinance/gefi/blob/860957cc4dfe6597f7fe4d20c45cb365e927f9ab/platform/services/quant-engine/declarations/runway-1.0.0.json#L7-L20)
[GF-M38 study](https://github.com/GenerativeFinance/gefi/blob/860957cc4dfe6597f7fe4d20c45cb365e927f9ab/platform/docs/financial/model-evidence-register.json#L2822-L2887)
[Import-closure exception](https://github.com/GenerativeFinance/gefi/blob/860957cc4dfe6597f7fe4d20c45cb365e927f9ab/platform/ci/import_closure_ratchet.py#L57)

All three positions deny replay of the chain. The lock preview examined 197 paths and found 113 different paths spanning
53 locked components. It lists 101 validation entries across 81 distinct product test files. Those preview entries state
`not_run`. Two historical compatibility and register tests ran through the model repository using the read-only product
objects. A pin refresh still needs product-owner resolution of GF-M38, review of the affected validation, and an
independently reviewed lock with current interfaces and provenance.

The clean three-position read took 10.80 s and read 961 distinct Git blobs, totaling 79,638,388 bytes. Reuse of that
trusted local receipt checked the commit objects and returned byte-identical JSON in 42.8 ms with zero blob reads. A
missing local commit is unavailable even if a cached position names it. The receipt digest is an integrity check for
local reuse. For any pin decision, regenerate directly from the product Git objects. The static closure does not resolve
arbitrary dynamic imports.

## Reproduce the compatibility and affected-validation output

```bash
evidence_dir="$(mktemp -d)"
product=/path/to/local/gefi
library=61d787a315a1883012273075efe56de12951be94
current=860957cc4dfe6597f7fe4d20c45cb365e927f9ab
uv run gefi-model register --repo "$product" --new "$library" > "$evidence_dir/library-register.json"
uv run gefi-model register --repo "$product" --new "$current" > "$evidence_dir/current-register.json"
uv run gefi-model compatibility --repo "$product" --at "library=$library" --at "current=$current" \
  > "$evidence_dir/compatibility.json"
uv run gefi-model compatibility --repo "$product" --at "current=$current" --propose-lock current \
  > "$evidence_dir/affected-validation.json"
```

The compatibility command exits 1 for the recorded replay denial. The preview writes no lock. Re-run the comparison
against the locked SHA to withdraw an observation. Rebuild any stale research brief from the currently admitted revision.
