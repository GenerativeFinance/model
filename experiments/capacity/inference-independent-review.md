# Independent inference capacity review

This review replays [PR #314](https://github.com/GenerativeFinance/model/pull/314) at head
`bf7efb2562eeda126b4f546ceb18a0da20b502ca` and uses model main
`699019d6e04992da2be629201796fd5bb1ca2e40` as the implementation baseline. All workload and backend evidence
is synthetic (`integration: mock`). Wall time and process memory describe the Linux rehearsal.

## Queue selection

The replay produced identical answer digests for the active scan and the PR #314 query at 1,000, 10,000 and
100,000 finished jobs. With 46 compatible jobs out of 500 at the start, the claim sampled after 40 rounds
decoded 461 versus 7 manifests and ran about 14,500 versus 3,400 SQLite VM instructions. Outlook ran about 4,600
in both arms with zero manifest decodes. Those counts held at all three history sizes.

The new replay holds queue size, history and submission order fixed within each workload. The controls are an
active-state scan with history indexes enabled and PR #314's profile-index join. The new path uses an equality
lookup when a worker has one eligible profile, including the empty profile for execution-only work. The
existing index can stream matching positions in order, and the query still works if the index is removed.
Multiple profiles use the existing join and sort. All arms pass the requested manifests to the same placement
logic, and the replay compares every sequential claim and outlook response.

The 500-job workloads ran 40 rounds at both history sizes. Each VM and manifest count below is from a claim
sampled after the timed rounds. Counts matched across history sizes and all eight sets of response digests
matched across the three implementations. SQLite 3.53.1 used the profile index with an in-order lookup for
the one-profile path. PR #314's join used the same index with a temporary B-tree for ordering.

| Workload | Compatible at start | Claim VM steps, scan / #314 / ordered | Manifest decodes, scan / #314 / ordered |
| --- | ---: | ---: | ---: |
| Sparse, one profile | 46 | 14,500 / 3,400 / 3,200 | 461 / 7 / 7 |
| Half compatible, two profiles | 250 | 14,500 / 13,600 / 13,600 | 461 / 211 / 211 |
| All compatible, one profile | 500 | 14,500 / 26,400 / 15,000 | 461 / 461 / 461 |
| All compatible, two profiles | 500 | 14,500 / 26,500 / 26,500 | 461 / 461 / 461 |

At 100,000 finished jobs, maintaining the profile index used 40–44 KiB beyond the indexed-history control.
Peak process RSS across those twelve cases was approximately 18.6–19.8 MiB. Fully compatible queues
decoded the same manifests with either path. For one profile, the equality lookup removed about 43% of
claim VM instructions from PR #314's dense replay, leaving 15,000 versus 14,500 for the scan.
For two profiles, the join still runs about 83% more VM instructions than the scan on this fully compatible
queue. The half-compatible join did about 6% less VM work than the scan and decoded 54% fewer manifests.
In the half-compatible fixture only two of four tenants had eligible jobs. Both received 20 of the 40 claims.

Wall-time tails varied under shared-host load, including across controls with identical queries. At 100,000
finished jobs, sparse claim p95 was 25.8 / 42.0 / 32.9 ms for the scan, join and equality lookup. Dense
single-profile p95 was 95.7 / 135.7 / 410.1 ms. The SQL instruction and decode counts establish the
work reduction. These timings do not establish an end-to-end speedup on dense queues.

Four concurrent workers use separate SQLite connections. The benchmark synchronizes before claiming, then
again while all four leases are held. Every round gives one place to each of four backlogged tenants with
a one-lease cap. The test records the actual job, tenant, terminal state, fence and result for each claim.
It cancels one queued and one leased job. The queued job records zero attempts and the leased job records
one attempt, stops extending its lease and refuses completion. The test checks the durable terminal states
and verifies the database with SQLite's integrity check.

Each contention arm started with 640 waiting jobs, split across two covered profiles (half the jobs) and a
third profile served by an idle worker. Each arm completed 159 jobs with 40 claims per tenant and two
cancellations including the queued cancellation. The run found zero duplicate leases or result publications.
The sampled p95 includes database lock acquisition and is descriptive under shared-host load.

| Finished jobs | Claim p95, scan / #314 / ordered |
| ---: | ---: |
| 1,000 | 621.6 / 474.9 / 319.1 ms |
| 100,000 | 441.1 / 369.8 / 163.8 ms |

These workers all support two profiles, so the two indexed arms use the same claim query. Their timing
difference estimates replay variability and cannot be attributed to the single-profile change.

## Context, streams and batched work

The bounded context plan and exhaustive control retained the same segments at 8,192, 16,384 and 32,768
fixture tokens, with 512 reserved for generation. The plan made nine tokenizer calls in each case,
versus 101, 208 and 256. The remaining-allowance tests cover required context, optional dropping
and a terminal usage overrun that is charged and returns a refusal. Stream regressions exercise duplicate or
missing terminal events, out-of-order frames, interrupted transport, cancellation followed by another
request, and common parser limits using mock backends and scripted subprocesses.

A batch's existing estimate already reserves eight framing tokens per input for accounting.
Planning now includes that reserve in the per-item context check too. Reranking includes the UTF-8 bytes
of the repeated query on every document. A later oversized item refuses the entire operation before the first
backend call. For a 4,096-token fixture, a six-byte query leaves 4,082 bytes for each document. The test
accepts the boundary and rejects one additional byte, with zero calls and zero charged tokens on refusal.
Item count, request text bytes, aggregate input and vector dimensions keep their existing limits.
The UTF-8 bound and framing reserve depend on the target tokenizer and template. A runtime must validate
those assumptions and verify usage and truncation behavior before qualification.

The scripted Unix-socket run had a median cold start of 174 ms over five launches. Across 100 warm
requests, p95 first-token and end-to-end times were 11.8 and 25.9 ms. The child process high-water mark was
14.9 MiB. Cancellation completed 6.0 ms after it was requested, followed by a successful request.
These are transport and test-host measurements of a fixed 201-token reply.

The 20 vector arms (five sizes, scalar and batch, embeddings and reranking) produced identical
paired output digests at every size and completed five workloads per arm. At 1,000 items, each workload
used 16 embedding and four reranking backend calls with batching, compared with 1,000 scalar calls each.
Five paired runs charged 92,215 tokens in each embedding arm and 127,215 in each reranking arm.
The fixture's p95 elapsed time at that size was 7,946 to 52 ms for embeddings and 5,686 to 13 ms for reranking.
These times include Python and receipt writes. The batch arms held roughly 36 MiB RSS, including the
Python process, without a model loaded.

The read-only INT-09 compatibility suite uses GeFi commit
[`a81d26931d59006789e1157a0260df00c39da205`](https://github.com/GenerativeFinance/gefi/commit/a81d26931d59006789e1157a0260df00c39da205)
and checks canonical digests, weight identity, uniform KV cache estimates and the paired sign test. The
authorized Drive folder returned a proxy CONNECT 403 on a reachability check. This fixture-based replay used
no material from it.

An offline wheel installed into a fresh environment passed the ordered lookup and reranking context checks outside
the checkout. The installed schema command also matched a copy of the published schema directory.

## Deployment comparison

The scorecard's `runtime_comparison` adds a machine-readable comparison checklist. Pair measurements within
the same capability, fixed workload, independent case set, host class and concurrency. Bind each result to
the runtime build, artifact, numeric precision or quantization, tokenizer and template, context, applicable
rights and authority. Treat CPU and Apple device measurements as separate strata. For each configuration,
establish exact amounts, receipts and refusal behavior first. Apply independent per-holdout quality and
coverage thresholds, then exercise deadlines, cancellation and restart under sustained load before ranking
qualifying measurements by latency, device-and-host memory and cost.

| Candidate | Rehearsal scope | Next comparator |
| --- | --- | --- |
| Python | Deterministic calculations, context planning and queue coordination | Use the existing implementation as the control. Measure the end-to-end CPU and allocation breakdown before replacing a component. |
| Rust | Native candidate for a measured deterministic hotspot. Implementation and paired measurements are unavailable. | Require exact currency, unit, period, amount and refusal parity with the pinned calculator, then include process or FFI boundary costs in CPU and RSS comparisons. |
| MLX | Scripted worker protocol, cancellation and version/error regressions | Use an approved Apple Silicon host with an exact approved local artifact. Record wired memory and phase-specific throughput under memory pressure. |
| llama.cpp | Scripted Unix-socket generation and bounded vector adapters | Test pinned CPU and Apple builds as separate targets. Use the same permitted tasks, tokenizer semantics, output constraints and representative concurrency. |

Per-accepted-task cost uses the costs of all attempts, including failed attempts, plus tool and reviewer
effort divided by independently verified accepted tasks. With zero accepted tasks or missing cost input,
report cost as unavailable. Queue throughput and fixture token rates cannot supply energy price, reviewer
time, model quality or a hardware purchase case. All production choices remain empty. A live result still
requires human approval, current rights, a verified local artifact, observed hardware and independent
holdout evidence. Use the existing [hardware protocol](../../profiles/apple-silicon-benchmark.md).

## Follow-up priorities

1. Validate input framing and truncation for each authorized vector runtime before using context-bound inputs.
   Collect per-request token receipts and check whether batch usage is complete. Retain the conservative
   estimate when exact token accounting is unavailable.
2. Profile the compare-and-sort path with several eligible profiles and dense active queues. Test ordered
   merging of per-profile cursors against the active scan and the current join before adopting it.
   Preserve placement, submission order and tenant caps across cancellation and restart.
3. Isolate remaining dense-queue work by measuring placement and expiration separately from SQLite sorting.
   Run longer multi-process contention drills with mixed representative traffic, queue depth, retries and
   expired leases. This four-connection drill covers overlapping claims and cancellation, with operational
   throughput and long-run fairness still open.
4. Collect approved per-runtime hardware measurements and independent financial acceptance results before
   comparing real deployment cost. Keep the existing approval and capability gates in place.

## Reproduce

From the repository root with locked dependencies, use a short private temporary path for socket-backed runs.

```bash
export PYTHONPATH=tests
export TMPDIR="$(mktemp -d)"
out="$(mktemp -d)"
uv run python tests/inference/benchmark_queue_selectivity.py --histories 1000 100000 --rounds 40 > "$out/selectivity.json"
uv run python tests/inference/benchmark_advanced.py context > "$out/context.json"
uv run python tests/inference/benchmark_runtime.py > "$out/runtime.json"
for task in embedding reranking; do
  for size in 1 16 64 256 1000; do
    for mode in individual batch; do
      uv run python tests/inference/benchmark_batches.py "$task" "$size" "$mode" --rounds 5
    done
  done
done > "$out/batches.jsonl"
uv run pytest -q tests/inference/test_queue_history.py tests/inference/test_batches.py \
  tests/inference/test_protocol.py tests/inference/test_remaining_tokens.py tests/inference/test_advanced_scorecard.py
```

Generate the full runtime comparison using the inputs from the
[advanced scorecard procedure](advanced-inference.md#reproduce). The test matrix and digests can be rerun
independently of local wall-time measurements.
