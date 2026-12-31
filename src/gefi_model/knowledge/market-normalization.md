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
| Bond yield and credit spread | Levels and changes in basis points for matching tenor and quotation conventions | A 1.8% → 2.0% yield change is 20 bp. The synthetic credit spread 1.25% → 1.5% moves 25 bp. |
| Clean bond price | Levels and percentage-point changes in percent of par | A price of 105 can fall to 102 as the quoted yield rises. Coupon, accrued interest and bond total return require separate evidence and calculations. |
| Commodity spot | Levels, changes and positive-mark returns within the same exposure and physical unit | Differing units or exposures require an external reviewed normalization. |
| Listed future | Individual-contract levels and changes, and matched-exposure calendar spreads | −20 minus 25 gives −45 USD/bbl. A known roll suppresses change across that boundary. Investment return requires settlement and capital evidence. |
| Continuous future | Levels within one declared roll methodology | A back-adjusted series is explanatory for return and change. |
| Explicit 24/7 spot convention | Same-basis levels, changes and positive-mark returns on seven-day valuation calendars | Saturday and Sunday are kept alongside the weekday sessions. Matching a five-day series is refused. |

The calendar merge aligns local session dates and verifies both UTC closes against the supplied
tolerance, zero by default and at most six hours. Separate holidays, null observations and missing
conversion marks remain visible. A caller can set `max_mark_delay` to flag values published, received
or approved too long after the close. Availability uses the latest of close, publication, receipt and
admission, and cannot exceed the decision cutoff. Comparisons preserve later corrections only in later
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
bounded #258 windows and returns an in-memory result. This operator API leaves the #258 schema unchanged.
Reverting the introducing commit removes the comparison path without changing stored market tapes or rights.
