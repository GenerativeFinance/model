"""Whether a candidate could change which tests run, or how they are set up.

A list of file names cannot answer this, because a configuration can import any module. So the tests run once on the
clean base commit, without the candidate, and recorder.py notes what decides them. Then this compares the files of the
candidate with the notes. It is `independent` only if every note was understood and none of them meets the candidate.

It covers the selection and the setup of the tests, and not the honesty of the code under test. That code runs in the
process of its test and can still give this one test any outcome. No receipt can show that.
"""

from __future__ import annotations

from collections.abc import Container, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import canonical_bytes, digest, sha256_hex, strict_loads
from gefi_model.contracts import Contract, Integration
from gefi_model.contracts.common import Count, Digest, GitSha, Identifier, Model, RepoPath, ShortText
from gefi_model.errors import ContractError
from gefi_model.runner.recorder import KINDS

Verdict = Literal["independent", "not_independent", "undetermined", "unsupported"]
Outcome = Literal["passed", "failed", "skipped", "not_run"]
SUPPORTED = ("python-unittest", "python-pytest")
CODES = {
    "base_run_incomplete": "The tests did not end on the base commit, so nobody knows what decides them.",
    "discovery_changed": "A test that ran on the base commit was missing or skipped with the candidate.",
    "harness_unsupported": "Nothing here can tell what decides the tests of this harness.",
    "helper_beside_test": "The candidate changes a file beside a test, or one that it uses from a test folder.",
    "helper_unclear": "The candidate changes a module that a test imports. It may be a helper, or data of one.",
    "setup_changed": "The candidate changes a file that configures or sets up the tests.",
    "setup_folder_changed": "The candidate adds a file to a folder that the setup of the tests lists.",
    "setup_shadowed": "The candidate adds a file where the setup of the tests looks for one.",
    "setup_unresolved": "The setup of the tests starts a program or a library, and nobody saw what that reads.",
    "test_not_collected": "A test does not exist on the base commit.",
}
_TEST_FOLDERS = {"test", "tests", "testing", "spec", "specs", "__tests__"}
_HELPER_WORDS = {"helper", "helpers", "support", "fixture", "fixtures", "testutil", "testutils", *_TEST_FOLDERS}
_UNKNOWN = {"base_run_incomplete", "helper_unclear", "setup_unresolved", "test_not_collected"}


class SetupFile(Model):
    path: RepoPath
    sha256: Digest


class BaseOutcome(Model):
    test_id: ShortText
    outcome: Outcome


class RunIndependence(Contract):
    """For one candidate and one run. Anything but `independent` needs a person."""

    CONTRACT: ClassVar[str] = "gefi.model.run-independence.v1"
    contract: Literal["gefi.model.run-independence.v1"] = "gefi.model.run-independence.v1"

    verdict: Verdict
    codes: tuple[Identifier, ...]
    covers: Literal["selection_and_setup"] = Field(
        default="selection_and_setup",
        description="The code under test can still forge the outcome of the test that runs it.",
    )
    harness: Identifier
    harness_sha256: Digest
    recorder_sha256: Digest
    base_sha: GitSha
    candidate_digest: Digest
    test_manifest_digest: Digest
    command_digest: Digest
    image_digest: Digest
    setup: tuple[SetupFile, ...] = Field(description="Files of the base commit that select or set up the tests.")
    under_test: tuple[RepoPath, ...] = Field(description="Changed files that a test imports.")
    base_tests: tuple[BaseOutcome, ...]
    base_run_ms: Count | None = Field(description="Null if the notes of an earlier run on the same base were used.")
    integration: Integration

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        codes = set(self.codes)
        if not codes <= set(CODES) or _verdict(codes) != self.verdict:
            raise ValueError("the verdict does not follow from the codes")
        if self.verdict == "independent" and (self.harness not in SUPPORTED or not self.setup or not self.base_tests):
            raise ValueError("an independent verdict needs what the base commit showed")
        return self

    def inputs_digest(self) -> str:
        """Everything that chose, set up and judged the tests, in one value. The candidate is not part of it."""
        names = {"harness", "harness_sha256", "recorder_sha256", "base_sha", "test_manifest_digest", "command_digest"}
        body = self.to_wire()
        return digest({name: body[name] for name in (*names, "image_digest", "setup")})

    @classmethod
    def of(cls, receipt: Mapping[str, Any]) -> RunIndependence | None:
        """The verdict in the receipt of a run, or None if it has none. Refuses one that is about another run."""
        if "independence" not in receipt:
            return None
        made = cls.model_validate_json(canonical_bytes(receipt["independence"]))
        same = ("candidate_digest", "command_digest", "harness", "image_digest", "test_manifest_digest")
        if any(getattr(made, name) != receipt[name] for name in same):
            raise ValueError("the verdict is about another run")
        return made


