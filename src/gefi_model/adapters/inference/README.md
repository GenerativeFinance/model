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
