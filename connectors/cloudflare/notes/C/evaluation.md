# Evaluation at 10,000 resources

`integration: mock`, invented data, one machine. The figures say nothing about Cloudflare's speed or limits.

```bash
node --expose-gc tests/C/bench.ts
```

The estate has 5 accounts (one shared with another team), 10 zones and 3 environments. Workers form one long ring through
service bindings, which is the hardest shape for a walk. Expected results come from a ledger written while the estate is
built, not from the code under test.

Measured on 2026-12-24 with Node 22.24.0.

| Question | Result |
| --- | --- |
| Complete? | 10,175 of 10,175 resources, 15,850 edges. 0 missing, 0 surplus, 0 duplicate refs |
| Paging | 387 pages of our own lists, 0 errors |
| Search | 0 wrong answers. p50 0.9 ms, p95 20.2 ms, maximum 20.2 ms |
| Traversal | 0 wrong answers. p50 0.5 ms, p95 0.9 ms, maximum 3.4 ms |
| Impact questions | p50 1.5 ms, p95 2.8 ms, maximum 6.6 ms |
| Comparison of two snapshots | 126 ms. 20 added, 30 removed and 10 changed resources all found, 0 errors |
| Broken provider answers | 812 injected. 0 resources called deleted, 0 incomplete reads called complete |
| Foreign data | 1,000 attempts to cross a scope, 0 answered. 0 foreign names in the snapshot |
| Cost of the scan | 3,489 calls, 887 kB, 629 ms without any network |
| Memory | 10.5 MiB of heap for the scan result. The snapshot is 10.2 MB as JSON and loads in 256 ms. The whole process, with the test world, peaked at 513 MiB |

A first run lost 1,134 resources. The cause was the test world: its short ids collided, and the scan reported each one as
`conflict`. The world now uses ids that cannot collide.

# Evaluation at 50,000 resources and repeated snapshots

```bash
node --expose-gc tests/C/bench-history.ts
```

One full scan, then eight increments with known changes. In two of them some reads fail. Measured on 2026-12-25 with Node 22.24.0,
alone on the machine. `tests/C/history-scale.test.ts` checks the same counts in the test suite.

| Question | Result |
| --- | --- |
| Discovery | 50,815 of 50,815 resources, 79,210 edges. 0 missing, 0 surplus |
| Partial scans | 0 resources called deleted because of a failed read. 0 calls outside the accounts of an increment |
| Drift and history | 0 wrong changes, 0 wrong states at a time |
| Search, walk, provenance | 3,006 questions, 0 wrong answers. Search p95 0.5 ms, walk p95 0.4 ms, state p95 0.02 ms, provenance p95 0.04 ms over 1,560 datasets |
| Foreign data | 0 names or resources of another project |
| Full scan | 5.0 s without any network |
| Increment, append, comparison | p50 3.1 s, 1.3 s and 0.8 s |
| First question about a version | p50 0.7 s to load it. Four versions stay loaded |
| Memory | 163 MiB of heap for the history. The process, with the test world, peaked at 1.3 GiB |

The counts come from a ledger that the test keeps while it changes the estate. Eight increments are too few for a real p95, so only
medians are given for them. Real scans also wait for the provider, which this does not measure.

A second check applies random changes and failing reads and asks a scan without failures what really existed. 250 random histories
gave no wrong state; 40 of them run in the test suite.

# Snapshot archive at 10,000 to 100,000 resources

```bash
node --expose-gc tests/C/bench-archive.ts 10000 50000 100000
```

`HistoryArchive` keeps the history in one file. Each run appends one full scan and three increments, closes the file and
opens it again. Measured on 2026-12-26 with Node 22.24.0. Other work ran on the machine during the 100,000 run.

| Measure | 10,000 | 50,000 | 100,000 |
| --- | --- | --- | --- |
| Resources, edges | 9,976 / 15,653 | 49,816 / 78,213 | 99,616 / 156,413 |
| Missing, surplus | 0, 0 | 0, 0 | 0, 0 |
| Full scan, no network | 0.7 s | 3.8 s | 7.9 s |
| First append | 0.3 s | 1.5 s | 3.3 s |
| Later append, p50 | 0.3 s | 2.0 s | 4.8 s |
| Increment, p50 | 0.4 s | 2.3 s | 5.0 s |
| File after 1 and 4 versions | 1.4, 2.3 MiB | 7, 11.3 MiB | 13.9, 22.5 MiB |
| Reopen with 4 versions | 2.6 s | 15.5 s | 34.4 s |
| First question after reopening | 0.4 s | 2.2 s | 5.4 s |
| Impact, p50 and p95 | 4.5, 8.7 ms | 105, 149 ms | 605, 805 ms |
| Coverage report | 16 ms | 56 ms | 102 ms |
| Memory of the process, with the test world | 0.6 GiB | 2.3 GiB | 3.4 GiB |

Two limits follow. Opening checks every stored version, so it grows with the number of versions: about 9 s for each version at
100,000. Impact grows with the number of findings, because this estate links most Workers in one ring.

# Pictures, evidence and erasure at 10,000 and 50,000 resources

`node --expose-gc tests/C/bench-archive.ts 10000 50000`, one run on a shared machine, 2026-12-27, Node 22.24.0.
`integration: mock`. Four versions in the archive.

| | 9,976 resources | 49,816 resources |
| --- | --- | --- |
| Picture of one Worker, p50 / p95 | 10 / 12 ms | 239 / 268 ms |
| Evidence record, p50 / p95 | 0.4 / 0.6 ms | 2.2 / 2.5 ms |
| Impact of deleting a database, p50 / p95 | 3.2 / 5.7 ms | 104 / 125 ms |
| Erase one Worker with its 7 parts | 2.9 s | 15.3 s |
| Reopen | 2.1 s | 12.4 s |
| Memory of the process | 602 MiB | 2,471 MiB |

A picture takes most of its time for the reach of a change. An erasure checks every version again, so it takes a little longer
than opening the archive. 100,000 resources were `not_run` with these parts.

# Replacing an archive after a revocation

`node tests/C/bench-compaction.ts 10000` and `50000`, one run each on a shared machine with other benchmarks at the same time,
2026-12-27, Node 22.24.0. `integration: mock`. Four versions, one of five accounts and one Worker revoked. The archive
benchmark above was repeated for the same sizes and gave slower times under this load: erasing one Worker 3.7 s and 27 s,
reopening 2.9 s and 17 s.

| | 9,976 resources | 49,816 resources |
| --- | --- | --- |
| Stored parts: keep / write anew / remove | 3 / 4 / 1 | 3 / 4 / 1 |
| Resources left out | 1,891 | 9,411 |
| File before / after | 2.3 / 2.0 MiB | 11.3 / 10.0 MiB |
| Most disk space at once | 4.3 MiB | 21.3 MiB |
| Plan | 0.15 s | 1.0 s |
| Write the new file | 4.0 s | 44 s |
| Compare all versions and answers | 8.6 s (40,425 answers) | 63 s (202,025 answers) |
| Open the new file | 1.9 s | 15 s |
| Memory of the process | 791 MiB | 3,028 MiB |

The comparison takes longest, because it reads every version of both files and asks every resource in every version.
100,000 resources were `not_run`.
