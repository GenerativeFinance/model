# Benchmark procedure for one Apple Silicon Mac

For the person who operates the machine. **It has never been carried out:** no Mac was available, no model was approved and
no weights were obtained. The commands were tried on Linux with scripted models of a few kilobytes, which says nothing about
speed, memory or quality.

## Before the day

Each point is a decision by a person. No command here can make it, and none of them downloads anything.

| Needed | Who decides | How it is recorded |
|---|---|---|
| This machine may run local inference | Owner of the machine | Reference in the profile's `approval` |
| The model may be used, in this converted form | Whoever decides on rights | `rights` in the model entry, with a reference |
| Obtaining the files, and from where | The same person | `conversion` in the entry; the files are placed by hand |
| The runtime build | Session 1 or the owner | Version and digest in the profile |
| Which data the model may read | Owner of the data | `clearance.json`; not needed for public text |

Leave the source of Qwen3.5-9B for MLX out until its conflict is settled (see `README.md`).

## 1. Prepare the machine

- Connect power, turn off Low Power Mode and automatic sleep, and restart once.
- Close everything but the editor. Turn off the network after the files are in place. No step needs it.
- Use a normal account with an empty private folder. The path must be shorter than 80 characters:

```bash
mkdir -m 700 ~/gefi-bench
```

## 2. Look at the machine

```bash
uv run gefi-model inference hardware --label bench-1 --source-revision "$(git rev-parse HEAD)" --out ~/gefi-bench/hardware.json
```

It ends with exit code 3 **always**: a machine alone qualifies nothing. Read `problems`:

| Problem | Meaning |
|---|---|
| `accelerator_missing:apple_gpu` | Not an Apple Silicon Mac, or macOS did not name the GPU. Stop |
| `gpu_wired_limit_unknown` | macOS uses its default and does not report it. The estimates assume two thirds of memory |
| `runtime_absent`, `runtime_identity_unknown` | Install the approved build, or reinstall it: its files differ from what was recorded |

`largest_estimated_context` is an estimate. Choose a context at or below it.

## 3. Bind model, runtime and machine

```bash
uv run gefi-model inference probe --label bench-1 --out ~/gefi-bench/host.json
```

```bash
uv run gefi-model inference files ~/gefi-bench/model --out ~/gefi-bench/files.json
```

Compare every digest with the publisher's. Then fill in the entry and build the profile with `profiling.approval.build`: one
request at a time, stop thresholds, approver and an end date of at most 30 days.

## 4. Diagnose

```bash
uv run gefi-model inference diagnose --profile ~/gefi-bench/profile.json --entry ~/gefi-bench/entry.json \
  --models-dir ~/gefi-bench/model --revocations ~/gefi-bench/revocations.json --state-dir ~/gefi-bench \
  --executable <llama-server> --label bench-1 --data-class public --out ~/gefi-bench/diagnosis.json
```

For MLX, give `--python <interpreter of the MLX environment>` instead of `--executable`. It lists all problems at once and
starts nothing. Continue only with exit code 0. Use the same `--label` everywhere: it is part of the machine's identity.

## 5. Try the capabilities

```bash
uv run gefi-model inference capabilities --profile ~/gefi-bench/profile.json --entry ~/gefi-bench/entry.json \
  --models-dir ~/gefi-bench/model --revocations ~/gefi-bench/revocations.json --state-dir ~/gefi-bench \
  --executable <llama-server> --label bench-1 --source-revision "$(git rev-parse HEAD)" --out ~/gefi-bench/capabilities-1.json
```

| Probe | It passes if |
|---|---|
| `context_limit` | the longest allowed prompt is read whole, and one step more is refused |
| `text`, `latency` | an answer comes; time and speed are recorded, not judged |
| `structured_output`, `tool_calling` | the form is right every time. The content is not judged |
| `cancellation` | a stop ends the request, and the next one works |
| `one_request_at_a_time` | a second request is refused while one runs |
| `memory` | the peak could be read. More than planned plus the margin ends the session by itself |

Run it three times. `outcomes_digest` has to be the same each time; times and memory may differ. `failed` is a result about
this model and is kept. `not_run` means that the machine or an approval stood in the way, so solve that and repeat.

## 6. Measure

Run the 30-minute protocol as in `README.md`, once per context: 8K, then 16K, then 32K. Between two runs let the machine
cool for 15 minutes. Stop thresholds end a run by themselves. **Do not loosen them to finish.** An aborted receipt is
a result.

Compare MLX and llama.cpp only with the same model revision, a similar quantization, the same requests and the same context.
Change the order of the two on a second day, because heat and caches favour whoever runs in better conditions.

For an approved non-Apple local host, use its approved runtime and backend with the same approval, diagnosis, capability
and measurement steps. Record an unavailable reason for Apple-specific measurements or backends. Compare rows with matching
model revision, tokenizer, quantization, workload and context. Leave time to first token, RSS or device peak memory unset
when that signal is unavailable.

Record a separate row for each of the 8K, 16K and 32K contexts and each approved backend.

| Record | What to capture |
| --- | --- |
| Identity | Exact model-repo revision, product pin, OS build, accelerator, RAM and free disk, runtime version and artifact digest, tokenizer/template and weight digests, model rights and expiry |
| Limits | Context and output allowance, concurrency one, estimated resident weights, KV cache, runtime buffers, OS and editor use, and reserve |
| Observations | Cold load, five warm repeats, first-token and full latency, decode throughput, peak memory and its source, swap, thermal drift and cancellation delay |
| Outcome | `unavailable`, `refused`, or a measured receipt with the stop reason, digest and independent review decision |

The scripted transport benchmark is separate from this procedure. From a development checkout on a local Unix host
with the repository's dev dependencies installed, run:

```bash
PYTHONPATH=tests uv run python tests/inference/benchmark_runtime.py
```

It creates a temporary process and Unix socket, performs five process startups and 100 requests on the final process,
then cancels one pending request and verifies reuse with another. It runs a Python fixture with a fixed 200-fragment
response and prints `integration: mock`. That throughput is scripted event delivery, and the Linux RSS measures the
fixture process. Neither can populate a hardware qualification row.

## 7. Hand over

Keep `hardware.json`, `diagnosis.json`, all `capabilities-*.json`, all receipts and `receipts.jsonl`. They contain no prompts,
paths, serial numbers or names. Check that before anything leaves the machine, and commit nothing to this public repository
without the owner's agreement. Session 4 evaluates quality on independent cases. Until its qualification exists, the
matrix keeps the row `unavailable` or `measured`, and the specialist runtime stays in rehearsal.

## If something goes wrong

| What you see | What to do |
|---|---|
| `host_busy` | Another session, or its runtime, still runs under this account. End that one; do not delete the lock |
| `host_changed` | macOS was updated or the label differs. Make a new profile and have it approved |
| `runtime_changed`, `weight_digest_mismatch` | Files changed. Find out why before anything else |
| `runtime_absent`, `runtime_version_mismatch` | Check the binary or package environment matches the approved build and rerun diagnosis |
| `model_directory_missing`, `weight_file_unavailable` | Check the path and the existing files against the approved model entry |
| `memory_plan_exceeded` | The estimate was too low. Keep the receipt, report it and do not raise the plan by hand |
| `thermal_throttling`, `memory_pressure:*`, `swap_growth_exceeded` | The machine cannot sustain this profile |
| The command was killed | The runtime ends with it. Run `diagnose` again; `host_is_free` tells whether it did |

To withdraw a model at once, add it to `revocations.json`. The next request is refused.
