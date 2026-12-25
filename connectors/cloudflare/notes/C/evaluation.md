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
alone on the machine, before the last fixes of the review below. `tests/C/history-scale.test.ts` checks the same counts in the test suite.
