"""Lock files against the packages of an image. All text, no network. Package names and digests are invented."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from gefi_model.runner.dependencies import MAX_LOCK, LockedPackage, check_locks, read_lock, sbom_packages

ROOT = Path(__file__).resolve().parents[2]
A, B = "sha256:" + "a" * 64, "sha256:" + "b" * 64
ONE, TWO = "sha512-" + "A" * 86 + "==", "sha512-" + "B" * 86 + "=="

UV = f"""
version = 1
[[package]]
name = "demo"
version = "0.1.0"
source = {{ editable = "." }}
[[package]]
name = "alpha"
version = "1.0"
source = {{ registry = "https://pypi.org/simple" }}
sdist = {{ url = "https://files.pythonhosted.org/alpha.tar.gz", hash = "{B}" }}
wheels = [{{ url = "https://files.pythonhosted.org/alpha.whl", hash = "{A}" }}]
"""
NPM: dict[str, Any] = {
    "lockfileVersion": 3,
    "packages": {
        "": {"name": "demo"},
        "node_modules/@s/alpha": {
            "version": "1.0.0", "resolved": "https://registry.npmjs.org/@s/alpha/-/alpha-1.0.0.tgz", "integrity": ONE,
        },
        "node_modules/x/node_modules/other-os": {
            "version": "2.0.0", "resolved": "https://registry.npmjs.org/other-os/-/other-os-2.0.0.tgz",
            "integrity": TWO, "optional": True,
        },
    },
}  # fmt: skip
PNPM = f"""lockfileVersion: '9.0'

importers:

  packages/web:
    dependencies:
      '@s/alpha':
        specifier: ^1.0.0
        version: 1.0.0(peer@1.0.0)
      shared:
        specifier: workspace:*
        version: link:../shared

packages:

  '@s/alpha@1.0.0':
    resolution: {{integrity: {ONE}}}
    engines: {{node: '>=18'}}

  other-os@2.0.0:
    resolution: {{integrity: {TWO}}}
    os: [darwin]

snapshots:

  '@s/alpha@1.0.0(peer@1.0.0)':
    dependencies:
      peer: 1.0.0

  other-os@2.0.0:
    optional: true
