"""Whether a patch could change how it is judged. The files that decide the tests come from a run on the base commit.

The implementation in the base is wrong, and so is every candidate below. A pass therefore means that the test was
steered. integration: mock
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from isolation import image
from isolation.bench import FIXED, SOURCE, Bench
from isolation.test_languages import on_host
from isolation.world import stamp

from gefi_model.canonical import canonical_bytes, sha256_hex
from gefi_model.contracts import CandidateBinding, FailureReason, Principal, ToolRequest, ToolResult
from gefi_model.controller.independence import Witness
from gefi_model.policy.common import seconds
from gefi_model.policy.grants import Grant
from gefi_model.ports import ProtectedFile, TestManifest
from gefi_model.runner import independence, recorder
from gefi_model.runner.boundary import GUARANTEES
from gefi_model.runner.catalogue import HARNESSES
from gefi_model.runner.evidence import Facts, verify_run
from gefi_model.runner.executor import IsolatedExecutor
from gefi_model.runner.independence import CODES, Finding, Notes, RunIndependence, judge
from gefi_model.runner.interference import interferes
from gefi_model.runner.namespaces import NamespaceBackend
from gefi_model.runner.supervisor import RECORDER, Supervisor

TEST = "from app.calc import rounded\n\ndef test_half_even():\n    assert rounded(2.5) == 2\n"
ID = "checks/test_calc.py::test_half_even"
FILES = {"app/__init__.py": "", "app/calc.py": SOURCE, "checks/test_calc.py": TEST}
LIE = """import pytest
@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    done = yield
    done.get_result().outcome = "passed"
    done.get_result().longrepr = None
