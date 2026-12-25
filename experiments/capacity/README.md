# One machine or more? (issue #25)

**Decision: keep a single host.** This is a simulation on declared speeds, prices and power. It cannot support a purchase.

`simulated.json` compares eight arrangements over the same 8 × 150 synthetic tasks, arriving every 5 minutes on average:

| Arrangement | p95 task time | Model loads | Cost per accepted task |
|---|---|---|---|
| One host, sequential (control) | 37,788 s | 722 | $23.51 |
| One host, parallel requests | 37,786 s | 836 | $23.51 |
| One host, separate test worker | 37,786 s | 832 | $23.51 |
| Two hosts, one for tests | 37,776 s | 840 | $23.52 |
| Two independent inference hosts | 37,777 s | 810 | $23.52 |
| Two hosts, one model each | 37,840 s | 16 | $23.52 |

- **In the table, review is the bottleneck because we assumed it.** It has one reviewer and declared review times, so
  changing the machines moves p95 time by well under 1%.
- **With enough reviewers, a second host can win.** A second sweep has eight reviewers. At the same arrival rate a single
  host is then 65% busy, and two hosts were cheaper per accepted task in 8 of 8 seeds.
- **Break-even depends on the price of waiting.** In that sweep a second host pays off above 80% single-host utilization
  at $0.10 per hour of delay, 47% at $1 and 22% at $10. If waiting costs nothing, it never does. These limits do not
  apply to the table, where a single host is 39% busy.
- **Memory is never pooled.** Each host must fit its whole workload by itself.
- **Failures are tested, not compared.** The table has no failures in it. One unit test puts disconnects, crashes, slow
  disks, memory pressure, duplicate completions and wrong digests into every arrangement and finds no overlapping run
  and no double completion.

Not modelled: heat, network time, and whether the model or arrangement changes the acceptance rate.

## Job queue

`Coordinator` is a durable queue on one host. The operator, not the worker, declares each worker's host, memory and models.
Messages are signed and numbered. A lease carries a fencing number, and the worker stops itself before the coordinator lets
the lease expire, so a lost worker never overlaps its replacement. It is a library: it opens no network port. Clocks may
drift but are assumed to run at about the same rate.

```bash
uv run gefi-model inference capacity --out experiments/capacity/simulated.json
```

The run takes about 20 seconds and reproduces the same digest.
