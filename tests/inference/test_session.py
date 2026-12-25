from __future__ import annotations

import json
import os
import pwd
import tempfile
import threading
import time
import unittest
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from inference import support as s

from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling import approval, hardware, memory
from gefi_model.adapters.inference.profiling.canon import Refusal, seal
from gefi_model.adapters.inference.session import RECEIPT_SCHEMA, Budget, HostLock, ReceiptLog, host_lock_directory


class Base(unittest.TestCase):
    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.dir = holder.name

    def refuses(self, reason: Any, call: Any, *args: Any, **kwargs: Any) -> None:
        with pytest.raises(Refusal) as caught:
            call(*args, **kwargs)
        assert caught.value.reason == reason

    def receipts(self) -> Any:
        with open(f"{self.dir}/state/receipts.jsonl", encoding="utf-8") as stream:
            return [json.loads(line) for line in stream]


class LoadGate(Base):
    def test_unapproved_expired_and_revoked_profiles_never_reach_the_backend(self) -> None:
        model, machine = s.entry(), s.host()
        cases: Any = {
            "profile_not_approved": {"prof": s.profile(approve=False)},
            "approval_expired_or_not_yet_valid": {"now": "2027-02-01T00:00:00Z"},
            "model_revoked:bad": {
                "revocations": {**s.NO_REVOCATIONS, "revoked": [{"model_id": "synthetic-8b", "reason": "bad"}]}
            },
            "revocation_state_unavailable": {"revocations": None},
            "host_changed": {"machine": s.host(os_version="27.1"), "prof": s.profile(model, machine)},
            "license_expired": None,
        }
        expired = s.entry(
            license={
                "status": "resolved",
                "spdx": "Apache-2.0",
                "evidence_ref": "x",
                "expires_at": "2026-12-24T11:59:59Z",
            }
        )
        cases["license_expired"] = {"model": expired}
        for reason, options in cases.items():
            with self.subTest(reason):
                backend = MockBackend()
                self.refuses(reason, s.session(self.dir, backend=backend, **options).load)
                assert not backend.opened

    def test_changed_entry_is_refused(self) -> None:
        changed = s.entry(files=[{"path": "model.gguf", "sha256": s.sha("other"), "bytes": 4 * s.GIB}])
        self.refuses("entry_changed", s.session(self.dir, model=changed, prof=s.profile()).load)

    def test_pressure_and_occupied_memory_refuse(self) -> None:
        for sample, reason in (
            (hardware.pressure("warn", 40 * s.GIB), "memory_pressure:warn"),
            (hardware.pressure("unknown"), "memory_pressure_unknown"),
            (hardware.pressure("normal", 40 * s.GIB, 0, 60), "thermal_throttling"),
            (hardware.pressure("normal", 2 * s.GIB), "insufficient_available_memory"),
        ):
            with self.subTest(reason):
                self.refuses(reason, s.session(self.dir, sample=lambda value=sample: value).load)

    def test_one_loaded_model_per_host(self) -> None:
        first, second = s.session(self.dir), s.session(self.dir)
        first.load()
        self.refuses("host_busy", second.load)
        first.unload()
        second.load()
        second.unload()

    def test_runtime_identity_mismatches_unload(self) -> None:
        for field, value, reason in (
            ("runtime_version", "2", "runtime_version_mismatch"),
            ("context_tokens", 2048, "runtime_context_mismatch"),
            ("template_sha256", None, "chat_template_missing"),
            ("template_sha256", s.sha("x"), "chat_template_mismatch"),
        ):
            backend = OddBackend({field: value})
            with self.subTest(reason):
                self.refuses(reason, s.session(self.dir, backend=backend).load)
                assert not backend.opened

    def test_unverified_weights_refuse_for_a_real_backend(self) -> None:
        backend = MockBackend()
        backend.measurement = "measured"
        self.refuses("weights_unverified", s.session(self.dir, backend=backend).load)


