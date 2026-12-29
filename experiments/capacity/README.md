# One machine or more? (issue #25)

**Decision: keep a single host.** This is a simulation on declared speeds, prices and power. It cannot support a purchase.

The [capacity follow-up](follow-up.md) records the current queue and batch limits, local mock benchmarks, simulated
fleet economics and qualification gates.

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

## One worker against one to four Macs

`fleet.json` gives each arrangement the same backlog of 150 tasks, six times. Every speed is declared and equal for all
machines. Review never waits. **No Mac was measured.**

| Arrangement | Backlog finished in | Against one worker | With a 30-minute crash |
|---|---|---|---|
| One 48 GB Mac, one worker (control) | 8.6 h | 1.00 | 9.1 h |
| One 48 GB Mac, two workers, one model each | 5.0 h | 1.71 | 5.2 h |
| One 64 GB Mac, the same | 5.0 h | 1.71 | 5.2 h |
| 48 GB and 24 GB, small model on the second | 4.3 h | 1.99 | 4.6 h |
| Two 48 GB | 4.4 h | 1.96 | 4.6 h |
| Three 48 GB | 3.0 h | 2.89 | 3.1 h |
| Four 48 GB | 2.3 h | 3.79 | 2.4 h |
| Four 24 GB | cannot run: the larger model fits on none | | |

- **A second worker on the same Mac is worth measuring before a second Mac.** Its gain rests on two assumptions: each of
  two simultaneous requests keeps 65% of its speed, and two test runs do not slow each other down.
- **More memory alone gives no speed here**, because both models already fit in 48 GB. It would allow a larger one.
- **A small second Mac is enough for the small model** in this mix. With other work it is not.
- **Good scaling with a backlog says nothing about need.** With normal arrivals the machines are mostly idle, as above.
- **Turns protect a small tenant.** When another tenant queues everything at once, its 95th-percentile wait is 7 minutes
  with turns and 4.2 hours without. The price is 20 model loads and 0.6% more time.

Every run is checked against a lower bound on the time (`least_ms`), and none had an overlapping or a double completion.

```bash
uv run gefi-model inference fleet --out experiments/capacity/fleet.json
```

## A broken worker and a busy project

`reliability.json` puts 4 × 80 tasks in the queue at once. In the first part one worker fails every inference job after
five seconds, from half an hour on and for four hours. Such a worker is always free, so it takes one job after the other.

| | One Mac: tasks lost | One Mac: finished in | Four Macs: tasks lost | Four Macs: finished in |
|---|---|---|---|---|
| Nothing broken | 0 of 320 | 4.8 h | 0 of 320 | 1.3 h |
| Broken, no rule | **224 of 320** | not comparable | **56 of 320** | not comparable |
| Broken, the worker rests | 0 of 320 | 9.4 h | 0 of 320 | 1.4 h |

In the second part one project of a tenant queues everything at once. The other project's 95th-percentile wait is
9 minutes on one Mac with turns and 2.1 hours without. On four Macs it is 1 minute and 25 minutes. On one Mac, turns
lower the share of jobs that find their model loaded from 67% to 63%.

```bash
uv run gefi-model inference reliability --out experiments/capacity/reliability.json
```

## Job queue

`Coordinator` is a durable queue on one host. The operator, not the worker, declares each worker's host, memory and models.
Messages are signed and numbered. A lease carries a fencing number, and the worker stops itself before the coordinator lets
the lease expire, so a lost worker never overlaps its replacement. It is a library: it opens no network port. Clocks may
drift but are assumed to run at about the same rate.

- **Backpressure:** the queue closes at a high mark and opens at a low one (`queue_busy`). Each tenant can have a limit of
  waiting and of running jobs. `pressure()` tells a caller how full it is, without naming anyone.
- **Turns:** the tenant with the fewest running jobs goes first, then the one served longest ago.
  Projects of one tenant take turns in the same way.
- **Worker health** (`health.py`, off unless a `Health` is given): after three failures in a row a worker rests for five
  minutes, then twice as long each time, up to two hours. After a rest it gets one job at a time. A finished job clears
  the record, a new start does not. A stop by a person, memory pressure and a shutdown do not count. A failed job goes to
  another worker first, for a minute, and comes last on the worker where it failed. `health()` shows each worker.
- **Waiting time:** `outlook(kind)` estimates how long a new job would wait, or says that too little is known.
- **Context:** `allocation.py` lists what each number of parallel slots would serve in the same memory. It proposes a
  setting, which is a new profile and needs its own measurement and approval.
- **Isolation:** a worker process runs one tenant at a time. A model that served another tenant is loaded again
  (`clean`), because its cache may hold that tenant's text.
- **Late work:** a job submitted with `start_within_ms` expires if nobody started it by then.

```bash
uv run gefi-model inference capacity --out experiments/capacity/simulated.json
```

The run takes about 20 seconds and reproduces the same digest.

## A long history

`queue-history.json` was **measured** on one Linux machine, unlike the simulations above. No model ran. 100 jobs wait
behind 1,000, 10,000 and 100,000 finished ones, for 4 tenants with 3 projects each. Each case answers 40 estimates and
40 claims.

| Finished jobs | Estimate p95, before | now | Claim p95, before | now | Lock held for a claim p95, before | now | Peak memory, before | now |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 7.7 ms | 0.25 ms | 4.3 ms | 5.6 ms | 3.2 ms | 4.8 ms | 46 MiB | 45 MiB |
| 10,000 | 108 ms | 0.21 ms | 15 ms | 4.6 ms | 14 ms | 3.3 ms | 55 MiB | 47 MiB |
| 100,000 | 808 ms | 0.16 ms | 116 ms | 3.6 ms | 115 ms | 2.8 ms | 139 MiB | 48 MiB |

- **An estimate reads no manifest any more.** Before, it decoded all of them: 100,100 in the last row. A claim still
  decodes those that wait or run, 61 here.
- **The database does the same work for every history**: 1,000 steps for an estimate and 2,200 for a claim. Before, it was
  2.2 and 3.5 million at 100,000 jobs. Milliseconds of a few vary with the load of the machine, as the first row shows.
- **The answers are the same.** `Plain` in `capacity/history.py` still reads everything. The tests play the same random
  requests to both, with equal times, restarts, expired leases, failing workers, limits and turns, and compare every
  reply, job and event.
- **Cost:** three indexes, 6.8 MiB for a file of 59 MiB. The first start with an old file of 100,000 jobs takes 0.26 s and
  locks it for that time.

The indexes hold nothing that the jobs do not hold. The kind of a job is read from its manifest, so no second copy can
go wrong.

- **Interrupted:** an index is built whole or not at all. The next start builds what is missing.
- **Check and repair:** `check()` lets SQLite compare jobs and indexes, and `rebuild()` makes the indexes again. Neither
  changes a job.
- **Going back:** an earlier version can use the file as it is. `DROP INDEX jobs_history`, `jobs_tenant_turn` and
  `jobs_project_turn` removes everything that was added. Without them all answers stay the same and get slow again.
- **Limits:** an estimate looks at 1 to 1,000 finished jobs. A manifest that is no JSON stops the start with
  `queue_manifest_damaged`, because the queue cannot tell what the job was.

```bash
uv run gefi-model inference queue-history --out experiments/capacity/queue-history.json
```

It takes about a minute. Times differ on every run. `same_answers`, steps and counts do not.
