# Market comparison and normalization

`market_normalization.compare()` takes an authorized `MarketStore`, two existing market receipts
and two approved convention references. An explicit third receipt and convention can supply an FX mark.
A `Convention` serializes as `gefi.market-convention.v1` and binds the exact series, source calendar,
venue, exposure, currency, quote kind, and any tenor, day-count, compounding or roll conventions.
`ConventionRegistry` resolves the exact operator-reviewed digest for each ID and revision. A convention
definition has no authority by itself.

Require `market:compare` and the existing per-source rights. All legs must share a tenant, project,
historical as-received request, decision cutoff and declared integration. The store reopens the receipts
under the same authority snapshot and retains only observed, non-target marks. Reopening respects
withdrawn rights and verifies original receipt identity. The result carries original receipts, convention
digests and per-row original selected observations. Apply the same current rights before reusing a result
in a later decision.

`compare` means the matching observations retain their units. `normalize` means at least one approved
transform was applied. `explain_only` reports a semantic mismatch or an incomplete change window,
and `refuse` reports an inadmissible or empty comparison. A malformed, unauthorized or stale receipt can
raise a stable `Refused` error before any observation is returned.

| Instrument or representation | Supported operations | Golden synthetic example or boundary |
| --- | --- | --- |
| Raw equity price | Levels and price changes or returns under an uninterrupted basis | A raw split interval returns `split_requires_adjusted_marks`. |
| Split-adjusted equity or total-return index | Levels, differences and returns within the same basis | The adjusted split interval has return 0. Index 98.00 → 100.45 returns 1/40. A known cash dividend needs total-return marks for a return claim. |
| FX spot | Levels, changes and returns in one explicit quote direction | USD/EUR 1.25 → 2 returns 3/5. Its reciprocal 0.8 → 0.5 returns −3/8. |
| Bond yield and credit spread | Levels and changes in basis points for matching conventions, and spreads between tenors of the same yield curve | A 1.8% → 2.0% yield change is 20 bp. The synthetic credit spread 1.25% → 1.5% moves 25 bp. |
| Clean bond price | Levels and percentage-point changes in percent of par | A price of 105 can fall to 102 as the quoted yield rises. Coupon, accrued interest and bond total return require separate evidence and calculations. |
| Commodity spot | Levels, changes and positive-mark returns within the same exposure and physical unit | Differing units or exposures require an external reviewed normalization. |
| Listed future | Individual-contract levels and changes, and matched-exposure calendar spreads | −20 minus 25 gives −45 USD/bbl. A known roll suppresses change across that boundary. Investment return requires settlement and capital evidence. |
| Continuous future | Levels within one declared roll methodology | A back-adjusted series is explanatory for return and change. |
| Explicit 24/7 spot convention | Same-basis levels, changes and positive-mark returns on seven-day valuation calendars | Saturday and Sunday are kept alongside the weekday sessions. Matching a five-day series is refused. |

The calendar merge aligns local session dates and verifies both UTC closes against the supplied
tolerance, zero by default and at most six hours. Separate holidays, null observations and missing
conversion marks remain visible. A caller can set `max_mark_delay` to flag values published, received
or approved too long after the close. Availability uses the latest of close, event, publication, provider availability,
receipt and admission, and cannot exceed the decision cutoff. Comparisons preserve later corrections only in later
decision windows. There is no carry-forward or interpolation. Nominal and real values cannot mix, and
different real price bases require an independently reviewed deflator. Close alignment supplies no
evidence of simultaneous liquidity, executable prices or trading P&L.