class Generation(Base):
    def loaded(self, **options: Any) -> Any:
        session = s.session(self.dir, **options)
        session.load()
        self.addCleanup(session.unload)
        return session

    def test_text_is_deterministic_and_receipts_hold_no_content(self) -> None:
        session = self.loaded()
        first, second = session.generate(s.ask("secret-marker")), session.generate(s.ask("secret-marker"))
        assert first == second
        assert first["measurement"] == "simulated"
        assert [r["outcome"] for r in self.receipts()] == ["completed:text"] * 2
        raw = json.dumps(self.receipts())
        assert "secret-marker" not in raw
        assert first["result"]["text"].split()[0] not in raw

    def test_streamed_text_is_provisional_then_validated(self) -> None:
        events = list(self.loaded(script=[{"text": "a b c"}]).stream(s.ask()))
        assert "".join(e["provisional"] for e in events[:-1]) == "a b c"
        assert events[-1]["response"]["result"]["text"] == "a b c"

    def test_valid_read_proposal_is_data_only(self) -> None:
        session = self.loaded(script=[{"calls": [{"name": "read_file", "arguments": {"path": "src/a.py"}}]}])
        result = session.generate(s.ask(tools=[s.READ_FILE]))["result"]
        assert (result["kind"], result["executed"], result["arguments"]) == (
            "tool_proposal",
            False,
            {"path": "src/a.py"},
        )

    def test_valid_abstention(self) -> None:
        session = self.loaded(script=[{"calls": [{"name": "abstain", "arguments": {"reason": "no log"}}]}])
        assert session.generate(s.ask(tools=[s.READ_FILE]))["result"] == {"kind": "abstention", "reason": "no log"}

    def test_bad_output_refuses_and_the_session_survives(self) -> None:
        good, call = {"path": "a"}, "read_file"
        cases: Any = {
            "tool_arguments_malformed": {"calls": [{"name": call, "arguments": '{"path": "a"'}]},
            "tool_unknown": {"calls": [{"name": "rm_rf", "arguments": good}]},
            "tool_call_duplicate": {"calls": [{"name": call, "arguments": good}] * 2},
            "tool_calls_multiple": {
                "calls": [{"name": call, "arguments": good}, {"name": call, "arguments": {"path": "b"}}]
            },
            "tool_call_truncated": {"calls": [{"name": call, "arguments": good}], "finish_reason": "length"},
            "value_unknown_field:$": {"calls": [{"name": call, "arguments": {**good, "sudo": True}}]},
            "value_pattern:$.path": {"calls": [{"name": call, "arguments": {"path": "a; rm"}}]},
            "value_type:$.start_line": {"calls": [{"name": call, "arguments": {**good, "start_line": True}}]},
            "tool_call_missing": {"text": "x", "finish_reason": "tool_calls"},
            "finish_reason_unknown": {"text": "x", "finish_reason": "content_filter"},
            "response_empty": {"text": " "},
        }
        session = self.loaded(script=[*cases.values(), {"text": "fine"}])
        for reason in cases:
            with self.subTest(reason):
                self.refuses(reason, session.generate, s.ask(tools=[s.READ_FILE]))
        assert session.generate(s.ask())["result"]["text"] == "fine"
        assert len(self.receipts()) == len(cases) + 1

    def test_duplicate_json_keys_refuse(self) -> None:
        session = self.loaded(script=[{"calls": [{"name": "read_file", "arguments": '{"path":"a","path":"b"}'}]}])
        self.refuses("tool_arguments_malformed", session.generate, s.ask(tools=[s.READ_FILE]))

    def test_tool_call_without_offered_tools_refuses(self) -> None:
        session = self.loaded(script=[{"calls": [{"name": "read_file", "arguments": {"path": "a"}}]}])
        self.refuses("tool_call_without_tools", session.generate, s.ask())

    def test_structured_output(self) -> None:
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["n"],
            "properties": {"n": {"type": "integer"}},
        }
        session = self.loaded(
            script=[{"text": '{"n":3}'}, {"text": "{n:3}"}, {"text": '{"n":3}', "finish_reason": "length"}]
        )
        ask = s.ask(response_schema=schema)
        assert session.generate(ask)["result"] == {"kind": "structured", "value": {"n": 3}}
        self.refuses("json_malformed", session.generate, ask)
        self.refuses("structured_output_truncated", session.generate, ask)

    def test_context_and_output_limits_are_checked_before_generation(self) -> None:
        session = self.loaded()
        self.refuses("output_limit_exceeded", session.generate, s.ask(max_output_tokens=257))
        self.refuses("context_exceeded", session.generate, s.ask("word " * 4096))
        assert session.backend.requests == []

    def test_budget_reserves_the_worst_case(self) -> None:
        session = self.loaded(budget=Budget(calls=1, tokens=10**6, time_us=10**9))
        session.generate(s.ask())
        self.refuses("budget_exhausted:calls", session.generate, s.ask())
        tight = Budget(calls=9, tokens=30, time_us=10**9)
        session.budget = tight
        self.refuses("budget_exhausted:tokens", session.generate, s.ask())
        assert tight.spent["calls"] == 0

    def test_transport_fault_unloads_and_needs_an_explicit_reload(self) -> None:
        session = self.loaded(script=[{"text": "a", "refuse": "transport_interrupted"}, {"text": "ok"}])
        self.refuses("transport_interrupted", session.generate, s.ask())
        self.refuses("model_not_loaded", session.generate, s.ask())
        session.load()
        assert session.generate(s.ask())["result"]["text"] == "ok"

    def test_approval_expiring_mid_session_stops_the_next_request(self) -> None:
        clock = ["2026-12-24T12:00:00Z"]
        session = self.loaded(now=lambda: clock[0])
        session.generate(s.ask())
        clock[0] = "2027-01-31T00:00:00Z"
        self.refuses("approval_expired_or_not_yet_valid", session.generate, s.ask())

    def test_closing_the_stream_cancels_and_is_recorded(self) -> None:
        session = self.loaded(script=[{"text": "a b c d"}])
        stream = session.stream(s.ask())
        next(stream)
        self.refuses("session_busy", session.generate, s.ask())
        self.refuses("session_busy", session.unload)
        stream.close()
        assert self.receipts()[-1]["outcome"] == "refused:closed_by_caller"
        session.generate(s.ask())

    def test_malformed_requests(self) -> None:
        session = self.loaded()
        image = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "http://example.invalid/x"}}]}]
        self.refuses("message_malformed", session.generate, {**s.ask(), "messages": image})
        self.refuses("request_unknown_field:temperature", session.generate, {**s.ask(), "temperature": 1})
        assert self.receipts()[0]["request_digest"] is None


