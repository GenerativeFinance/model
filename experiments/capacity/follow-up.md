# Capacity, batch limits and compute economics

The base is `ba8182486fbc04d1fcf0ba896c5049e3fc1bb476`. The implementation is
`c39b103b32e4bb67129ec0789080b31eaab25e3e`. Queue history indexes and ordinal-validated batch splitting are already in
main from [#199](https://github.com/GenerativeFinance/model/pull/199) and
[#197](https://github.com/GenerativeFinance/model/pull/197). These results use the existing paths.
The read-only GeFi reference was checked against the pinned host-limit contract and current product main.
[Pinned host limits](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/ci/intelligence/local_runtime/host_limits.py#L1-L18)
[Product main](https://github.com/GenerativeFinance/gefi/commit/b621b744b6a25c64ccb1082c16def2f62c78b10f)

## Scheduling and memory

- The operator can set priority 0 through 2 at first submission. The number applies after tenant and project turns,
  within eligible work for the selected project. Aging takes precedence once the next job in that turn has waited
  ten minutes. Priority neither preempts a lease nor changes the signed worker manifest. Resubmission with a different
  priority conflicts. Existing backpressure and per-tenant limits continue to apply.
- Pending start deadlines wake the queue even when no lease is running. Cancellation still terminates waiting jobs
  immediately and fences leased work when the worker stops or its lease expires.
- A resident model and its running jobs reserve the largest recorded weight estimate for the same profile. A replacement
  process waits for the previous instance's leases to expire. Neighbours on the same host still see that memory booked.
  An eligible next job can reuse the runtime within a tenant. A change of tenant requires a clean load.
- Worker sequence and lease state change in the same SQLite transaction. One claim reuses its worker-health snapshot and
  does not repeatedly decode a retry's manifest. At a fixed active set, the history and project-turn queries still use
  covering indexes. Active claims visit the waiting and leased rows.

The baseline admitted a second request against a 12-unit host budget despite 14 units of demand, because it used the
smaller follow-up weight estimate. It also reported no wake-up for a queued start deadline. The regression tests cover
both controls, priority across tenants and projects, cancellation, and recovery after worker replacement.

## Embedding and reranking

One transport batch is limited to 256 KiB of UTF-8 input, with at most 64 embedding items or 256 reranking items. A
reranking query and the largest individual document must fit together. An operation keeps at most 1,048,576 embedding
values across batches. Dimensions known from a loaded model can reject the operation before a transport call. For a
first request, the first bounded reply establishes the dimension or is refused. No partial result is returned.

The validated input snapshot is used for every split request. A batch that consumes more tokens than estimated is
charged at the reported count. Work stops once another batch would exceed the allowance, and an observed overrun
returns a refusal even if it occurs on the final batch. Existing permission, withdrawal, cancellation, timeout, model
identity, vector and ordinal checks remain in the session path. The benchmark runs with caching disabled.

The baseline failed five adversarial controls covering the wire limit, input mutation, aggregate output size, and
measured token overruns before and during follow-up batches.

## Local measurements on synthetic work

The [measurement record](follow-up-measurements.json) contains the raw observations. The Linux queue benchmark uses
100 waiting jobs, four tenants, three projects and 40 completion rounds per history size. Five percent of the terminal
history records are synthetic failures. Each round estimates, claims and completes one job. SQLite VM-step counts are
sampled in units of 100. Queue p95 wait uses the fixture clock. Latency and throughput use wall time on the shared runner.

| Terminal history | Outlook p95 base / candidate | Claim p95 base / candidate | Candidate claim lock p95 | Candidate jobs/s | Candidate peak RSS |
|---:|---:|---:|---:|---:|---:|
| 1,000 | 0.52 / 0.62 ms | 32.01 / 11.42 ms | 10.74 ms | 102.7 | 14.6 MiB |
| 10,000 | 0.70 / 0.38 ms | 45.95 / 7.76 ms | 7.42 ms | 118.8 | 17.3 MiB |
| 100,000 | 0.70 / 0.71 ms | 20.91 / 25.95 ms | 25.53 ms | 58.9 | 17.7 MiB |

All three sizes returned the same answer digests as indexed main and the whole-history reference. Across sizes the
candidate outlook took 1,000 VM steps and decoded zero manifests. Claims took 2,300 steps and decoded 61 manifests,
compared with 2,200 steps and 61 decodes on indexed main. At 100,000 jobs, the whole-history reference decoded 100,100
manifests for one outlook and spent about 2.3 million VM steps. The candidate index overhead was 6.8 MiB at that size.
The candidate replay completed all 40 foreground attempts at each size, with a synthetic p95 queue wait of 18.836 s and
a Jain service-share index of 1.0 across the four tenants. This workload used default priorities. Absolute timings varied
by run, and the 100,000-row claim p95 was higher than indexed main in the paired run.

The batch benchmark ran nine workloads per row through a loaded mock session, including validation, receipt writes and
local I/O. Each cell gives individual / batched. All 20 runs had zero failed workloads and every pair returned the same
ordered results.

| Task | Items | Runtime calls per workload | p50 latency | p95 latency | Items per wall second |
|---|---:|---:|---:|---:|---:|
| Embedding | 1 | 1 / 1 | 3.2 / 1.7 ms | 7.4 / 2.9 ms | 268 / 515 |
| Embedding | 16 | 16 / 1 | 45.5 / 2.1 ms | 61.2 / 4.0 ms | 338 / 6,875 |
| Embedding | 64 | 64 / 1 | 427 / 2.8 ms | 530 / 7.5 ms | 156 / 17,424 |
| Embedding | 256 | 256 / 4 | 1,085 / 12 ms | 2,632 / 25 ms | 187 / 19,251 |
| Embedding | 1,000 | 1,000 / 16 | 11,627 / 86 ms | 14,699 / 455 ms | 90 / 7,367 |
| Reranking | 1 | 1 / 1 | 33.8 / 9.0 ms | 92.6 / 32.0 ms | 30 / 99 |
| Reranking | 16 | 16 / 1 | 141 / 8.6 ms | 218 / 23 ms | 104 / 1,618 |
| Reranking | 64 | 64 / 1 | 637 / 10.8 ms | 1,010 / 41.8 ms | 90 / 4,587 |
| Reranking | 256 | 256 / 1 | 3,396 / 7.4 ms | 3,621 / 27.5 ms | 78 / 26,680 |
| Reranking | 1,000 | 1,000 / 4 | 4,290 / 9.3 ms | 8,408 / 17.6 ms | 197 / 103,965 |

The one-item arms use the same operation path and show the timing noise on this host. Mock setup and load took 3 to
27 ms. Whole-process peak RSS was 43.5 to 48.8 MiB. The mock embeddings have eight dimensions. The separate
4,096-dimensional regression covers the aggregate output limit. Actual model, energy and reviewer costs were unmeasured.

## Simulated Apple Silicon fleet

These are six seeds of 150 synthetic tasks each, with idle reviewers and a saturated backlog. Compute includes
declared hardware allocation and modeled electricity. Total adds modeled review and delay. The per-accepted figures
divide pooled costs, including failed attempts, by the pooled accepted count. Each runnable arrangement accepted 734
tasks both with and without a simulated crash.

| Arrangement | Backlog cleared | Compute per accepted task | Total per accepted task | Compute with crash |
|---|---:|---:|---:|---:|
| One 48 GiB, one worker | 8.59 h | $0.00638 | $24.55 | $0.00671 |
| One 48 GiB, two workers | 5.02 h | $0.00372 | $21.84 | $0.00385 |
| 48 GiB and 24 GiB | 4.32 h | $0.00641 | $21.15 | $0.00673 |
| Four 48 GiB | 2.27 h | $0.00669 | $19.51 | $0.00701 |
| Four 24 GiB | Larger model cannot fit on any host | — | — | — |

The crash replay requeued six leases per runnable arrangement with zero unfinished tasks. In the separate flood
simulation, turns reduced the small tenant's p95 wait from 4.16 h to 6.87 min with 20 cache-cleaning reloads. The
normal-arrival economics and failure-only simulations reproduced byte for byte. [Fleet assumptions and results](fleet.json)

## Qualification and rollback

The fleet timings, costs, power and contention inputs are declared. The hardware profiles are declarations and the
checked-in qualification matrix contains zero measured entries. Keep a single host pending measured host reserve,
steady and cold model throughput, energy, review time, network and lease recovery on approved machines, with approved
model rights and independent review. An expired lease fences publication. Overlap prevention still relies on workers
stopping at their local lease deadlines.

The priority migration adds one durable column with a zero default. The older coordinator can read the database and
will ignore priority. Drain or fence active leases and back up the queue before changing binaries, and account for any
nonzero priority jobs that would change order. Keep the signed job and completion records intact. Batch rollback also
restores the older payload, output and token behavior. Withdraw affected capacity evidence if its bounds no longer hold.

## Reproduce

Use the locked project environment. On the local runner, the test fixture needs a private writable temporary directory.
The batch benchmark uses the real session and log path with a mock backend.

```bash
evidence_dir="$(mktemp -d)"
base=ba8182486fbc04d1fcf0ba896c5049e3fc1bb476
git worktree add --detach "$evidence_dir/base" "$base"
PYTHONPATH="$evidence_dir/base/src" .venv/bin/python -m gefi_model inference queue-history \
  --out "$evidence_dir/base-queue.json"
uv run gefi-model inference queue-history --out "$evidence_dir/queue.json"
for checkout in "$evidence_dir/base" "$PWD"; do
  PYTHONPATH="$checkout/src" .venv/bin/python - <<'PY'
import json
from concurrent.futures import ProcessPoolExecutor
from gefi_model.adapters.inference.capacity.history import SIZES, measure

for size in SIZES:
    with ProcessPoolExecutor(1) as pool:
        print(json.dumps(pool.submit(measure, size, False).result()))
PY
done
uv run gefi-model inference capacity --out "$evidence_dir/capacity.json"
uv run gefi-model inference fleet --out "$evidence_dir/fleet.json"
uv run gefi-model inference reliability --out "$evidence_dir/reliability.json"
for task in embedding reranking; do
  for size in 1 16 64 256 1000; do
    for mode in individual batch; do
      PYTHONPATH=tests:src uv run python tests/inference/benchmark_batches.py "$task" "$size" "$mode"
    done
  done
done > "$evidence_dir/batch-runs.jsonl"
git worktree remove "$evidence_dir/base"
```
