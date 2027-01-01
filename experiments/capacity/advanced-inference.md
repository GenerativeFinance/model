# Advanced inference and capacity rehearsal

The included benchmarks measure Python, SQLite and scripted transports on public synthetic work.
The evidence is marked `integration: mock`. Apple Silicon capacity figures are simulations. The scorecard separates
routing correctness, financial arithmetic, explanatory evidence, regime classification and adapter throughput.

## Mixed queue selection

Promoting the waiting profile to a partial SQLite expression index lets a worker read compatible queued manifests
in original submission order. A validated execution job has an empty profile key. An inference job carries its profile
digest. The existing placement logic still applies memory, tenancy, retries, probation, priority, age and load decisions
to the original manifests. The expression is maintained in the job transaction. Its index contains only queued rows.

These measurements compare the previous indexed-history implementation with the new lookup. Each case starts with 500
queued jobs, 46 compatible with the measured worker, four tenants, three projects and 40 completion rounds. Both
implementations produced identical response digests and completed all work. The sample of SQL VM instructions,
rounded to units of 100, is taken after those 40 rounds.

| Finished jobs | Old / new claim p95 | Old / new claim lock p95 | Old / new outlook p95 | Old / new jobs per second |
| ---: | ---: | ---: | ---: | ---: |
| 1,000 | 9.17 / 2.59 ms | 8.83 / 1.71 ms | 0.67 / 0.71 ms | 147.8 / 521.0 |
| 10,000 | 11.28 / 3.50 ms | 10.93 / 3.28 ms | 1.39 / 1.57 ms | 116.9 / 333.4 |
| 100,000 | 15.05 / 3.85 ms | 14.41 / 2.83 ms | 1.33 / 1.63 ms | 98.3 / 369.3 |

At every history size, outlook decoded zero manifests and took 4,600 VM steps in both implementations. The sampled
claim path went from 461 to seven JSON manifest decodes and from 14,500 to 3,400 VM steps. SQLite used
`SEARCH jobs USING INDEX jobs_waiting_profile (<expr>=?)` and sorted matching positions. The previous path searched
`jobs_state` and decoded the waiting manifests in Python. At 100,000 finished jobs peak process RSS was 19.6 MiB
before and 18.5 MiB after. The allocated database difference was 40 KiB for the new index in that replay. These are
descriptive local timings. Outlook wall time rose in these measurements despite identical counted work.

Seeded scheduler differential tests include duplicate requests, ties, different worker profiles, lease expiry,
cancellation, tenant admission, health, restarting and rollback. The whole-history reference retains the active scan.
The existing oldest/newest history benchmark complements the mixed workload with 100 queued jobs and a worker that
supports the full workload. The new measurements cover the additional active-queue bottleneck.

SQLite can resolve placement with the partial index removed. Verify the queue with its integrity check and use
`Coordinator.rebuild()` after taking the queue out of service if the indexes need repair. Rebuild is transactional.
For rollback, stop new dispatches, fence or drain active leases, and use the prior coordinator with the current
job records. An unused partial index may be dropped with `DROP INDEX IF EXISTS jobs_waiting_profile`. Earlier
job manifests and completions use their existing format.

## Planning and transport

The context fixture uses 255 optional segments and one required segment. It charges four framing tokens per message
and counts the separated words in the message body. The planner and an exhaustive prefix control retained identical
messages. The measured tokenizer calls at 8K, 16K and 32K were 9 in each case, versus 101, 208 and 256 for the
linear control. At 8K the plan kept 100 segments and used 7,612 fixture prompt tokens with 512 reserved for output.
The planner traversed 0.56 MB of tokenizer input in that case, versus 3.51 MB for the exhaustive control.
These are fixture token counts. A deployed tokenizer and chat template require their own receipts.

The guarded llama.cpp transport ran against the scripted local Unix-socket server. Five cold loads gave a 159 ms
median. Across 100 warm synthetic requests, first-token latency was 0.83 / 2.28 ms at p50 / p95 and end-to-end latency
was 3.63 / 7.13 ms. The worker reported a 14.9 MiB peak high-water mark. The cancellation drill stopped in 5.41 ms
and the following request succeeded. The fixture emits a fixed 201-token reply. Its throughput measures local
stream handling, with real model throughput unavailable.

Embedding and reranking were measured at 1, 16, 64, 256 and 1,000 items with five workloads per arm.
Ordered outputs matched and all paired workloads completed. At 1,000 items, bounded batching uses 16 embedding and
four reranking calls per workload, from 1,000 each. The benchmark reports p50/p95, process RSS, throughput, fixture
tokens and charged tokens. Equal output digests and lower call count support batching on that fixture. Input tokens
are still charged per item, including the repeated reranking query. Real model quality and dollars per accepted
request are unavailable.

