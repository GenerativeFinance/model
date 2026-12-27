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
