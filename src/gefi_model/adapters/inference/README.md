# Local inference adapter (issue #10)

`LocalInference` implements the shared `gefi_model.ports.InferenceBackend`. Behind it, `InferenceSession` guards one of
three backends: `LlamaCppBackend`, `MlxBackend` or the deterministic `MockBackend`. There is no hosted backend, no
fallback and no download.

## What must hold

- **Before loading**: approved and unexpired profile, resolved licence, no revocation, same host, matching runtime identity
  and weight digests, a memory plan made for this model, enough memory, normal pressure. One model per account on a host,
  enforced by a lock in `~/.gefi-model`. Another account on the same host has its own lock.
- **After loading**: the runtime must report the approved version, context size and chat template, and the weight files
  must not have changed since they were hashed.
- **When the host process dies**: a guard stops the runtime within seconds. The runtime inherits the lock, so nothing
  else can load before it is gone.
- **For each request**: text only, a closed schema for every tool, and prompt plus output within the context, the session
  budget and the caller's budget.
- **For each reply**: plain text, a value matching the schema, an abstention, or tool *proposals* whose arguments match the
  tool's schema. The adapter never runs a tool. A malformed or truncated call is refused, never repaired. Tool markup
  that the runtime left in the text is refused too (`tool_call_unparsed`), because it is not an answer.
- **For each schema**: a closed subset, checked before the model runs. A pattern needs `maxLength` and may not repeat a
  group, so that model output can never make a check slow.
- **When our own code fails**: the refusal is `internal_error:<type>`, the receipt says so and the model is unloaded.
- **Under pressure**: the model is unloaded and the request is refused.
- **For private text**: `data_class` names the most sensitive text in a request. Without it the request counts as
  restricted. A real model reads anything but public text only under a `clearance` for exactly that profile, which a
  person gives and can withdraw. An attached server reads public text only.
- **Memory**: a runtime whose observed peak exceeds the approved plan and its margin is stopped (`memory_plan_exceeded`).
- **Receipt**: digests, counts, timings and the outcome, also for a refused load. Never the prompt or the reply.

Refusals are `GefiModelError`s with a stable code, for example `profile_not_approved` or `memory_pressure`.

## What a runtime may send

`protocol.py` checks every event of every runtime with one state machine, also of `MockBackend`.

- A reply has exactly one end, and it is the last event. An unknown kind, a missing or additional field, a second end or
  anything after it refuses the whole reply (`transport_event_malformed`, `transport_event_after_end`) and unloads the
  model, because its state is unknown.
- A reply has at most 8 events for each allowed output token and 64 more, and 1,024 bytes for each, up to 4 MiB. These
  numbers follow from the request and not from what the runtime reports.
- llama.cpp sends tool calls in parts. They have to come one call after the other, each with one name. At most 8 calls.
- Text for which the runtime counts no token is refused. If it counts fewer prompt tokens than were counted before, the
  higher number is charged. A reply without a usable count is charged as the worst case.
- `stream` yields `{"provisional": text}` while the model writes and `{"response": ...}` once, at the end. Provisional
  text has passed no check. Only a response can hold a tool proposal, and the specialist runtime uses nothing else.
- `first_token_us` is the time of the first generated token, also one of the reasoning or of a tool call. A sign of life
  is no token. If the runtime never said when it generated something, the time is null, and then so is every percentile
  that needs it.
- `cancel(request_id)` stops only the request of that name. Without a name it stops whatever runs, which is for the
  person at the machine. A stop that comes before validation commits the response wins.
- The MLX worker numbers every command, repeats the number in each answer and stops only the command that a cancel names.
  A line with another number unloads the model (`transport_reply_of_other_request`).

The wire boundary also has to close. For llama.cpp the HTTP body must contain one `[DONE]` and no data frames after it.
For MLX the worker sends a closing frame with the same command ID after `end`. The client checks both before accepting
the result. The pipe queue holds at most eight frames and a frame can be at most 1 MiB. On cancellation or iterator close
the worker is reusable only after the remaining reply is drained through its closing frame. An incomplete drain discards
the runtime. A successor can then load through the approval and memory checks again. Use the private worker and client
from the same checkout.

Prompt counting, generation and final validation share one request deadline. The response is committed under the same
lock that orders cancellation. A refusal before that point withholds final output. If generation already started, the
attempt charges usable terminal usage, including when the final memory check refuses the reply. A stream without
usable usage is charged its reservation. Actual token charges have to fit both the caller's remaining allowance and
the cumulative session budget before the response is accepted. Exceeding the latter records
`budget_exhausted:tokens` and keeps the full charge in the receipt. The supervisor skips a reload when the caller's
entire token allowance has already been spent.

A receipt has two fields for this. `request_id` is the name that the caller gave. `stream` holds what was
counted here: `events`, `bytes`, `first_token_us`, `first_text_us` (the first text that a person could see) and `stop_us`
(from the first stop to the end of the request). A refused reply can retain `usage` if its terminal counts passed
protocol validation. An interrupted or malformed stream has null usage.

