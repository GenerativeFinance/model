"""Runs the tests of a Python harness once and writes down what decides them, to /out/setup.json.

    python -I -B /in/recorder.py /in/harness_pytest.py

The host starts this on the clean base commit, before the candidate exists in any guest. All code that runs here is
therefore the reviewed one. For every file, name and folder that somebody looks at below /work, it notes who looked:
the innermost file of /work on the stack, or null for the harness, pytest and the standard library. The host draws the
conclusions, see independence.py.

It imports nothing that the harness does not import by itself. Such a module would look as if it were loaded before
anything of /work, and in the real run a file of the candidate could take its place.
"""

from __future__ import annotations

import builtins
import importlib
import json
import os
import subprocess
import sys

TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any

WORK = "/work"
NOTES, REPORT = "/tmp/notes.json", "/out/setup.json"  # noqa: S108 - private to this guest
KINDS = ("import", "read", "stat", "shown")
"""`stat` asks about a file without its content. `shown` reads the lines of a failure for its message."""
_STARTS = {
    "subprocess.Popen", "os.system", "os.exec", "os.fork", "os.forkpty", "os.posix_spawn", "os.spawn", "pty.spawn",
}  # fmt: skip
_ATTACH = 24  # SQLITE_ATTACH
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
        self._opening = False
        self._real_connect: Any = None
        self._find: Any = None

    def install(self) -> None:
        sys.addaudithook(self._event)
        for name in ("stat", "lstat", "access", "readlink"):
            setattr(os, name, self._looking(getattr(os, name)))
        real, by_name = builtins.__import__, importlib.import_module

        def statement(
            name: str,
            globals: Any = None,
            locals: Any = None,
            fromlist: Any = (),
            level: int = 0,
        ) -> Any:
            package = (globals or {}).get("__package__") or ""
            wanted = _whole("." * level + name, package) if level and package else name
            parts = [part for part in fromlist or () if isinstance(part, str) and part != "*"]
            try:
                return real(name, globals, locals, fromlist, level)
            finally:
                self._late()
                self._named(wanted, parts)

        def function(name: str, package: str | None = None) -> Any:
            try:
                return by_name(name, package)
            finally:
                self._late()
                self._named(_whole(name, package), [])

        builtins.__import__, importlib.import_module = statement, function
        self._late()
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
        elif event in ("os.listdir", "os.scandir"):
            self._folder("." if arguments[0] is None else arguments[0])
        elif event == "sqlite3.connect":  # SQLite opens its files by itself, without the event `open`.
            self._file(_database(arguments[0]), "read")
        elif event == "sqlite3.connect/handle":
            if not self._opening:  # Not by `connect`, so nobody sees what it attaches later.
                self.started.add((self._who()[0], event))
        elif event in _STARTS or (event == "ctypes.dlopen" and _below(arguments[0]) is not None):
            self.started.add((self._who()[0], event))

    def _late(self) -> None:
        """Watch `find_spec` and `connect` as soon as somebody has imported them."""
        util = sys.modules.get("importlib.util")
        find = getattr(util, "find_spec", None)
        if find is not None and self._find is None:
            self._find = find
            setattr(util, "find_spec", self._spec)  # noqa: B010 - the type of a module has no such name
        for name in ("sqlite3.dbapi2", "sqlite3"):
            real = getattr(sys.modules.get(name), "connect", None)
            if real is None or getattr(real, "__func__", None) is Recorder._connect:
                continue
            self._real_connect = real
            setattr(sys.modules[name], "connect", self._connect)  # noqa: B010 - the type of a module has no `connect`

    def _spec(self, name: str, package: str | None = None) -> Any:
        try:
            return self._find(name, package)
        finally:
            self._named(_whole(name, package), [])

    def _connect(self, *given: Any, **named: Any) -> Any:
        self._opening = True
        try:
            made = self._real_connect(*given, **named)
        finally:
            self._opening = False
        made.set_authorizer(self._attached)
        return made

    def _attached(self, action: int, first: str | None, *_: Any) -> int:
        if action == _ATTACH and self._on:
            if first is None:  # The name is a parameter of the statement, and SQLite does not tell it.
                self.started.add((self._who()[0], "sqlite3.attach"))
            else:
                self._file(_database(first), "read")
        return 0

    def _file(self, path: Any, kind: str) -> None:
        place = _below(path) if self._on else None
        if place is None:
            return
        self._on = False
        try:
            who, passed = self._who()
            there = os.path.lexists(f"{WORK}/{place}")
            if "linecache" in passed:  # It may ask the import system for the lines, and still imports nothing.
                kind = "shown"
            elif "importlib" in passed:
                kind = "import"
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
            # A folder without `__init__.py` is a package too. It has no file, but a place.
            folders = [] if getattr(module, "__file__", None) else list(getattr(module, "__path__", []))
            here = place is not None or any(_below(folder) is not None for folder in folders)
            self.names.add((who, whole, "tree" if here else "outside"))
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


def _whole(name: str, package: str | None) -> str:
    """`..calc` seen from `app.unit.deep` is `app.unit.calc`."""
    bare = name.lstrip(".")
    dots = len(name) - len(bare)
    if not dots or not package:
        return name
    parts = package.split(".")
    return ".".join([*parts[: len(parts) - dots + 1], bare]).rstrip(".")


def _database(name: Any) -> Any:
    """The file in `file:/work/x.sqlite?mode=ro`. A database in memory has a name too, and no such file is there."""
    if isinstance(name, str) and name.startswith("file:"):
        path = name[5:].partition("?")[0].partition("#")[0]
        path = path if not path.startswith("//") else "/" + path[2:].partition("/")[2]
        first, *others = path.split("%")
        return os.fsencode(first) + b"".join(bytes.fromhex(p[:2]) + os.fsencode(p[2:]) for p in others)
    return name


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
    module: dict[str, Any] = {"__name__": "harness", "__file__": harness}
    with open(harness, encoding="utf-8") as handle:
        exec(compile(handle.read(), harness, "exec"), module)  # noqa: S102 - the host's own harness
    recorder = Recorder()
    recorder.install()
    status: int = module["one"](test_id)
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
