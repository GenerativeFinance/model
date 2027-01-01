# Session 02 inference efficiency

The model comparison uses base `a9b092be2666ca94630866321841e7b743fd895a` and implementation
`ceed592b70f29a488bdacf8a11a74bd53a0d0bc7`. The pinned read-only product contract is GeFi commit `a81d26931d59006789e1157a0260df00c39da205`.
[Host limits](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/ci/intelligence/local_runtime/host_limits.py#L1-L18)

The four INT-09 compatibility tests passed at that pin and at product main
`f12a5ee394c9de6ccee896e7d6b2ba2d35013789`. They cover canonical digests, model and weight identity, a uniform
KV-cache estimate and the paired sign test. [Product main](https://github.com/GenerativeFinance/gefi/commit/f12a5ee394c9de6ccee896e7d6b2ba2d35013789)

## Deadline scheduling

Every `submit`, authenticated worker request, cancellation and pressure read can perform a deadline sweep inside a
SQLite write transaction. The state index previously visited all queued and leased jobs in each sweep. Three partial
indexes now cover start deadlines, lease expirations and held retries. They contain only applicable active jobs.
SQLite updates them within the job transaction. Deadline processing retains lease-before-start order and submission
order within each group. The coordinator can rebuild the indexes from the existing rows, including on an older
queue file. The previous binary can still open that file. Keep the durable jobs and event journal when rolling back.

The regression suite compares indexed and scan-based coordinators with identical randomized requests and restart
sequences. It compares all jobs and events, including retries, tenant and project turns, cancellation, priority and
hysteresis. A separate test reopens the queue with deadlines in reverse submission order. It checks the wake time,
expiry at the exact boundary, expiry order and preservation of jobs submitted without deadlines.

## Batch planning and exact context

ASCII input sizing uses the exact string length and avoids a temporary UTF-8 copy. Multilingual input still uses
strict UTF-8 encoding, including rejection of unpaired surrogates. Reranking still reserves query tokens per
document. Wire limits, framing allowance, result order and aggregate vector bounds apply as before. Requests still
use their validated input snapshot, and session-level authorization and result validation apply to every batch.

Context packing uses an exact tokenizer callback and propagates the highest data classification of selected evidence.
The context control checks observed prefix selection against linear assembly with the fixture tokenizer. It preserves
message order and the output reserve. No result or authorization decision is shared across tenants.

## Offline measurements

The deadline workload ran on Linux x86-64, Python 3.12.14 and SQLite 3.53.1. Each pair uses the same database and
performs 100 idle sweeps plus wake-up lookups with worker-health rules enabled. The fixed clock is earlier than the
nearest lease, start and retry deadline. The scan arm removes only the three new indexes. The first three rows
keep the active set fixed as terminal history grows. The fourth deliberately stresses a configured queue larger
than the default. Wall-time measurements share the runner with tests and show contention. SQLite instructions
count execution in a separate pass and are the primary comparison.

| Terminal jobs | Active jobs | SQLite instructions, scan / indexed | p50, scan / indexed | p95, scan / indexed | Extra disk |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 1,000 | 15,701 / 106 | 625 / 46 µs | 11,740 / 145 µs | 28 KiB |
| 10,000 | 1,000 | 15,701 / 106 | 7,508 / 41 µs | 61,830 / 627 µs | 28 KiB |
| 100,000 | 1,000 | 15,701 / 106 | 639 / 43 µs | 29,529 / 131 µs | 28 KiB |
| 100,000 | 10,000 | 156,326 / 106 | 121,235 / 46 µs | 529,394 / 247 µs | 144 KiB |

The exact base binary used 15,199 instructions with 1,000 active jobs and 151,324 with 10,000. The same-file scan
arm includes the explicit sort and null predicates in the new SQL. Index overhead grows with indexed active
jobs. Initial index creation still visits the table, and processing an actual burst of expirations remains
proportional to the number expiring. In a separate in-memory run where all 10,000 start deadlines were due,
SQLite used about 1.28 million instructions with the scan and 1.79 million with the indexes, including updates
to the job state and audit log. Both completed exactly 10,000 transitions with the same event digest, and the next
sweep processed zero. The indexes favor frequent checks with few due jobs and add write and ordering work to
large synchronized bursts.

Planning-only comparisons covered 16, 256 and 64 items at 512, 4,096 and 65,536 characters per item,
respectively. Both arms used the same synthetic texts, 101 timed rounds per case, and traced Python allocations
in a separate invocation. All 12 embedding and reranking plan digests matched, including batch boundaries and
reservations. The large ASCII embedding case fell from 66,793 to 1,276 peak Python allocation bytes. Reranking
fell from 67,017 to 1,532 bytes. Multilingual cases had the same allocations within 28 bytes. Short or multilingual
inputs show no consistent wall-time gain on this shared host.

The fixture context plans selected the same 100, 207 and 256 messages at 8,192, 16,384 and 32,768 tokens. The
existing packing algorithm used nine tokenizer passes in each case. The linear control needed 101, 208 and 256
passes. The observed prompt totals were 7,612, 15,860 and 19,624 fixture tokens, each with a separate 512-token
output reserve.

The four-worker contention fixture behind 1,000 terminal jobs gave each of four tenants 40 claims. It completed
159 leases, cancelled one leased job and cancelled one queued job without requeueing either. The fixture rejects
duplicate claims and enforces a running-job cap of one per tenant. Claim p95 was 965 ms on the shared runner.
This fixture uses multiple compatible profiles, so both the current coordinator and the joined placement control
had the same result and similar timing.

Mock batches completed all nine workloads in each of six runs. For 1,000 inputs, embedding used 16 calls per
workload and reranking used four, with p95 of 334 ms and 139 ms, respectively. Their receipts charged 165,987
and 228,987 aggregate fixture tokens across the nine workloads. These include script execution and local receipt
I/O. The paired scalar/batch result comparisons and refusal tests cover result order, model identity, malformed
responses, interrupted calls and permission withdrawal.

## Reproduction

Run in the locked Python environment. For a baseline, repoint `PYTHONPATH` to `src` from the exact base SHA while
continuing to use these benchmark scripts. Use a quiet runner for wall-time comparisons. The deadline script also
runs a same-file control with the three new indexes removed, after compacting each variant with `VACUUM`.

```bash
export PYTHONPATH="$PWD/src:$PWD/tests"
uv run python -m inference.benchmark_queue_deadlines
uv run python -m inference.benchmark_queue_deadlines --burst
uv run python -m inference.benchmark_batch_planning
uv run python -m inference.benchmark_advanced context
uv run python -m inference.benchmark_queue_selectivity --histories 1000 10000 100000
uv run python -m inference.benchmark_batches embedding 1000 batch
uv run python -m inference.benchmark_batches reranking 1000 batch
uv run gefi-model inference fleet --out /tmp/gefi-session02-fleet.json
uv run gefi-model inference reliability --out /tmp/gefi-session02-reliability.json
uv run gefi-model inference hardware --source-revision "$(git rev-parse HEAD)"
```

## Qualification and retained state

The fleet and recovery reports reproduced byte for byte. Across six seeds of 150 input tasks, each runnable
configuration accepted 734 tasks. The simulation estimated 8.59 hours and $0.00638 compute per accepted task for
one 48 GiB host and one worker. Two workers on that host took 5.02 hours and $0.00372. Four 48 GiB hosts took
2.27 hours and $0.00669. On four 24 GiB hosts the large workload could fit on none of them. These prices exclude
modeled review and delay. [Fleet assumptions and results](fleet.json) · [Failure and recovery scenarios](reliability.json)

The local readiness check exited 3. It reported no hardware approval, an absent Apple GPU, an unknown GPU wired
memory limit and an absent runtime. Zero models qualified and zero downloads were recorded.

The SQLite cases measure local scheduler work. The embedding, reranking and context cases use synthetic text and
scripted backends or tokenizers. Fleet estimates use declared model fit, contention, power, price and review effort.
Real accepted-task costs, GPU utilization, KV-cache behavior, quantization-related quality, model-switch overhead
and inter-host performance remain unmeasured. They require authorized model artifacts and execution on approved
hosts, representative workloads and independent evaluation. Keep live models disabled pending that evidence.

Completed-job records and the audit journal keep growing on disk. The deadline indexes exclude them. Full exports and
integrity checks still scale with retained history. Archival and pruning need a retention policy that preserves replay,
idempotency, job identity and project-turn evidence. The admission counter and placement still examine active jobs,
and the scheduler processes every job that actually becomes due. This change targets the idle sweep and wake-up path.
