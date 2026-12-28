# Hosts and models (issue #7)

**Nothing here is qualified.** No candidate was downloaded or run, no Mac was observed, and nobody has decided on the
rights. The records show what is known, what is estimated and what is missing.

| File | Content |
|---|---|
| `model-candidates.json` | Five candidates: exact revision, architecture, licence, tool support, artifacts and conversion |
| `mac-mini-m5-pro-{24,48,64}g.json` | *Declared* planning hosts. The sizes are not yet checked against Apple's page |
| `local-selection.json` | Which models fit on each host together, and the largest context for each. Estimates |
| `mlx-evaluation.json` | What an authorized MLX evaluation would run. It is not authorized and starts nothing |
| `qualification-matrix.json` | 90 rows: every candidate, host, runtime and context. 0 measured, 30 refused, 60 unavailable |

## What the estimates say

Memory needed at 16K context with llama.cpp, in GiB. It covers weights, cache and scratch, plus 13 GiB assumed for macOS,
the editor, a test sandbox and a margin.

| Model | Needed | 24 GB host | 48 GB host | 64 GB host |
|---|---|---|---|---|
| Qwen3.5-9B, Q4_K_M | 20.3 | fits, 3.7 left | fits | fits |
| Qwen3-Coder-30B-A3B-Instruct, Q4_K_M | 32.8 | **refused**, 8.8 short | fits, 15.2 left | fits |
| gpt-oss-20b, MXFP4 | 26.2 | **refused**, 2.2 short | fits, 21.8 left | fits |

"Fits" is not a recommendation. Two mixture-of-experts models activate about 3.3B and 3.6B parameters per token, but all
their weights stay in memory. macOS also limits what the GPU may wire. That limit is assumed to be two thirds of memory
until a real host reports it.

## Which models fit together

GGUF artifacts, each model in its own runtime. Chat models get 16K of context, the other two 8K. The 13 GiB for the system,
editor, sandbox and margin count once.

| Host | Largest set with gpt-oss-20b | Largest sets with Qwen3-Coder-30B | Chat models at once |
|---|---|---|---|
| 24 GB | none | none | Qwen3.5-9B only, with one small model and 0.7 GiB left |
| 48 GB | with Qwen3.5-9B and both small models, 8.6 GiB left | with both small models, 9.3 left; or Qwen3.5-9B and one small model, 5.0 left | two, but never both large ones |
| 64 GB | with Qwen3-Coder-30B and both small models, 12.2 GiB left | the same set; or with Qwen3.5-9B and both small models, 18.0 left | up to three |

On the 48 GB host the Coder model, Qwen3.5-9B and one small model need 30.0 GiB of GPU memory, and the limit is assumed to be
32 GiB. The two chat models alone need 27.0 GiB, so a lower real limit could rule out the pair as well. The report recommends no model, because quality,
speed and rights are unknown for all of them.

```bash
uv run gefi-model inference selection --host profiles/mac-mini-m5-pro-24g.json --host profiles/mac-mini-m5-pro-48g.json \
  --host profiles/mac-mini-m5-pro-64g.json --out profiles/local-selection.json
```

## Looking at a machine, a profile and a model

`apple-silicon-benchmark.md` is the procedure for the person at the Mac. It uses three commands:

| Command | Answers | Starts a model |
|---|---|---|
| `inference hardware` | What does each candidate still lack on this machine? | no |
| `inference diagnose` | What would stop this profile from loading, all at once, and who can solve it? | no |
| `inference capabilities` | Does the runtime keep its limits and promises: context, structured output, tools, stop, memory? | yes, if approved |

None of them downloads, approves or qualifies. What was not looked at is `not_checked`, `not_run` or `unavailable`.

## Before an MLX evaluation

`mlx-evaluation.json` fixes the models, file digests, contexts and protocol before anyone runs it. `readiness` lists what is
still missing per model, and ends with exit code 3 while anything is.

```bash
uv run gefi-model inference readiness --host profiles/mac-mini-m5-pro-48g.json
```

Today every model misses an observed host, a rights decision, an approved profile and evaluation cases. The MLX files of
Qwen3.5-9B also have the unresolved origin described below.

## Findings on the model sources

Checked on 2026-12-24 against the repositories' own files and listings on Hugging Face. Weight digests are the published
Git LFS values and were not recomputed.

- All five declare Apache-2.0. gpt-oss-20b adds a usage policy. The embedding and reranker repositories have no licence file,
  only a card tag.
- The MLX conversion of Qwen3.5-9B has **conflicting provenance**. Two repositories hold byte-identical weights, but the
  metadata of one names the *Base* model as the source. Resolve this before approving it.
- The two GGUF files from `ggml-org` for the larger models do not state the llama.cpp commit that converted them.
- Qwen3.5-9B is a hybrid. Only 8 of its 32 layers keep a growing cache, so GeFi INT-09's uniform formula would overstate it.
  gpt-oss-20b caps half of its layers at 128 tokens.

## Runtimes

| | llama.cpp v1.2.0 | MLX-LM 0.32.2 | Ollama |
|---|---|---|---|
| Format | GGUF | MLX | GGUF, repackaged |
| How we connect | private UNIX socket and random key | private pipe to our own worker | no adapter |
| Schema-constrained output | yes | no, checked afterwards | not evaluated |
| Embedding and reranking | yes | no, refused | not evaluated |
| Tested here | real build, tiny scripted model, Linux CPU | same | not run |

`mlx_lm.server` is not used: it has no authentication, allows every origin and can load or download any model named in a
request. Ollama remains optional. It adds its own model store and server, and neither was assessed here. vLLM and SGLang
were not evaluated.

## Measure an approved model

Needs an authorized Mac, weights already on disk, and a named approver.

1. Observe the host and hash the files.

   ```bash
   uv run gefi-model inference probe --label <host> --out host.json
   ```

   ```bash
   uv run gefi-model inference files <model directory> --out files.json
   ```

2. Fill in a model entry with those digests, the licence and the rights decision. Build a profile with
   `profiling.approval.build`. It fixes concurrency 1, the stop thresholds, the approver and the expiry.
3. Run the protocol: cold load, five warm repeats, then 30 minutes of sustained load.

   ```bash
   uv run gefi-model inference measure --profile profile.json --entry entry.json --models-dir <dir> \
     --requests requests.json --revocations revocations.json --state-dir <private dir> \
     --executable <llama-server> --source-revision <commit> --data-class public --out receipt.json
   ```

   Requests that are not public need `--clearance clearance.json`. Without `--data-class` they count as restricted.

4. Give the receipt to Session 5 for independent qualification.

A changed macOS version, runtime, format or weight file changes the digests, so the old profile is refused. To withdraw a
model, add it to the revocations file: it is refused at the next request.

Rebuild the matrix with `gefi-model inference matrix`. `tests/inference/test_published.py` checks that the committed copy
follows from its inputs.

Drive sources consulted: *GeFi_Local_AI_Coding_Intelligence_Blueprint.docx* (2026-12-16) and *GeFi — Intelligence Research
Priorities & Local Engineering Readiness* (2026-12-17).
