"""Runs the tests of a Python harness once and writes down what decides them, to /out/setup.json.

    python -I -B /in/recorder.py /in/harness_pytest.py

The host starts this on the clean base commit, before the candidate exists in any guest. All code that runs here is
therefore the reviewed one. For every file, name and folder that somebody looks at below /work, it notes who looked:
the innermost file of /work on the stack, or null for the harness, pytest and the standard library. The host draws the
conclusions, see independence.py.
"""

from __future__ import annotations

import builtins
import importlib
import importlib.util
import json
import os
import subprocess
import sys
from typing import Any

WORK = "/work"
NOTES, REPORT = "/tmp/notes.json", "/out/setup.json"  # noqa: S108 - private to this guest
KINDS = ("import", "read", "stat", "shown")
"""`stat` asks about a file without its content. `shown` reads the lines of a failure for its message."""
_STARTS = {
    "subprocess.Popen", "os.system", "os.exec", "os.fork", "os.forkpty", "os.posix_spawn", "os.spawn", "pty.spawn",
}  # fmt: skip
_NAMES = {90: "passed", 1: "failed", 91: "skipped", 92: "not_run"}


class Recorder:
    def __init__(self) -> None:
        self.files: set[tuple[str | None, str, str, bool]] = set()  # who, KIND, path, whether it is there
        self.names: set[tuple[str | None, str, str]] = set()  # who, module, "tree", "outside" or "missing"
        self.folders: set[tuple[str | None, str, str]] = set()  # who, "any" or "metadata", folder
        self.started: set[tuple[str | None, str]] = set()
        self.roots: set[str] = set()
        self._early = set(sys.modules)
        self._on = False

    def install(self) -> None:
        sys.addaudithook(self._event)
        for name in ("stat", "lstat", "access", "readlink"):
            setattr(os, name, self._looking(getattr(os, name)))
        real, by_name, find = builtins.__import__, importlib.import_module, importlib.util.find_spec

        def statement(
            name: str,
            globals: Any = None,
            locals: Any = None,
            fromlist: Any = (),
            level: int = 0,
        ) -> Any:
            package = (globals or {}).get("__package__") or ""
            wanted = importlib.util.resolve_name("." * level + name, package) if level and package else name
            parts = [part for part in fromlist or () if isinstance(part, str) and part != "*"]
            try:
                return real(name, globals, locals, fromlist, level)
            finally:
                self._named(wanted, parts)

        def function(name: str, package: str | None = None) -> Any:
            try:
                return by_name(name, package)
            finally:
                self._named(importlib.util.resolve_name(name, package) if name.startswith(".") else name, [])

        def spec(name: str, package: str | None = None) -> Any:
            try:
                return find(name, package)
            finally:
                self._named(importlib.util.resolve_name(name, package) if name.startswith(".") else name, [])

        builtins.__import__, importlib.import_module, importlib.util.find_spec = statement, function, spec
        self._on = True

    def stop(self) -> dict[str, Any]:
        self._on = False
        return {
            "files": [list(item) for item in self.files], "names": [list(item) for item in self.names],
            "folders": [list(item) for item in self.folders], "started": [list(item) for item in self.started],
            "roots": sorted(self.roots),
        }  # fmt: skip

    def _looking(self, function: Any) -> Any:
        def look(path: Any, *more: Any, **named: Any) -> Any:
            if named.get("dir_fd") is None:
                self._file(path, "stat")
            return function(path, *more, **named)

        return look

    def _event(self, event: str, arguments: tuple[Any, ...]) -> None:
        if not self._on:
            return
        if event == "open":
            self._file(arguments[0], "read")
        elif event == "exec":
            self._file(getattr(arguments[0], "co_filename", None), "import")
        elif event in ("os.listdir", "os.scandir"):
            self._folder("." if arguments[0] is None else arguments[0])
        elif event in _STARTS or (event == "ctypes.dlopen" and _below(arguments[0]) is not None):
            self.started.add((self._who()[0], event))

    def _file(self, path: Any, kind: str) -> None:
        place = _below(path) if self._on else None
        if place is None:
            return
        self._on = False
        try:
            who, passed = self._who()
            there = os.path.lexists(f"{WORK}/{place}")
            if "importlib" in passed:
                kind = "import"
            elif kind == "read" and "linecache" in passed:
                kind = "shown"
            self.files.add((who, kind, place, there))
        finally:
            self._on = True

    def _folder(self, path: Any) -> None:
        place = _below(path)
        if place is None:
            return
        who, passed = self._who()
        # The import system asks for names, which `_named` notes. So does pytest, which looks for each name by itself.
        if "metadata" in passed:
            self.folders.add((who, "metadata", place))
        elif "importlib" not in passed and not (who is None and "pytest" in passed):
            self.folders.add((who, "any", place))

    def _named(self, name: str, parts: list[str]) -> None:
        if not self._on:
            return
        roots = {place for entry in sys.path if (place := _below(entry or ".")) is not None}
        if not roots:
            self._early.update(sys.modules)
            return
        self.roots |= roots
        who, _ = self._who()
        if name in sys.modules and not hasattr(sys.modules[name], "__path__"):
            parts = []  # A module that is no package holds no other modules.
        pieces = name.split(".")
        for whole in [".".join(pieces[: count + 1]) for count in range(len(pieces))] + [f"{name}.{p}" for p in parts]:
            if whole in self._early:
                continue  # It was loaded before anything of /work could take its place.
            module = sys.modules.get(whole)
            if module is None:
                self.names.add((who, whole, "missing"))
                continue
            place = _below(getattr(module, "__file__", None) or "/")
            self.names.add((who, whole, "outside" if place is None else "tree"))
            if place is not None:
                self.files.add((who, "import", place, True))

    @staticmethod
    def _who() -> tuple[str | None, set[str]]:
        """The innermost file of /work on the stack, and the libraries between it and this call."""
        passed: set[str] = set()
        frame = sys._getframe(1)
        while frame is not None:
            name = frame.f_code.co_filename
            if name.startswith(f"{WORK}/"):
                return name[len(WORK) + 1 :], passed
            if name.startswith("<frozen importlib"):
                passed.add("importlib")
            elif "/importlib/metadata/" in name:
                passed.add("metadata")
            elif name.endswith("/linecache.py"):
                passed.add("linecache")
            elif "/_pytest/" in name:
                passed.add("pytest")
            frame = frame.f_back  # type: ignore[assignment]
        return None, passed