def _verdict(codes: set[str]) -> Verdict:
    if "harness_unsupported" in codes:
        return "unsupported"
    if codes - _UNKNOWN:
        return "not_independent"
    return "undetermined" if codes else "independent"


@dataclass(frozen=True)
class Notes:
    """What recorder.py wrote. Only base code ran, and still the form is checked, because a guest wrote it."""

    tests: Mapping[str, str]
    files: frozenset[tuple[str | None, str, str, bool]]
    names: frozenset[tuple[str | None, str, str]]
    folders: frozenset[tuple[str | None, str, str]]
    started: frozenset[tuple[str | None, str]]
    roots: frozenset[str]

    @classmethod
    def parse(cls, raw: bytes, test_ids: Iterable[str]) -> Notes | None:
        try:
            body: Any = strict_loads(raw)
            files, names, folders, started = (
                frozenset(tuple(item) for item in body[key]) for key in ("files", "names", "folders", "started")
            )
            made = cls(dict(body["tests"]), files, names, folders, started, frozenset(body["roots"]))
            sound = (
                set(body) == {"tests", "files", "names", "folders", "started", "roots"}
                and set(made.tests) == set(test_ids)
                and set(made.tests.values()) <= {"passed", "failed", "skipped", "not_run"}
                and all(
                    len(item) == 4 and _texts(item[:3]) and item[1] in KINDS and type(item[3]) is bool
                    for item in made.files
                )
                and all(len(item) == 3 and _texts(item) for item in made.names | made.folders)
                and all(len(item) == 2 and _texts(item) for item in made.started)
                and all(isinstance(item, str) for item in made.roots)
            )
        except (ContractError, KeyError, TypeError, ValueError):
            return None
        return made if sound else None


def _texts(item: tuple[Any, ...]) -> bool:
    return (item[0] is None or isinstance(item[0], str)) and all(isinstance(part, str) for part in item[1:])


@dataclass(frozen=True)
class Finding:
    verdict: Verdict
    codes: tuple[str, ...]
    setup: tuple[str, ...] = ()
    under_test: tuple[str, ...] = ()


def deciders(notes: Notes, tests: frozenset[str], helpers: frozenset[str] = frozenset()) -> frozenset[str | None]:
    """Who sets the tests up: the harness (None) and `helpers`, and what they read or import, and so on.

    What a test file *imports* is the code under test. What it reads in any other way is what it judges by. The harness
    asks about many files that it never opens. That matters only for a file that is absent, and `judge` looks at those.
    """

    def counts(who: str | None, kind: str) -> bool:
        if kind == "shown" or (who is None and kind == "stat"):
            return False
        return kind != "import" or who not in tests

    found: set[str | None] = {None, *helpers}
    while True:
        new = {path for who, kind, path, there in notes.files if there and who in found and counts(who, kind)} - found
        if not new:
            return frozenset(found)
        found |= new


def judge(
    harness: str, notes: Notes | None, test_files: Iterable[str], changed: Iterable[str], base: Container[str]
) -> Finding:
    """`changed` are the files of the candidate, and `base` holds the paths of the base commit."""
    if harness not in SUPPORTED:
        return Finding("unsupported", ("harness_unsupported",))
    if notes is None:
        return Finding("undetermined", ("base_run_incomplete",))
    paths = sorted(set(changed))
    read = {path for _, _, path, there in notes.files if there}
    own = frozenset(test_files) | frozenset(_test_files(harness, notes, read))
    # A module in a test folder is part of the test. What it imports is code under test, and what it reads is not.
    parts = frozenset(path for path in read if path.endswith(".py") and _in_test_folder(path))
    helpers = parts - deciders(notes, own) - own
    tests = own | helpers
    deciding = deciders(notes, tests, helpers)
    watched, others = deciding | tests, deciding - tests
    codes = set()
    if "not_run" in notes.tests.values():
        codes.add("test_not_collected")
    if any(who in watched for who, _ in notes.started):
        codes.add("setup_unresolved")
    # A test may import a module that only the candidate brings. It may not get another one in place of a library.
    names = {name for who, name, where in notes.names if who in others or (who in tests and where == "outside")}
    in_tree = {name for _, name, where in notes.names if where == "tree"}
    looked = {
        path
        for who, kind, path, there in notes.files
        if not there and (who in others or (who in tests and kind != "import"))
    }
    maybe = _maybe_helpers(notes, own, tests)
    their_data = {path for who, kind, path, _ in notes.files if who in maybe and kind in ("read", "stat")}
    tried = {name for who, name, where in notes.names if who in tests | maybe and where == "missing"}
    imported = {path for who, kind, path, there in notes.files if who in tests and kind == "import" and there}
    for path in paths:
        found = path in read
        by_test = path in maybe or path in their_data
        if path not in base:
            exact, above = _modules(path, notes.roots)
            wanted = bool((exact | above) & tried)
            by_test = by_test or (wanted and _unclear(own, path))
            found = wanted or path in looked
        if found and _in_test_folder(path):
            codes.add("helper_beside_test")
        elif by_test:
            codes.add("helper_unclear")
        if path in deciding or path in tests:
            codes.add("setup_changed")
        if path not in base:
            exact, above = _modules(path, notes.roots)
            if (
                path in looked
                or any(part in looked for part in _above(path))
                or exact & names
                or above & (names - in_tree)
            ):
                codes.add("setup_shadowed")
            if any(who in watched and _listed(kind, folder, path) for who, kind, folder in notes.folders):
                codes.add("setup_folder_changed")
        if any(_folder(test) != "." and path.startswith(f"{_folder(test)}/") for test in own):
            codes.add("helper_beside_test")
    setup = tuple(sorted(path for path in deciding if path is not None and path != "."))
    return Finding(_verdict(codes), tuple(sorted(codes)), setup, tuple(path for path in paths if path in imported))


