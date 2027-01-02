# Recorded chart index

`gefi-model chart-index` reads the public model-page catalogue and its source JSON as blobs in one pinned GeFi commit.
It uses the static chart loader, the public chart-source manifest and the product evidence register. It does not import
the loader or invoke the chart generator. A local Git clone with the required chart and referenced source blobs is
enough. Git replacement objects and lazy fetches are disabled during indexing.

- [Loader, recorded chart schema and no-table reason at current audited product revision](https://github.com/GenerativeFinance/gefi/blob/e62af91fd9ab877c823b44fadaacdde7d2f4d2b1/platform/apps/web/src/lib/site/model-charts/index.ts#L11-L74)
- [Source selection and joins described at the same revision](https://github.com/GenerativeFinance/gefi/blob/e62af91fd9ab877c823b44fadaacdde7d2f4d2b1/platform/apps/web/scripts/build-model-charts.mjs#L29-L75)
- [Product cell-source and row-position contract](https://github.com/GenerativeFinance/gefi/blob/e62af91fd9ab877c823b44fadaacdde7d2f4d2b1/platform/apps/web/src/lib/site/model-chart.ts#L228-L255)

## Query a pinned snapshot

```sh
gefi-model chart-index coverage --repo /path/to/gefi --sha e62af91fd9ab877c823b44fadaacdde7d2f4d2b1
gefi-model chart-index search --repo /path/to/gefi --sha e62af91fd9ab877c823b44fadaacdde7d2f4d2b1 \
  --model GF-M04 --chart curve-by-maturity --concept maturity --limit 5
gefi-model chart-index cell --repo /path/to/gefi --sha e62af91fd9ab877c823b44fadaacdde7d2f4d2b1 \
  --model GF-M04 --chart curve-by-maturity --series later --row 0
```

Search intersects exact model, chart, series or column ID, and source-field filters. Concept search matches all supplied
words against chart titles, source field names, axis labels, units and model metadata. Results identify the pinned
commit and include the view's verification reasons. `model` reports the status and views for one exact model ID.
`view` returns the recorded definition and the checked order, level, unit and other supporting references. `cell`
returns the original number text or null with its status, unit, role, the source SHA-256, and an RFC 6901 pointer
inside that source. Row ordinals are zero-based and distinct even when displayed order labels repeat.

`verified` means the chart and source agree on the exact text. `gap` preserves an explicit null, a null fraction,
an absent optional field or a missing join partner. `unresolved` withholds the evidence pointer and makes the cell
command exit nonzero. Coverage separates documented no-chart models, missing chart files, unavailable source blobs,
mismatched digests, broken row selections and unresolved cells. Each model retains its register identity. Version
is `null` with state `unattested`, since the published chart format does not bind a chart to a declared model version.
The index covers public recorded examples. Private computed runs and their authorization belong to the controller
and authority paths. Verified lineage makes no claim about forecast quality, product eligibility or deployment.

A process can reuse one `ChartRepository` across commits. `--previous` exercises the same path from the CLI.
If a model's chart blob, source blob identities, register identity or source selections change, the model's chart
evidence is recomputed. Removed sources or nonregular path entries invalidate earlier evidence. Readers holding an
older snapshot keep its original commit and evidence. The index is held in memory and writes no product data or
cache files. Rollback removes the command and drops the in-memory snapshot.

## Evidence at the audited commits

Both the issue revision `cc38353703a7134e98afc50ff41cb3a9e31203db` and current main
`e62af91fd9ab877c823b44fadaacdde7d2f4d2b1` contain 91 recorded chart JSON files, 296 views and one documented
no-table model, GF-M76. The counts come from each Git tree and its loader. At current main, all 8,644 non-null
cells resolved to exact source values, and 957 cells were verified gaps. The unresolved cell and source lists were
empty. Another 4,090 references resolved, including order values, level lines, stated units and test evidence.
The explicit product audit round-trips GF-M01, GF-M04, GF-M38, GF-M53, GF-M55, GF-M57 and GF-M89. Run it against
a local mirror with both committed product snapshots and their chart evidence hydrated.

```sh
uv run python tests/repo/chart_product_check.py --repo /path/to/gefi
```

The mandatory pytest suite runs the synthetic chart regressions without a product checkout. The product audit
requires the mirror and returns an error when the pinned evidence is unavailable.

The [synthetic downstream fixture](../../../../tests/repo/data/chart-handoff-261.json) supplies one independently
matched cell and a refusal after changing its source without regenerating the chart. The
[test](../../../../tests/repo/test_charts.py) replays both through the installed command interface. Consumers should
propagate the evidence status and keep the original commit, view, model and source digest together.


## Coverage by family at the previous audit

An unresolved count of zero represents the hydrated, pinned sample. The live coverage command also includes chart
form, axis type and reasons or source paths for unavailable inputs.

| Family | Charts | Views | Exact cells | Gaps | Unresolved cells |
| --- | ---: | ---: | ---: | ---: | ---: |
| AML | 1 | 2 | 68 | 4 | 0 |
| Banking / ALM | 2 | 7 | 124 | 17 | 0 |
| Banking / Capital | 1 | 3 | 50 | 12 | 0 |
| Banking / Provisioning | 1 | 4 | 35 | 12 | 0 |
| Capital Budgeting | 1 | 3 | 19 | 4 | 0 |
| Compliance | 2 | 5 | 235 | 113 | 0 |
| Compliance / NLP | 1 | 2 | 20 | 30 | 0 |
| Credit | 1 | 4 | 28 | 0 | 0 |
| Credit / Risk | 1 | 4 | 93 | 0 | 0 |
| Crypto / Compliance | 1 | 4 | 63 | 12 | 0 |
| Crypto / Risk | 2 | 6 | 75 | 17 | 0 |
| ESG | 1 | 2 | 29 | 15 | 0 |
| Fraud / AML | 1 | 3 | 42 | 0 | 0 |
| Generative / Copilot | 0 | 0 | 0 | 0 | 0 |
| Generative / Documents | 3 | 9 | 115 | 51 | 0 |
| Generative / Narrative | 1 | 3 | 37 | 15 | 0 |
| Insurance | 1 | 4 | 70 | 0 | 0 |
| Insurance / Pricing | 1 | 4 | 38 | 4 | 0 |
| Insurance / Reserving | 1 | 5 | 749 | 0 | 0 |
| Investing | 1 | 4 | 64 | 2 | 0 |
| M&A | 8 | 23 | 432 | 162 | 0 |
| Macro | 1 | 5 | 344 | 0 | 0 |
| Macro / Investing | 1 | 8 | 999 | 0 | 0 |
| NLP / Investing | 1 | 3 | 129 | 13 | 0 |
| Ops / Risk | 1 | 4 | 51 | 1 | 0 |
| Optimisation / Investing | 1 | 3 | 194 | 4 | 0 |
| Payments | 1 | 5 | 29 | 0 | 0 |
| Primitives / Simulation | 1 | 3 | 25 | 6 | 0 |
| Primitives / Treasury | 1 | 4 | 78 | 19 | 0 |
| Primitives / Volatility | 1 | 4 | 95 | 24 | 0 |
| Private Funds | 2 | 5 | 56 | 15 | 0 |
| Project Finance | 3 | 9 | 129 | 43 | 0 |
| Real Estate | 3 | 7 | 73 | 36 | 0 |
| Risk | 1 | 5 | 69 | 7 | 0 |
| Structured Finance | 1 | 4 | 81 | 12 | 0 |
| Trade Finance / Compliance | 1 | 3 | 93 | 7 | 0 |
| Trading / Arbitrage | 8 | 22 | 564 | 48 | 0 |
| Trading / Directional | 6 | 23 | 2027 | 18 | 0 |
| Trading / Factor | 4 | 12 | 216 | 25 | 0 |
| Trading / Infrastructure | 1 | 4 | 83 | 17 | 0 |
| Trading / ML & Alt-Data | 4 | 11 | 184 | 33 | 0 |
| Trading / Microstructure | 2 | 5 | 55 | 6 | 0 |
| Treasury | 2 | 6 | 158 | 6 | 0 |
| Valuation | 2 | 5 | 76 | 22 | 0 |
| Venture / Growth | 10 | 35 | 450 | 125 | 0 |

## Timing

Run the benchmark from the model checkout with both sets of pinned product Git blobs available.

```sh
PYTHONPATH=tests uv run python tests/repo/bench_charts.py --repo /path/to/gefi \
  --old cc38353703a7134e98afc50ff41cb3a9e31203db \
  --new e62af91fd9ab877c823b44fadaacdde7d2f4d2b1 --repeat 12
```

This Linux run used a shared workspace while the repository checks were running. Cold builds start with an empty
in-process chart cache. Indexed queries and cell traces start with the snapshot already built. The incremental
and clean snapshots had identical coverage and lookup results.

| Operation | Runs | p50 ms | p95 ms | Git blobs read per build | Models reused |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cold build | 12 | 6,803.077 | 18,507.902 | 296 | 0 |
| Refresh from issue pin | 12 | 1,945.454 | 3,651.998 | 32 | 84 |
| Reopen the same commit | 12 | 93.898 | 332.446 | 3 | 92 |
| Scoped indexed lookup | 2000 | 0.005 | 0.007 | — | — |
| Cell source trace | 2000 | 0.010 | 0.027 | — | — |

The refresh read 36,995,629 bytes, down from 78,661,634 for a cold build. Reopening the exact same commit read the
three catalogue metadata blobs and reused all 92 model entries, including the no-table entry.

## Current main audit and batch handoff

The product main ref resolved to `1b134dd59f1398e8264b7fb51e5cb3c15a38a809`. The audit read its committed Git objects
and independently reconciled the register against the lock at `a81d26931d59006789e1157a0260df00c39da205`. It did not
run product code. The loader, recorded charts, source manifest and register match the prior chart audit revision.
The current register states and the older model lock remain distinct. [Register on GeFi main](https://github.com/GenerativeFinance/gefi/blob/1b134dd59f1398e8264b7fb51e5cb3c15a38a809/platform/docs/financial/model-evidence-register.json#L1-L38)

| Current main | Count |
| --- | ---: |
| Model identities joined to the same-commit register | 92 |
| Recorded charts, families, views | 91, 45, 296 |
| Bars, lines, tables | 230, 44, 22 |
| Verified cells, of which numeric | 8,644, 7,258 |
| Verified references, including 18 new row-name traces | 4,108 |
| Unresolved cells or sources | 0 |
| Gaps from absent optional fields, explicit nulls, unmatched joins and null fractions | 686, 234, 30, 7 |
| Views with repeated displayed labels on ordered axes | 3 |
| Recorded charts with explicit version binding | 0 |
| Model declarations at the lock and current main | 113, 224 |
| Current declarations with complete, incomplete and unpinned import closure | 199, 17, 8 |
| Current declaration records with ambiguous normalized versions | 26 |
| Routed models at the lock and current main | 10, 58 |
| Current experiment protocols verified, drifted and absent per declaration | 63, 2, 159 |
| Verified experiment protocols also bound by their declaration | 47 |

GF-M76 still has a documented no-table state. The register independently retains 5 assigned and 219 unassigned
versions, with two fully owned and three partly owned models. Both current drifted experiment protocols are visible
under GF-M65 and GF-M90. GF-M38 still has incomplete import closure even with a verified declaration, matching route
and bound protocol. Static availability describes present implementation evidence. Product authority and specialist
qualification require separate decisions.

| Question or evidence | What the index supports |
| --- | --- |
| Exact value, position and unit in a recorded chart | Return the selected cell's value, source digest, and RFC 6901 pointer. Keep missing cells null. |
| Repeated names and nested, multi-series comparisons | Verify recorded names against the manifest and nested source fields. Match by row ordinal and field ID. Use a single bounded batch for several fields and rows. |
| An ordered series or a named method comparison | Provide exact inputs and units for a recorded comparison. A separately reviewed verifier resolves compatibility and validates the arithmetic. |
| Scenario or volatility displays | Supply recorded columns and series, including verified coordinate cells where present. Scenario assumptions, semantic surface axes, and predictive meaning require separately reviewed evidence. |
| A tested model version or calculation that produced the chart | Report the matching model identity, candidate declarations, import closure, route and protocol status. Public charts lack a version-attested calculation receipt. |
| Private run, forecasts, or real-world qualification | Require the product-host scope, authorized source and independent evaluation. The public matrix grants no capability. |

`cells` returns up to 400 consecutive rows and 12 distinct plotted or table fields, in row-major order. It retains
both source revision and cell status. An unresolved selected cell exits with status 1. Check the `view_reasons`
field for unresolved evidence elsewhere in the view. A complete selection can contain known gaps. Row labels in
a batch come from the checked display order. Bind downstream evidence to the exact commit, chart, field, row and
source digest. The new status fields keep a verified test statement distinct from the ability to reproduce a result.
[Public row labels, nested fields and source locations](https://github.com/GenerativeFinance/gefi/blob/1b134dd59f1398e8264b7fb51e5cb3c15a38a809/platform/apps/web/scripts/build-model-charts.mjs#L216-L281)

```sh
sha=1b134dd59f1398e8264b7fb51e5cb3c15a38a809
gefi-model chart-index cells --repo /path/to/gefi --sha "$sha" --model GF-M04 --chart curve-by-maturity \
  --select today --select later --start 0 --stop 4
gefi-model chart-index matrix --repo /path/to/gefi --sha "$sha" > chart-coverage.json
uv run python tests/repo/chart_product_check.py --repo /path/to/gefi --current "$sha" --all-models
```

The `matrix` and `--all-models` modes require the referenced register objects in addition to the chart inputs.
`matrix` records a per-model and per-view field inventory, reasons for gaps, repeated labels and independent
register evidence. It joins by exact definition and experiment identity at the same commit. A declaration-only
addition refreshes the register context while reusing verified chart values. Editing or removing a referenced
source invalidates its dependent chart. An older snapshot retains its own evidence. The synthetic tests use
invented scenario values, nested escaped paths and a separate coordinate column. They also reject a substituted
field with the same value and a test outcome without a source.

### Reproduce current measurements

```sh
PYTHONPATH=tests uv run python tests/repo/bench_charts.py --repo /path/to/gefi \
  --old cc38353703a7134e98afc50ff41cb3a9e31203db \
  --new 1b134dd59f1398e8264b7fb51e5cb3c15a38a809 --repeat 6 --cli-rounds 3
PYTHONPATH=tests uv run python tests/repo/bench_index.py --files 1000 10000 --rounds 2 --changes same edit remove
```

The CLI comparison reads the same eight source-backed cells, with one catalogue build for `cells` and eight for
the separate `cell` calls. In-process measurements exclude interpreter startup. The targeted benchmark checks
clean and incremental equality after adding a declaration, changing one source, regenerating the chart, and
removing the source. The broader repository benchmark uses its existing synthetic parser double. Model inference
and real-world qualification are outside these measurements.

| Chart benchmark on this Linux workspace | Runs | p50 | p95 | Models rebuilt |
| --- | ---: | ---: | ---: | ---: |
| Cold catalogue build | 6 | 5.548 s | 7.117 s | 92 |
| Refresh from the issue revision | 6 | 1.681 s | 2.035 s | 8 |
| Reopen the same commit | 6 | 87.353 ms | 147.190 ms | 0 |
| In-process scoped lookup | 2,000 | 0.004 ms | 0.018 ms | 0 |
| In-process eight-cell batch | 2,000 | 0.049 ms | 0.134 ms | 0 |
| Eight CLI calls | 3 | 59.322 s | 66.899 s | Eight catalogue builds |
| One batch CLI call | 3 | 6.339 s | 8.574 s | One catalogue build |
| Synthetic source edit | 6 | 11.510 ms | 14.402 ms | 1 |
| Synthetic source removal | 6 | 11.071 ms | 13.945 ms | 1 |
| Synthetic declaration addition | 6 | 8.256 ms | 11.505 ms | 0 |

The three paired CLI trials were about 9.4 times faster at the median with batching. Peak chart benchmark process
RSS was 435.3 MiB. The small CLI sample describes this workspace. The cold and incremental builds read 78.7 and
37.0 MB of Git blobs, respectively. All selected cells matched between the single-cell and batch paths.

Among the displayed fields, all 1,096 input cells resolved. The 957 gaps are in result, comparison, note or limit
columns. The index found a declared and source-matched chart test statement in 282 views. Of those, 232 recorded
pass, 32 recorded failure and 18 recorded inconclusive. The other 14 views have no such statement. A chart test
statement is separate from the experiment protocol and the provenance of each calculation.

| Synthetic repository index | Cold p50 | Same tree p50 | One edit p50 | One removal p50 |
| --- | ---: | ---: | ---: | ---: |
| 1,000 files | 0.524 s | 0.378 s | 0.271 s | 0.234 s |
| 10,000 files | 5.173 s | 3.700 s | 3.332 s | 2.658 s |

Every incremental logical digest matched a clean build. At 10,000 files, the cold run parsed 9,501 content units,
the one-file edit parsed one, and removal parsed zero. Peak RSS was 91 MiB across the 10,000-file incremental
cases. Timing includes index publication and the synthetic parser. In a separate three-run Git read benchmark,
the current register took 2.919 s cold and 2.749 s with a reused reader at the median. Both modes read 1,187 Git
blobs and produced the same register digest.

The [financial catalogue and chart impact audit](chart-impact-report.md) updates coverage to the observed product
main, records which display metadata must bind to the manifest, and gives commands to trace affected models after a
source, declaration or shared implementation changes.
