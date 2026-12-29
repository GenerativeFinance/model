# Financial evidence and affected validation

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