"""
ALPHA = LockedPackage(ecosystem="npm", package="@s/alpha@1.0.0", integrity=ONE)
WHEEL = LockedPackage(ecosystem="pypi", package="alpha@1.0", integrity=A)


def codes(locks: dict[str, bytes], *image: LockedPackage, omitted: tuple[str, ...] = ()) -> list[str]:
    return [item.code for item in check_locks(locks, image, omitted)]


def npm(**changes: Any) -> dict[str, bytes]:
    body = json.loads(json.dumps(NPM))
    entry = body["packages"]["node_modules/@s/alpha"]
    entry.update(changes)
    body["packages"]["node_modules/@s/alpha"] = {k: v for k, v in entry.items() if v is not None}
    return {"package-lock.json": json.dumps(body).encode()}


def test_an_image_that_holds_every_locked_package_fits() -> None:
    assert codes({"uv.lock": UV.encode()}, WHEEL) == []
    assert codes(npm(), ALPHA) == [], "a package for another system may be absent"
    assert codes({"a/pnpm-lock.yaml": PNPM.encode()}, ALPHA) == []
    assert codes({"uv.lock": UV.encode(), **npm()}, WHEEL, ALPHA) == []


@pytest.mark.parametrize(
    ("path", "smallest"),
    [("uv.lock", 15), ("connectors/cloudflare/package-lock.json", 20)],
)
def test_the_locks_of_this_repository_can_be_read_completely(path: str, smallest: int) -> None:
    raw = (ROOT / path).read_bytes()
    packages, findings = read_lock(path, raw)
    assert findings == []
    assert len(packages) >= smallest
    held = [LockedPackage(ecosystem=p.ecosystem, package=p.package, integrity=min(p.integrities)) for p in packages]
    assert codes({path: raw}, *held) == []
    changed = held[0].model_copy(update={"integrity": B if held[0].ecosystem == "pypi" else TWO})
    assert codes({path: raw}, changed, *held[1:]) == ["integrity_differs"]
    needed = next(i for i, item in enumerate(packages) if not item.optional)
    assert codes({path: raw}, *held[:needed], *held[needed + 1 :]) == ["package_missing"]


def test_what_the_image_holds_must_be_locked_and_the_reverse() -> None:
    assert codes({"uv.lock": UV.encode()}) == ["package_missing"]
    assert codes({"uv.lock": UV.encode()}, omitted=("alpha@1.0",)) == []
    newer = WHEEL.model_copy(update={"package": "alpha@1.1"})
    assert codes({"uv.lock": UV.encode()}, newer) == ["package_missing", "package_not_locked"]
    assert codes({"uv.lock": UV.encode()}, WHEEL.model_copy(update={"integrity": "sha256:" + "c" * 64})) == [
        "integrity_differs"
    ]
    assert codes({}, WHEEL) == ["lock_missing", "package_not_locked"]
    assert codes(npm(), ALPHA, WHEEL) == ["package_not_locked"], "another ecosystem is another package"


def test_two_locks_may_not_disagree() -> None:
    other = {"b/package-lock.json": npm(integrity=TWO)["package-lock.json"]}
    found = check_locks({**npm(), **other}, [ALPHA])
    assert [item.code for item in found] == ["integrity_differs"] * 2
    assert ["locked twice" in item.detail for item in found].count(True) == 1


@pytest.mark.parametrize(
    ("old", "new", "code"),
    [
        (f', hash = "{A}"', "", "integrity_missing"),
        (A, "md5:0", "integrity_missing"),
        (
            'registry = "https://pypi.org/simple"',
            'registry = "https://pypi.example.invalid/simple"',
            "source_forbidden",
        ),
        ('registry = "https://pypi.org/simple"', 'git = "https://github.com/x/alpha?rev=main"', "source_forbidden"),
        ('registry = "https://pypi.org/simple"', 'path = "../alpha"', "source_forbidden"),
        ('registry = "https://pypi.org/simple"', 'url = "https://example.invalid/a.whl"', "source_forbidden"),
        ("https://files.pythonhosted.org/alpha.whl", "https://example.invalid/alpha.whl", "source_forbidden"),
        ('editable = "."', 'editable = "../elsewhere"', "source_forbidden"),
        (f'wheels = [{{ url = "https://files.pythonhosted.org/alpha.whl", hash = "{A}" }}]', "", "install_runs_code"),
        ("version = 1\n", "version = 2\n", "lock_unsupported"),
        ("[[package]]", "[[package", "lock_unreadable"),
        ('name = "alpha"\n', "", "lock_unreadable"),
        ('name = "alpha"\n', 'name = "alpha beta"\n', None),
    ],
)
def test_uv_lock_entries_that_cannot_be_trusted(old: str, new: str, code: str | None) -> None:
    assert old in UV
    found = codes({"uv.lock": UV.replace(old, new, 1).encode()}, WHEEL)
    assert (code in found) if code else found


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"integrity": None}, "integrity_missing"),
        ({"integrity": "sha1-AAAAAAAAAAAAAAAAAAAAAAAAAAA="}, "integrity_missing"),
        ({"integrity": f"{ONE} sha1-AAAA"}, "integrity_missing"),
        ({"resolved": None}, "source_forbidden"),
        ({"resolved": "git+ssh://git@github.com/x/alpha.git#0"}, "source_forbidden"),
        ({"resolved": "file:../alpha.tgz"}, "source_forbidden"),
        ({"resolved": "https://registry.npmjs.org.example.invalid/a.tgz"}, "source_forbidden"),
        ({"link": True}, "source_forbidden"),
        ({"hasInstallScript": True}, "install_runs_code"),
        ({"name": "another"}, "package_not_locked"),
        ({"version": "1.0.1"}, "package_not_locked"),
    ],
)
def test_npm_lock_entries_that_cannot_be_trusted(changes: dict[str, Any], code: str) -> None:
    assert code in codes(npm(**changes), ALPHA)


@pytest.mark.parametrize(
    ("old", "new", "code"),
    [
        (f"{{integrity: {ONE}}}", "{tarball: https://example.invalid/a.tgz}", "source_forbidden"),
        (f"{{integrity: {ONE}}}", f"{{integrity: {ONE}, tarball: https://example.invalid/a.tgz}}", "source_forbidden"),
        (f"{{integrity: {ONE}}}", "{type: git, repo: https://example.invalid/a, commit: abc}", "source_forbidden"),
        (f"    resolution: {{integrity: {ONE}}}\n", "", "integrity_missing"),
        (ONE, "sha1-AAAA", "integrity_missing"),
        ("    engines: {node: '>=18'}", "    requiresBuild: true", "install_runs_code"),
        ("version: link:../shared", "version: link:../../../outside", "source_forbidden"),
        ("version: link:../shared", "version: link:/outside", "source_forbidden"),
        ("version: link:../shared", "version: file:../shared", "source_forbidden"),
        ("version: link:../shared", "version: https://codeload.github.com/x/y/tar.gz/0", "source_forbidden"),
        ("'9.0'", "'6.0'", "lock_unsupported"),
        ("\npackages:", "\npackages: {}", "lock_unsupported"),
        ("\nsnapshots:", "\npackages:\nsnapshots:", "lock_unsupported"),
        ("\nsnapshots:", "\n   hidden@1.0.0:\n    resolution: {}\nsnapshots:", "lock_unsupported"),
        ("\nsnapshots:", '\n  "hidden@1.0.0": {resolution: {}}\nsnapshots:', "lock_unsupported"),
        ("\nsnapshots:", "\n---\nsnapshots:", "lock_unsupported"),
        ("\nimporters:", "\npatchedDependencies:\n  '@s/alpha@1.0.0': abc\n\nimporters:", "source_forbidden"),
        ("1.0.0(peer@1.0.0)':", "1.0.0(patch_hash=abc)(peer@1.0.0)':", "source_forbidden"),
        ("\nimporters:", "\n'patchedDependencies':\n  '@s/alpha@1.0.0': abc\n\nimporters:", "lock_unsupported"),
        ("\nimporters:", "\npnpmfileChecksum: abc\n\nimporters:", "lock_unsupported"),
    ],
)
def test_pnpm_lock_entries_that_cannot_be_trusted(old: str, new: str, code: str) -> None:
    assert old in PNPM
    assert code in codes({"pnpm-lock.yaml": PNPM.replace(old, new, 1).encode()}, ALPHA)


@pytest.mark.parametrize(
    ("path", "raw"),
    [
        ("yarn.lock", b"x"),
        ("uv.lock", b"\xff"),
        ("uv.lock", b""),
        ("package-lock.json", b"[]"),
        ("package-lock.json", b'{"lockfileVersion": 1}'),
        ("package-lock.json", b'{"lockfileVersion": 3, "packages": {"": {}}}'),
        ("package-lock.json", b'{"lockfileVersion": 3, "packages": {"node_modules/x": 1}}'),
        ("package-lock.json", b"[" * 100_000),
        ("pnpm-lock.yaml", b"lockfileVersion: '9.0'\n"),
        ("pnpm-lock.yaml", b" " * (8 * 1024 * 1024 + 1)),
    ],
)
def test_a_file_that_cannot_be_read_is_a_finding_and_not_an_empty_lock(path: str, raw: bytes) -> None:
    packages, findings = read_lock(path, raw)
    assert packages == []
    assert findings[0].code in ("lock_unsupported", "lock_unreadable")


def test_an_unknown_version_and_an_oversized_file_are_not_read() -> None:
    later = json.dumps(NPM | {"lockfileVersion": 4}).encode()
    padded = json.dumps(NPM).encode() + b" " * MAX_LOCK
    for raw in (later, padded):
        packages, findings = read_lock("package-lock.json", raw)
        assert (packages, [item.code for item in findings]) == ([], ["lock_unsupported"])


def test_component_lists() -> None:
    def listed(*purls: Any, kind: str = "CycloneDX") -> bytes:
        return json.dumps({"bomFormat": kind, "components": [{"purl": purl} for purl in purls]}).encode()

    assert sbom_packages(listed("pkg:npm/%40s/alpha@1.0.0", "pkg:pypi/alpha@1.0", "pkg:cargo/syn@2.0.1")) == {
        ("npm", "@s/alpha@1.0.0"), ("pypi", "alpha@1.0"), ("cargo", "syn@2.0.1"),
    }  # fmt: skip
    for raw in (listed("pkg:deb/x@1"), listed(None), listed(kind="SPDX"), b"{}", b"no", b"[]"):
        assert sbom_packages(raw) is None


def test_the_usual_sections_of_a_pnpm_lock_are_no_reason_to_refuse() -> None:
    more = (
        "\nsettings:\n  autoInstallPeers: true\n\noverrides:\n  peer: 1.0.0\n\ncatalogs:\n  default: {}\n\nimporters:"
    )
    assert codes({"pnpm-lock.yaml": PNPM.replace("\nimporters:", more, 1).encode()}, ALPHA) == []


CRATE = "registry+https://github.com/rust-lang/crates.io-index"
CARGO = f"""version = 4

