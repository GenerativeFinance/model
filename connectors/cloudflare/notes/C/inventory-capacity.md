# Inventory lookup and archive recovery

Refs #65 and #122. This work preserves the existing snapshot and archive formats. The bounded authorization walk is tracked separately in [PR #289](https://github.com/GenerativeFinance/model/pull/289). The compaction and backup controls from [PR #243](https://github.com/GenerativeFinance/model/pull/243) remain the basis for restore verification.

## Repeat the synthetic run

Run in `connectors/cloudflare` with Node 22.24.0 and the lockfile dependencies. Use a fresh process for each capacity to reset peak memory. Copy the same driver into `tests/C` of a detached baseline worktree at `59b3665228520b40cd794d520a2095be311fb071` to repeat the comparison.

```bash
npm ci --ignore-scripts
for size in 1000 10000 50000 100000; do
  node --expose-gc --max-old-space-size=6144 tests/C/bench-inventory-capacity.ts "$size"
done
node --test tests/C/{inventory-capacity,graph,history,archive,compaction,impact}.test.ts
```

Each size uses the existing five-account synthetic organization. It builds a snapshot and graph, issues 60 bounded reverse queries through `Inventory` and 60 unrestricted dependency queries, and appends two one-account refreshes. It restores a backup with a newer revocation floor and queries all three historical versions. The driver asserts the scoped query output and the revoked-resource refusal. It records full initial and final snapshot digests, finding counts, provider call counts, SQLite file size, retained V8 heap after GC and process peak RSS. The mock provider, graphs, archive replay and test harness all contribute to the memory figures.

## Measured capacity

Single-process sweeps used a shared Linux x86-64 runner and one run per revision and size. Each latency cell shows baseline → updated in milliseconds. Query percentiles use 60 observations per size. Cold timings include archive validation, parsing and storage. Treat differences in one cold run as measurements with noise.

| Resources / relationships | Full scan | Graph build | Scoped p50 / p95 | Full reverse p50 / p95 | One-account refresh, median |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1,011 / 1,574 | 140.49 → 219.44 | 12.96 → 21.43 | 0.108 → 0.115 / 0.846 → 1.265 | 0.188 → 0.232 / 0.920 → 1.843 | 66.45 → 70.78 |
| 9,975 / 15,650 | 1,151.71 → 1,442.07 | 114.98 → 146.42 | 0.938 → 0.236 / 1.831 → 0.997 | 4.321 → 3.526 / 10.115 → 8.682 | 843.33 → 640.01 |
| 49,815 / 78,210 | 6,951.30 → 7,258.15 | 766.97 → 709.19 | 13.781 → 1.705 / 21.085 → 4.389 | 98.016 → 92.914 / 330.679 → 451.904 | 3,550.52 → 4,140.86 |
| 99,615 / 156,410 | 16,967.74 → 18,158.00 | 2,319.44 → 2,945.66 | 27.113 → 3.611 / 38.595 → 10.635 | 363.178 → 433.618 / 737.388 → 1,301.682 | 8,603.47 → 11,226.75 |

| Resources | SQLite after three versions (MiB) | Restore (ms) | First historical lookup (ms) | Retained heap (MiB) | Process peak RSS (MiB) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1,011 | 0.2 | 191.39 → 171.45 | 78.67 → 48.58 | 20.2 → 19.1 | 118.7 → 122.3 |
| 9,975 | 2.0 | 2,014.36 → 1,679.95 | 660.67 → 651.34 | 105.0 → 96.2 | 560.3 → 484.3 |
| 49,815 | 9.9 | 9,863.51 → 11,757.32 | 3,608.37 → 3,920.71 | 465.9 → 423.5 | 1,927.9 → 1,554.5 |
| 99,615 | 19.7 | 21,681.32 → 32,594.70 | 7,950.60 → 9,641.35 | 924.9 → 840.0 | 3,190.9 → 2,181.3 |

Initial and final snapshot digests, finding counts and archive sizes matched the baseline at each size. A full organization scan at the largest size used 33,337 mock calls. A single-account refresh averaged 6,118 over two runs. Untouched accounts kept their original observation times.

For a wider revocation floor, rerun with the following command.

```bash
CAPACITY_REVOCATIONS=80 node --expose-gc --max-old-space-size=6144 tests/C/bench-inventory-capacity.ts 10000
```

A restore applying 80 revocations took 2,878 ms on the baseline and 2,574 ms on the updated code. This includes replaying three versions, checking the head and writing the authority floor. In a separate same-file control at 49,815 resources, each process restored a fresh copy of the same three-version SQLite file with an 80-resource floor. Alternating baseline and candidate runs gave median restore times of 17.58 and 17.23 seconds, and median process CPU times of 21.60 and 21.23 seconds, respectively. The full sweep still measured slower cold recovery at the two largest sizes.

As an engineering threshold, investigate storage changes at about 50,000 resources if the deployment needs to reopen after a restart within ten seconds. The current reader verifies and rebuilds all versions, so retain that integrity check in any authenticated checkpoint and suffix replay design. Unrestricted reverse dependency output also exceeds an example interactive p95 budget of 250 ms from about 50,000 resources. Its rendered paths grow with the full result, while bounded traversal can limit output. These thresholds apply to this synthetic estate and example latency targets. Validate them using the approved workload and retention policy before making an operational commitment.

## Discovery and recovery behavior

- A page with overlap advances by the number of distinct identities. A positive explicit page count bounds the scan. A zero count leaves the end to be determined from other evidence. An echoed page number for the wrong request is withheld. A page repeated in a different row order still terminates the scan. The unique-item limit also applies to rows in the final page.
- Contradictory observations of one identity are excluded for that scan. The result is partial and carries a conflict gap, so an older observation becomes unknown. A later complete scan can prove presence or absence. An incremental merge also refuses a cell older than the one it would replace.
- Reverse lookup shares a snapshot-scoped evidence index for exact gap keys and relevant account observations. Scope checks still run for each request. A historical point lookup can use a reference index without building either an adjacency index or a label index. Graph validation still runs before a cold snapshot answers a query.
- Replay reuses verified account parts within a 32 MiB decoded-input budget. The cache exists for one archive open and is discarded after replay. The full digest of every reconstructed snapshot and all journal entries still verify. The budget measures uncompressed input bytes. Parsed JavaScript objects take additional memory.
- Restoration checks the expected head before applying the current authority floor. The floor is applied in one transaction. If a later floor entry conflicts with a recorded decision, the backup keeps its original head. A successful restore keeps the revocations on the next reopen and exposes no affected resources through historical queries. The host still supplies the current expected head and authority floor from outside the backup.

The tests read product declarations only through exact Git objects when `GEFI_REPO` is supplied. The connector product fixture pins are `a81d26931d59006789e1157a0260df00c39da205` for the [intent comparison](../../tests/C/gefi/profile.ts) and `63aeb9c7c36551db32cf36df91465506857b4271` for the [estate comparison](../../tests/C/gefi/estate.ts).

Use the existing backup and compaction procedure for staged replacement and rollback. This run used temporary synthetic archives. Cross-host durability, live provider behavior, and independent acceptance remain open. [Archive operations](archive-operations.md)