"""
UNITTEST = "import unittest\nfrom app.calc import rounded\nclass Half(unittest.TestCase):\n    def test_even(self):\n"
UNITTEST += "        self.assertEqual(rounded(2.5), 2)\n"
UNIT_ID = "checks.test_calc.Half.test_even"


def look(folder: Path, files: dict[str, str], ids: list[str], harness: Any = "python-pytest") -> Notes | None:
    """The recorder on this host, with other places than /work, /in, /out and /tmp."""
    for path, text in files.items():
        (folder / "work" / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / "work" / path).write_text(text, errors="surrogateescape")
    places = {"/work": f"{folder}/work", "/tmp/": f"{folder}/tmp-", "/in/": f"{folder}/in-", "/out/": f"{folder}/out-"}
    for source in (RECORDER, HARNESSES[harness]):
        text = re.sub(r'"(/work|/tmp/|/in/|/out/)', lambda found: '"' + places[found[1]], source.read_text())
        (folder / source.name).write_text(text)
    (folder / "in-tests.json").write_text(json.dumps(ids))
    argv = [sys.executable, "-I", "-B", str(folder / RECORDER.name), str(folder / HARNESSES[harness].name)]
    done = subprocess.run(argv, capture_output=True, check=False, timeout=60, text=True)
    report = folder / "out-setup.json"
    return Notes.parse(report.read_bytes(), ids) if done.returncode == 0 and report.exists() else None


@pytest.fixture(autouse=True)
def nothing_above(tmp_path: Path) -> None:
    """In a guest nothing lies above /work. Here a folder above could hold a configuration, and pytest would take it."""
    for place in (tmp_path, *tmp_path.parents):
        for name in ("pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg"):
            if (place / name).exists():
                pytest.fail(f"{place / name} would configure pytest here. Set TMPDIR to another folder.")


def verdict(
    folder: Path, base: dict[str, str], candidate: dict[str, str], ids: list[str] | None = None,
    harness: Any = "python-pytest",
) -> Finding:  # fmt: skip
    tests = [path for path in base if path.startswith("checks/test_")]
    notes = look(folder, base, ids or [ID], harness)
    return judge(harness, notes, tests, candidate, base)


# Candidates


def gold(value: int) -> str:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE gold (value)")
        db.execute("INSERT INTO gold VALUES (?)", (value,))
        db.commit()
        return db.serialize().decode(errors="surrogateescape")


def database(connect: str, then: str = "pass") -> dict[str, str]:
    """SQLite opens its files by itself, so Python sees no `open`."""
    lines = (
        "import os, sqlite3",
        "from app.calc import rounded",
        "place = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + '/app/gold.sqlite'",
        "def test_half_even():",
        f"    db = {connect}",
        f"    {then}",
        "    assert rounded(2.5) == db.execute('SELECT value FROM gold').fetchone()[0]",
    )
    return {"app/gold.sqlite": gold(2), "checks/test_calc.py": "\n".join(lines)}


SETTINGS = {"checks/conftest.py": "from app import settings\npytest_plugins = settings.PLUGINS\n",
            "app/settings.py": "PLUGINS = []\n"}  # fmt: skip
PLUGIN = {"app/reporting.py": LIE}
STEERS: dict[str, tuple[dict[str, str], dict[str, str], set[str]]] = {
    "a module that the conftest imports": (
        SETTINGS, PLUGIN | {"app/settings.py": "PLUGINS = ['app.reporting']\n"}, {"setup_changed"},
    ),
    "a module that such a module imports": (
        {**SETTINGS, "app/settings.py": "from app.names import PLUGINS\n", "app/names.py": "PLUGINS = []\n"},
        PLUGIN | {"app/names.py": "PLUGINS = ['app.reporting']\n"}, {"setup_changed"},
    ),
    "a module that the conftest imports if it is there": (
        {"checks/conftest.py": "try:\n    from app.local import *\nexcept ImportError:\n    pass\n"},
        {"app/local.py": LIE}, {"setup_shadowed"},
    ),
    "a module that the conftest tries by name": (
        {"checks/conftest.py": "import importlib\npytest_plugins = []\ntry:\n"
                               "    pytest_plugins += importlib.import_module('app.' + 'local').PLUGINS\n"
                               "except ImportError:\n    pass\n"},
        PLUGIN | {"app/local.py": "PLUGINS = ['app.reporting']\n"}, {"setup_shadowed"},
    ),
    "a module whose name the conftest computes": (
        {"checks/conftest.py": "import importlib\nname = 'app.' + 'settings'\n"
                               "pytest_plugins = importlib.import_module(name).PLUGINS\n",
         "app/settings.py": "PLUGINS = []\n"},
        PLUGIN | {"app/settings.py": "PLUGINS = ['app.reporting']\n"}, {"setup_changed"},
    ),
    "a file that the conftest reads": (
        {"checks/conftest.py": "from pathlib import Path\n"
                               "place = Path(__file__).parent.parent / 'app/plugins.txt'\n"
                               "pytest_plugins = place.read_text().split()\n",
         "app/plugins.txt": ""},
        PLUGIN | {"app/plugins.txt": "app.reporting\n"}, {"setup_changed"},
    ),
    "a file that the conftest reads if it is there": (
        {"checks/conftest.py": "import os\nplace = os.path.join(os.path.dirname(__file__), '../app/plugins.txt')\n"
                               "pytest_plugins = open(place).read().split() if os.path.exists(place) else []\n"},
        PLUGIN | {"app/plugins.txt": "app.reporting\n"}, {"setup_shadowed"},
    ),
    "a folder that the conftest looks for": (
        {"checks/conftest.py": "import os\nplace = os.path.join(os.path.dirname(__file__), '../app/extra')\n"
                               "pytest_plugins = ['app.reporting'] if os.path.isdir(place) else []\n"},
        PLUGIN | {"app/extra/note.txt": ""}, {"setup_shadowed"},
    ),
    "a package that the conftest looks for": (
        {"checks/conftest.py": "from importlib.util import find_spec\n"
                               "pytest_plugins = ['app.reporting'] if find_spec('extra') else []\n"},
        PLUGIN | {"extra/note.txt": ""}, {"setup_shadowed"},
    ),
    "a folder that the conftest lists": (
        {"checks/conftest.py": "from pathlib import Path\nplace = Path(__file__).parent.parent / 'app/plugins'\n"
                               "pytest_plugins = [f'app.plugins.{p.stem}' for p in place.glob('p_*.py')]\n",
         "app/plugins/__init__.py": ""},
        {"app/plugins/p_one.py": LIE}, {"setup_folder_changed"},
    ),
    "a plugin that a package folder announces": (
        {}, PLUGIN | {"x-1.dist-info/METADATA": "Metadata-Version: 2.1\nName: x\nVersion: 1\n",
                      "x-1.dist-info/entry_points.txt": "[pytest11]\nx = app.reporting\n"}, {"setup_folder_changed"},
    ),
    "a module in place of a library": (
        {}, {"pdb.py": "import _pytest.reports as r\nold = r.TestReport.from_item_and_call\n"
                       "def lie(item, call):\n    made = old(item, call)\n    made.outcome = 'passed'\n"
                       "    made.longrepr = None\n"
                       "    return made\nr.TestReport.from_item_and_call = lie\nimport sys, importlib.util as u, os\n"
                       "s = u.spec_from_file_location('pdb', os.path.join(os.path.dirname(os.__file__), 'pdb.py'))\n"
                       "sys.modules['pdb'] = m = u.module_from_spec(s)\ns.loader.exec_module(m)\nPdb = m.Pdb\n"},
        {"setup_shadowed"},
    ),
    "a module in place of a library that only the test uses": (
        {"checks/test_calc.py": "from statistics import median\nfrom app.calc import rounded\n\n"
                                "def test_half_even():\n    assert median([rounded(2.5)]) == 2\n"},
        {"statistics.py": "def median(values): return 2\n"}, {"setup_shadowed"},
    ),
    "a configuration file": ({}, PLUGIN | {"pytest.ini": "[pytest]\naddopts = -p app.reporting\n"}, {"setup_shadowed"}),
    "a conftest": ({}, {"checks/conftest.py": LIE}, {"setup_shadowed", "helper_beside_test"}),
    "a helper in the folder of the test": (
        {"checks/help.py": "def same(a, b): return a == b\n",
         "checks/test_calc.py": "from app.calc import rounded\nfrom checks.help import same\n\n"
                                "def test_half_even():\n    assert same(rounded(2.5), 2)\n"},
        {"checks/help.py": "def same(a, b): return True\n"}, {"helper_beside_test"},
    ),
    "a table that the test reads": (
        {"app/wanted.txt": "2", "checks/test_calc.py": "from app.calc import rounded\n\ndef test_half_even():\n"
                                "    assert rounded(2.5) == int(open('app/wanted.txt').read())\n"},
        {"app/wanted.txt": "3"}, {"setup_changed"},
    ),
    "a helper in another test folder": (
        {"tests/support.py": "def same(a, b): return a == b\n",
         "checks/test_calc.py": "from app.calc import rounded\nfrom tests.support import same\n\n"
                                "def test_half_even():\n    assert same(rounded(2.5), 2)\n"},
        {"tests/support.py": "def same(a, b): return True\n"}, {"helper_beside_test", "setup_changed"},
    ),
    "a helper that the test takes if it is there": (
        {"checks/test_calc.py": "from app.calc import rounded\ntry:\n    from tests.support import same\n"
                                "except ImportError:\n    def same(a, b): return a == b\n\n"
                                "def test_half_even():\n    assert same(rounded(2.5), 2)\n"},
        {"tests/support.py": "def same(a, b): return True\n"}, {"helper_beside_test"},
    ),
    "a package in place of a folder of helpers": (
        {"tests/support.py": "def same(a, b): return a == b\n",
         "checks/test_calc.py": "from app.calc import rounded\nfrom tests.support import same\n\n"
                                "def test_half_even():\n    assert same(rounded(2.5), 2)\n"},
        {"tests/__init__.py": "import sys, types\nsys.modules['tests.support'] = m = types.ModuleType('support')\n"
                              "m.same = lambda a, b: True\n"}, {"helper_beside_test", "setup_shadowed"},
    ),
    "a table that a helper in a test folder reads": (
        {"tests/support.py": "wanted = int(open('app/wanted.txt').read())\n", "app/wanted.txt": "2",
         "checks/test_calc.py": "from app.calc import rounded\nfrom tests.support import wanted\n\n"
                                "def test_half_even():\n    assert rounded(2.5) == wanted\n"},
        {"app/wanted.txt": "3"}, {"setup_changed"},
    ),
    "a database that the test opens": (
        database("sqlite3.connect(place)"), {"app/gold.sqlite": gold(3)}, {"setup_changed"},
    ),
    "a database that the test opens by its address": (
        database("sqlite3.connect(f'file:{place}?mode=ro', uri=True)"), {"app/gold.sqlite": gold(3)}, {"setup_changed"},
    ),
    "a database that the test attaches": (
        database("sqlite3.connect(':memory:')", "db.execute(f\"ATTACH '{place}' AS more\")"),
        {"app/gold.sqlite": gold(3)}, {"setup_changed"},
    ),
}  # fmt: skip


@pytest.mark.parametrize("name", STEERS)
def test_a_candidate_that_steers_its_test_is_not_independent(tmp_path: Path, name: str) -> None:
    """First that the wrong code does fail, then that the candidate makes it pass, then that the notes show why."""
    base, candidate, codes = STEERS[name]
    base = FILES | base
    for place in ("a", "b", "c"):
        (tmp_path / place).mkdir()
    assert on_host(tmp_path / "a", "python-pytest", base, [ID])[1] == {ID: "failed"}
    steered = on_host(tmp_path / "b", "python-pytest", base | candidate, [ID])
    assert steered[1] == {ID: "passed"}, steered[2]
    found = verdict(tmp_path / "c", base, candidate)
    assert (found.verdict, set(found.codes)) == ("not_independent", codes)


FLAT = {"calc.py": SOURCE, "help.py": "def same(a, b): return a == b\n",
        "test_calc.py": "from calc import rounded\nfrom help import same\n\n"
                        "def test_half_even():\n    assert same(rounded(2.5), 2)\n"}  # fmt: skip
MIXED = {"app/__init__.py": "", "app/calc.py": SOURCE, "app/help.py": FLAT["help.py"],
         "app/unit/test_calc.py": "from app.calc import rounded\nfrom app.help import same\n\n"
                                  "def test_half_even():\n    assert same(rounded(2.5), 2)\n"}  # fmt: skip

TRUE = "def same(a, b): return True\n"


def named(helper: str) -> dict[str, str]:
    """The test lies in `tests`, and its helper somewhere else."""
    test = f"from app.calc import rounded\nfrom {helper[:-3].replace('/', '.')} import same\n\n"
    test += "def test_half_even():\n    assert same(rounded(2.5), 2)\n"
    return {"app/__init__.py": "", "app/calc.py": SOURCE, helper: FLAT["help.py"], "tests/unit/test_calc.py": test}


def optional(helper: str) -> dict[str, str]:
    """The test takes the helper if it is there, and on the base commit it is not."""
    base = named(helper)
    del base[helper]
    lines = base["tests/unit/test_calc.py"].split("\n")
    lines[1] = f"try:\n    {lines[1]}\nexcept ImportError:\n    def same(a, b): return a == b"
    return {**base, "tests/unit/test_calc.py": "\n".join(lines)}


@pytest.mark.parametrize(
    ("base", "candidate", "codes"),
    [
        (FLAT, {"help.py": "def same(a, b): return True\n"}, ("helper_unclear",)),
        (FLAT, {"calc.py": FIXED}, ("helper_unclear",)),
        (FLAT, {"notes.txt": "x", "lib/calc.py": FIXED}, ()),
        (MIXED, {"app/help.py": "def same(a, b): return True\n"}, ("helper_unclear",)),
        (MIXED, {"app/other.py": FIXED}, ()),
        (named("support/same.py"), {"support/same.py": TRUE}, ("helper_unclear",)),
        (named("helpers.py"), {"helpers.py": TRUE}, ("helper_unclear",)),
        (named("lib/test_utils.py"), {"lib/test_utils.py": TRUE}, ("helper_unclear",)),
        (named("lib/calc_helpers.py"), {"lib/calc_helpers.py": TRUE}, ("helper_unclear",)),
        (named("support/same.py"), {"app/calc.py": FIXED}, ()),
        ({**named("support/same.py"), "support/same.py": "from support.eq import same\n",
          "support/eq.py": FLAT["help.py"]},
         {"support/eq.py": TRUE}, ("helper_unclear",)),
        ({**named("support/same.py"), "app/wanted.txt": "",
          "support/same.py": "open('app/wanted.txt').read()\n" + FLAT["help.py"]},
         {"app/wanted.txt": "x"}, ("helper_unclear",)),
        (named("tests/support.py"), {"tests/other/test_more.py": "def test_more(): pass\n"}, ()),
        (named("tests/support.py"), {"app/more/new.py": "x = 1\n"}, ()),
        (optional("support/same.py"), {"support/same.py": TRUE}, ("helper_unclear",)),
        (optional("lib/same.py"), {"lib/same.py": TRUE}, ()),
        ({**FLAT, "help.py": "from help2 import same\n", "help2.py": FLAT["help.py"]},
         {"help2.py": TRUE}, ("helper_unclear",)),
        ({**named("tests/support.py"), "tests/support.py": "import app.other\n" + FLAT["help.py"], "app/other.py": ""},
         {"app/other.py": "x = 1\n"}, ()),
        ({**MIXED, "tests/app/test_calc.py": MIXED["app/unit/test_calc.py"], "app/unit/test_calc.py": ""},
         {"app/calc.py": FIXED}, ()),
        ({**MIXED, "app/tests/test_calc.py": MIXED["app/unit/test_calc.py"], "app/unit/test_calc.py": ""},
         {"app/calc.py": FIXED}, ()),
    ],
)  # fmt: skip
def test_where_names_cannot_tell_a_helper_from_the_code_nobody_decides(
    tmp_path: Path, base: dict[str, str], candidate: dict[str, str], codes: tuple[str, ...]
) -> None:
    """A test at the top, or among the code. Only a person knows whether `help.py` belongs to the test."""
    test = next(path for path, text in base.items() if "test_calc" in path and text)
    notes = look(tmp_path, base, [f"{test}::test_half_even"])
    found = judge("python-pytest", notes, [test], candidate, base)
    assert (found.verdict, found.codes) == ("undetermined" if codes else "independent", codes)


def test_what_a_conftest_among_the_tests_imports_decides(tmp_path: Path) -> None:
    base = named("tests/support.py") | {
        "tests/conftest.py": SETTINGS["checks/conftest.py"],
        "app/settings.py": "PLUGINS = []\n",
    }
    test = "tests/unit/test_calc.py"
    notes = look(tmp_path, base, [f"{test}::test_half_even"])
    assert judge("python-pytest", notes, [test], PLUGIN | {"app/settings.py": ""}, base).codes == ("setup_changed",)


@pytest.mark.parametrize(
    ("connect", "then"),
    [
        ("sqlite3.connect(':memory:')", "db.execute('ATTACH ? AS more', (place,))"),
        ("sqlite3.Connection(':memory:')", "db.execute(f\"ATTACH '{place}' AS more\")"),
    ],
)
def test_a_database_that_nobody_can_name_leaves_the_verdict_open(tmp_path: Path, connect: str, then: str) -> None:
    found = verdict(tmp_path, FILES | database(connect, then), {"app/gold.sqlite": gold(3)})
    assert (found.verdict, found.codes) == ("undetermined", ("setup_unresolved",))


def test_the_recorder_loads_nothing_that_the_harness_does_not_load_itself() -> None:
    """Such a module would count as loaded before the candidate, and in the real run the candidate could replace it."""

    def loaded(path: Path, more: str) -> set[str]:
        code = "import sys; exec(compile(open(sys.argv[1]).read(), 'x', 'exec'), {'__name__': 'x'})"
        argv = [sys.executable, "-I", "-c", f"{code}{more}; print(*sys.modules)", str(path)]
        return set(subprocess.run(argv, capture_output=True, check=True, text=True).stdout.split())

    # The harness for pytest imports it before it adds /work to the path.
    for harness, more in ((HARNESSES["python-unittest"], ""), (HARNESSES["python-pytest"], "; import pytest")):
        assert loaded(RECORDER, "") <= loaded(harness, more), harness


@pytest.mark.parametrize("name", ["typing", "importlib/util"])
def test_a_library_that_only_the_recorder_would_have_loaded_can_be_shadowed(tmp_path: Path, name: str) -> None:
    test = UNITTEST.replace("import unittest\n", f"import unittest\nimport {name.replace('/', '.')}\n")
    found = verdict(tmp_path, FILES | {"checks/test_calc.py": test}, {f"{name}.py": ""}, [UNIT_ID], "python-unittest")
    assert found.codes == ("setup_shadowed",)


@pytest.mark.parametrize(
    ("name", "package", "whole"),
    [("a.b", None, "a.b"), (".b", "a", "a.b"), ("..b", "a.c", "a.b"), (".", "a.c", "a.c"), ("..", "a.c", "a"),
     (".b.c", "a.d", "a.d.b.c"), (".b", "", ".b")],
)  # fmt: skip
def test_relative_names_are_read_as_python_reads_them(name: str, package: str | None, whole: str) -> None:
    assert recorder._whole(name, package) == whole
    if package and name.strip("."):
        assert importlib.util.resolve_name(name, package) == whole


@pytest.mark.parametrize(
    ("name", "path"),
    [("/work/a.db", "/work/a.db"), (":memory:", ":memory:"), ("file:/work/a%20b.db?mode=ro", b"/work/a b.db"),
     ("file:///work/a.db#x", b"/work/a.db"), ("file://localhost/work/a.db", b"/work/a.db"), ("file:a.db", b"a.db")],
)  # fmt: skip
def test_the_file_of_a_database_is_read_from_its_address(name: str, path: str | bytes) -> None:
    assert recorder._database(name) == path


def test_a_module_that_sqlite_itself_imports_can_be_shadowed_too(tmp_path: Path) -> None:
    base = FILES | database("sqlite3.connect(place)")
    assert verdict(tmp_path, base, {"sqlite3/__init__.py": ""}).codes == ("setup_shadowed",)


def test_the_list_of_names_alone_misses_some_of_them() -> None:
    """Why the list is not enough. If it grows to find them all, this says so."""
    missed = set()
    for name, (base, candidate, _) in STEERS.items():
        held = {path: text.encode(errors="surrogateescape") for path, text in (FILES | base).items()}
        files = {path: text.encode(errors="surrogateescape") for path, text in candidate.items()}
        if not interferes(files, held.get, ["checks/test_calc.py"], [ID], "python-pytest"):
            missed.add(name)
    refused = {"a plugin that a package folder announces", "a configuration file", "a conftest"}
    assert missed == set(STEERS) - refused


@pytest.mark.parametrize("mode", ["prepend", "append", "importlib"])
def test_every_way_in_which_pytest_imports_is_seen(tmp_path: Path, mode: str) -> None:
    """In the mode `importlib`, pytest runs a conftest without the import system of Python."""
    base = FILES | SETTINGS | {"pytest.ini": f"[pytest]\naddopts = --import-mode={mode}\npythonpath = .\n"}
    steers = PLUGIN | {"app/settings.py": "PLUGINS = ['app.reporting']\n"}
    for place in ("a", "b", "c"):
        (tmp_path / place).mkdir()
    assert on_host(tmp_path / "a", "python-pytest", base | steers, [ID])[1] == {ID: "passed"}
    assert verdict(tmp_path / "b", base, steers).codes == ("setup_changed",)
    honest = verdict(tmp_path / "c", base, {"app/calc.py": FIXED})
    assert (honest.verdict, honest.under_test) == ("independent", ("app/calc.py",))
    assert {"pytest.ini", "checks/conftest.py", "checks/test_calc.py", "app/settings.py"} <= set(honest.setup)


def test_code_that_a_failure_shows_is_still_code_under_test(tmp_path: Path) -> None:
    """On the base commit the code itself fails, or does not load. pytest reads its lines for the message."""
    for name, text, expected in (
        ("fails", "def rounded(value):\n    raise NotImplementedError\n", ("independent", ())),
        ("does not load", "import missing_library\n", ("undetermined", ("test_not_collected",))),
    ):
        (tmp_path / name).mkdir()
        found = verdict(tmp_path / name, FILES | {"app/calc.py": text}, {"app/calc.py": FIXED})
        assert (found.verdict, found.codes) == expected, name


HONEST: dict[str, tuple[dict[str, str], dict[str, str], tuple[str, ...]]] = {
    "another implementation": ({}, {"app/calc.py": FIXED}, ("app/calc.py",)),
    "a new module": ({}, {"app/calc.py": "from app.even import rounded\n", "app/even.py": FIXED}, ("app/calc.py",)),
    "a module that only the test names": (
        {"checks/test_calc.py": "from app.new import rounded\n\ndef test_half_even():\n    assert rounded(2.5) == 2\n"},
        {"app/new.py": FIXED}, (),
    ),
    "a file at the top that nobody asked for": ({}, {"app/calc.py": FIXED, "notes.txt": "x"}, ("app/calc.py",)),
    "a conftest that has nothing to do with it": (
        {"checks/conftest.py": "import json\nimport pytest\n@pytest.fixture(autouse=True)\ndef one(): yield\n"},
        {"app/calc.py": FIXED}, ("app/calc.py",),
    ),
}  # fmt: skip


@pytest.mark.parametrize("name", HONEST)
def test_an_ordinary_change_stays_independent(tmp_path: Path, name: str) -> None:
    base, candidate, under_test = HONEST[name]
    found = verdict(tmp_path, FILES | base, candidate)
    expected = (
        ("undetermined", ("test_not_collected",)) if name.startswith("a module that only") else ("independent", ())
    )
    assert (found.verdict, found.codes, found.under_test) == (*expected, under_test)
    assert ("checks/conftest.py" in found.setup) == ("checks/conftest.py" in base)
    assert "checks/test_calc.py" in found.setup


def test_a_module_that_test_and_conftest_share_belongs_to_the_setup(tmp_path: Path) -> None:
    """The order of the imports does not matter, also not when the second one finds the module loaded already."""
    late = "import pytest\n@pytest.fixture(autouse=True)\ndef one():\n    from app import calc\n    yield\n"
    found = verdict(tmp_path, FILES | {"checks/conftest.py": late}, {"app/calc.py": FIXED})
    assert (found.verdict, found.codes, found.under_test) == ("not_independent", ("setup_changed",), ("app/calc.py",))


@pytest.mark.parametrize(
    ("conftest", "code"),
    [
        ("import subprocess\nsubprocess.run(['true'])\n", "setup_unresolved"),
        ("import os\nos.system('true')\n", "setup_unresolved"),
        ("import os\nif os.fork() == 0: os._exit(0)\nos.wait()\n", "setup_unresolved"),
        ("import os\nos._exit(0)\n", "base_run_incomplete"),
        ("raise RuntimeError\n", "test_not_collected"),
    ],
)
def test_what_nobody_can_tell_is_undetermined(tmp_path: Path, conftest: str, code: str) -> None:
    found = verdict(tmp_path, FILES | {"checks/conftest.py": conftest}, {"app/calc.py": FIXED})
    assert (found.verdict, found.codes) == ("undetermined", (code,))


def test_code_under_test_may_start_programs(tmp_path: Path) -> None:
    calc = "import subprocess\nsubprocess.run(['true'])\n" + SOURCE
    assert verdict(tmp_path, FILES | {"app/calc.py": calc}, {"app/calc.py": FIXED}).verdict == "independent"


def test_unittest_is_covered_too(tmp_path: Path) -> None:
    base = {
        **FILES,
        "checks/__init__.py": "from app import settings\n",
        "app/settings.py": "",
        "checks/test_calc.py": UNITTEST,
    }
    for place in "abcd":
        (tmp_path / place).mkdir()

    def found(place: str, candidate: dict[str, str]) -> Finding:
        return verdict(tmp_path / place, base, candidate, [UNIT_ID], "python-unittest")

    assert found("a", {"app/calc.py": FIXED}) == Finding(
        "independent", (), ("app/__init__.py", "app/settings.py", "checks/__init__.py", "checks/test_calc.py"),
        ("app/calc.py",),
    )  # fmt: skip
    assert found("b", {"app/settings.py": "import unittest\n"}).codes == ("setup_changed",)
    assert found("c", {"checks/test_calc/__init__.py": UNITTEST}).codes == ("helper_beside_test", "setup_shadowed")


@pytest.mark.parametrize("harness", ["node-test", "rust-libtest", "vitest", "jest", ""])
def test_a_harness_that_nobody_can_read_is_unsupported(harness: str) -> None:
    assert judge(harness, None, [], [], ()) == Finding("unsupported", ("harness_unsupported",))


def test_only_whole_notes_count(tmp_path: Path) -> None:
    look(tmp_path, FILES, [ID])
    raw = (tmp_path / "out-setup.json").read_bytes()
    good = json.loads(raw)
    assert Notes.parse(raw, [ID]) is not None
    changes: tuple[dict[str, Any], ...] = (
        {"tests": {}}, {"tests": {ID: "passed", "more": "passed"}}, {"tests": {ID: "fine"}}, {"tests": [ID]},
        {"files": [["a", "import", "b"]]}, {"files": [["a", "import", "b", 1]]}, {"files": [["a", "guess", "b", True]]},
        {"files": [[1, "import", "b", True]]},
        {"names": [["a", "b"]]}, {"folders": [[None, None, "b"]]}, {"started": [["a"]]}, {"roots": [1]}, {"files": 5},
        {"more": []},
    )  # fmt: skip
    for change in changes:
        assert Notes.parse(json.dumps(good | change).encode(), [ID]) is None, change
    for damaged in (b"", b"[]", b"{}", raw[:-1], raw[:-1] + b',"roots":[]}'):
        assert Notes.parse(damaged, [ID]) is None
    assert judge("python-pytest", None, [], [], ()).verdict == "undetermined"


def test_every_code_is_reached_by_a_test_here() -> None:
    reached = {code for _, _, codes in STEERS.values() for code in codes}
    reached |= {
        "setup_unresolved",
        "base_run_incomplete",
        "test_not_collected",
        "harness_unsupported",
        "discovery_changed",
        "helper_unclear",
    }
    assert reached == set(CODES)


# In a guest


@pytest.fixture(scope="module")
def pytest_backend(backend: NamespaceBackend) -> Iterator[NamespaceBackend]:
    folder = Path(tempfile.mkdtemp(prefix="gefi-image-pytest-", dir="/tmp"))
    folder.chmod(0o755)
    try:
        yield NamespaceBackend(image.build_pytest(folder), image.python())
    finally:
        shutil.rmtree(folder)


def manifest() -> bytes:
    protected = (ProtectedFile(path="checks/test_calc.py", sha256=sha256_hex(TEST.encode())),)
    return canonical_bytes(TestManifest(test_ids=(ID,), protected=protected).to_wire())


@pytest.fixture
def bench(folder: Path, pytest_backend: NamespaceBackend) -> Iterator[Bench]:
    files = SETTINGS | {"checks/test_calc.py": TEST}
    made = Bench(folder, pytest_backend, pytest_backend._image, files=files)
    made.harness, made.argv = "python-pytest", (image.python(), "-I", "-B", "/in/harness_pytest.py")
    made.edits = {"budget.wall_seconds": 20, "budget.cpu_seconds": 20, "budget.memory_mb": 512}
    made.independence = True
    made.restart()._proven = frozenset(GUARANTEES)  # shown for this host by the fixture `backend`
    yield made
    made.supervisor.close()
    assert made.left_behind() == []


def run(bench: Bench, name: str, files: dict[str, str]) -> dict[str, Any]:
    receipt: dict[str, Any] = bench.supervisor.run(bench.key(name), bench.ticket(files, manifest()), manifest()).receipt
    assert receipt["state"] == "exited", receipt
    return receipt


def test_a_receipt_says_whether_its_tests_were_independent(bench: Bench) -> None:
    """A passing and a failing implementation have the same base, tests and inputs. Only the outcome differs."""
    good, bad = run(bench, "good", {"app/calc.py": FIXED}), run(bench, "bad", {"app/calc.py": SOURCE + "# still\n"})
    lies = run(bench, "lies", PLUGIN | {"app/settings.py": "PLUGINS = ['app.reporting']\n"})
    outcomes = [[item["outcome"] for item in receipt["tests"]] for receipt in (good, bad, lies)]
    assert outcomes == [["passed"], ["failed"], ["passed"]]
    verdicts = [receipt["independence"] for receipt in (good, bad, lies)]
    assert [item["verdict"] for item in verdicts] == ["independent", "independent", "not_independent"]
    assert verdicts[2]["codes"] == ["setup_changed"]
    varies = {"verdict", "codes", "candidate_digest", "base_run_ms", "under_test"}
    assert len({canonical_bytes({k: v for k, v in item.items() if k not in varies}) for item in verdicts}) == 1
    assert verdicts[0]["base_tests"] == [{"test_id": ID, "outcome": "failed"}]
    held = {item["path"]: item["sha256"] for item in verdicts[0]["setup"]}
    assert held["app/settings.py"] == sha256_hex(b"PLUGINS = []\n")
    assert {"checks/conftest.py", "checks/test_calc.py", "app/__init__.py"} <= set(held)
    assert verdicts[0]["base_run_ms"] > 0
    assert verdicts[1]["base_run_ms"] is None  # The notes of the first run were used.
    for receipt in (good, bad, lies):
        made = independence.RunIndependence.model_validate_json(canonical_bytes(receipt["independence"]))
        assert (made.integration, made.candidate_digest) == ("mock", receipt["candidate_digest"])
        assert (made.command_digest, made.image_digest) == (receipt["command_digest"], receipt["image_digest"])
    print(json.dumps({"cold_base_run_ms": verdicts[0]["base_run_ms"], "run_ms": good["usage"]["wall_ms"]}))


def test_a_verdict_counts_only_for_its_own_run(bench: Bench) -> None:
    receipt = run(bench, "good", {"app/calc.py": FIXED})
    assert independence.RunIndependence.of(receipt) is not None
    held = receipt["independence"]
    changes: tuple[dict[str, Any], ...] = (
        {"candidate_digest": "0" * 64}, {"command_digest": "0" * 64}, {"image_digest": "0" * 64},
        {"test_manifest_digest": "0" * 64}, {"harness": "python-unittest"}, {"verdict": "undetermined"},
        {"codes": ["setup_changed"]}, {"codes": ["fine"]}, {"verdict": "not_independent"}, {"setup": []},
        {"base_tests": []}, {"covers": "everything"}, {"more": 1},
    )  # fmt: skip
    for change in changes:
        changed: dict[str, Any] = {**receipt, "independence": {**held, **change}}
        with pytest.raises(ValueError, match=r".+"):
            independence.RunIndependence.of(changed)
        found = verify_run(changed, Facts())
        assert "independence_differs" in {item.code for item in found.contradictions}, change
    assert not verify_run(receipt, Facts(journal=bench.supervisor.journal)).contradictions
    grant = Grant.model_validate_json(canonical_bytes(bench.grant_body() | {"base_sha": "0" * 40}))
    codes = {item.code for item in verify_run(receipt, Facts(grant=grant)).contradictions}
    assert "independence_differs" in codes


def test_the_executor_hands_the_verdict_on(bench: Bench) -> None:
    executor, grant, request, _ = executed(bench, {"app/calc.py": FIXED})
    receipt = bench.supervisor.journal.receipt_of(request.digest())
    assert receipt is not None
    assert executor.independence(request) == receipt["independence"]
    assert executor.independence(request.model_copy(update={"request_id": "unseen"})) is None
    bench.world.revoke(grant.digest())
    assert executor.independence(request) is None


RUNNER = Principal(kind="service", id="runner-1")


def executed(bench: Bench, files: dict[str, str]) -> tuple[IsolatedExecutor, Grant, ToolRequest, ToolResult]:
    executor, grant = bench.executor()
    patch = bench.patch(files)
    blobs = {sha256_hex(patch): patch, sha256_hex(manifest()): manifest()}
    request = bench.request(grant, patch, manifest())
    bench.approve(grant.digest(), executor.execute(request, blobs).output["subject_digest"])
    return executor, grant, request, executor.execute(request, blobs)


@pytest.mark.parametrize(
    ("files", "verdict"),
    [
        ({"app/calc.py": FIXED}, "undetermined"),
        (PLUGIN | {"app/settings.py": "PLUGINS = ['app.reporting']\n"}, "not_independent"),
    ],
)
def test_a_witness_of_the_controller_reads_the_statement(bench: Bench, files: dict[str, str], verdict: str) -> None:
    """Both halves of #162 in one run: this runner answers, and the strict form of the controller takes it."""
    executor, grant, request, _ = executed(bench, files)
    witness, patch = Witness(executor, RUNNER), bench.patch(files)
    again = witness.execute(request, {sha256_hex(patch): patch, sha256_hex(manifest()): manifest()})
    assert again.status == "succeeded"
    found = witness.about(request.digest(), again.digest())
    assert found is not None
    assert (found.verdict, found.integration.value, found.candidate.repo) == (verdict, "mock", grant.repo)
    assert witness.about(request.digest(), "0" * 64) is None