[[package]]
name = "demo"
version = "0.1.0"
dependencies = ["syn"]

[[package]]
name = "syn"
version = "2.0.1+meta"
source = "{CRATE}"
checksum = "{"a" * 64}"
"""
SYN = LockedPackage(ecosystem="cargo", package="syn@2.0.1+meta", integrity=A)


def test_a_cargo_lock_against_an_image() -> None:
    assert codes({"x/Cargo.lock": CARGO.encode()}, SYN) == []
    assert codes({"x/Cargo.lock": CARGO.encode()}) == ["package_missing"]
    assert codes({"x/Cargo.lock": CARGO.encode()}, SYN.model_copy(update={"integrity": B})) == ["integrity_differs"]
    alone = CARGO.partition('[[package]]\nname = "syn"')[0]
    assert codes({"Cargo.lock": alone.encode()}) == [], "a workspace without any foreign package is no empty file"
    assert codes({"Cargo.lock": b"version = 4\npackage = []\n"}) == ["lock_unreadable"]


@pytest.mark.parametrize(
    ("old", "new", "code"),
    [
        ("version = 4", "version = 2", "lock_unsupported"),
        ("version = 4\n", "", "lock_unsupported"),
        ("version = 4", "version = 5", "lock_unsupported"),
        ("version = 4", "version = 4\nroot = 1", "lock_unsupported"),
        ("version = 4", "version = 4\n[metadata]\nx = 1", "lock_unsupported"),
        (CRATE, "git+https://example.invalid/syn?rev=1#abc", "source_forbidden"),
        (CRATE, "registry+https://example.invalid/index", "source_forbidden"),
        (CRATE, "sparse+https://example.invalid/", "source_forbidden"),
        (f'source = "{CRATE}"\n', "", "source_forbidden"),
        (f'checksum = "{"a" * 64}"\n', "", "integrity_missing"),
        ("a" * 64, "a" * 63, "integrity_missing"),
        ('dependencies = ["syn"]', 'replace = "syn 1.0.0"', "source_forbidden"),
        ('checksum = "', 'replace = "syn 1.0.0"\nchecksum = "', "source_forbidden"),
        ("version = 4", 'version = 4\n[[patch.unused]]\nname = "x"\nversion = "1.0.0"', "source_forbidden"),
        ("[[package]]\nname", "[[package]]\nname_", "lock_unreadable"),
    ],
)
def test_cargo_lock_entries_that_cannot_be_trusted(old: str, new: str, code: str) -> None:
    assert old in CARGO
    assert code in codes({"Cargo.lock": CARGO.replace(old, new, 1).encode()}, SYN)
