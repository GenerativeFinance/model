"""Hardware profile `gefi.model.hardware-profile.v1` and live pressure samples.

A profile wraps an INT-09 `gefi.intel-local.hardware.v1` snapshot and adds what qualification needs: chip, OS build,
storage, the GPU wired-memory limit and the runtimes that are installed. The probe runs a fixed list of read-only
commands and never records serial numbers, hardware UUIDs, host names, user names or paths. Anything it cannot read is
listed in `unavailable`; a gap is never filled from a specification sheet.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference.profiling.canon import (
    HEX64,
    IDENT,
    Record,
    Refusal,
    check_seal,
    digest,
    need_int,
    need_keys,
    need_str,
    seal,
)

SNAPSHOT_SCHEMA = "gefi.intel-local.hardware.v1"
SCHEMA = "gefi.model.hardware-profile.v1"
PRESSURE_SCHEMA = "gefi.model.pressure-sample.v1"
SOURCES = {"probe": "observed", "declared": "declared", "fixture": "synthetic"}
LEVELS = ("normal", "warn", "critical", "unknown")
RUNTIME_KINDS = ("llama_cpp", "mlx", "ollama")

# The only commands this module may run. All are read-only and take no caller input.
COMMANDS = {
    "sysctl": ("/usr/sbin/sysctl", "-n"),
    "sw_vers": ("/usr/bin/sw_vers",),
    "gpu": ("/usr/sbin/system_profiler", "SPDisplaysDataType", "-json"),
    "vm_stat": ("/usr/bin/vm_stat",),
    "thermal": ("/usr/bin/pmset", "-g", "therm"),
}


Run = Callable[..., str | None]


def run_command(name: str, *arguments: str) -> str | None:
    """Return stdout of an allowlisted command, or None if it is missing, slow or failing."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed read-only commands
            [*COMMANDS[name], *arguments],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            stdin=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def sha256_file(path: str | Path, chunk: int = 1 << 20) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as stream:
        while block := stream.read(chunk):
            hasher.update(block)
    return hasher.hexdigest()


def binary_identity(path: str | Path) -> str:
    """SHA-256 over a runtime binary and its own shared libraries.

    `llama-server` is usually a small launcher, so hashing it alone would miss a replaced `libllama` or `libggml`.
    """
    path = Path(path).resolve(strict=True)
    parts = {path}
    for folder in {path.parent, path.parent.parent / "lib"}:
        for stem in ("libllama", "libggml", "libmtmd", "libserver"):
            parts |= {item.resolve() for item in folder.glob(f"{stem}*") if item.is_file()}
    return digest("gefi.model.runtime-binary.v1", sorted([item.name, sha256_file(item)] for item in parts))


def _integer(text: str | None) -> int | None:
    return int(text) if text is not None and re.fullmatch(r"\d{1,20}", text) else None


def _runtime(kind: str, status: str, version: str | None = None, artifact: str | None = None) -> Record:
    return {"kind": kind, "status": status, "version": version, "artifact_sha256": artifact}


# Runs inside the MLX environment. It hashes the installed files itself: RECORD only says what pip once wrote.
MLX_IDENTITY = """
import base64, hashlib, json
from importlib import metadata
try:
    packages = [metadata.distribution(name) for name in ("mlx-lm", "mlx")]
except metadata.PackageNotFoundError:
    print(json.dumps({"status": "absent"}))
    raise SystemExit
records, intact = [], True
for package in packages:
    record = package.read_text("RECORD")
    records.append(record or "")
    intact = intact and bool(record)
    for item in package.files or ():
        if item.hash is None or item.suffix == ".pyc":
            continue
        try:
            found = hashlib.new(item.hash.mode, item.locate().read_bytes()).digest()
        except (OSError, ValueError):
            intact = False
            continue
        intact = intact and base64.urlsafe_b64encode(found).rstrip(b"=").decode() == item.hash.value
digest = hashlib.sha256("\\0".join(records).encode()).hexdigest() if intact else None
print(json.dumps({"status": "present", "version": packages[0].version, "artifact_sha256": digest}))
"""