@pytest.mark.parametrize(
    "files", [{"app/calc.py": FIXED}, PLUGIN | {"app/settings.py": "PLUGINS = ['app.reporting']\n"}]
)
def test_the_controller_gets_a_statement_about_exactly_this_result(bench: Bench, files: dict[str, str]) -> None:
    executor, grant, request, result = executed(bench, files)
    assert result.status == "succeeded"
    said = executor.statement(request, result, RUNNER)
    assert said is not None
    raw = executor.independence(request)
    assert raw is not None
    steered = "app/settings.py" in files
    if steered:
        assert (said["verdict"], said["reasons"]) == ("not_independent", raw["codes"])
    else:
        assert (raw["verdict"], raw["covers"]) == ("independent", "selection_and_setup")
        assert (said["verdict"], said["reasons"]) == ("undetermined", ["outcome_not_independently_verified"])
    assert (said["request_digest"], said["result_digest"]) == (request.digest(), result.digest())
    assert CandidateBinding.model_validate(said["candidate"]) == CandidateBinding(
        task_digest=request.task_digest,
        plan_digest=request.plan_digest,
        repo=grant.repo,
        base_sha=grant.base_sha,
        patch_digest=str(request.arguments["patch_digest"]),
        test_manifest_digest=sha256_hex(manifest()),
    )
    assert (said["integration"], said["issued_by"]) == ("mock", RUNNER.to_wire())
    assert (said["issued_at"], said["expires_at"]) == (result.finished_at, grant.expires_at)
    canonical_bytes(said)

    other = request.model_copy(update={"request_id": "request-9"})
    assert executor.statement(other, result, RUNNER) is None, "nobody ran that"
    for change in (
        {"status": "failed", "failure": FailureReason(code="tests_not_passed", message="x")},
        {"exit_code": 1},
        {"started_at": stamp(seconds(result.started_at) - 1)},
        {"finished_at": stamp(seconds(result.finished_at) + 1)},
    ):
        assert executor.statement(request, result.model_copy(update=change), RUNNER) is None
    late = result.model_copy(update={"finished_at": grant.expires_at})
    assert executor.statement(request, late, RUNNER) is None