class Batches(Base):
    def test_embedding_and_reranking_are_guarded_and_recorded(self) -> None:
        session = s.session(self.dir, model=s.entry(task="embedding"))
        self.refuses("model_not_loaded", session.embed, ["a"])
        session.load()
        assert session.embed(["a", "b"]) == session.embed(["a", "b"])
        self.refuses("context_exceeded", session.embed, ["x" * 4097])
        self.refuses("batch_malformed", session.embed, [])
        self.refuses("model_is_not_for_reranking", session.rerank, "q", ["a"])
        session.unload()
        assert self.receipts()[1]["outcome"] == "completed:embedding"
        session = s.session(self.dir, model=s.entry(task="reranking"))
        session.load()
        assert session.rerank("red car", ["a red car", "blue"]) == [2 * 10**6, 0]
        session.unload()


class OddBackend(MockBackend):
    """Reports something other than what was approved."""

    def __init__(self, changes: Any) -> None:
        super().__init__()
        self.changes = changes

    def open(self, profile: Any, entry: Any, timeout: Any) -> Any:
        return {**super().open(profile, entry, timeout), **self.changes}


class SlowBackend(MockBackend):
    """Blocks after its first word until it is cancelled, like a real socket read."""

    def __init__(self) -> None:
        super().__init__()
        self.wake = threading.Event()

    def stream(self, req: Any, tools: Any, timeout: Any) -> Generator[Any]:
        self.wake.clear()
        yield {"type": "text", "text": "first"}
        self.wake.wait(10)
        raise Refusal("transport_interrupted")

    def cancel(self) -> None:
        self.wake.set()