The checks cost about 1 µs for an event. 100 simulated replies of 200 tokens each, three runs before and after on one
Linux machine: median 1.1 to 1.2 ms before and 1.3 to 1.4 ms after, from cancel to end 0.4 ms in both, peak memory 36 MiB
in both. This says nothing about a real model.

Replay the scripted llama.cpp transport with `PYTHONPATH=tests uv run python tests/inference/benchmark_runtime.py`.
The cancellation sample starts after the first provisional text so it measures the end of an active stream.

## Many texts at once

`embed(texts)` and `rerank(query, documents)` take any number of texts up to a limit and give one row for each, in their
order. `batches.py` cuts them into batches, which run one after the other. There is never more than one at a time.

| Limit | Value |
| --- | --- |
| Texts of one operation | 4,096 |
| UTF-8 bytes of one operation | 16 MiB. A query counts again for every document, because the model reads it again |
| One text, with the query | the context of the approved profile |
| Texts of one batch | 64 for vectors, 256 for scores |
| UTF-8 bytes of one batch | 256 KiB |
| Reply of the runtime | 4 MiB |
| Numbers of one vector | 4,096, and always the same for a loaded model |
| Time of one operation | the request timeout of the profile, for all batches together |
| Tokens of one operation | reserved before the first batch: one for each byte and 8 more for each text |

- Nothing is shortened. A text that does not fit refuses the operation before anything is sent.
- Approval, revocations, clearance and a cancel are read again before every batch.
- All rows or none. If one batch fails, the caller gets a refusal. The receipt says how many texts were done.
- Every index has to come back once. Empty vectors, vectors of zeros, numbers that are not finite or above 10^6, and
  another vector length or model name are refused.
- `batch` in the receipt holds the counts, bytes, estimated and measured tokens, the slowest batch and the peak memory.
  `measured_tokens` is null when the runtime did not count one of the batches. The higher of both numbers is charged.
- Nothing is cached. A cache would have to be tied to the model, its tokenizer, the clearance and the source.
- The llama.cpp server now reads texts for vectors and scores in one piece as long as the context. Its default refuses
  more than 512 tokens. This needs more memory for its buffers, which the memory plan of a profile has to cover.
- `routing.retrieval.SessionModel.order` fits the `Ranker` of session 2. It gives every position once.

About 250 bytes a text, vectors of 1,024 numbers, a scripted server on one Linux machine, no model. The vectors and scores
are the same before and after.

| Texts | Vectors before, p50 / p95 ms | now | Largest reply before | now | Scores before, p50 ms | now |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 2.4 / 2.9 | 2.0 / 2.4 | 10 KiB | 5 KiB | 1.8 | 2.0 |
| 16 | 10 / 13 | 6.3 / 7.3 | 161 KiB | 85 KiB | 1.8 | 1.8 |
| 64 | 34 / 35 | 21 / 22 | 640 KiB | 343 KiB | 2.2 | 2.3 |
| 256 | 136 / 190 | 83 / 98 | 2.5 MiB | 343 KiB | 2.6 | 2.7 |
| 1,000 | refused, model unloaded | 322 / 329 | above 4 MiB | 343 KiB | 5.3 | 9.9 |

Scores for 1,000 documents take longer, because they are four requests instead of one. With a real model that is a small
part of the time. Python's own peak for 256 vectors fell from 18 to 11 MiB. Most of it is the result itself.

## Around the session

| Module | What it does |
|---|---|
| `context.py` | Fits segments into the window with the runtime's own tokenizer. Required text is kept or the request is refused; what is left out is named; nothing is cut in the middle |
| `faults.py` | One table that gives every refusal a kind and an action. A test compares it with the source, so a new code cannot be forgotten |
| `recovery.py` | Reloads a failed runtime through the full gate, retries a request once, and stops after too many restarts |

## Asking a specialist

`gefi_model.routing.runtime.SpecialistRuntime` is the interface for all specialists. A caller never talks to a model.

```python
from gefi_model.routing import runtime, specialists

specialist = bindings["typescript-engineer", "0.1"]  # from profiles/specialists.json
asked = specialists.request(
    specialist,
    "Why does this fail?",
    request_id="r1",
    project="acme",
    data_class="internal",
    sources=[specialists.source("app.ts", "code", text, project="acme", data_class="internal")],
    tools=[read_file],
)
result = runtime.SpecialistRuntime(bindings, choose=choose, connect=connect, now=now, receipts=receipts).run(asked)
```

| `state` | Meaning |
|---|---|
| `completed` | A draft: text, or claims that each name a source |
| `proposed` | A tool call that nobody ran |
| `calculation` | A registered calculation answers this, not a model |
| `abstained` | `reasons` says what is missing |
| `cancelled` | A person stopped it |

