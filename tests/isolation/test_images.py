"""The reviewed contract of an image, and what the supervisor does with it."""

from __future__ import annotations

import json
import os
import platform
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from isolation.bench import FIXED, Bench
from isolation.test_dependencies import ALPHA, NPM, ONE, TWO

from gefi_model.canonical import sha256_hex
from gefi_model.policy.common import Denied
from gefi_model.runner.boundary import GuestResult, GuestSpec, StopReason, TestDouble
from gefi_model.runner.catalogue import Catalogue, Command
from gefi_model.runner.images import MOUNT_POINTS, Image, ImageContract, ImageRegistry, host_platform, tree_digest

LOCK = "app/package-lock.json"
SBOM = json.dumps({"bomFormat": "CycloneDX", "components": [{"purl": "pkg:npm/%40s/alpha@1.0.0"}]}).encode()


def body(root: Path, **changes: Any) -> dict[str, Any]:
    return {
        "contract": "gefi.model.image-contract.v1",
        "image_id": "synthetic",
        "image_digest": tree_digest(root),
        "status": "synthetic_fixture",
        "platform": host_platform(),
        "base": "example.invalid/base@sha256:" + "d" * 64,
        "harness": "python-unittest",
        "packages": [ALPHA.to_wire()],
        "omitted": [],
        "locks": [LOCK],
        "install_scripts": "disabled",
        "sbom_digest": sha256_hex(SBOM),
        "built_by": "builder-1",
        "reviewed_by": None,
    } | changes


def contract(root: Path, **changes: Any) -> ImageContract:
    return ImageContract.model_validate_json(json.dumps(body(root, **changes)))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    made = tmp_path / "image"
    for name in MOUNT_POINTS:
        (made / name).mkdir(parents=True)
    alpha = made / "app/node_modules/@s/alpha"
    alpha.mkdir(parents=True)
    (alpha / "package.json").write_text('{"name": "@s/alpha", "version": "1.0.0"}')
    return made


REVIEWED = {"status": "approved", "reviewed_by": "reviewer-1"}


@pytest.mark.parametrize(
    "changes",
    [
        {"base": "python:3.12"},
        {"base": "python@sha256:abc"},
        {"install_scripts": "enabled"},
        {"platform": "darwin/arm64"},
        {"harness": "shell"},
        {"status": "approved"},
        {"reviewed_by": "reviewer-1"},
        REVIEWED | {"reviewed_by": "Builder-1"},
        {"packages": [ALPHA.to_wire(), ALPHA.to_wire() | {"integrity": TWO}]},
        {"packages": [ALPHA.to_wire() | {"integrity": "sha1-x"}]},
        {"locks": []},
        {"extra": 1},
    ],
)
def test_a_contract_is_closed_and_reviewed_by_somebody_else(root: Path, changes: dict[str, Any]) -> None:
    contract(root)
    contract(root, **REVIEWED)
    with pytest.raises(ValueError, match="ImageContract"):
        contract(root, **changes)


def test_a_component_list_must_be_the_reviewed_one_and_name_every_package(root: Path) -> None:
    assert contract(root).matches_sbom(SBOM)
    assert not contract(root).matches_sbom(SBOM + b" ")
    assert not contract(root, packages=[]).matches_sbom(SBOM)
    other = SBOM.replace(b"alpha", b"omega")
    assert not contract(root, sbom_digest=sha256_hex(other)).matches_sbom(other)


def code(call: Any, *arguments: Any) -> str:
    with pytest.raises(Denied) as caught:
        call(*arguments)
    return caught.value.code


def registry(root: Path, held: ImageContract | None, **changes: Any) -> ImageRegistry:
    image = {"digest": tree_digest(root), "status": "approved", "reviewed_by": "reviewer-1", "contract": held} | changes
    return ImageRegistry({"i": Image(**image)}, {"i": root})


