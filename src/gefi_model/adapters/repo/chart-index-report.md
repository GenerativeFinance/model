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


## Current product coverage by family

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
uv run python tests/repo/bench_charts.py --repo /path/to/gefi \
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
