from __future__ import annotations

import base64
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, ClassVar

import pytest
from inference import support as s

from gefi_model.adapters.inference.mock import MockBackend
from gefi_model.adapters.inference.profiling import approval, cost, hardware, matrix, measure, memory, models
from gefi_model.adapters.inference.profiling.canon import (
    Record,
    Refusal,
    canonical,
    digest,
    need_keys,
    percentile,
    seal,
    strict_loads,
)

VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               100000.
Pages active:                             200000.
Pages inactive:                           300000.
Pages speculative:                         10000.
Pages purgeable:                            5000.
"""


def refuses(test: Any, reason: Any, call: Any, *args: Any, **kwargs: Any) -> None:
    with pytest.raises(Refusal) as caught:
        call(*args, **kwargs)
    assert caught.value.reason == reason


class Canon(unittest.TestCase):
    def test_canonical_rules(self) -> None:
        assert canonical({"b": 1, "a": "é"}) == '{"a":"é","b":1}'.encode()
        assert digest("a", {}) != digest("b", {})
        refuses(self, "non_canonical_value:$.x", canonical, {"x": 1.0})
        refuses(self, "json_duplicate_key", strict_loads, '{"secret words":1,"secret words":2}')
        refuses(self, "json_malformed", strict_loads, '{"n":' + "9" * 5000 + "}")
        refuses(self, "non_canonical_value:$", canonical, strict_loads('"\\ud800"'))
        refuses(self, "x_unknown_field:extra", need_keys, {"extra": 1}, "x", ())
        refuses(self, "x_unknown_field", need_keys, {"the model wrote this": 1}, "x", ())
        refuses(self, "json_malformed", strict_loads, b"\xff")
        assert [percentile([4, 1, 3, 2], p) for p in (500, 950, 1000)] == [2, 4, 4]


def fake_mac(changes: Any = None) -> Any:
    values = {
        "hw.model": "Mac99,1",
        "machdep.cpu.brand_string": "Apple M5 Pro",
        "hw.perflevel0.physicalcpu": "6",
        "hw.perflevel1.physicalcpu": "12",
        "iogpu.wired_limit_mb": "0",
        "kern.memorystatus_vm_pressure_level": "2",
        "vm.swapusage": "total = 2048.00M  used = 512.25M  free = 1535.75M  (encrypted)",
        **(changes or {}),
    }
    gpu = {
        "SPDisplaysDataType": [
            {
                "sppci_model": "Apple M5 Pro",
                "sppci_cores": "20",
                "spdisplays_ndrvs": [{"_spdisplays_display-serial-number": "SECRET-SERIAL"}],
            }
        ]
    }

    def run(name: Any, *arguments: Any) -> Any:
        if name == "sysctl":
            return values.get(arguments[0])
        return {
            "sw_vers": {"-productVersion": "27.2", "-buildVersion": "27C52"}.get(arguments[0]) if arguments else None,
            "gpu": json.dumps(gpu),
            "vm_stat": VM_STAT,
            "thermal": "CPU_Speed_Limit = 87",
        }[name]

    return run


def mac(changes: Any = None, **options: Any) -> Any:
    return hardware.probe(
        "/",
        run=fake_mac(changes),
        system="Darwin",
        arch="arm64",
        memory_bytes=64 * s.GIB,
        cores=18,
        runtimes=[],
        **options,
    )


class Hardware(unittest.TestCase):
    def test_apple_probe_is_observed_and_holds_no_identifiers(self) -> None:
        found = mac()
        assert found["evidence_class"] == "observed"
        assert (found["machine"]["gpu_cores"], found["os"]["build"]) == (20, "27C52")
        assert "SECRET-SERIAL" not in json.dumps(found)
        assert "gpu_wired_limit" in found["unavailable"]
        assert mac({"iogpu.wired_limit_mb": "57344"})["gpu_wired_limit_bytes"] == 56 * s.GIB

    def test_host_identity_changes_with_os_but_not_disk(self) -> None:
        first = mac()
        body = {k: v for k, v in first.items() if k != "digest"}
        fuller = seal({**body, "storage": {**first["storage"], "free_bytes": 1}})
        newer = seal({**body, "os": {**first["os"], "build": "27D1"}})
        assert hardware.host_digest(first) == hardware.host_digest(fuller)
        assert hardware.host_digest(first) != hardware.host_digest(newer)

    def test_a_fixture_cannot_claim_to_be_observed(self) -> None:
        body = {k: v for k, v in s.host().items() if k != "digest"}
        refuses(
            self,
            "hardware_profile_evidence_class_mismatch",
            hardware.validate,
            seal({**body, "evidence_class": "observed"}),
        )

    def test_pressure_samples(self) -> None:
        sample = hardware.sample_pressure(run=fake_mac(), system="Darwin")
        assert (sample["level"], sample["speed_limit_pct"], sample["available_bytes"]) == ("warn", 87, 410000 * 16384)
        assert sample["swap_used_bytes"] == 51225 * (1 << 20) // 100
        blind = hardware.sample_pressure(run=lambda *_: None, system="Darwin")
        assert (blind["level"], blind["available_bytes"]) == ("unknown", None)
        assert approval.pressure_reasons(s.STOP, blind) == ["memory_pressure_unknown"]

    def test_binary_identity_covers_libraries(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            binary, library = Path(name) / "llama-server", Path(name) / "libllama.dylib"
            binary.write_text("x")
            library.write_text("one")
            before = hardware.binary_identity(binary)
            library.write_text("two")
            assert before != hardware.binary_identity(binary)


class Memory(unittest.TestCase):
    def plan(self, gib: Any, weights: Any = 18, **load: Any) -> Any:
        return memory.plan(s.ARCHITECTURE, weights * s.GIB, s.host(gib), memory.workload(**load))

    def test_cache_groups(self) -> None:
        uniform = [{"kind": "kv", "layers": 32, "kv_heads": 8, "head_dim": 128}]
        window = [
            {"kind": "kv", "layers": 12, "kv_heads": 8, "head_dim": 64},
            {"kind": "kv_window", "layers": 12, "kv_heads": 8, "head_dim": 64, "window": 128},
        ]
        assert memory.cache_bytes({"cache": uniform}, 16384) == 2 * 32 * 8 * 128 * 16384 * 2
        assert memory.cache_bytes({"cache": window}, 32768) == 2 * 12 * 8 * 64 * 2 * (32768 + 128)
        assert memory.cache_bytes({"cache": [{"kind": "state", "layers": 24, "bytes_per_layer": 7}]}, 99) == 168

    def test_total_and_gpu_limits_are_separate(self) -> None:
        assert self.plan(64)["status"] == "fits"
        assert self.plan(24)["reasons"] == ["insufficient_memory", "exceeds_gpu_wired_limit"]
        tight = memory.plan(s.ARCHITECTURE, 25 * s.GIB, s.host(48, gpu_wired_limit_bytes=24 * s.GIB), memory.workload())
        assert tight["reasons"] == ["exceeds_gpu_wired_limit"]
        assert self.plan(64)["gpu_limit_source"] == "assumed_share"

    def test_context_storage_and_server_prompt_cache(self) -> None:
        assert "context_exceeds_model_max" in self.plan(64, context_tokens=65536)["reasons"]
        full = s.host(storage={"total_bytes": s.GIB * 500, "free_bytes": s.GIB})
        assert memory.plan(s.ARCHITECTURE, 9 * s.GIB, full, memory.workload())["reasons"] == ["insufficient_storage"]
        assert (
            self.plan(64, prompt_cache_bytes=8 * s.GIB)["required_bytes"] - self.plan(64)["required_bytes"] == 8 * s.GIB
        )


def fake_mlx(root: Path, code: str = "generate") -> Path:
    """An interpreter whose `mlx-lm` and `mlx` are two tiny packages installed under `root`."""
    site = root / "site"
    for name in ("mlx-lm", "mlx"):
        stem = name.replace("-", "_")
        info = site / f"{stem}-0.32.2.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 0.32.2\n")
        (site / f"{stem}.py").write_text(code)
        recorded = base64.urlsafe_b64encode(hashlib.sha256(code.encode()).digest()).rstrip(b"=").decode()
        (info / "RECORD").write_text(f"{stem}.py,sha256={recorded},{len(code)}\n{stem}-0.32.2.dist-info/RECORD,,\n")
    python = root / "python"
    lines = (f"#!{sys.executable}", "import sys", f"sys.path.insert(0, {str(site)!r})", "exec(sys.argv[3])")
    python.write_text("\n".join(lines))
    python.chmod(0o700)
    return python


class Mlx(unittest.TestCase):
    def test_identity_comes_from_the_interpreter_that_will_run_it(self) -> None:
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            first, second = fake_mlx(Path(one)), fake_mlx(Path(two), "changed")
            found = hardware.mlx_runtime(first)
            assert (found["status"], found["version"]) == ("present", "0.32.2")
            assert found["artifact_sha256"]
            assert found["artifact_sha256"] != hardware.mlx_runtime(second)["artifact_sha256"]
            listed = hardware.discover_runtimes(which=lambda _: None, mlx_python=first)
            assert found in listed
            # A file that no longer has its recorded hash leaves no identity, so no profile can match it.
            (Path(one) / "site" / "mlx_lm.py").write_text("patched")
            assert hardware.mlx_runtime(first)["artifact_sha256"] is None
        assert hardware.mlx_runtime("/nonexistent/python")["status"] == "absent"


class Models(unittest.TestCase):
    def test_entry_rules(self) -> None:
        cases: Any = {
            "model_revision_not_exact_invalid": {"revision": "main"},
            "chat_template_missing_invalid": {"template_sha256": None},
            "entry_task_or_format_unknown": {"format": "safetensors"},
        }
        for reason, change in cases.items():
            with self.subTest(reason):
                refuses(self, reason, models.validate_entry, s.entry(**change))
        rights = {**s.entry()["rights"], "decision": "unresolved"}
        refuses(self, "grants_without_approval", models.validate_entry, s.entry(rights=rights))
        layers = {**s.ARCHITECTURE, "layers": 33}
        refuses(self, "cache_groups_do_not_cover_layers", models.validate_entry, s.entry(architecture=layers))

    def test_symlink_out_of_the_model_directory_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            root = Path(name) / "m"
            root.mkdir()
            (Path(name) / "out").write_text("w")
            (root / "model.gguf").symlink_to(Path(name) / "out")
            model = s.entry(files=[{"path": "model.gguf", "sha256": s.sha("w"), "bytes": 1}])
            refuses(self, "weight_file_outside_root:model.gguf", models.verify_files, model, root)


class Measurement(unittest.TestCase):
    SHORT: ClassVar = {"sustained_us": 60 * 10**6}

    def measure(
        self, *, machine: Any = None, sample: Any = None, script: Any = (), protocol: Any = None, backend: Any = None
    ) -> Any:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        clock, machine = s.Clock(), machine or s.host()
        prof = s.profile(machine=machine)
        session = s.session(
            holder.name,
            clock=clock,
            machine=machine,
            prof=prof,
            script=script,
            backend=backend(clock) if backend else None,
            sample=sample,
        )
        receipt = measure.run(
            session,
            profile=prof,
            hardware=machine,
            requests=[s.ask()],
            clock_us=clock,
            sample=sample or s.calm(),
            observed_at=s.NOW,
            source_revision="0" * 40,
            protocol=self.SHORT if protocol is None else protocol,
        )
        assert session.loaded is None
        return receipt, prof

    def test_full_protocol_with_the_mock_stays_synthetic(self) -> None:
        receipt, prof = self.measure(
            protocol={}, backend=lambda c: MockBackend(clock=c, peak_bytes=5 * s.GIB, token_us=200_000)
        )
        measure.verify(receipt)
        assert (receipt["status"], receipt["evidence_class"], len(receipt["warm"])) == ("complete", "synthetic", 5)
        assert receipt["sustained_us"] >= 1800 * 10**6
        assert receipt["summary"]["sustained_throughput_milli_p50"] == 5000
        assert measure.usable(receipt, prof) == ["measurement_synthetic"]
        assert receipt["memory"]["observed_peak_bytes"] == 5 * s.GIB

    def test_a_simulated_adapter_on_a_real_host_is_still_synthetic(self) -> None:
        receipt, _ = self.measure(machine=mac())
        assert receipt["evidence_class"] == "synthetic"

    def test_short_protocol_and_missing_memory_are_not_usable(self) -> None:
        receipt, prof = self.measure()
        assert measure.usable(receipt, prof) == [
            "measurement_synthetic",
            "peak_memory_unobserved",
            "measurement_protocol_weakened",
        ]

    def test_pressure_stops_the_run(self) -> None:
        readings = [hardware.pressure("normal", 40 * s.GIB, 0)] * 12
        receipt, _ = self.measure(
            sample=lambda: readings.pop() if readings else hardware.pressure("critical", 40 * s.GIB, 0)
        )
        assert receipt["status"] == "aborted"
        assert "memory_pressure:critical" in receipt["aborted"]

    def test_drift_is_unstable(self) -> None:
        class Fading(MockBackend):
            def stream(self, *args: Any) -> Any:
                self.token_us += 400
                return super().stream(*args)

        receipt, _ = self.measure(backend=lambda clock: Fading(clock=clock))
        assert receipt["status"] == "unstable"
        assert receipt["summary"]["throughput_drift_milli"] > 150

    def test_edited_statistics_are_found_even_when_resealed(self) -> None:
        receipt, _ = self.measure()
        body = {k: v for k, v in receipt.items() if k != "digest"}
        body["summary"] = {**body["summary"], "sustained_throughput_milli_p50": 10**6}
        refuses(self, "measurement_summary_inconsistent", measure.verify, seal(body))


class Cost(unittest.TestCase):
    RATES: ClassVar = {
        "hardware_microusd": 2_000_000_000,
        "lifetime_active_seconds": 10_000_000,
        "electricity_microusd_per_kwh": 200_000,
        "review_microusd_per_hour": 60_000_000,
    }

    def test_failures_and_review_are_paid_for(self) -> None:
        done = cost.task_cost(
            active_us=3600 * 10**6,
            energy_mj=360_000_000,
            review_us=1800 * 10**6,
            attempted=10,
            accepted=4,
            rates=self.RATES,
        )
        assert done["parts_microusd"] == {"hardware": 720000, "review": 30000000, "energy": 20000}
        assert done["microusd_per_accepted_task"] == 30740000 // 4

    def test_unknown_energy_and_no_accepted_task(self) -> None:
        done = cost.task_cost(active_us=1, energy_mj=None, review_us=0, attempted=1, accepted=0, rates=self.RATES)
        assert done["incomplete"] == ["energy_unmeasured", "no_accepted_tasks"]
        assert done["microusd_per_accepted_task"] is None


class Matrix(unittest.TestCase):
    def candidates(self, level: Any = "primary") -> Record:
        proof = {"level": level, "ref": "synthetic" if level != "unverified" else None}
        artifact = {
            "repo": "synthetic/x",
            "revision": "c" * 40,
            "format": "gguf",
            "scheme": "q4-synthetic",
            "bits_per_weight_milli": 4500,
            "bytes": 18 * s.GIB,
            "publisher": "synthetic",
            "conversion": "synthetic",
            "file_sha256": {"model.gguf": s.sha("weights")},
        }
        return {
            "schema": models.CANDIDATES_SCHEMA,
            "observed_at": s.NOW,
            "models": [
                {
                    "model_id": "synthetic-8b",
                    "repo": "synthetic/x",
                    "revision": "c" * 40,
                    "task": "chat",
                    "architecture": s.ARCHITECTURE,
                    "license": "Apache-2.0",
                    "tool_support": "native",
                    "artifacts": [artifact],
                    "notes": [],
                    "evidence": dict.fromkeys(("architecture", "license", "tool_support", "artifacts"), proof),
                }
            ],
        }

    def test_no_row_is_routable_without_a_measurement(self) -> None:
        result = matrix.build(self.candidates(), [s.host(24), s.host(64)], source_revision="0" * 40)
        assert result["counts"] == {"measured": 0, "refused": 3, "unavailable": 9}
        assert not any(row["routable"] for row in result["rows"])
        fits = [row for row in result["rows"] if row["estimate"] and row["estimate"]["status"] == "fits"]
        assert fits
        assert all("measurement_absent" in row["reasons"] for row in fits)

    def test_a_synthetic_receipt_does_not_make_a_row_measured(self) -> None:
        case = Measurement()
        self.addCleanup(case.doCleanups)
        prof = s.profile(
            runtime={"kind": "llama_cpp", "version": "1", "artifact_sha256": s.sha("r"), "backend": "metal"},
            limits={"context_tokens": 8192},
        )
        receipt, _ = case.measure()
        result = matrix.build(
            self.candidates(),
            [s.host()],
            runtimes=("llama_cpp",),
            contexts=(8192,),
            source_revision="0" * 40,
            measured=[("synthetic-64g", "synthetic-8b", "q4-synthetic", "llama_cpp", 8192, s.entry(), prof, receipt)],
        )
        assert not result["rows"][0]["routable"]
        assert "measurement_synthetic" in result["rows"][0]["reasons"]

    def measured(self, machine: Any, model: Any = None, scheme: Any = "q4-synthetic", candidates: Any = None) -> Any:
        """A matrix for `machine` with a genuine-looking receipt that was made on the 64 GB host."""
        model, host = model or s.entry(), s.observed_host()
        prof, receipt = s.measured(model, host, limits={"context_tokens": 8192})
        label = machine["snapshot"]["label"]
        return matrix.build(
            candidates or self.candidates(),
            [machine],
            runtimes=("llama_cpp",),
            contexts=(8192,),
            source_revision="0" * 40,
            measured=[(label, "synthetic-8b", scheme, "llama_cpp", 8192, model, prof, receipt)],
        )["rows"][0]

    def test_a_receipt_counts_only_for_its_own_host_scheme_and_files(self) -> None:
        row = self.measured(s.observed_host())
        assert (row["status"], row["routable"], row["reasons"]) == ("measured", True, [])
        other = s.observed_host(cores=99)  # same label, another machine
        refuses(self, "matrix_receipt_for_other_host", self.measured, other)
        refuses(self, "matrix_receipt_does_not_match_row", self.measured, s.observed_host(), scheme="q8")
        files = [{"path": "model.gguf", "sha256": s.sha("other weights"), "bytes": 4 * s.GIB}]
        row = self.measured(s.observed_host(), s.entry(files=files))
        assert (row["routable"], row["reasons"]) == (False, ["measurement_for_other_files"])

    def test_a_receipt_does_not_lift_a_refusal(self) -> None:
        candidates = self.candidates()
        candidates["models"][0]["artifacts"][0]["bytes"] = 900 * s.GIB
        row = self.measured(s.observed_host(), candidates=candidates)
        assert (row["status"], row["routable"]) == ("refused", False)


if __name__ == "__main__":
    unittest.main()