def test_an_approved_image_needs_a_contract_for_exactly_it(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = contract(root, **REVIEWED)
    assert registry(root, good).verified("i") == root
    assert code(registry(root, None).verified, "i") == "image_contract_mismatch"
    for changes in ({"image_digest": "e" * 64}, {"reviewed_by": "reviewer-2"}):
        assert code(registry, root, contract(root, **REVIEWED | changes)) == "image_contract_mismatch"
    assert code(registry, root, contract(root)) == "image_contract_mismatch"
    monkeypatch.setattr(platform, "machine", lambda: "riscv64")
    assert code(registry(root, good).verified, "i") == "image_contract_mismatch"


def test_an_image_that_changes_during_a_run_makes_the_run_worthless(tmp_path: Path, root: Path) -> None:
    program = root / "app/program"
    program.write_text("reviewed")
    times = (program.stat().st_atime_ns, program.stat().st_mtime_ns)

    def edited(spec: GuestSpec, stop: StopReason) -> GuestResult:
        """Another program for the length of the run, and the reviewed one again before anybody looks."""
        program.write_text("replaced")
        program.write_text("reviewed")
        os.utime(program, ns=times)
        return GuestResult("exited", 0)

    def swapped(spec: GuestSpec, stop: StopReason) -> GuestResult:
        program.rename(root / "app/aside")
        (root / "app/aside").rename(program)
        return GuestResult("exited", 0)

    before = tree_digest(root)
    for number, change in enumerate((edited, swapped)):
        place = tmp_path / str(number)
        place.mkdir()
        bench = Bench(place, TestDouble(change), root)
        receipt = bench.run().receipt
        bench.supervisor.close()
        assert (receipt["state"], receipt["reason"], receipt["tests"]) == ("refused", "image_not_approved", [])
    assert tree_digest(root) == before, "the digest alone shows nothing"


def test_the_image_must_hold_what_its_contract_lists(root: Path) -> None:
    held = contract(root)

    def said(**changes: Any) -> str:
        fresh = contract(root, **changes)
        return code(registry(root, fresh, status="synthetic_fixture", reviewed_by=None).verified, "i")

    assert registry(root, held, status="synthetic_fixture", reviewed_by=None).verified("i") == root
    assert said(packages=[]) == "image_contract_mismatch"
    (root / "app/node_modules/@s/alpha/package.json").write_text('{"name": "@s/alpha", "version": "1.0.1"}')
    assert said() == "image_contract_mismatch"


def test_the_image_list_takes_no_entry_without_a_contract(root: Path, tmp_path: Path) -> None:
    held = body(root, **REVIEWED)
    entry = {"digest": held["image_digest"], "status": "approved", "reviewed_by": "reviewer-1", "contract": held}
    place = tmp_path / "images.json"

    def load(value: dict[str, Any]) -> ImageRegistry:
        place.write_text(json.dumps({"contract": "gefi.model.images.v1", "images": {"i": value}}))
        return ImageRegistry.load(place, {"i": root})

    assert load(entry).verified("i") == root
    assert code(load, {key: value for key, value in entry.items() if key != "contract"}) == "image_not_approved"
    assert code(load, entry | {"contract": None}) == "image_contract_mismatch"
    assert (
        code(load, entry | {"contract": {k: v for k, v in held.items() if k != "omitted"}}) == "image_contract_mismatch"
    )
    assert code(load, entry | {"digest": "e" * 64}) == "image_contract_mismatch"


def test_an_approval_binds_the_contract_and_the_harness(root: Path) -> None:
    def named(held: ImageContract | None, **command: Any) -> str | None:
        images = registry(root, held, status="synthetic_fixture", reviewed_by=None)
        return Catalogue({"t": Command(("/x",), "i", {}, **command)}, images).digest("t")

    values = {named(None), named(contract(root)), named(contract(root, image_id="b")), named(None, harness="node-test")}
    values |= {named(None, harness="python-pytest"), named(None, harness="rust-libtest")}
    assert len(values) == 6
    assert None not in values
    with pytest.raises(Denied, match="command_not_allowlisted"):
        Command(("/x",), "i", {}, "shell")  # type: ignore[arg-type]


# In a supervised run


@pytest.fixture
def bench(tmp_path: Path, root: Path) -> Iterator[Bench]:
    double = TestDouble(lambda spec, stop: GuestResult("exited", 1))
    made = Bench(tmp_path, double, root, files={LOCK: json.dumps(NPM)})
    made.image = Image(made.image.digest, "synthetic_fixture", None, contract(root))
    made.restart()
    yield made
    made.supervisor.close()


def reason(bench: Bench, files: dict[str, str], name: str = "request-1") -> str | None:
    record = bench.run(files, name=name)
    assert (record.receipt["state"] == "exited") == (record.receipt["reason"] is None)
    found: str | None = record.receipt["reason"]
    return found


def test_a_run_needs_an_image_that_holds_what_the_candidate_locks(bench: Bench) -> None:
    bench.edits = {
        **bench.edits,
        "write_paths": sorted(["app", LOCK, "app/uv.lock"]),
    }  # A grant has to name such a file.
    record = bench.run()
    assert record.receipt["state"] == "exited"
    assert bench.image.contract is not None
    assert record.receipt["image_contract_digest"] == bench.image.contract.digest()
    changed = json.dumps(NPM).replace(ONE, TWO)
    assert reason(bench, {LOCK: changed}, "request-2") == "dependency_mismatch"
    assert reason(bench, {LOCK: json.dumps(NPM, indent=1)}, "request-3") is None, "the same packages in other words"
    assert reason(bench, {LOCK: ""}, "request-4") == "dependency_mismatch"
    assert reason(bench, {"app/uv.lock": "version = 1\n"}, "request-5") == "dependency_mismatch"


def test_a_lock_that_the_commit_does_not_have_refuses(bench: Bench, root: Path) -> None:
    bench.image = Image(bench.image.digest, "synthetic_fixture", None, contract(root, locks=["app/uv.lock"]))
    bench.restart()
    assert reason(bench, {"app/calc.py": FIXED}) == "dependency_mismatch"
    both = contract(root, locks=[LOCK, "web/package-lock.json"])
    bench.image = Image(bench.image.digest, "synthetic_fixture", None, both)
    bench.restart()
    assert reason(bench, {"app/calc.py": FIXED}, "request-2") == "dependency_mismatch", "one of two is not enough"


def test_without_a_contract_no_candidate_may_touch_a_lock(bench: Bench) -> None:
    bench.edits = {**bench.edits, "write_paths": ["app", LOCK]}  # A grant has to name such a file.
    bench.image = Image(bench.image.digest, "synthetic_fixture", None)
    bench.restart()
    assert reason(bench, {LOCK: json.dumps(NPM, indent=1)}) == "dependency_mismatch"
    assert reason(bench, {"app/calc.py": FIXED}, "request-2") is None


def test_a_command_with_another_harness_than_the_image_refuses(bench: Bench) -> None:
    bench.harness = "node-test"
    bench.restart()
    assert reason(bench, {"app/calc.py": FIXED}) == "image_contract_mismatch"
