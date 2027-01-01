# GeFi capability portfolio

[Capability contracts](next-stage-contracts.v1.json) specify inputs, features, outputs, proposed resource targets,
independent evaluation criteria, fallbacks and the next trial for 12 capabilities.
[The machine-readable scorecard](next-stage-scorecard.v1.json) binds those contracts to the benchmark reports by SHA-256.
It extends the [PR #314 benchmarks](advanced-inference.md) and keeps all candidate selections disabled. The budgets are
review targets for the named workload. Model resident memory, cold-load latency and inference cost require separate
measurements on the approved runtime.

## Recommended sequence

| Capability | Smallest approach to trial | Evidence and stopping rule |
| --- | --- | --- |
| Exact amounts | Pinned deterministic calculator | GF-M38 passed the 91-case synthetic product replay. It includes 85 cases with hand-derived values. Require exact units, periods and bounds. Profile CPU and serialization before considering Rust. |
| Recorded charts | Native table and deterministic verifier | The image benchmark’s table path was under 1 ms median at all three fixture sizes. Preserve exact values, row identity and missingness through the authorized table port. |
| Financial questions | Existing rule router | Both alternatives answered 71 of 82 correctly with zero unsafe proposals. Median was 1.11 ms for the rule control and 1.43 ms for the whole-question alternative. Compare bounded language-model proposals only on independently labelled residuals. |
| Economic retrieval | Rights-checked graph with lexical fallback | At 5,048 sources, lexical, entity and graph modes found 14, 20 and 31 of 31 relevant references. Entity and graph found all eight counterevidence references. Graph warm p50/p95 were 1.19/5.06 ms. Independently test wrong-country, stale and adverse evidence before adding a vector component. |
| Embedding and reranking | Bounded adapters behind retrieval controls | A 1,000-item scripted workload used 16 embedding and four reranking calls with batching. Ordered result digests matched individual requests. Measure incremental citation and ranking quality on exact eligible candidates before using an approved artifact. |
| Market patterns | Deterministic trailing event detector | The 10,000-slot streaming and batch runs emitted the same 303 event IDs. Stream used 27.57 MiB peak process RSS and batch used 30.00 MiB. Historical labels and future outcomes require separate evaluation. |
| Market regimes | Threshold control | No learned arm matched coverage and applicable accuracy across all declared holdouts. Retain regularized softmax and the forward filter as disabled trials. Inspect each market, calibration and transition delay before comparing footprint. |
| Macro forecasts | Naive and seasonal controls | In the held-out economy, the bridge improved paired error in nine cells, regressed in five and had two incomplete comparisons. Ridge improved eight and regressed in eight. Seasonal improved four and regressed in 12. The lab took 0.58 s median CPU for 512 synthetic forecasts. Keep gaps and vintage differences in the denominator. |
| Scenario analysis | Deterministic conditional simulation | The pinned scenario component matched eight replay cases. All outcomes are hypothetical. Separate propagation timing from forecast fitting before setting a runtime budget. |
| External chart images | Native table first, then bounded local OCR trial | All 22 retained estimates per resolution contained the synthetic table value. Eleven cropped requests per resolution abstained. The OCR responses were scripted. Compare approved OCR with a multimodal candidate on the same held-out layouts only if OCR leaves useful residuals. |
| Financial narratives | Verified receipts with authorized retrieval | The scripted explanations matched the retrieval arm on the favorable example. Bound candidate calls by context and output tokens. Verify every amount and citation after generation, and withhold unsupported claims. |

For a capability that passes its independent quality and safety gates, compare p95, peak resident memory, cold-start
cost, accepted-task cost and reviewer time at the target concurrency. Select the least expensive implementation that
preserves the required coverage. Include refusals, timeouts and retries in the denominator. Repeat the held-out
comparisons when the model, quantization, tokenizer, runtime, financial contract or source rights change.

## Verified changes

- The llama.cpp adapter bounds both the encoded and decoded float32 payload before building a vector. It reuses Python
  rounding for the already typed float elements and retains malformed, NaN and infinity refusals.
- The regime classifier scores each row using the same ordered products and strict shape check. The implementation uses
  the standard-library iterator for multiplication and preserves the exact study and prediction digests.

| Public synthetic check | Before | After |
| --- | ---: | ---: |
| 64 × 128 float32 wire decode, wall median | 2.380 ms | 0.999 ms |
| 64 × 768 float32 wire decode, wall median | 13.852 ms | 8.698 ms |
| 64 × 4,096 float32 wire decode, wall median | 68.034 ms | 36.699 ms |
| Regime study, CPU | 1,368.53 ms | 900.98 ms |

The 21 vector samples per size measure only adapter decoding on a shared Linux x86-64 host with Python 3.12.14.
The sampled p95 values are in the scorecard. All input and result digests matched. The scripted llama.cpp run measured
100 warm requests and recorded p95 of 13.3 ms to first token and 25.0 ms end to end. These figures measure the local
transport and validation around a scripted worker. The qualification matrix has 60 unavailable and 30 refused
configurations. MLX, real llama.cpp weights, native Rust finance kernels and production workload costs are unmeasured.

The replay uses GeFi lock `a81d26931d59006789e1157a0260df00c39da205`. At public main
`f12a5ee394c9de6ccee896e7d6b2ba2d35013789`, the scenario and host-limit files have identical hashes. The observed
chart contract keeps nulls distinct from zero and uses decimals and exact fractions for comparison. [Observed chart contract](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/apps/web/src/lib/site/model-chart.ts#L1-L17) · [Pinned scenario implementation](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/evaluation/scenario_set.py#L1) · [Pinned runtime limits](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/ci/intelligence/local_runtime/host_limits.py#L1-L18)

## Reproduce

Run the [PR #314 commands](advanced-inference.md#reproduce) for the existing nine inputs. Use only a verified read-only
product checkout at the lock listed above. Keep the output directory outside Git and use a short path for the scripted
socket. Set `evidence_dir` to an absolute path and set `GEFI_MODEL_PRODUCT_REPO` to that pinned checkout.

```bash
export PYTHONPATH=tests
test "$(git -C "$GEFI_MODEL_PRODUCT_REPO" rev-parse HEAD)" = a81d26931d59006789e1157a0260df00c39da205
uv run gefi-model eval capability evidence --only GF-M38/runway@runway-1.0.0 > "$evidence_dir/amount.json"
uv run gefi-model eval forecast scenarios > "$evidence_dir/scenarios.json"
uv run python tests/repo/bench_economic.py --padding 0 5000 --repeat 5 > "$evidence_dir/retrieval.json"
uv run python tests/inference/benchmark_chart_image.py > "$evidence_dir/chart_image.json"
uv run python tests/evaluation/benchmark_market_patterns.py --phase stream --size 10000 > "$evidence_dir/stream.json"
uv run python tests/evaluation/benchmark_market_patterns.py --phase batch --size 10000 > "$evidence_dir/batch.json"
jq -s '{integration:"mock",runs:.}' "$evidence_dir/stream.json" "$evidence_dir/batch.json" > "$evidence_dir/patterns.json"
uv run python tests/evaluation/benchmark_macro_lab.py --runs 5 --output "$evidence_dir/forecast-study.json" \
  > "$evidence_dir/forecast.json"
uv run python tests/inference/benchmark_vector_decode.py > "$evidence_dir/vectors.json"

mkdir -p "$evidence_dir/baseline"
git archive fe85d54503aec772f5ed85bdba9a9ab8fcdfdd33 src | tar -xf - -C "$evidence_dir/baseline"
PYTHONPATH="$evidence_dir/baseline/src:tests" uv run python tests/inference/benchmark_vector_decode.py \
  > "$evidence_dir/baseline/vectors.json"
PYTHONPATH="$evidence_dir/baseline/src:tests" uv run python tests/inference/benchmark_market_regimes.py \
  > "$evidence_dir/baseline/regimes.json"
uv run python tests/inference/benchmark_scorecard.py "$evidence_dir" --portfolio \
  --baseline "$evidence_dir/baseline" --out "$evidence_dir/portfolio.json"
```

Fresh timings and report hashes can vary. The paired optimizer rejects changed vector outputs or regime evidence.
Real qualification still requires authorized point-in-time data, independently authored holdouts, owner-approved
thresholds and exact model/runtime receipts from approved hardware. The Drive connection was unavailable in this
workspace. All scorecard inputs used public or synthetic evidence.