- `choose` is a prepared `select.select`. `connect` lends a loaded session for one route.
- `receipts` gives the evaluations. Each has to name the exact binding, the evaluated model profiles and the verdict
  `passed`. A changed instruction needs a new evaluation. Without receipts every call ends in an abstention.
- `rehearsal=True` skips the evaluations and accepts simulated sessions only.
- A required source that does not fit into the context ends in an abstention.
- A financial specialist passes on no figure in a draft, a tool argument or an abstention, unless a source or the person
  gave it. An argument is compared by value: 500 stands for `$500`, and never for `5%` or a spelling with two readings.
  Claims carry `checked: quotes_only`: that a sentence uses a figure correctly has to be read by a person.
- `routing/dispatch.py` names the specialist for a task, `routing/evidence.py` turns results into the evidence for a
  portfolio decision, and `routing/finance_plan.py` handles questions with several parts.

```bash
uv run gefi-model inference specialists
```

shows what each specialist still needs.

### How a run is bound and how it ends

- Before a model sees any text, `authority` (`gefi.model.inference-authority.v1`) is sealed. It names the request, the
  binding, the project and data class, the tools, the exact model with its runtime and limits, the selection and the
  evaluations. An answer that names another model is refused, and so is a selection that was made for another task.
- Evaluations, the binding and the selection are read again before every attempt. What was withdrawn in between counts.
  Evaluations and binding are read once more after the answer, so an approval that ended meanwhile withholds it.
- `within={"max_wall_ms": ..., "max_total_tokens": ..., "max_attempts": ...}` narrows the limits for one request. It can
  never widen them.
- `retries` (0 to 2, default 0) asks the same route again, only after its runtime broke and only while it still
  qualifies. A bad answer, a timeout and a refusal are never repeated. Every attempt counts against the limits.
- A runtime that says nothing is stopped at the time limit or when a person cancels. Loading cannot be interrupted; it
  ends at the load timeout of the profile, and nothing is sent after it.
- `attempts` lists every attempt with its tokens, time, first token, peak memory and the digest of its authority. The
  tokens add up to `usage.model_tokens`. `cost_microusd` stays null, because nobody measured it.
- `runtime.verify(result, asked, binding)` checks a result without a session or a store. Call it before using one.
- `SpecialistRuntime.readiness(project=..., connect=False)` says per specialist `ready`, `rehearsal` or `blocked`, with
  reasons. `connect=True` also loads the first route. No text reaches a model.

### Working with the runtime without a model

`gefi_model.routing.rehearsal.RehearsalHost` is the same runtime with real guarded sessions and scripted answers. The
machine, the model and its approval are invented, and it only runs as a rehearsal.

```python
host = RehearsalHost(state_dir, bindings, {"first": [{"text": "a reply"}], "second": [...]})
result = host.runtime.run(asked)
```

`eval/routes/specialist-examples.json` holds one request and result for every way to end. It is
`integration: mock`. Rebuild it with `uv run gefi-model inference rehearse --out eval/routes/specialist-examples.json`.
Fields may be added to `gefi.model.specialist-result.v1`; none is renamed or removed under that name.

### Receipts and results together

`eval/routes/receipt-examples.json` holds receipts of the session for programs that read them: 14 cases with each field
known and unknown, and one result with the receipts of its two attempts. They are `simulated` and hold no text. Rebuild
it with `uv run gefi-model inference rehearse --receipts --out eval/routes/receipt-examples.json`.

- Join them by name: `session_request_id` of an attempt is `request_id` in the receipts. It is random, or counted in a rehearsal, and says nothing
  about the task. It is null when the attempt never got as far as asking a session.
- One attempt has several receipts, because the session also counts the tokens of the request (`completed:count`).
- `tokens` in `budget_spent` counts from the start of the session. For one attempt use `model_tokens` of the result.
- A price is in neither. What a run cost stays unknown until someone states a price.

## Before a model runs

`qualify.py` answers three questions without approving anything: what each candidate lacks on a machine (`inference
hardware`), what would stop a profile from loading (`inference diagnose`), and whether an approved model keeps its
limits (`inference capabilities`). See `profiles/README.md` and `profiles/apple-silicon-benchmark.md`.

## Limits

- Attaching to a llama.cpp server that someone else started is possible but labelled `attached`: we cannot prove which
  weights it loaded, so `describe()` gives no weight digest and its measurements cannot support routing.
- A process running as the same user can reach the private socket's directory. Separating users is Session 4's boundary.
- Tested with real runtimes on Linux CPU with scripted models. **Not run**: Metal, macOS, or any candidate model.

## Tests with real runtimes

The tests are skipped unless you name an existing build. They install nothing. `tiny_models.py` writes the scripted models
and needs the `gguf` and `mlx` packages in its own environment.

```bash
GEFI_TINY_MODELS=<dir> GEFI_LLAMA_SERVER=<llama-server> GEFI_MLX_PYTHON=<python> \
  uv run pytest tests/inference/test_real_runtimes.py
```