class Interruption(Base):
    def test_cancel_from_another_thread(self) -> None:
        session = s.session(self.dir, backend=SlowBackend())
        session.load()
        threading.Timer(0.1, session.cancel).start()
        self.refuses("cancelled", session.generate, s.ask())
        assert session.loaded is not None
        session.unload()

    def test_timeout_and_pressure_unload(self) -> None:
        started = time.monotonic()
        session = s.session(self.dir, backend=SlowBackend(), prof=s.profile(limits={"request_timeout_ms": 200}))
        session.load()
        self.refuses("request_timeout", session.generate, s.ask())
        assert session.loaded is None
        readings = [hardware.pressure("normal", 40 * s.GIB)] * 3
        session = s.session(
            self.dir,
            backend=SlowBackend(),
            sample=lambda: readings.pop() if readings else hardware.pressure("critical", 40 * s.GIB),
        )
        session.load()
        self.refuses("memory_pressure:critical", session.generate, s.ask())
        assert session.loaded is None
        assert time.monotonic() - started < 5


class LateBackend(MockBackend):
    """Cancelled while it counts the prompt, or just before its stream opens. The first cancel is then lost."""

    def __init__(self, when: str) -> None:
        super().__init__()
        self.when, self.session, self.cancels = when, None, 0
        self.wake = threading.Event()

    def count_prompt(self, req: Any, tools: Any, timeout: Any) -> Any:
        if self.when == "count":
            self.session.cancel()  # type: ignore[attr-defined]
        return super().count_prompt(req, tools, timeout)

    def stream(self, req: Any, tools: Any, timeout: Any) -> Generator[Any]:
        if self.when == "open":
            self.session.cancel()  # type: ignore[attr-defined]
        self.wake.clear()
        self.wake.wait(5)
        raise Refusal("transport_interrupted")
        yield {}

    def cancel(self) -> None:
        self.cancels += 1
        self.wake.set()


class LostSignals(Base):
    def test_an_early_cancel_is_not_lost(self) -> None:
        for moment in ("count", "open"):
            backend = LateBackend(moment)
            session = backend.session = s.session(self.dir, backend=backend)
            session.load()
            started = time.monotonic()
            with self.subTest(moment):
                self.refuses("cancelled", session.generate, s.ask())
                assert time.monotonic() - started < 2
                assert session.budget.spent["calls"] == (0 if moment == "count" else 1)
            session.unload()

    def test_a_cancel_after_the_end_does_not_reach_the_next_request(self) -> None:
        session = s.session(self.dir)
        session.load()
        session.generate(s.ask())
        session.cancel()
        assert session.generate(s.ask())["result"]["kind"] == "text"
        session.unload()

    def test_closing_the_stream_is_charged(self) -> None:
        session = s.session(self.dir, budget=Budget(calls=2, tokens=10**6, time_us=10**9))
        session.load()
        for _ in range(2):
            stream = session.stream(s.ask())
            next(stream)
            stream.close()
        assert session.budget.spent["calls"] == 2
        assert session.budget.spent["tokens"] >= 2 * 64
        self.refuses("budget_exhausted:calls", session.generate, s.ask())
        session.unload()

    def test_a_broken_batch_unloads(self) -> None:
        class Broken(MockBackend):
            def embed(self, texts: Any, timeout: Any) -> Any:
                raise Refusal("transport_interrupted")

        session = s.session(self.dir, model=s.entry(task="embedding"), backend=Broken())
        session.load()
        self.refuses("transport_interrupted", session.embed, ["a"])
        self.refuses("model_not_loaded", session.embed, ["a"])


