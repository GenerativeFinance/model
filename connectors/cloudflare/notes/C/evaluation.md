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