def _below(path: Any) -> str | None:
    """`path` relative to /work, `.` for /work itself, or None for another place."""
    if isinstance(path, int) or path is None:
        return None
    try:
        whole = os.path.normpath(os.path.join(os.getcwd(), os.fsdecode(path)))
    except (TypeError, ValueError, OSError):
        return None
    if whole == WORK:
        return "."
    return whole[len(WORK) + 1 :] if whole.startswith(f"{WORK}/") else None


def one(harness: str, test_id: str) -> int:
    spec = importlib.util.spec_from_file_location("harness", harness)
    if spec is None or spec.loader is None:
        raise ImportError(harness)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    recorder = Recorder()
    recorder.install()
    status: int = module.one(test_id)
    notes = recorder.stop()
    with open(NOTES, "x", encoding="utf-8") as handle:
        json.dump(notes, handle)
    return status


def every(harness: str) -> dict[str, Any]:
    """Each test in a process of its own, as in the harness. A test that leaves no notes makes the whole unusable."""
    with open("/in/tests.json", encoding="utf-8") as handle:
        test_ids = json.load(handle)
    merged: dict[str, Any] = {"files": [], "names": [], "folders": [], "started": [], "roots": []}
    outcomes = {}
    for test_id in test_ids:
        done = subprocess.run([sys.executable, "-I", "-B", __file__, harness, test_id], check=False, cwd=WORK)  # noqa: S603 - host's ids
        outcomes[test_id] = _NAMES.get(done.returncode, "failed")
        with open(NOTES, encoding="utf-8") as handle:
            notes = json.load(handle)
        os.unlink(NOTES)
        for key, found in notes.items():
            merged[key] += [item for item in found if item not in merged[key]]
    return {"tests": outcomes, **merged}


def main() -> int:
    if len(sys.argv) == 3:
        return one(sys.argv[1], sys.argv[2])
    found = every(sys.argv[1])
    with open(REPORT, "x", encoding="utf-8") as handle:
        json.dump(found, handle)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