class Binding(Base):
    def test_one_lock_for_all_state_directories(self) -> None:
        lock = s.private_dir(self.dir, "shared")
        sessions = []
        for name in ("one", "two"):
            os.mkdir(f"{self.dir}/{name}")
            session = s.session(f"{self.dir}/{name}")
            session.lock = HostLock(lock)
            sessions.append(session)
        sessions[0].load()
        self.refuses("host_busy", sessions[1].load)
        sessions[0].unload()

    def test_the_lock_place_ignores_the_environment(self) -> None:
        home = pwd.struct_passwd(("u", "x", os.getuid(), 0, "", self.dir, "/bin/sh"))
        changed = {"HOME": "/elsewhere", "TMPDIR": "/elsewhere"}
        with mock.patch.object(pwd, "getpwuid", return_value=home), mock.patch.dict(os.environ, changed):
            assert host_lock_directory() == Path(self.dir) / ".gefi-model"

    def test_a_memory_plan_for_a_smaller_model_is_refused(self) -> None:
        small, large = s.entry(), s.entry(files=[{"path": "m.gguf", "sha256": s.sha("w"), "bytes": 30 * s.GIB}])
        made = s.profile(large)
        body = {k: v for k, v in made.items() if k != "digest"}
        prof = seal({**body, "memory_plan": s.profile(small)["memory_plan"]})
        self.refuses("memory_plan_for_other_model", s.session(self.dir, model=large, prof=prof).load)

    def test_files_replaced_while_loading_are_refused(self) -> None:
        folder = Path(self.dir)
        weights = folder / "models" / "model.gguf"
        weights.parent.mkdir()
        weights.write_text("weights")

        class Replacing(MockBackend):
            measurement = "measured"

            def open(self, *args: Any) -> Any:
                (folder / "new").write_text("WEIGHTS")
                os.replace(folder / "new", weights)
                return super().open(*args)

        model = s.entry(files=[{"path": "model.gguf", "sha256": s.sha("weights"), "bytes": 7}])
        session = s.session(self.dir, model=model, backend=Replacing(), models_dir=weights.parent)
        self.refuses("weights_changed_during_load", session.load)
        assert session.loaded is None


class Receipts(Base):
    def test_two_sessions_share_one_chain(self) -> None:
        path = s.private_dir(self.dir) / "receipts.jsonl"
        logs = [ReceiptLog(path) for _ in range(4)]
        body = {"schema": RECEIPT_SCHEMA}
        threads = [threading.Thread(target=lambda log=log: [log.append(body) for _ in range(20)]) for log in logs]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(self.receipts()) == 80
        ReceiptLog(path)

    def test_a_refused_load_leaves_a_receipt(self) -> None:
        self.refuses("profile_not_approved", s.session(self.dir, prof=s.profile(approve=False)).load)
        assert [r["outcome"] for r in self.receipts()] == ["load_refused:profile_not_approved"]

    def test_restart_continues_the_chain_and_tampering_is_found(self) -> None:
        for _ in range(2):
            session = s.session(self.dir)
            session.load()
            session.generate(s.ask())
            session.unload()
        path = f"{self.dir}/state/receipts.jsonl"
        rows = self.receipts()
        assert rows[1]["previous"] == rows[0]["digest"]
        with open(path, encoding="utf-8") as stream:
            lines = stream.readlines()
        with open(path, "w", encoding="utf-8") as stream:
            stream.write(lines[1])
        self.refuses("receipt_chain_broken", ReceiptLog, path)

    def test_profile_rules(self) -> None:
        self.refuses("only_concurrency_one_is_supported", s.profile, limits={"max_concurrency": 2})
        self.refuses("output_limit_leaves_no_prompt", s.profile, limits={"max_output_tokens": 4096})
        self.refuses(
            "memory_plan_covers_less_context_than_limits", s.profile, load=memory.workload(context_tokens=2048)
        )
        broken = {**s.profile(), "model_id": "other"}
        self.refuses(f"record_digest_mismatch:{approval.SCHEMA}", approval.validate, broken)


if __name__ == "__main__":
    unittest.main()