def mlx_runtime(python: str | Path = sys.executable) -> Record:
    """MLX-LM and MLX core as installed for `python`, the interpreter that will run them.

    The identity covers the file hashes that pip recorded for both, and only if the files on disk still have them.
    """
    try:
        done = subprocess.run(  # noqa: S603 - a fixed script; -I ignores PYTHON* and the working directory
            [str(python), "-I", "-c", MLX_IDENTITY],
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
            stdin=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"},
        )
        found = json.loads(done.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return _runtime("mlx", "absent")
    if found["status"] != "present":
        return _runtime("mlx", "absent")
    return _runtime("mlx", "present", found["version"], found["artifact_sha256"])


def discover_runtimes(
    which: Any = shutil.which, version_of: Any = None, mlx_python: str | Path = sys.executable
) -> list[Record]:
    """List installed runtimes. Looks only at PATH and package metadata; starts no server and loads no model."""

    def binary_version(path: str) -> str | None:
        try:
            done = subprocess.run(  # noqa: S603 - the binary found on PATH, asked only for its version
                [path, "--version"],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
                stdin=subprocess.DEVNULL,
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            )
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
            return None
        match = re.search(r"version:?\s*(?:is\s+)?v?([0-9][0-9A-Za-z.+-]{0,63})", done.stdout + done.stderr)
        return match[1] if match else None

    version_of = version_of or binary_version
    found = []
    for kind, name in (("llama_cpp", "llama-server"), ("ollama", "ollama")):
        path = which(name)
        found.append(
            _runtime(kind, "present", version_of(path), binary_identity(path)) if path else _runtime(kind, "absent")
        )
    found.append(mlx_runtime(mlx_python))
    return sorted(found, key=lambda item: item["kind"])


def _darwin(run: Run, missing: list[str]) -> Any:
    def read(key: str) -> str | None:
        return run("sysctl", key)

    machine = {
        "model_code": read("hw.model"),
        "chip": read("machdep.cpu.brand_string"),
        "performance_cores": _integer(read("hw.perflevel0.physicalcpu")),
        "efficiency_cores": _integer(read("hw.perflevel1.physicalcpu")),
        "gpu_cores": None,
    }
    accelerators, discovery = [], "not_attempted"
    try:
        cards = json.loads(run("gpu") or "")["SPDisplaysDataType"]
        names = [c for c in cards if str(c.get("sppci_model", "")).startswith("Apple ")]
        if names:  # keep only the GPU name and core count: display entries can carry serial numbers
            accelerators = [{"kind": "apple_gpu", "name": names[0]["sppci_model"], "memory_bytes": None}]
            machine["gpu_cores"] = _integer(str(names[0].get("sppci_cores", "")))
        discovery = "observed"
    except (ValueError, KeyError, TypeError, AttributeError):
        missing.append("gpu")
    version = {"name": "macOS", "version": run("sw_vers", "-productVersion"), "build": run("sw_vers", "-buildVersion")}
    wired = _integer(read("iogpu.wired_limit_mb"))
    if not wired:  # 0 means "system default", whose value macOS does not report here
        missing.append("gpu_wired_limit")
    return machine, accelerators, discovery, version, wired * (1 << 20) if wired else None


def _linux(missing: list[str]) -> Any:
    version = {"name": "linux", "version": platform.release(), "build": None}
    missing += ["gpu", "gpu_wired_limit"]
    return (
        {"model_code": None, "chip": None, "performance_cores": None, "efficiency_cores": None, "gpu_cores": None},
        [],
        "not_attempted",
        version,
        None,
    )


def probe(
    storage_path: str | Path = ".",
    *,
    run: Any = run_command,
    system: Any = None,
    arch: Any = None,
    memory_bytes: Any = None,
    cores: int | None = None,
    runtimes: Sequence[Any] | None = None,
    label: str = "this-host",
) -> Record:
    """Observe this machine. Keyword arguments exist so tests can stand in for the operating system."""
    system = (system or platform.system()).lower()
    arch = {"aarch64": "arm64", "amd64": "x86_64"}.get(
        arch or platform.machine().lower(), arch or platform.machine().lower()
    )
    if system not in ("darwin", "linux") or arch not in ("arm64", "x86_64"):
        raise Refusal("hardware_probe_unsupported_platform")
    missing: list[str] = []
    machine, accelerators, discovery, version, wired = _darwin(run, missing) if system == "darwin" else _linux(missing)
    memory_bytes = memory_bytes or os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    usage = shutil.disk_usage(storage_path)
    missing += [f"machine.{key}" for key, value in machine.items() if value is None]
    missing += [f"os.{key}" for key, value in version.items() if value is None]
    snapshot = {
        "schema": SNAPSHOT_SCHEMA,
        "source": "probe",
        "os": system,
        "arch": arch,
        "memory": {
            "kind": "unified" if (system, arch) == ("darwin", "arm64") else "discrete",
            "system_bytes": memory_bytes,
        },
        "accelerators": accelerators,
        "accelerator_discovery": discovery,
        "cpu_logical_cores": cores or os.cpu_count() or 1,
        "label": need_str(label, "label", IDENT),
    }
    return validate(
        seal(
            {
                "schema": SCHEMA,
                "evidence_class": "observed",
                "snapshot": snapshot,
                "machine": machine,
                "os": version,
                "storage": {"total_bytes": usage.total, "free_bytes": usage.free},
                "gpu_wired_limit_bytes": wired,
                "runtimes": discover_runtimes() if runtimes is None else runtimes,
                "unavailable": sorted(set(missing)),
            }
        )
    )


def validate(raw: Record) -> Record:
    check_seal(raw, SCHEMA)
    need_keys(
        raw,
        "hardware_profile",
        (
            "schema",
            "evidence_class",
            "snapshot",
            "machine",
            "os",
            "storage",
            "gpu_wired_limit_bytes",
            "runtimes",
            "unavailable",
            "digest",
        ),
    )
    snap = need_keys(
        raw["snapshot"],
        "snapshot",
        ("schema", "source", "os", "arch", "memory", "accelerators", "accelerator_discovery", "cpu_logical_cores"),
        ("label",),
    )
    if snap["schema"] != SNAPSHOT_SCHEMA or SOURCES.get(snap["source"]) != raw["evidence_class"]:
        raise Refusal("hardware_profile_evidence_class_mismatch")
    need_keys(snap["memory"], "snapshot_memory", ("kind", "system_bytes"))
    need_int(snap["memory"]["system_bytes"], "system_bytes", 1)
    apple = any(a.get("kind") == "apple_gpu" for a in snap["accelerators"])
    if apple and (snap["os"], snap["arch"], snap["memory"]["kind"]) != ("darwin", "arm64", "unified"):
        raise Refusal("apple_gpu_requires_unified_darwin_arm64")
    if snap["accelerators"] and snap["accelerator_discovery"] == "not_attempted":
        raise Refusal("accelerators_listed_without_discovery")
    if raw["storage"] is not None:
        need_keys(raw["storage"], "storage", ("total_bytes", "free_bytes"))
        need_int(
            raw["storage"]["free_bytes"], "free_bytes", 0, need_int(raw["storage"]["total_bytes"], "total_bytes", 1)
        )
    if raw["gpu_wired_limit_bytes"] is not None:
        need_int(raw["gpu_wired_limit_bytes"], "gpu_wired_limit_bytes", 1)
    for item in raw["runtimes"]:
        need_keys(item, "runtime", ("kind", "status", "version", "artifact_sha256"))
        if item["kind"] not in RUNTIME_KINDS or item["status"] not in ("present", "absent"):
            raise Refusal("runtime_malformed")
        if item["artifact_sha256"] is not None:
            need_str(item["artifact_sha256"], "runtime_artifact_sha256", HEX64)
    return raw


def host_digest(profile: Record) -> str:
    """Identity of the machine and OS build. Free disk space and installed runtimes do not change it."""
    return digest(
        "gefi.model.host.v1", {key: profile[key] for key in ("snapshot", "machine", "os", "gpu_wired_limit_bytes")}
    )


def declared(
    *,
    label: str,
    system_bytes: int,
    chip: str,
    source: str = "declared",
    os_version: Any = None,
    storage: Any = None,
    gpu_wired_limit_bytes: Any = None,
    cores: int = 1,
    gpu_cores: Any = None,
    runtimes: Sequence[Any] = (),
) -> Record:
    """An Apple Silicon planning profile from a specification or fixture. It can never carry a measured result."""
    need_str(label, "label", IDENT)
    missing = ["os.build"] + ([] if gpu_wired_limit_bytes else ["gpu_wired_limit"]) + ([] if storage else ["storage"])
    return validate(
        seal(
            {
                "schema": SCHEMA,
                "evidence_class": SOURCES[source],
                "snapshot": {
                    "schema": SNAPSHOT_SCHEMA,
                    "source": source,
                    "os": "darwin",
                    "arch": "arm64",
                    "label": label,
                    "memory": {"kind": "unified", "system_bytes": system_bytes},
                    "accelerators": [{"kind": "apple_gpu", "name": chip, "memory_bytes": None}],
                    "accelerator_discovery": "declared",
                    "cpu_logical_cores": cores,
                },
                "machine": {
                    "model_code": None,
                    "chip": chip,
                    "performance_cores": None,
                    "efficiency_cores": None,
                    "gpu_cores": gpu_cores,
                },
                "os": {"name": "macOS", "version": os_version, "build": None},
                "storage": storage,
                "gpu_wired_limit_bytes": gpu_wired_limit_bytes,
                "runtimes": list(runtimes),
                "unavailable": sorted(missing),
            }
        )
    )


# --- live pressure ----------------------------------------------------------------------------------------------------


def pressure(
    level: Any = "unknown",
    available_bytes: int | None = None,
    swap_used_bytes: Any = None,
    speed_limit_pct: Any = None,
    source: str = "fixture",
) -> Record:
    if level not in LEVELS:
        raise Refusal("pressure_level_invalid")
    for name, value in (
        ("available_bytes", available_bytes),
        ("swap_used_bytes", swap_used_bytes),
        ("speed_limit_pct", speed_limit_pct),
    ):
        if value is not None:
            need_int(value, name)
    return {
        "schema": PRESSURE_SCHEMA,
        "source": source,
        "level": level,
        "available_bytes": available_bytes,
        "swap_used_bytes": swap_used_bytes,
        "speed_limit_pct": speed_limit_pct,
    }


def _swap_bytes(text: str | None) -> int | None:
    match = re.search(r"used = ([0-9]+)\.([0-9]{2})M", text or "")
    return (int(match[1]) * 100 + int(match[2])) * (1 << 20) // 100 if match else None


def sample_pressure(
    *, run: Any = run_command, system: Any = None, read: Any = lambda p: Path(p).read_text(encoding="ascii")
) -> Any:
    """One live sample. Unreadable values stay None and an unreadable level stays `unknown`."""
    if (system or platform.system()).lower() == "darwin":
        level = {"1": "normal", "2": "warn", "4": "critical"}.get(
            run("sysctl", "kern.memorystatus_vm_pressure_level"), "unknown"
        )
        stats, available = run("vm_stat") or "", None
        page = re.search(r"page size of (\d+) bytes", stats)
        pages = [re.search(rf"Pages {kind}:\s+(\d+)", stats) for kind in ("free", "inactive", "speculative")]
        known = [int(match[1]) for match in pages if match]
        if page and len(known) == len(pages):
            available = int(page[1]) * sum(known)
        thermal = re.search(r"CPU_Speed_Limit\s*=\s*(\d+)", run("thermal") or "")
        return pressure(
            level,
            available,
            _swap_bytes(run("sysctl", "vm.swapusage")),
            int(thermal[1]) if thermal else None,
            "darwin_probe",
        )
    try:
        info = dict(re.findall(r"^(\w+):\s+(\d+) kB", read("/proc/meminfo"), re.MULTILINE))
        total, available = int(info["MemTotal"]), int(info["MemAvailable"])
        swap = (int(info["SwapTotal"]) - int(info["SwapFree"])) * 1024
    except (OSError, KeyError, ValueError):
        return pressure(source="linux_probe")
    share = available * 1000 // total  # Linux has no kernel level equivalent, so derive one from fixed shares
    return pressure(
        "critical" if share < 50 else "warn" if share < 100 else "normal", available * 1024, swap, None, "linux_probe"
    )


def process_peak_bytes(pid: int, *, read: Any = lambda p: Path(p).read_text(encoding="ascii")) -> Any:
    """Peak resident bytes of a Linux process, else None. macOS RSS omits Metal buffers, so it is not reported here."""
    try:
        match = re.search(r"^VmHWM:\s+(\d+) kB", read(f"/proc/{int(pid)}/status"), re.MULTILINE)
    except OSError:
        return None
    return int(match[1]) * 1024 if match else None