def _test_files(harness: str, notes: Notes, read: set[str]) -> set[str]:
    if harness == "python-pytest":
        return {test_id.partition("::")[0] for test_id in notes.tests}
    found = set()
    for test_id in notes.tests:
        parts = test_id.split(".")
        found |= {path for n in range(len(parts)) if (path := "/".join(parts[: n + 1]) + ".py") in read}
    return found


def _folder(path: str) -> str:
    return path.rpartition("/")[0] or "."


def _in_test_folder(path: str) -> bool:
    return not _TEST_FOLDERS.isdisjoint(path.split("/")[:-1])


def _unclear(tests: Iterable[str], path: str) -> bool:
    """Whether the names leave open if a module belongs to the tests or to the code.

    It has the name of a helper, or tests and code share their folder.
    """

    def shared(test: str) -> bool:
        if "/" not in test:
            return "/" not in path
        if _in_test_folder(test) or path.startswith(f"{_folder(test)}/"):
            return False
        return test.partition("/")[0] == path.partition("/")[0]

    words = {word for part in path.removesuffix(".py").split("/") for word in part.split("_")}
    return not _HELPER_WORDS.isdisjoint(words) or any(shared(test) for test in tests)


def _maybe_helpers(notes: Notes, own: frozenset[str], tests: frozenset[str]) -> set[str]:
    """Modules that a test imports and that may be its helpers, and those that such a module imports."""
    found: set[str] = set()
    while True:
        new = {
            path
            for who, kind, path, there in notes.files
            if there and kind == "import" and (who in tests or who in found) and _unclear(own, path)
        }
        if new <= found:
            return found - tests
        found |= new


def _above(path: str) -> list[str]:
    parts = path.split("/")[:-1]
    return ["/".join(parts[: count + 1]) for count in range(len(parts))]


def _listed(kind: str, folder: str, path: str) -> bool:
    below = path if folder == "." else path.removeprefix(f"{folder}/") if path.startswith(f"{folder}/") else None
    if below is None:
        return False
    # Whoever looks for installed packages reads only folders and files with these endings.
    return kind != "metadata" or below.partition("/")[0].lower().endswith(
        (".dist-info", ".egg-info", ".egg", ".egg-link")
    )


def _modules(path: str, roots: Iterable[str]) -> tuple[set[str], set[str]]:
    """The names by which Python could import `path`, and the names of the folders above it."""
    exact, above = set(), set()
    for root in roots:
        if root != "." and not path.startswith(f"{root}/"):
            continue
        parts = (path if root == "." else path[len(root) + 1 :]).split("/")
        stem, dot, ending = parts[-1].partition(".")
        names = [".".join(parts[: count + 1]) for count in range(len(parts) - 1)]
        above |= set(names)
        if dot and ending.rpartition(".")[2] in ("py", "pyc", "so"):
            exact.add(names[-1] if stem == "__init__" and names else ".".join([*parts[:-1], stem]))
    return exact, above


def identify(paths: Iterable[str], base: Mapping[str, bytes]) -> tuple[SetupFile, ...]:
    """A folder that was looked at is no file, so it has no digest and is left out."""
    return tuple(SetupFile(path=path, sha256=sha256_hex(base[path])) for path in paths if path in base)