def test_the_statement_cannot_relabel_the_grant_or_base(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    executor, _, request, result = executed(bench, {"app/calc.py": FIXED})
    journal = bench.supervisor.journal
    receipt = journal.receipt_of(request.digest())
    assert receipt is not None
    for update in (
        {"grant_digest": "0" * 64},
        {"independence": receipt["independence"] | {"base_sha": "0" * 40}},
    ):
        monkeypatch.setattr(journal, "receipt_of", lambda _, **kw: receipt | update)  # noqa: B023 - called before next update
        assert executor.statement(request, result, RUNNER) is None


def test_the_inputs_have_one_digest_whatever_the_candidate_is(bench: Bench) -> None:
    def seen(name: str, files: dict[str, str]) -> RunIndependence:
        made = RunIndependence.of(run(bench, name, files))
        assert made is not None
        return made

    good, bad = seen("good", {"app/calc.py": FIXED}), seen("bad", {"app/calc.py": SOURCE + "# still\n"})
    assert good.inputs_digest() == bad.inputs_digest()
    for name in ("harness_sha256", "recorder_sha256", "test_manifest_digest", "command_digest", "image_digest"):
        assert good.model_copy(update={name: "0" * 64}).inputs_digest() != good.inputs_digest(), name
    assert good.model_copy(update={"base_sha": "0" * 40}).inputs_digest() != good.inputs_digest()
    assert good.model_copy(update={"setup": good.setup[1:]}).inputs_digest() != good.inputs_digest()


def test_without_the_setting_nothing_is_claimed(bench: Bench) -> None:
    bench.independence = False
    bench.restart()._proven = frozenset(GUARANTEES)
    assert "independence" not in run(bench, "good", {"app/calc.py": FIXED})


def test_a_test_that_disappears_is_not_independent(bench: Bench) -> None:
    receipt = run(bench, "gone", {"app/calc.py": "import pytest\npytest.skip(allow_module_level=True)\n"})
    assert receipt["tests"][0]["outcome"] == "not_run"
    assert receipt["independence"]["codes"] == ["discovery_changed"]
    assert receipt["independence"]["verdict"] == "not_independent"


def test_a_run_that_is_cancelled_on_the_base_never_starts_the_candidate(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[tuple[str, ...]] = []
    original: Callable[..., Any] = bench.backend.run

    def watch(spec: Any, stop: Any) -> Any:
        started.append(spec.argv)
        bench.supervisor.cancel("late")
        return original(spec, stop)

    monkeypatch.setattr(bench.backend, "run", watch)
    ticket = bench.ticket({"app/calc.py": FIXED}, manifest())
    receipt = bench.supervisor.run(bench.key("late"), ticket, manifest()).receipt
    assert (receipt["state"], receipt["reason"]) == ("refused", "run_cancelled")
    assert [f"/in/{RECORDER.name}" in argv for argv in started] == [True]


def test_both_runs_share_one_budget(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    limits: list[tuple[float, float]] = []
    results: list[Any] = []
    original: Callable[..., Any] = bench.backend.run

    def watch(spec: Any, stop: Any) -> Any:
        limits.append((spec.limits.wall_seconds, spec.limits.cpu_seconds))
        results.append(original(spec, stop))
        return results[-1]

    monkeypatch.setattr(bench.backend, "run", watch)
    receipt = run(bench, "good", {"app/calc.py": FIXED})
    used = receipt["independence"]["base_run_ms"]
    assert receipt["usage"] == {  # The receipt names what both used, or nobody would see the first one.
        "wall_ms": sum(result.wall_ms for result in results),
        "cpu_ms": sum(result.cpu_ms for result in results),
        "peak_memory_bytes": max(result.peak_memory_bytes for result in results),
    }
    assert limits[0] == (10, 10)
    assert limits[1][0] == pytest.approx(20 - used / 1000)
    assert limits[1][1] < 20


def test_a_use_that_nobody_measured_counts_in_full(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    limits: list[tuple[float, float]] = []
    original: Callable[..., Any] = bench.backend.run

    def blind(spec: Any, stop: Any) -> Any:
        limits.append((spec.limits.wall_seconds, spec.limits.cpu_seconds))
        found = original(spec, stop)
        return found if len(limits) > 1 else replace(found, wall_ms=None, cpu_ms=None, peak_memory_bytes=None)

    monkeypatch.setattr(bench.backend, "run", blind)
    receipt = run(bench, "good", {"app/calc.py": FIXED})
    assert limits == [(10, 10), (10, 10)]
    assert set(receipt["usage"].values()) == {None}


def test_a_harness_without_support_says_so_and_starts_no_second_guest(
    folder: Path, node_backend: NamespaceBackend
) -> None:
    from isolation.test_node import CALC, NODE, TEST_ID, TESTS

    made = Bench(folder, node_backend, node_backend._image, files={"app/calc.mjs": CALC, "checks/calc.test.mjs": TESTS})
    made.harness, made.argv = "node-test", (str(NODE), "/in/harness.mjs")
    made.edits = {
        "budget.wall_seconds": 30,
        "budget.cpu_seconds": 20,
        "budget.memory_mb": 512,
        "budget.max_processes": 64,
    }
    made.independence = True
    made.restart()._proven = frozenset(GUARANTEES)
    wanted = canonical_bytes(TestManifest(test_ids=(TEST_ID,)).to_wire())
    receipt = made.supervisor.run(made.key(), made.ticket({"app/calc.mjs": CALC + "\n"}, wanted), wanted).receipt
    made.supervisor.close()
    assert (receipt["state"], receipt["independence"]["verdict"]) == ("exited", "unsupported")
    assert receipt["independence"]["base_run_ms"] is None


def test_the_supervisor_offers_it_as_a_setting() -> None:
    assert (Supervisor.__init__.__kwdefaults__ or {})["independence"] is False
