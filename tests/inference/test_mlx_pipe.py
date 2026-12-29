from __future__ import annotations

import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from inference import support as s

from gefi_model.adapters.inference import mlx
from gefi_model.adapters.inference.profiling.canon import Refusal
from gefi_model.adapters.inference.profiling.hardware import sha256_file

FAKE = textwrap.dedent("""
    import json, sys, time
    def send(**event): print(json.dumps({"id": c["id"], **event}), flush=True)
    for line in sys.stdin:
        c = json.loads(line)
        if c["op"] == "load":
            mode = __import__("pathlib").Path(c["path"], "model.safetensors").read_text()
            if mode == "missing": send(ok=False, error="mlx_package_missing"); continue
            if mode == "version": send(ok=False, error="mlx_version_unsupported"); continue
            send(ok=True, runtime_version="0.32.2", template="synthetic-template", peak_memory_bytes=5)
        elif c["op"] == "count": send(ok=True, tokens=3)
        elif c["op"] == "generate":
            fault = c["messages"][-1]["content"]
            send(event="text", text="Hi")
            if fault == "die": sys.exit(1)
            if fault == "junk": print("not json", flush=True)
            if fault == "shapeless": print("[1]", flush=True)
            if fault == "partial": send(event="end", finish_reason="stop")
            if fault == "stuck": time.sleep(60)
            if fault == "wait":
                assert json.loads(sys.stdin.readline()) == {"op": "cancel", "id": c["id"]}
                send(event="text", text="stale")
                send(event="end", finish_reason="cancelled", prompt_tokens=3, completion_tokens=1, peak_memory_bytes=9)
                send(event="done")
                continue
            if fault == "malformed": send(event="call", name="", arguments="", malformed=True)
            if fault == "error": send(ok=False, error="worker_RuntimeError"); continue
            send(event="end", finish_reason="stop", prompt_tokens=3, completion_tokens=1, peak_memory_bytes=9)
            if fault == "no_done": sys.exit(0)
            if fault == "duplicate_end": send(event="end", finish_reason="stop")
            if fault == "after_end": send(event="text", text="late")
            send(event="done")
""")


class Pipe(unittest.TestCase):
    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.dir = Path(holder.name)
        worker = self.dir / "worker.py"
        worker.write_text(FAKE, encoding="utf-8")
        for name, value in (("WORKER", worker), ("CANCEL_GRACE", 0.5)):
            patch = mock.patch.object(mlx, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.models = self.dir / "m"
        self.models.mkdir()
        (self.models / "model.safetensors").write_text("w", encoding="utf-8")

    def session(self, identity: Any = None, timeout_ms: Any = 5000) -> Any:
        artifact = s.sha("mlx")
        path = self.models / "model.safetensors"
        model = s.entry("mlx", [{"path": path.name, "sha256": sha256_file(path), "bytes": path.stat().st_size}])
        machine = s.host(
            runtimes=[{"kind": "mlx", "status": "present", "version": "0.32.2", "artifact_sha256": artifact}]
        )
        prof = s.profile(
            model,
            machine,
            limits={"request_timeout_ms": timeout_ms},
            runtime={"kind": "mlx", "version": "0.32.2", "artifact_sha256": artifact, "backend": "metal"},
        )
        backend = mlx.MlxBackend(
            python=sys.executable, models_dir=self.models, artifact_check=lambda: identity or artifact
        )
        return s.session(self.dir, model=model, machine=machine, prof=prof, backend=backend, models_dir=self.models)

    def refuses(self, reason: Any, call: Any, *args: Any) -> None:
        with pytest.raises(Refusal) as caught:
            call(*args)
        assert caught.value.reason == reason

    def test_changed_environment_is_refused(self) -> None:
        self.refuses("runtime_changed", self.session(identity=s.sha("upgraded")).load)

    def test_missing_and_incompatible_mlx_packages(self) -> None:
        for mode, reason in (("missing", "runtime_absent"), ("version", "runtime_version_mismatch")):
            with self.subTest(mode):
                (self.models / "model.safetensors").write_text(mode)
                session = self.session()
                self.refuses(reason, session.load)
                assert session.loaded is None
                assert session.backend.process is None

    def test_reply_and_memory(self) -> None:
        session = self.session()
        assert session.load()["peak_memory_bytes"] == 5
        reply = session.generate(s.ask("hi"))
        assert (reply["result"]["text"], reply["usage"]["peak_memory_bytes"]) == ("Hi", 9)
        session.unload()

    def test_faults(self) -> None:
        for fault, reason in (
            ("die", "transport_interrupted"),
            ("junk", "transport_event_malformed"),
            ("shapeless", "transport_event_malformed"),
            ("partial", "transport_event_malformed"),
            ("duplicate_end", "transport_event_after_end"),
            ("after_end", "transport_event_after_end"),
            ("no_done", "transport_interrupted"),
            ("malformed", "tool_arguments_malformed"),
            ("error", "runtime_error:worker_RuntimeError"),
        ):
            with self.subTest(fault):
                session = self.session()
                session.load()
                self.refuses(reason, session.generate, s.ask(fault, tools=[s.READ_FILE]))
                assert (session.loaded is None) == reason.startswith(("transport_", "runtime_"))
                session.unload()

    def test_leftovers_of_a_cancelled_reply_never_reach_the_next_one(self) -> None:
        session = self.session()
        session.load()
        stream = session.stream(s.ask("wait"))
        next(stream)
        stream.close()
        assert session.generate(s.ask("hi"))["result"]["text"] == "Hi"
        session.unload()

    def test_close_when_worker_ignores_cancel_invalidates_the_load(self) -> None:
        session = self.session()
        session.load()
        stream = session.stream(s.ask("stuck"))
        assert next(stream) == {"provisional": "Hi"}
        stream.close()
        assert session.loaded is None
        session.load()
        assert session.generate(s.ask("hi"))["result"]["text"] == "Hi"
        session.unload()

    def test_a_worker_that_ignores_cancel_is_killed(self) -> None:
        session = self.session(timeout_ms=300)
        session.load()
        child, started = session.backend.process.process, time.monotonic()
        self.refuses("request_timeout", session.generate, s.ask("stuck"))
        assert child.poll() is not None
        assert time.monotonic() - started < 4


if __name__ == "__main__":
    unittest.main()
