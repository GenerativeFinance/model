from __future__ import annotations

import base64
import contextlib
import fcntl
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from array import array
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from inference import support as s

from gefi_model.adapters.inference.batches import MAX_DIMENSIONS
from gefi_model.adapters.inference.launch import RuntimeProcess
from gefi_model.adapters.inference.llama_cpp import LlamaCppBackend, _vector
from gefi_model.adapters.inference.profiling.canon import Refusal
from gefi_model.adapters.inference.profiling.hardware import binary_identity, sha256_file
from gefi_model.adapters.inference.transport import Endpoint

FAKE = Path(__file__).with_name("fake_llama_server.py")


def test_wire_vector_preserves_exact_rounding_at_dimension_limit() -> None:
    numbers = array("f", [0.0078125, 0.0234375, -0.0234375, -0.0] * (MAX_DIMENSIONS // 4))
    payload = base64.b64encode(numbers).decode()
    assert _vector(payload) == [7812, 23438, -23438, 0] * (MAX_DIMENSIONS // 4)


@pytest.mark.parametrize(
    "payload",
    ["", "%", None, base64.b64encode(b"123").decode(),
     *(base64.b64encode(array("f", [value])).decode() for value in (float("nan"), float("inf"), float("-inf")))],
)  # fmt: skip
def test_wire_vector_rejects_malformed_and_non_finite_samples(payload: str | None) -> None:
    with pytest.raises(ValueError, match=r"embedding (size|value)|base64|NaN"):
        _vector(payload)


def test_wire_vector_caps_encoded_size_before_decoding() -> None:
    payload = base64.b64encode(array("f", [1.0]) * (MAX_DIMENSIONS + 1)).decode()
    with (
        mock.patch("gefi_model.adapters.inference.llama_cpp.base64.b64decode") as decoder,
        pytest.raises(ValueError, match="embedding size"),
    ):
        _vector(payload)
    decoder.assert_not_called()


def test_wire_vector_rejects_an_extra_byte_inside_the_encoded_limit() -> None:
    raw = (array("f", [1.0]) * MAX_DIMENSIONS).tobytes()
    payload = base64.b64encode(raw + b"\x00").decode()
    assert len(payload) == len(base64.b64encode(raw))
    with pytest.raises(ValueError, match="embedding size"):
        _vector(payload)


class LlamaCpp(unittest.TestCase):
    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.dir = Path(holder.name)
        self.server = self.dir / "llama-server"
        self.server.write_text(f"#!{sys.executable}\n" + FAKE.read_text(encoding="utf-8"), encoding="utf-8")
        self.server.chmod(0o700)
        self.models = self.dir / "models"
        self.models.mkdir()

    def refuses(self, reason: Any, call: Any, *args: Any, **kwargs: Any) -> None:
        with pytest.raises(Refusal) as caught:
            call(*args, **kwargs)
        assert caught.value.reason == reason

    def session(self, fault: Any = "none", task: Any = "chat", timeout_ms: Any = 5000, artifact: Any = None) -> Any:
        weights = self.models / "model.gguf"
        weights.write_text(fault, encoding="utf-8")
        model = s.entry(files=[{"path": "model.gguf", "sha256": sha256_file(weights), "bytes": len(fault)}], task=task)
        artifact = artifact or binary_identity(self.server)
        machine = s.host(
            runtimes=[{"kind": "llama_cpp", "status": "present", "version": "b1-fake", "artifact_sha256": artifact}]
        )
        prof = s.profile(
            model,
            machine,
            limits={
                "request_timeout_ms": timeout_ms,
                "load_timeout_ms": 600 if fault in ("loading", "slow_props") else 5000,
            },
            runtime={"kind": "llama_cpp", "version": "b1-fake", "artifact_sha256": artifact, "backend": "metal"},
        )
        backend = LlamaCppBackend(models_dir=self.models, executable=self.server)
        return s.session(self.dir, model=model, machine=machine, prof=prof, backend=backend, models_dir=self.models)

    def test_launch_generate_tool_embed_and_stop(self) -> None:
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://192.0.2.1:1", "LLAMA_ARG_HOST": "192.0.2.1"}):
            session = self.session()
            loaded = session.load()
        assert loaded["identity"] == "launched_verified"
        assert loaded["peak_memory_source"] == ("linux_vmhwm" if sys.platform == "linux" else None)
        reply = session.generate(s.ask("hi"))
        assert (reply["result"]["text"], reply["usage"]["prompt_tokens"]) == ("Hello there", 1)
        proposal = session.generate(s.ask("tool", tools=[s.READ_FILE]))["result"]
        assert proposal["arguments"] == {"path": "src/a.py"}
        assert session.backend.embed(["abc", "a"], 5).rows == [[300000, -500000], [100000, -500000]]
        assert session.backend.rerank("q", ["a", "b"], 5).rows == [0, -1000000]
        child, work = session.backend.process.process, session.backend.process.dir
        assert work.stat().st_mode & 511 == 448
        session.unload()
        assert child.poll() is not None
        assert not work.exists()

    def test_the_runtime_dies_with_a_killed_host_and_keeps_the_lock_until_then(self) -> None:
        lock = s.private_dir(self.dir, "lock") / "inference.lock"
        pid_file = self.dir / "pid"
        runtime = self.dir / "runtime"
        # It ignores SIGTERM, so only the guard's second step can end it.
        runtime.write_text(f"#!/bin/sh\ntrap '' TERM\necho $$ > {pid_file}\nwhile :; do sleep 0.1; done\n")
        runtime.chmod(0o700)
        host = textwrap.dedent(f"""
            import fcntl, os, time
            from gefi_model.adapters.inference.launch import RuntimeProcess
            from gefi_model.adapters.inference.profiling.hardware import binary_identity
            handle = os.open({str(lock)!r}, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
            fcntl.flock(handle, fcntl.LOCK_EX)
            process = RuntimeProcess({str(runtime)!r}, binary_identity({str(runtime)!r}))
            process.start([], hold=(handle,))
            time.sleep(60)
        """)
        parent = subprocess.Popen([sys.executable, "-c", host])
        self.addCleanup(parent.kill)
        while not pid_file.exists() or not pid_file.read_text().strip():
            assert parent.poll() is None
            time.sleep(0.02)
        pid = int(pid_file.read_text())
        parent.kill()
        parent.wait()
        with open(lock, "rb") as handle:
            with pytest.raises(BlockingIOError):
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the orphan still runs
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(0.05)
            else:
                raise AssertionError("the lock was never freed")
        with contextlib.suppress(ProcessLookupError):
            while time.monotonic() < deadline:
                os.kill(pid, 0)
                time.sleep(0.05)
            raise AssertionError("the runtime is still there")

    def test_wire_faults_are_named_and_unload(self) -> None:
        cases = {
            "status": "transport_status:500",
            "redirect": "transport_status:302",
            "html": "transport_content_type",
            "cut": "transport_interrupted",
            "die": "transport_interrupted",
            "error": "transport_server_error",
            "huge": "transport_response_too_large",
            "nan": "transport_event_malformed",
            "shape": "transport_event_malformed",
            "list": "transport_event_malformed",
            "second": "transport_event_malformed",
            "nousage": "usage_or_finish_reason_missing",
            "duplicate_done": "transport_event_after_end",
            "after_done": "transport_event_after_end",
        }
        for fault, reason in cases.items():
            with self.subTest(fault):
                session = self.session()
                session.load()
                self.refuses(reason, session.generate, s.ask(fault))
                assert session.loaded is None, "all of these may be retried, and only on a fresh runtime"
                session.unload()

    def test_a_server_that_only_pings_hits_the_deadline(self) -> None:
        session = self.session(timeout_ms=400)
        session.load()
        started = time.monotonic()
        self.refuses("request_timeout", session.generate, s.ask("hang"))
        assert time.monotonic() - started < 3

    def test_cancel_closes_the_socket(self) -> None:
        session = self.session()
        session.load()
        with contextlib.closing(session.stream(s.ask("hang_after_text"), request_id="stop-wire")) as events:
            assert next(events) == {"provisional": "pending"}
            session.cancel("stop-wire")
            self.refuses("cancelled", next, events)
        assert session.generate(s.ask("hi"))["result"]["text"] == "Hello there"
        session.unload()

    def test_load_faults(self) -> None:
        for fault, reason in (
            ("exit", "runtime_exited_during_load"),
            ("loading", "load_timeout"),
            ("slow_props", "load_timeout"),
            ("other", "runtime_serves_other_model"),
        ):
            with self.subTest(fault):
                session = self.session(fault)
                self.refuses(reason, session.load)
                assert session.backend.process is None

    def test_changed_binary_or_weights_refuse_before_launch(self) -> None:
        session = self.session(artifact=s.sha("other"))
        self.refuses("runtime_changed", session.load)
        session = self.session()
        (self.dir / "libllama.so").write_text("replaced", encoding="utf-8")
        self.refuses("runtime_changed", session.load)
        session = self.session()
        (self.models / "model.gguf").write_text("nonf", encoding="utf-8")
        self.refuses("weight_digest_mismatch:model.gguf", session.load)
        session = self.session()
        (self.models / "extra.gguf").write_text("x", encoding="utf-8")
        self.refuses("unregistered_model_file:extra.gguf", session.load)

    def test_stop_kills_a_process_that_ignores_sigterm(self) -> None:
        self.server.write_text(
            f"#!{sys.executable}\nimport signal,time\nsignal.signal(15, signal.SIG_IGN)\ntime.sleep(60)\n"
        )
        process = RuntimeProcess(self.server, binary_identity(self.server))
        process.start([])
        time.sleep(0.3)
        process.stop(grace=0.3)
        assert not process.running


class Endpoints(unittest.TestCase):
    def test_only_protected_local_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            private = s.private_dir(name)
            key = private / "key"
            key.write_text("k" * 40)
            key.chmod(0o600)
            Endpoint("http://127.0.0.1:9931", key)
            Endpoint("http://[::1]:9931", key)
            Endpoint(f"unix:{private}/s.sock")
            for url in (
                "http://localhost:1",
                "http://0.0.0.0:1",
                "http://192.168.1.4:1",
                "https://api.example.com:443",
                "http://127.0.0.1:1/v1",
                "http://127.0.0.1@example.com:80",
                "http://127.0.0.1:99999",
            ):
                with self.subTest(url), pytest.raises(Refusal) as caught:
                    Endpoint(url, key)
                assert caught.value.reason == "endpoint_not_loopback"
            with pytest.raises(Refusal) as caught:
                Endpoint("http://127.0.0.1:1")
            assert caught.value.reason == "endpoint_unauthenticated"
            key.chmod(0o644)
            with pytest.raises(Refusal) as caught:
                Endpoint("http://127.0.0.1:1", key)
            assert caught.value.reason == "private_path_exposed"
            private.chmod(0o755)
            with pytest.raises(Refusal):
                Endpoint(f"unix:{private}/s.sock")


if __name__ == "__main__":
    unittest.main()
