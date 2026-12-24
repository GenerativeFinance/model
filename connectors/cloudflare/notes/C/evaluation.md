# Evaluation at 10,000 resources

`integration: mock`, invented data, one machine. The figures say nothing about Cloudflare's speed or limits.

```bash
node --expose-gc tests/C/bench.ts
```

The estate has 5 accounts (one shared with another team), 10 zones and 3 environments. Workers form one long ring through
service bindings, which is the hardest shape for a walk. Expected results come from a ledger written while the estate is
built, not from the code under test.

BENCH

A first run lost 1,134 resources. The cause was the test world: its short ids collided, and the scan reported each one as
`conflict`. The world now uses ids that cannot collide.
