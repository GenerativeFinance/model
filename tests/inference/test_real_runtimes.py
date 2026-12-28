"""Conformance of both adapters with the real runtimes, on scripted models that `tiny_models.py` generates.

Skipped unless the paths are given; nothing is installed or downloaded:

    GEFI_TINY_MODELS=DIR GEFI_LLAMA_SERVER=.../llama-server GEFI_MLX_PYTHON=.../bin/python \\
        uv run pytest tests/inference/test_real_runtimes.py

This proves protocol behaviour only. A tiny scripted model is not a candidate and qualifies nothing.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
from inference import support as s

from gefi_model.adapters.inference import qualify
from gefi_model.adapters.inference.llama_cpp import LlamaCppBackend
from gefi_model.adapters.inference.mlx import MlxBackend
from gefi_model.adapters.inference.profiling import measure, memory
from gefi_model.adapters.inference.profiling.canon import Refusal, digest, seal, strict_loads
from gefi_model.adapters.inference.profiling.hardware import binary_identity, probe, sample_pressure, sha256_file
from gefi_model.routing import engine, runtime, select, specialists
from gefi_model.routing.finance_routers import ModelRouter

ROOT = Path(__file__).parents[2]
MODELS, LLAMA, MLX = (os.environ.get(name, "") for name in ("GEFI_TINY_MODELS", "GEFI_LLAMA_SERVER", "GEFI_MLX_PYTHON"))
ARCHITECTURE = {
    "total_params": 10**6,
    "active_params": 10**6,
    "layers": 1,
    "max_context_tokens": 4096,
    "experts": None,
    "cache": [{"kind": "kv", "layers": 1, "kv_heads": 2, "head_dim": 8}],
}
MIB = 1 << 20
LOAD = memory.workload(
    context_tokens=1024,
    scratch_per_sequence_bytes=64 * MIB,
    runtime_fixed_bytes=64 * MIB,
    os_bytes=s.GIB,
    editor_bytes=0,
    sandbox_bytes=0,
    margin_bytes=s.GIB,
)
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["ok"],
    "properties": {"ok": {"type": "boolean"}},
}


class Conformance(unittest.TestCase):
    __test__ = False  # only the two subclasses run
    folder = fmt = ""
    broken_reasons: tuple[str, ...] = ()

    def runtime(self) -> tuple[str, str, str]:
        raise NotImplementedError

    def backend(self, root: Path) -> Any:
        raise NotImplementedError

    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.dir = holder.name

    def open(
        self, script: Any, timeout_ms: Any = 20000, load: bool = True, context: int = 1024, task: str = "chat"
    ) -> Any:
        root = Path(MODELS) / script / self.folder
        files = [{"path": p.name, "sha256": sha256_file(p), "bytes": p.stat().st_size} for p in sorted(root.iterdir())]
        model = s.entry(
            self.fmt,
            files,
            template=(Path(MODELS) / "template.jinja").read_text(),
            architecture=ARCHITECTURE,
            task=task,
        )
        kind, version, artifact = self.runtime()
        machine = probe(
            self.dir, runtimes=[{"kind": kind, "status": "present", "version": version, "artifact_sha256": artifact}]
        )
        limits = {
            "context_tokens": context,
            "max_output_tokens": 512,
            "request_timeout_ms": timeout_ms,
            "load_timeout_ms": 60000,
        }
        prof = s.profile(
            model,
            machine,
            limits=limits,
            load={**LOAD, "context_tokens": context},
            stop={"min_available_bytes": 256 * MIB},
            runtime={"kind": kind, "version": version, "artifact_sha256": artifact, "backend": "cpu"},
        )
        session = s.session(
            self.dir,
            model=model,
            machine=machine,
            prof=prof,
            backend=self.backend(root),
            models_dir=root,
            sample=sample_pressure,
        )
        import time

        session.clock_us = lambda: time.monotonic_ns() // 1000
        self.profile, self.machine = prof, machine
        if load:
            session.load()
        self.addCleanup(session.unload)
        return session

    def refuses(self, reason: Any, call: Any, *args: Any) -> None:
        with pytest.raises(Refusal) as caught:
            call(*args)
        assert caught.value.reason == reason

    def test_text_and_usage(self) -> None:
        session = self.open("text")
        first, second = session.generate(s.ask("hi")), session.generate(s.ask("hi"))
        assert first["result"]["text"] == "Hello from a scripted model."
        assert first["result"] == second["result"]
        usage = first["usage"]
        assert usage["prompt_tokens"] == usage["counted_prompt_tokens"]
        assert usage["peak_memory_bytes"] > 0
        assert usage["first_token_us"] > 0
        assert first["measurement"] == "measured"

    def test_tool_proposal_and_conversation(self) -> None:
        session = self.open("tool")
        result = session.generate(s.ask("read it", tools=[s.READ_FILE]))["result"]
        assert (result["kind"], result["tool"], result["arguments"]) == (
            "tool_proposal",
            "read_file",
            {"path": "src/a.py"},
        )
        history = [
            {"role": "user", "content": "read it"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "call00001", "name": "read_file", "arguments": {"path": "src/a.py"}}],
            },
            {"role": "tool", "content": "print(1)", "tool_call_id": "call00001"},
        ]
        again = session.generate({**s.ask(tools=[s.READ_FILE]), "messages": history})["result"]
        assert again["repeats_earlier_call"]

    def test_broken_tool_call_is_never_returned_as_a_proposal(self) -> None:
        session = self.open("broken-tool")
        with pytest.raises(Refusal) as caught:
            session.generate(s.ask("read it", tools=[s.READ_FILE]))
        assert caught.value.reason in self.broken_reasons

    def test_output_cap_cancel_and_reuse(self) -> None:
        session = self.open("endless")
        capped = session.generate(s.ask("go", max_output_tokens=8))
        assert (capped["finish_reason"], capped["usage"]["completion_tokens"]) == ("length", 8)
        assert capped["result"]["truncated"]
        stream = session.stream(s.ask("go", max_output_tokens=512))
        next(stream)
        stream.close()
        assert session.generate(s.ask("go", max_output_tokens=4))["usage"]["completion_tokens"] == 4

    def test_the_probes_tell_what_a_real_runtime_does(self) -> None:
        """Each scripted model gives one kind of answer, so each may pass only its own probe of a form."""
        session = self.open("text", load=False)
        made = qualify.probe(session, observed_at=s.NOW, source_revision="0" * 40, repeats=2)
        found = {name: item["status"] for name, item in made["probes"].items()}
        for name in ("context_limit", "text", "latency", "memory"):
            assert found[name] == "passed", (name, made["probes"][name])
        assert found["tool_calling"] == "failed"
        assert made["probes"]["context_limit"]["seen"]["longest_prompt_tokens"] <= 1020
        assert made["integration"] == "integrated"
        assert made["complete"] is made["qualifies"] is False
        assert session.lock.handle is None
        endless = self.open("endless", load=False)
        made = qualify.probe(
            endless, observed_at=s.NOW, source_revision="0" * 40, only=["cancellation", "one_request_at_a_time"]
        )
        assert made["probes"]["cancellation"]["status"] == "passed", made["probes"]["cancellation"]
        assert made["probes"]["one_request_at_a_time"]["status"] == "passed"
        tool = self.open("tool", load=False)
        made = qualify.probe(tool, observed_at=s.NOW, source_revision="0" * 40, repeats=2, only=["tool_calling"])
        assert made["probes"]["tool_calling"]["status"] == "passed"

    def test_the_measurement_protocol_reads_tokens_time_and_memory(self) -> None:
        """A short run. The receipt says so itself, so it can never stand in for the 30-minute protocol."""
        session = self.open("endless", load=False)
        short = {"warm_repeats": 2, "sustained_us": 10**6, "drift_window": 2, "max_drift_milli": 1000}
        receipt = measure.run(
            session,
            profile=self.profile,
            hardware=self.machine,
            requests=[s.ask("go", max_output_tokens=32)],
            clock_us=session.clock_us,
            sample=sample_pressure,
            observed_at=s.NOW,
            source_revision="0" * 40,
            protocol={**short, "max_requests": 20},
        )
        measure.verify(receipt)
        assert receipt["aborted"] is None
        assert {item["completion_tokens"] for item in receipt["sustained"]} == {32}
        assert receipt["summary"]["sustained_throughput_milli_p50"] > 0
        assert receipt["memory"]["observed_peak_bytes"] > 0
        assert "measurement_protocol_weakened" in measure.usable(receipt, self.profile)

    def test_a_model_that_answers_with_text_cannot_route_a_financial_question(self) -> None:
        offered = [{"operation": "cash_runway", "kind": "calculation", "description": "Months of cash left."}]
        router = ModelRouter(self.open("text", context=4096), max_output_tokens=32)
        self.refuses("tool_call_missing", router.vote, "How long does our cash last?", offered)
        router.session.unload()  # one model at a time on a host
        # The scripted model always proposes `read_file`. It was not offered, so the session refuses it.
        router = ModelRouter(self.open("tool", context=4096), max_output_tokens=64)
        with pytest.raises(Refusal) as caught:
            router.vote("How long does our cash last?", offered)
        assert caught.value.reason.startswith("tool_")

    def test_one_specialist_runtime_serves_text_and_proposals(self) -> None:
        """The same code on both runtimes. The receipt is invented, so `qualified` says nothing about this model."""
        raw = specialists.validate_set(strict_loads((ROOT / "profiles/specialists.json").read_bytes()))
        item = raw["typescript-engineer", "0.1"]
        small = {**item, "limits": {**item["limits"], "max_output_tokens": 64}}
        receipt = {
            "receipt_digest": "0" * 64,
            "evaluator": "x",
            "integration": "integrated",
            "expires_at": "2099-01-01T00:00:00Z",
            "verdict": "passed",
            "binding_digest": specialists.binding_digest(small),
        }

        def answer(script: str, receipts: Any) -> Any:
            session = self.open(script, context=4096)
            receipts = {k: {**v, "profile_digests": [session.profile["digest"]]} for k, v in receipts.items()}
            route = {"route_id": "tiny", "profile_digest": session.profile["digest"], "eligible": True}

            def choose(job: Any, demand: Any, _: Any) -> Any:
                """Of a host that has one route. Only what the runtime reads is filled in."""
                return seal(
                    {
                        "schema": select.SCHEMA,
                        "status": "model",
                        "routes": ["tiny"],
                        "considered": [route],
                        "abstention": [],
                        "task_digest": digest(engine.TASK_SCHEMA, job),
                        "demand_digest": demand["digest"],
                    }
                )

            found = runtime.SpecialistRuntime(
                {("typescript-engineer", "0.1"): small},
                choose=choose,
                connect=lambda _: nullcontext(session),
                now=lambda: s.NOW,
                receipts=lambda *_: receipts,
            ).run(
                specialists.request(
                    small,
                    "read it",
                    request_id="r1",
                    project="acme",
                    data_class="internal",
                    sources=[specialists.source("a.ts", "code", "x", project="acme", data_class="internal")],
                    tools=[s.READ_FILE],
                )
            )
            session.unload()
            return found

        full = {"typescript-repairs": receipt}
        text, tool, waiting = answer("text", full), answer("tool", full), answer("text", {})
        assert (text["state"], text["output"]["text"]) == ("completed", "Hello from a scripted model.")
        assert (tool["state"], tool["output"]["arguments"], tool["executed"]) == (
            "proposed",
            {"path": "src/a.py"},
            False,
        )
        assert text["usage"]["peak_memory_bytes"] > 0
        assert text["integration"] == "integrated"
        assert (waiting["state"], waiting["qualified"]) == ("abstained", False)

    def test_context_limit(self) -> None:
        self.refuses("context_exceeded", self.open("text").generate, s.ask("x" * 1000, max_output_tokens=512))


@unittest.skipUnless(MODELS and LLAMA, "GEFI_TINY_MODELS and GEFI_LLAMA_SERVER are not set")
class RealLlamaCpp(Conformance):
    __test__ = True
    folder = fmt = "gguf"
    broken_reasons = (
        "transport_server_error",
        "tool_arguments_malformed",
        "tool_call_missing",
        "tool_call_truncated",  # build f99016f closes the arguments itself and reports the length limit
        "transport_status:500",
    )

    def runtime(self) -> Any:
        text = subprocess.run([LLAMA, "--version"], capture_output=True, text=True, check=True)
        build = (text.stdout + text.stderr).split("(build ")[1].split(")")[0]
        number, commit = build.split(", commit ")
        return "llama_cpp", f"b{number}-{commit}", binary_identity(LLAMA)

    def backend(self, root: Any) -> Any:
        return LlamaCppBackend(models_dir=root, executable=LLAMA)

    def test_structured_output_is_constrained_by_the_grammar(self) -> None:
        result = self.open("text").generate(s.ask("hi", response_schema=SCHEMA))["result"]
        assert result["kind"] == "structured"

    def test_vectors_of_long_texts_and_of_many(self) -> None:
        """Longer than the 512 tokens that the server reads in one piece by default, and more than one batch."""
        session = self.open("vectors", context=4096, task="embedding")
        long = "ab" * 1500
        (first, other), alone = session.embed([long, "b" * 3000]), session.embed([long])[0]
        assert first == alone
        assert first != other
        receipt = strict_loads((Path(self.dir) / "state/receipts.jsonl").read_bytes().splitlines()[0])
        assert (receipt["batch"]["measured_tokens"], receipt["batch"]["estimated_tokens"]) == (6000, 6016)
        texts = [chr(97 + i % 26) * (1 + i // 26) + "z" for i in range(150)]
        whole = session.embed(texts)
        assert whole == session.embed(texts[:70]) + session.embed(texts[70:])
        assert whole[149] == session.embed(texts[149:])[0]
        self.refuses("context_exceeded", session.embed, ["a" * 4097])


@unittest.skipUnless(MODELS and MLX, "GEFI_TINY_MODELS and GEFI_MLX_PYTHON are not set")
class RealMlx(Conformance):
    __test__ = True
    folder = fmt = "mlx"
    broken_reasons = ("tool_arguments_malformed",)

    def runtime(self) -> Any:
        return "mlx", "0.32.2", self.identity()

    @staticmethod
    def identity() -> Any:
        module = "gefi_model.adapters.inference.profiling.hardware"
        code = f"from {module} import mlx_runtime as m; print(m()['artifact_sha256'])"
        source = str(Path(__file__).resolve().parents[2] / "src")
        done = subprocess.run([MLX, "-c", code], capture_output=True, text=True, check=True, env={"PYTHONPATH": source})
        return done.stdout.strip()

    def backend(self, root: Any) -> Any:
        return MlxBackend(python=MLX, models_dir=root, artifact_check=self.identity)


if __name__ == "__main__":
    unittest.main()
