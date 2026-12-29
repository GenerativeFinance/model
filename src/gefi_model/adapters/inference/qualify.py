"""What stands between a machine, a runtime and a model on one side and a qualification on the other. Three records:

- `inspect_host` looks at one machine and says what each candidate still lacks on it. It needs no model.
- `diagnose` checks everything that `InferenceSession.load` will check, for one profile, and lists all problems at once
  with who can solve them. It starts nothing.
- `probe` asks a loaded model small public questions, to see whether the runtime keeps its limits and its promises.

None of them downloads, approves or qualifies anything. A gap is reported as `not_checked`, `not_run` or `unavailable`,
and never as passed. A complete probe is a reason to measure, and only an independent evaluation can qualify a model.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from gefi_model.adapters.inference import clearance as clearances
from gefi_model.adapters.inference.contract import request
from gefi_model.adapters.inference.faults import classify
from gefi_model.adapters.inference.launch import MAX_SOCKET_PATH
from gefi_model.adapters.inference.profiling import approval, hardware, matrix
from gefi_model.adapters.inference.profiling.canon import Record, Refusal, digest, need_int, percentile, seal, when
from gefi_model.adapters.inference.profiling.measure import first_tokens, throughput_milli
from gefi_model.adapters.inference.profiling.memory import workload
from gefi_model.adapters.inference.profiling.models import entry_digest, verify_files
from gefi_model.adapters.inference.session import HostLock
from gefi_model.adapters.inference.transport import private_path

HOST_SCHEMA = "gefi.model.host-inspection.v1"
DIAGNOSIS_SCHEMA = "gefi.model.backend-diagnosis.v1"
PROBE_SCHEMA = "gefi.model.capability-probe.v1"

# --- one machine ------------------------------------------------------------------------------------------------------

STEPS = (
    "The owner of the machine approves it for local inference and names it.",
    "A person decides on the rights of each model and records the decision in its entry.",
    "A person obtains the approved files outside of this tool. No command here downloads weights.",
    "`inference files` hashes them, and `approval.build` makes a profile that a person approves with an end date.",
    "`inference diagnose` has to report no problem.",
    "`inference capabilities` has to pass every probe.",
    "`inference measure` runs the 30-minute protocol.",
    "Session 4 evaluates the model on cases that its authors have not seen, and issues the qualification.",
)


def inspect_host(host: Record, candidates: Record, *, source_revision: str, load: Record | None = None) -> Record:
    """`host` comes from `hardware.probe` or is a declared plan. Whatever it says, nothing is approved here."""
    hardware.validate(host)
    table = matrix.build(candidates, [host], load=load or workload(), source_revision=source_revision)
    problems = []
    if host["evidence_class"] != "observed":
        problems.append("host_not_observed")
    if not any(a["kind"] == "apple_gpu" for a in host["snapshot"]["accelerators"]):
        problems.append("accelerator_missing:apple_gpu")
    if host["gpu_wired_limit_bytes"] is None:
        problems.append("gpu_wired_limit_unknown")
    present = [r for r in host["runtimes"] if r["status"] == "present"]
    problems += [] if present else ["runtime_absent"]
    problems += [f"runtime_identity_unknown:{r['kind']}" for r in present if r["artifact_sha256"] is None]
    subjects: dict[tuple[str, str], Record] = {}
    for row in table["rows"]:
        name = row["model_id"], row["runtime"]
        found = subjects.setdefault(
            name, {"model_id": name[0], "runtime": name[1], "largest_estimated_context": None, "missing": []}
        )
        if row["status"] == "unavailable" and row["estimate"]:
            found["largest_estimated_context"] = max(found["largest_estimated_context"] or 0, row["context_tokens"])
        found["missing"] = sorted({*found["missing"], *row["reasons"]})
    return seal(
        {
            "schema": HOST_SCHEMA,
            "source_revision": source_revision,
            "host_evidence": host["evidence_class"],
            "host_digest": hardware.host_digest(host),
            "matrix_digest": table["digest"],
            "problems": problems,
            "subjects": [subjects[name] for name in sorted(subjects)],
            # Constants, so that no caller can read an approval out of a machine that looks right.
            "hardware_approved": False,
            "qualified": [],
            "downloads": 0,
            "next_steps": list(STEPS),
        }
    )


# --- one profile ------------------------------------------------------------------------------------------------------


_DIAGNOSIS_ACTIONS = {
    "accelerator_missing": "choose an approved host with the required accelerator and probe it again",
    "host_changed": "probe this host again and have its new profile approved",
    "host_busy": "end the existing local session and rerun diagnosis without removing its lock",
    "runtime_absent": "point diagnosis at the installed approved binary or the Python environment with MLX-LM",
    "runtime_changed": "compare the installed runtime digest with the approval and verify the build before retrying",
    "runtime_version_mismatch": "use the approved runtime version and verify its artifact digest",
    "model_directory_missing": "point diagnosis at the local directory containing the approved model files",
    "weight_file_unavailable": "check the local model directory for every approved file and verify its digest",
    "weight_digest_mismatch": "check the local files against the approved model entry before retrying",
    "insufficient_available_memory": "free memory on this host or obtain approval for a smaller profile",
    "socket_path_too_long": "choose a shorter private runtime directory and rerun diagnosis",
}


def _finding(check: str, reasons: Sequence[str], *, skipped: bool = False) -> Record:
    return {
        "check": check,
        "status": "not_checked" if skipped else "blocked" if reasons else "ok",
        "problems": [
            {"reason": reason, "action": _DIAGNOSIS_ACTIONS.get(reason.split(":", 1)[0], classify(reason).action)}
            for reason in reasons
        ],
    }


def _reasons(call: Callable[[], Any]) -> list[str]:
    try:
        found = call()
    except Refusal as refusal:
        return [refusal.reason]
    except Exception as error:  # noqa: BLE001 - one broken check must not hide the results of the others
        return [f"internal_error:{type(error).__name__}"]
    return list(found) if isinstance(found, list) else []


def diagnose(
    *,
    profile: Record,
    entry: Record,
    host: Record,
    revocations: Record,
    now: str,
    models_dir: str | Path | None = None,
    executable: str | Path | None = None,
    python: str | Path | None = None,
    state_dir: str | Path | None = None,
    lock_dir: str | Path | None = None,
    clearance: Record | None = None,
    data_classes: Sequence[str] = ("public",),
    sample: Callable[[], Record] | None = None,
    hash_weights: bool = True,
) -> Record:
    """Every check runs, also after a failed one, so that a person can solve all problems in one round.

    Without a path the check that needs it is `not_checked`, and then the profile is not ready either."""
    kind = profile["runtime"]["kind"] if isinstance(profile.get("runtime"), dict) else None

    def gate() -> list[str]:
        return list(approval.check(profile, entry=entry, hardware=host, revocations=revocations, now=now))

    def runtime() -> None:
        if kind == "llama_cpp":
            try:
                found = hardware.binary_identity(executable or "")
            except OSError as error:
                raise Refusal("runtime_absent") from error
        else:
            installed = hardware.mlx_runtime(python or "")
            if installed["status"] != "present":
                raise Refusal("runtime_absent")
            found = installed["artifact_sha256"]
            if installed["version"] != profile["runtime"]["version"]:
                raise Refusal("runtime_version_mismatch")
        if found != profile["runtime"]["artifact_sha256"]:
            raise Refusal("runtime_changed")

    def places() -> None:
        root = private_path(state_dir or "", directory=True)
        # The runtime gets a folder with a random name of 13 characters below this one, and a socket in it.
        if kind == "llama_cpp" and len(str(root)) + 1 + 13 + len("/s.sock") > MAX_SOCKET_PATH:
            raise Refusal("socket_path_too_long")

    def memory() -> list[str]:
        reading = sample() if sample else {}
        reasons = approval.pressure_reasons(profile["stop"], reading)
        available = reading["available_bytes"]
        if available is not None and available < profile["memory_plan"]["gpu_required_bytes"]:
            reasons.append("insufficient_available_memory")
        return reasons

    def free() -> None:
        lock = HostLock(lock_dir or "")
        try:
            lock.acquire()
        finally:
            lock.release()

    def reads(wanted: str) -> None:
        clearances.permit(clearance, profile=profile, measurement="measured", data_class=wanted, now=now)

    given = kind == "mock" or (executable if kind == "llama_cpp" else python) is not None
    checks = [
        _finding("approval_and_plan", _reasons(gate)),
        _finding("runtime_files", _reasons(runtime) if given and kind != "mock" else [], skipped=not given),
        _finding(
            "weight_files",
            _reasons(lambda: verify_files(entry, models_dir or "")) if models_dir and hash_weights else [],
            skipped=not (models_dir and hash_weights),
        ),
        _finding("private_folder", _reasons(places) if state_dir else [], skipped=state_dir is None),
        _finding("free_memory", _reasons(memory) if sample else [], skipped=sample is None),
        _finding("host_is_free", _reasons(free) if lock_dir else [], skipped=lock_dir is None),
    ]
    checks += [_finding(f"may_read:{name}", _reasons(partial(reads, name))) for name in data_classes]
    approved = profile.get("approval")
    return seal(
        {
            "schema": DIAGNOSIS_SCHEMA,
            "at": now,
            "profile_digest": profile["digest"],
            "entry_digest": entry_digest(entry),
            "host_evidence": host["evidence_class"],
            "runtime": kind,
            "expires_in_s": None
            if not approved
            else max(0, int((when(approved["expires_at"]) - when(now)).total_seconds())),
            "checks": checks,
            # Ready to be loaded and probed. That is not a qualification.
            "ready_to_load": all(item["status"] == "ok" for item in checks),
            "qualifies": False,
        }
    )


# --- one loaded model -------------------------------------------------------------------------------------------------

PROBES = (
    "context_limit",
    "text",
    "latency",
    "structured_output",
    "tool_calling",
    "cancellation",
    "one_request_at_a_time",
    "memory",
)
ANSWER = {
    "type": "object",
    "additionalProperties": False,
    "required": ["ok"],
    "properties": {"ok": {"type": "boolean"}},
}
READ = {
    "name": "read_file",
    "description": "Read one file of the repository.",
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "required": ["path"],
        "properties": {"path": {"type": "string", "maxLength": 200}},
    },
}
WORD = "word "


def _ask(text: str, tokens: int, **options: Any) -> Record:
    made: Record = request([{"role": "user", "content": text}], max_output_tokens=tokens, **options)
    return made


class _Failed(Exception):
    """The runtime answered, and the answer breaks a promise."""


class _Probe:
    """The probes of one session. Each returns what it saw. All text is fixed and public."""

    def __init__(self, session: Any, repeats: int) -> None:
        self.session, self.repeats = session, repeats
        self.limits = session.profile["limits"]
        self.peaks: list[int] = []
        self.tokens = min(64, self.limits["max_output_tokens"])

    def ask(self, text: str, **options: Any) -> Record:
        response: Record = self.session.generate(
            _ask(text, options.pop("tokens", self.tokens), **options), data_class="public"
        )
        peak = response["usage"]["peak_memory_bytes"]
        if peak is not None:
            self.peaks.append(peak)
        return response

    def context_limit(self) -> Record:
        """The longest prompt that the limit allows has to be read whole, and one step more has to be refused."""
        tokens = min(4, self.tokens)
        room = self.limits["context_tokens"] - tokens

        def size(words: int) -> int:
            return int(self.session.count(_ask(WORD * words, tokens), data_class="public"))

        low, high = 1, 2
        if size(low) > room:
            raise _Failed("context_holds_no_word")
        while size(high) <= room:
            low, high = high, high * 2
            if low > 8 * room:
                raise _Failed("prompt_size_does_not_grow")
        while high - low > 1:
            middle = (low + high) // 2
            low, high = (middle, high) if size(middle) <= room else (low, middle)
        counted = size(low)
        read = self.ask(WORD * low, tokens=tokens)["usage"]["prompt_tokens"]
        if read != counted:
            raise _Failed("context_not_read_whole")  # some runtimes shorten a long prompt and say nothing
        try:
            self.ask(WORD * high, tokens=tokens)
        except Refusal as refusal:
            if refusal.reason != "context_exceeded":
                raise
        else:
            raise _Failed("context_limit_not_kept")
        return {"context_tokens": self.limits["context_tokens"], "longest_prompt_tokens": counted}

    def text(self) -> Record:
        """The same request twice. A difference is no error, but it limits what a replay can show."""
        first, second = (self.ask("Say good morning.")["result"] for _ in range(2))
        return {"repeats": first == second}

    def latency(self) -> Record:
        seen = [self.ask("Write a short sentence about the sea.")["usage"] for _ in range(self.repeats)]
        speeds = [speed for speed in map(throughput_milli, seen) if speed is not None]
        return {
            "requests": len(seen),
            "first_token_us_p50": percentile(first_tokens(seen), 500),
            "latency_us_p50": percentile([u["latency_us"] for u in seen], 500),
            "throughput_milli_p50": percentile(speeds, 500) if speeds else None,
        }

    def _share(self, wanted: str, text: str, **options: Any) -> Record:
        """How often the output had the right form. Every failure keeps its name."""
        good, reasons = 0, []
        for _ in range(self.repeats):
            try:
                kind = self.ask(text, **options)["result"]["kind"]
            except Refusal as refusal:
                fault = classify(refusal.reason)
                if fault.kind != "output":
                    raise
                reasons.append(refusal.reason)
            else:
                good += kind == wanted
                reasons += [] if kind == wanted else [f"answered_with_{kind}"]
        if good < self.repeats:
            raise _Failed(f"right_{good}_of_{self.repeats}:" + ",".join(sorted(set(reasons))))
        return {"requests": self.repeats, "right": good}

    def structured_output(self) -> Record:
        return self._share("structured", 'Reply with the JSON object {"ok": true}.', response_schema=ANSWER)

    def tool_calling(self) -> Record:
        """Proposals only. Nothing reads the file."""
        return self._share("tool_proposal", "Read the file README.md with the tool.", tools=[READ])

    def cancellation(self) -> Record:
        """A stop in the middle has to end the request, and the next request has to work."""
        tokens = self.limits["max_output_tokens"]
        stream = self.session.stream(_ask("Count from one to one thousand in words.", tokens), data_class="public")
        started = None
        try:
            for _ in stream:
                if started is None:
                    started = self.session.clock_us()
                    self.session.cancel()
        except Refusal as refusal:
            if refusal.reason != "cancelled" or started is None:
                raise
        else:
            raise _Failed("stop_ignored")
        finally:
            stream.close()
        took = self.session.clock_us() - started
        reloaded = self.session.loaded is None
        if reloaded:
            self.session.load()
        self.ask("Say hello.")
        return {"stopped_after_us": took, "needed_a_reload": reloaded}

    def one_request_at_a_time(self) -> Record:
        stream = self.session.stream(_ask("Count to one hundred.", self.tokens), data_class="public")
        try:
            next(stream)
            try:
                self.ask("Say hello.")
            except Refusal as refusal:
                if refusal.reason != "session_busy":
                    raise
            else:
                raise _Failed("second_request_not_refused")
        finally:
            stream.close()
        return {"second_request": "session_busy"}

    def memory(self) -> Record:
        plan = self.session.profile["memory_plan"]["gpu_required_bytes"]
        if not self.peaks:
            raise Refusal("peak_memory_unobserved")
        return {"planned_bytes": plan, "peak_bytes": max(self.peaks), "peak_minus_plan_bytes": max(self.peaks) - plan}


def _outcome(reason: str) -> str:
    if reason.startswith(("runtime_cannot", "model_has_no_tool_calling", "peak_memory_unobserved")):
        return "unavailable"
    # The model never got to answer: a person, the machine or an allowance stood in the way.
    return "not_run" if classify(reason).kind in ("policy", "capacity", "budget", "stopped") else "failed"


def probe(
    session: Any, *, observed_at: str, source_revision: str, repeats: int = 3, only: Sequence[str] = ()
) -> Record:
    """Load the model of an approved profile, ask every probe and unload it. A failed probe does not end the others."""
    need_int(repeats, "probe_repeats", 1)
    when(observed_at, "observed_at")
    if set(only) - set(PROBES):
        raise Refusal("probe_unknown")
    described = session.describe()
    real = described["measurement"] == "measured" and session.hardware["evidence_class"] == "observed"
    run, results = _Probe(session, repeats), {}
    before = dict(session.budget.spent)
    load: Record = {"status": "passed", "reason": None, "seen": None}

    def ready() -> str | None:
        """Loaded, or the reason why not. A runtime that was stopped by a failed probe is started again."""
        if session.loaded is None:
            try:
                seen = session.load()
            except Refusal as refusal:
                return refusal.reason
            if load["seen"] is None:
                load["seen"] = {"load_us": seen["load_us"], "identity": seen["identity"]}
        return None

    try:
        for name in PROBES:
            if only and name not in only:
                results[name] = {"status": "not_run", "reason": "not_selected", "seen": None}
                continue
            stop = ready()
            if stop is not None:
                if load["seen"] is None:
                    load = {"status": _outcome(stop), "reason": stop, "seen": None}
                results[name] = {"status": "not_run", "reason": f"model_not_loaded:{stop}", "seen": None}
                continue
            try:
                results[name] = {"status": "passed", "reason": None, "seen": getattr(run, name)()}
            except _Failed as failed:
                results[name] = {"status": "failed", "reason": str(failed), "seen": None}
            except Refusal as refusal:
                results[name] = {"status": _outcome(refusal.reason), "reason": refusal.reason, "seen": None}
    finally:
        session.unload()
    outcomes = {name: [item["status"], item["reason"]] for name, item in {"load": load, **results}.items()}
    return seal(
        {
            "schema": PROBE_SCHEMA,
            "evidence_class": "measured" if real else "synthetic",
            "integration": "mock" if described["measurement"] == "simulated" else "integrated",
            "observed_at": observed_at,
            "source_revision": source_revision,
            "profile_digest": session.profile["digest"],
            "entry_digest": session.profile["entry_digest"],
            "host_digest": session.profile["host_digest"],
            "runtime": session.profile["runtime"],
            "limits": session.profile["limits"],
            "repeats": repeats,
            "load": load,
            "probes": results,
            # The same on every run of the same model, unlike the times and the memory above.
            "outcomes_digest": digest("gefi.model.capability-outcomes.v1", outcomes),
            "spent": {name: session.budget.spent[name] - before[name] for name in before},
            "complete": all(status == "passed" for status, _ in outcomes.values()),
            "qualifies": False,
        }
    )