The read-only product reference formats exact display numbers and gates date buckets. The Python
comparison preserves the underlying versioned observations and uses exact fractions throughout.
No live provider or proprietary research was used. [Pinned GeFi replay source](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/apps/web/src/lib/m8/market-replay.ts#L127-L180)

Run `uv run pytest -q tests/knowledge/test_market_normalization.py` for the registry, policy, semantics
and late-correction rehearsal. Run `PYTHONPATH=tests uv run python tests/knowledge/benchmark_normalization.py`
for the synthetic streaming alignment kernel. On Linux x86-64, Python 3.12.14 and an AMD EPYC 9V74,
ten runs at each size measured the following.

| Nominal sessions per leg | Merged rows | Gap rows | Median | p95 | Rows/s at median | Peak traced Python heap |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10,000 | 9,974 | 972 | 70.5 ms | 134.0 ms | 141,547 | 2.4 KiB |
| 100,000 | 99,744 | 9,719 | 507.0 ms | 564.1 ms | 196,721 | 2.4 KiB |

The measured kernel streams preordered synthetic marks. Its heap figure excludes database reads,
rights checks, provider events and result materialization. The complete comparison API keeps its
bounded #258 windows and returns an in-memory result.

## Source clocks and dated feature inputs

`gefi.market-tape.v1` can carry two optional UTC instants on each `MarketRecord`. `event_at` is the exact instant of the
observation or effective action. The existing `effective_on` and `reference_start` identify its local day or macroeconomic
reference period. A daily quote with an explicit instant must match its calendar's close. A dated action such as a split
can be announced earlier, but a historical window includes it only once the effective instant has arrived. A revision
cannot move an existing observation to another event instant.

`published_at` and `published_on` specify the public release. A date-only release stays day-resolution evidence and uses
the next local midnight as its conservative publication boundary. `available_at` is the optional time the provider made
that release available for use. The store records `received_at` and `admitted_at` separately and supplies these clocks
from its own audit path. For example, an invented macro record could have these times:

| Clock | UTC instant |
| --- | --- |
| Reference event | `2026-02-28T17:00:00Z` |
| Public release | `2026-03-09T14:00:00Z` |
| Receipt and admission | `2026-03-09T15:00:00Z` |
| Availability from this provider | `2026-03-10T13:15:00Z` |

An `as_published` research window can reconstruct the public release at its published time. An `as_received` input can
first use this observation at 13:15 UTC on March 10. `latest` uses the latest eligible observation at the store clock, with
historical event boundaries and its own research or target permissions. A revision must be published later than its
predecessor and cannot be admitted at an earlier time than that predecessor. A withdrawn eligible revision stops the
read without resurrecting an older value. Apply the existing approved lineage pairing for input and target datasets.

Pattern, regime and forecast consumers can request observed `as_received` input windows and retain `MarketReceipt` and
the selected rows. `SelectedRecord.usable_from(series)` gives the earliest usable timestamp for a selected input. Missing
sessions and null source observations remain explicit. Use the existing `open` or `open_comparison` to revalidate the
receipt under current rights. The synthetic coverage in `tests/knowledge/test_market.py` varies provider delay, exact event
cutoffs, DST transitions, available currency precision, revisions and withdrawal without using a live data source.
The checked-in `tests/knowledge/market-fixture.v1.json` provides ten reproducible `MarketWindow` inputs. Use `equity_input`
and `futures_roll` to exercise missing bars and continuity, `fx` and `bond_tenor` for regime features, and
`macro_received` paired with `macro_latest_target` to rehearse vintage and target separation. These are mock windows.

At GeFi revision `f12a5ee394c9de6ccee896e7d6b2ba2d35013789`, the product observed macro releases expose a reference period,
`publishedAt` and a vintage. The model-side provider availability, local receipt and independent admission times come
from the corresponding importer and reviewer. [Product macro release contract](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/services/quant-engine/gefi_quant/macro_observed_releases.py#L17-L55)

Existing tapes without the optional clocks keep their original wire representation and receipt digests. The private
SQLite migration adds two nullable columns and leaves historical rows intact. Older binaries refuse the updated schema.
A strict reader must understand the optional fields before it can read a tape that supplies them.
A rollback to an older binary needs an authorized pre-migration backup and reconciliation of any later imports or rights
decisions before use.

## Curve spreads and split adjustments

An explicit `spread` request on two approved yield tenors now computes left yield minus right yield in exact basis points.
Both legs must identify the same provider, geography, curve exposure and venue, and share day count and compounding. The
tenors must be distinct and comparable within days/weeks or months/years. For example, 1.90% at ten years minus 160 bp
at two years is 30 bp. This is a difference between two reported marks. It supplies no interpolation or bond return.

A return or change across split-adjusted marks needs a common adjustment timestamp within each leg. With incompatible
adjustment horizons the result is `explain_only` with `split_adjustment_basis_differs`. This prevents a pre-split 100 mark
and a post-split 50 mark with different stated bases from producing a false 50% loss. A consistent adjustment timestamp
is a comparability check. The provider's actual adjustment methodology still needs independent evidence.

## Ingestion and historical replay benchmark

Run the following on an operator-owned host. `${PRIVATE_STATE_PARENT}` must be an approved private directory outside the
checkout. Omit `--source-clocks` to measure legacy rows with day and publication timestamps only.

```bash
uv run python tests/knowledge/benchmark_market.py 1000 --source-clocks --parent "$PRIVATE_STATE_PARENT"
uv run python tests/knowledge/benchmark_market.py 100000 --source-clocks --parent "$PRIVATE_STATE_PARENT"
```

The synthetic workload measures admission of the initial dataset, one correction, and 30 reads of the same 20-row
window. A cold read opens a fresh SQLite connection. Each run checks that full replay and incremental import return
identical windows and that the correction leaves the original historical receipt intact. These wall-clock results came
from Linux x86-64 and CPython 3.12.14 on a shared runner during the test suite. Timing varies with runner load.

| Observations | Initial import | Observations/s | Single correction | Cold p95 | Warm p95 | Database | Peak process RSS |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 1.24 s | 808 | 82.0 ms | 48.5 ms | 42.7 ms | 1.18 MiB | 45.2 MiB |
| 100,000 | 111.78 s | 895 | 26.8 ms | 45.7 ms | 31.2 ms | 76.68 MiB | 72.0 MiB |

At both sizes SQLite read 21 candidate rows in two market SQL statements and 1,531 VM steps for the same window. With
legacy rows, current main `a9b092be2666ca94630866321841e7b743fd895a` used 1,339 steps at both sizes. This change uses
1,447 steps for those rows. The benchmark isolates the market-store window and uses an in-memory synthetic rights store.
It supplies no measurement of live source ingestion.
