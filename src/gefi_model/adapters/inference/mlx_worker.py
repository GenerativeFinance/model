"""MLX-LM worker process. Run by `mlx.py`; needs an environment with `mlx-lm`, and imports nothing from gefi_model.

Why not `mlx_lm.server`: at v0.32.2 it has no authentication, allows every CORS origin by default, loads any model or
adapter path that a request names (downloading it if absent) and silently drops tool calls it cannot parse. This worker
has no listener at all. It reads one JSON object per line on stdin and writes one per line on stdout.

Every command has a number, `id`, higher than the one before. Each answer repeats it, and a cancel stops only the
command that it names. A line that is no such command ends the worker, because what the parent wants is then unknown.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import queue
import sys
import threading
import time
from typing import Any

SUPPORTED = ("0.32.2",)


def main() -> None:
    # Libraries may print. Keep the protocol on a private descriptor and send stray output to stderr.
    out = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(2, 1)
    inbox: queue.Queue[Any] = queue.Queue()
    stopped = [0]  # the highest command that was cancelled

    def reader() -> None:
        last = 0
        for line in sys.stdin:
            try:
                command = json.loads(line)
                number, cancel = command["id"], command["op"] == "cancel"
                if type(number) is not int or not (1 <= number <= last if cancel else number > last):
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                os._exit(2)
            if cancel:
                stopped[0] = max(stopped[0], number)
            else:
                last = number
                inbox.put(command)
        os._exit(0)  # the parent is gone

    threading.Thread(target=reader, daemon=True).start()
    model = tokenizer = None
    while True:
        command = inbox.get()

        def send(number: int = command["id"], **event: Any) -> None:
            out.write(json.dumps({"id": number, **event}) + "\n")
            out.flush()

        def cancelled(number: int = command["id"]) -> bool:
            return stopped[0] >= number

        try:
            if command["op"] == "load":
                try:
                    version = importlib.metadata.version("mlx-lm")
                except importlib.metadata.PackageNotFoundError:
                    send(ok=False, error="mlx_package_missing")
                    continue
                if version not in SUPPORTED:
                    raise ValueError("mlx_version_unsupported")
                if not os.path.isdir(command["path"]):  # a missing path would be treated as a hub repository
                    raise ValueError("model_directory_missing")
                import mlx.core as mx  # type: ignore[import-not-found]
                from mlx_lm import load  # type: ignore[import-not-found]

                model, tokenizer = load(
                    command["path"], tokenizer_config={"trust_remote_code": False}, trust_remote_code=False
                )
                send(
                    ok=True,
                    runtime_version=version,
                    template=str(tokenizer.chat_template or ""),
                    peak_memory_bytes=int(mx.get_peak_memory()),
                )
            elif command["op"] == "count":
                send(ok=True, tokens=len(_prompt(tokenizer, command)))
            elif command["op"] == "generate":
                _generate(model, tokenizer, command, cancelled, send)
                send(event="done")
            else:
                raise ValueError("worker_operation_unknown")
        except ValueError as error:
            known = {
                "mlx_version_unsupported",
                "model_directory_missing",
                "model_has_no_tool_calling",
                "worker_operation_unknown",
            }
            reason = str(error)
            send(ok=False, error=reason if reason in known else "worker_value_error")
        except Exception as error:  # noqa: BLE001 - one broken request must not hide behind a hung pipe
            send(ok=False, error=f"worker_{type(error).__name__}")


def _prompt(tokenizer: Any, command: Any) -> Any:
    if command["tools"] and not tokenizer.has_tool_calling:
        raise ValueError("model_has_no_tool_calling")
    extra = {"tools": command["tools"]} if command["tools"] else {}
    return tokenizer.apply_chat_template(command["messages"], add_generation_prompt=True, tokenize=True, **extra)


def _generate(model: Any, tokenizer: Any, command: Any, cancelled: Any, send: Any) -> None:
    import mlx.core as mx
    from mlx_lm import stream_generate
    from mlx_lm.generate import make_text_state_machine  # type: ignore[import-not-found]
    from mlx_lm.sample_utils import make_sampler  # type: ignore[import-not-found]

    prompt = _prompt(tokenizer, command)
    initial = "normal"
    if tokenizer.has_thinking and tokenizer.rfind_think_start(prompt) > tokenizer.rfind_think_end(prompt):
        initial = "reasoning"
    machine = make_text_state_machine(tokenizer)
    state = machine.make_state(tokenizer.response_initial_state or initial)
    mx.random.seed(command["seed"])
    mx.reset_peak_memory()
    tool_text, last, finish = "", None, None

    def emit(name: str, text: str) -> None:
        if text and name != "tool":
            send(event="reasoning" if name == "reasoning" else "text", text=text)

    def finished_call(text: str) -> None:
        try:
            parsed = tokenizer.tool_parser(text, command["tools"])
        except Exception:  # noqa: BLE001 - report it; `mlx_lm.server` would drop it without a trace
            send(event="call", name="", arguments="", malformed=True)
            return
        for call in parsed if isinstance(parsed, list) else [parsed]:
            send(event="call", name=str(call.get("name")), arguments=json.dumps(call.get("arguments")), malformed=False)

    started = time.monotonic()
    for last in stream_generate(
        model, tokenizer, prompt, max_tokens=command["max_tokens"], sampler=make_sampler(temp=0.0)
    ):
        if cancelled():
            finish = "cancelled"
            break
        state, segments = machine.split(state, last.text)
        for position, (name, text) in enumerate(segments):
            if name == "tool":
                tool_text += text
                if position < len(segments) - 1:  # a later segment means the call was closed
                    finished_call(tool_text)
                    tool_text = ""
            else:
                emit(name, text)
        finish = last.finish_reason
        # Every pass is one generated token. One that is not shown, as in a tool call, is a fragment.
        send(event="progress" if any(text and name != "tool" for name, text in segments) else "fragment")
    if finish == "length":
        state, text, name = machine.flush(state)
        emit(name, text)
    if state[0] == "tool":  # some formats end a call with end-of-sequence instead of a closing marker
        if finish == "stop" and tokenizer.tool_call_end in (None, ""):
            finished_call(tool_text)
        else:
            send(event="call", name="", arguments="", malformed=True)
    send(
        event="end",
        finish_reason=finish,
        prompt_tokens=len(prompt),
        completion_tokens=last.generation_tokens if last else 0,
        peak_memory_bytes=int(mx.get_peak_memory()),
        elapsed_us=int((time.monotonic() - started) * 10**6),
    )


if __name__ == "__main__":
    main()