## Model-selection scorecard

The scorecard keeps live selection empty. These paths are the smallest candidates to put through the next review
given the evidence from the named capability only.

| Capability | Rehearsal choice | Evidence or gate |
| --- | --- | --- |
| Exact financial amount | Pinned deterministic calculator | Use exact amounts and reviewed input semantics. The explanation fixture treats a new one-cent discrepancy as a regression. |
| Financial explanation | Deterministic receipts with authorized retrieval where needed | On the scripted gain example, tools accepted 16 of 32 and retrieval accepted 32. The specialist also accepted 32. A withdrawn source blocks the evidence path. The synthetic accepted-task prices and review times in the report are declared examples. |
| Tool routing | Existing rule control | Both frozen routing arms got 71 of 82 correct. Both made correct proposals on 18 of 25 answerable cases, recorded zero unsafe proposals in this replay and used zero model tokens. |
| Market regime | Threshold rehearsal control | Compact learned arms increase balanced accuracy in some groups. The held-time pooled arm rose from 58.9% to 78.3%, with coverage falling from 82.8% to 81.7%. An alternative must have complete pairs and preserve coverage and applicable accuracy in every declared holdout before its footprint and CPU cost matter. Single-class holdouts use class recall. |
| Embedding and reranking | Bounded mock batching | Paired outputs and complete workloads check the adapter limits. Candidate models require independent retrieval-quality evidence. |

The deterministic contracts were checked at the read-only GeFi pin `a81d26931d59006789e1157a0260df00c39da205`.
The host-limit and budget file blobs match audited product main `1b134dd59f1398e8264b7fb51e5cb3c15a38a809`.
[Host limits](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/ci/intelligence/local_runtime/host_limits.py#L1-L18)

The three Apple Silicon RAM classes, five candidate models, both runtimes and three context sizes are read from
the existing qualification matrix. All 90 rows are unavailable or refused. Compare MLX and llama.cpp after obtaining
an approved observed host, model rights and exact already-present artifact. Run equivalent quantization and context,
with independent financial holdouts and a measured sustained-load profile. Future native Python or Rust engines need
pinned parity on minor units and refusal semantics before comparing end-to-end CPU cost and memory.
The simulated fleet still points to a single host pending measured throughput, memory reserve, energy and reviewer
cost. The one-worker 48 GiB scenario estimated $0.00638 compute and $24.55 total per accepted task, under declared
prices and review assumptions. Its simulated crash requeued six leases with zero unfinished tasks. The four-host
24 GiB case refused a job that exceeded each host's memory. These replays cannot establish measured costs or a
purchase case. Use the existing [hardware procedure](../../profiles/apple-silicon-benchmark.md).

## Reproduce

Run from the root with locked dependencies. Save the evidence outside the checkout. The scripts use public fixtures.
Use a short temporary directory for the Unix socket. The queue database is disposable.

```bash
export PYTHONPATH=tests
evidence_dir="$(mktemp -d)"
uv run python tests/inference/benchmark_advanced.py queue > "$evidence_dir/queue.json"
uv run python tests/inference/benchmark_advanced.py context > "$evidence_dir/context.json"
uv run python tests/inference/benchmark_runtime.py > "$evidence_dir/runtime.json"
uv run python eval/routes/benchmark.py --replay 10 > "$evidence_dir/routing.json"
uv run python tests/inference/benchmark_market_regimes.py > "$evidence_dir/regimes.json"
uv run gefi-model eval arms > "$evidence_dir/arms.json"
for mode in individual batch; do
  for task in embedding reranking; do
    for size in 1 16 64 256 1000; do
      uv run python tests/inference/benchmark_batches.py "$task" "$size" "$mode" --rounds 5
    done
  done
done > "$evidence_dir/batches.jsonl"
uv run python -c 'import json,sys; print(json.dumps([json.loads(line) for line in sys.stdin]))' \
  < "$evidence_dir/batches.jsonl" > "$evidence_dir/batches.json"
uv run gefi-model inference fleet --out "$evidence_dir/fleet.json"
uv run gefi-model inference reliability --out "$evidence_dir/reliability.json"
uv run gefi-model inference capacity --out "$evidence_dir/capacity.json"
uv run python tests/inference/benchmark_scorecard.py "$evidence_dir" --out "$evidence_dir/scorecard.json"
uv run pytest -q tests/inference/test_queue_history.py tests/inference/test_advanced_scorecard.py
```

The report hashes each source report, including timing and resource measurements. A fresh measurement should preserve
the fixed workload and outcome identities while timing-dependent hashes may change.
