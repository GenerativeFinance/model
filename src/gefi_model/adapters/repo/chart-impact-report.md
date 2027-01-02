# Financial catalogue and chart impact

This audit compared GeFi main at `f12a5ee394c9de6ccee896e7d6b2ba2d35013789` with the repository lock at
`a81d26931d59006789e1157a0260df00c39da205`. Both snapshots were read from prehydrated Git objects. The lock is
unchanged. No product code was executed. [Current product register](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/docs/financial/model-evidence-register.json#L13-L38) · [Locked product register](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/docs/financial/model-evidence-register.json#L13-L40)

## Reproduction

```sh
repo=/path/to/hydrated/read-only/gefi
sha=f12a5ee394c9de6ccee896e7d6b2ba2d35013789
locked=a81d26931d59006789e1157a0260df00c39da205
uv run gefi-model model-catalogue --repo "$repo" --sha "$sha" gaps
uv run gefi-model model-catalogue --repo "$repo" --sha "$sha" impact \
    --path platform/services/quant-engine/gefi_quant/runway.py
uv run gefi-model model-catalogue --repo "$repo" --sha "$sha" impact --previous "$locked"
uv run gefi-model chart-index matrix --repo "$repo" --sha "$sha"
uv run python tests/repo/chart_product_check.py --repo "$repo" --current "$sha" --all-models
```

The `gefi.model.financial-impact.v1` result accepts batches of up to 64 exact product paths per explicit query.
It records the current tree entry, old and new object IDs for changed paths, and the affected models with the
source's role. Each link identifies its definition, research ID, and the version, route or chart view when observed.
For example, `runway.py` is GF-M38 `runway-1.0.0`'s engine and a dependency of GF-M31's
`financed-startup-1.0.0`, `startup-1.0.0`, and `startup-unit-economics-1.0.0` declarations. API observations carry
the route key. A chart has a view-level source link when the path is both named by that view and listed in its
manifest. Unavailable charts keep model-level links to the manifest's declared paths where known.
[Runway entry](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/services/quant-engine/gefi_quant/runway.py#L11)

An exact path lookup with no known link returns `no_link_observed`. Reverse lookup covers declared files, static
Python imports, ownership records, model and study evidence, API pins, and the recorded chart source manifests.
Dynamic imports, private datasets, user-specific runs and data referenced only outside those records can leave
additional affected models unknown. `module_of_no_version` is a lead to investigate. It cannot establish that an
implementation was abandoned. Paths that Git reports changed without a tracked association are counted separately.

Two-commit impact compares both trees and keeps links from either side. A rename appears as a removal and an addition.
The register, catalogue definitions and chart manifest have per-model slices, so an edit to just one model's record
can leave the other models out of that path's impact. Changes to shared implementation files are reported for every
consumer found by the recorded or static links. Across the lock and current main, Git's comparison contains 3,874
changed paths. The index maps 366 of them and reports 3,508 without an observed link. At the locked revision the
chart catalogue is `unavailable`, with the register still indexed. A change matched through a static link is a
review target, independent of any actual financial result change.

The existing per-version register comparison independently counted 111 added declarations, 62 changed version
fields, 48 added route entries and 182 changed model fields. Its change digest is
`84de9bcac2179ded3a75d37b0cecb013be63eb7bfb5be72f572f24c5102b9a8a`. Run `uv run gefi-model register --repo "$repo"
--old "$locked" --new "$sha"` to produce the two product positions and their exact differences.

## Recomputed coverage and gap register

| Measure | Locked revision | Current main |
| --- | ---: | ---: |
| Defined models | 92 | 92 |
| Registered declaration rows | 113 | 224 |
| Models with a routed version | 10 | 58 |
| Versions with assigned owners | 5 | 5 |
| Versions with unassigned owners | 108 | 219 |
| Models without a declared version | 21 | 4 |
| Version records without a bound validation protocol | 86 | 177 |
| Declaration records requiring review for version, file, evidence or closure issues | 33 | 57 |
| Linked repository paths | 674 | 1,169 |
| Recorded model charts | Unavailable | 91 |
| Recorded views across 45 catalogue families | Unavailable | 296 |
| Verified cells | Unavailable | 8,644 |
| Explicit or source-derived gaps | Unavailable | 957 |
| Unresolved cells in the hydrated chart audit | Unavailable | 0 |
| Verified supporting references | Unavailable | 4,108 |

The `gefi.model.financial-evidence-gaps.v1` report provides the model and version or chart view, reason, and next
review action. It includes the source register's ambiguity and unused-module observations. Current main has 26
ambiguous version records and 96 engine modules outside the discovered version closures. The latter may be used
by study scripts or through other entry points. GF-M38's declared import closure remains incomplete. The broader
catalogue report covers exact input and output contracts, model methodology, documentation and example inventories.
It recorded 211 current declaration rows with byte-verified examples, including 209 with a recorded successful replay
and a present test path. The historical replay outcomes were read from records. [Catalogue coverage and methodology](catalogue-report.md)

All recorded charts still have an unattested model version. GF-M76 has a documented no-table state. The cell interface
returns recorded public examples with exact decimals or fractions, role, units, immutable source digest and row pointer.
Batch results include the pinned axis kind and unit. These observations can describe a scenario, forecast or comparison
recorded by the product. A role or a numeric match cannot establish its empirical status, the financial method that
created it, or authority to use it for an account. [Recorded chart loader](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/apps/web/src/lib/site/model-charts/index.ts#L74-L183)

Titles, view limits, missing-data descriptions, period rules, level labels and units, data references, and test descriptions
now have to match the committed source manifest. Unit, data and test-reason statements must use the named source and exact
resolved location, even when a nearby field holds identical text. A lost binding withholds the cell evidence in the affected
view. Compact synthetic projections can still prove exact values and axis provenance. Their `presentation_state` is
`unattested`, and they cannot attach level, period, unit-source, data-source or validation claims without definitions.
The product audit replayed all 91 chart records, including nested, repeated-label and multi-series examples.
[Product source-to-chart builder](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/apps/web/scripts/build-model-charts.mjs#L183-L284)

## Scaling measurements

```sh
previous=e62af91fd9ab877c823b44fadaacdde7d2f4d2b1
PYTHONPATH=tests uv run python tests/repo/bench_charts.py --repo "$repo" --old "$previous" --new "$sha" --repeat 5
uv run python tests/repo/bench_financial_impact.py --repo "$repo" --previous "$previous" --sha "$sha"
```

A five-repeat comparison with the base measured identical cold work of 296 Git blobs and 78,661,634 bytes.
The two benchmark chart snapshots have the same chart input objects, so the refresh and same-commit reopen now
both read zero Git blobs instead of three blobs and 845,010 bytes. Coverage and scoped lookups matched the cold
build. The one-source edit, source removal and declaration addition controls also matched clean builds.
The before/after wall timings ran under different CPU contention and do not support a latency gain claim.

The separate warm impact benchmark ran 1,000 batches of 32 exact paths over 1,169 indexed paths. It read zero Git
blobs during the queries. Observed p50 and p95 were 4.58 and 58.24 ms on the shared Linux host while other tests
were active. The register plus reverse lookup build took 18.83 s with the chart evidence cached. Those observations
describe this machine and benchmark workload.

## Operational limits

The chart cache is process-local and keyed by verified Git blob IDs. An unchanged loader, manifest and register reuse
those already-validated metadata objects. A changed input reopens the metadata and the chart cache still rebuilds only
models whose source identities or definition changed. A blob missing from a partial clone remains retryable after local
hydration. To discard the cache, construct a new reader. No product or model authority is stored by these commands.

Independent review is open under #9, #121, #185, #256 and #261. Resolving missing product ownership, version attestations
and validation evidence needs decisions from the respective product owners. No model or chart capability was qualified.
