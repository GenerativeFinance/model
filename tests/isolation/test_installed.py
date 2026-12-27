"""The packages that an unpacked image holds. Every name and file here is invented."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gefi_model.canonical import sha256_hex
from gefi_model.runner.dependencies import LockedPackage
from gefi_model.runner.installed import differences

SUM = "sha256:" + "a" * 64
WANTED = (
    LockedPackage(ecosystem="pypi", package="some-name@1.0", integrity=SUM),
    LockedPackage(ecosystem="npm", package="@s/alpha@1.0.0", integrity=SUM),
    LockedPackage(ecosystem="npm", package="plain@2.0.0", integrity=SUM),
    LockedPackage(ecosystem="cargo", package="syn@2.0.1", integrity=SUM),
)


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


CRATE = {"Cargo.toml": '[package]\nname = "syn"\nversion = "2.0.1"\n', "src/lib.rs": "pub fn x() {}\n"}


def vendored(files: dict[str, str], **listed: str) -> dict[str, str]:
    sums = {name: sha256_hex(text.encode()) for name, text in CRATE.items()}
    body = {"files": sums, "package": "a" * 64} | listed
    return {f"vendor/syn/{name}": text for name, text in files.items()} | {
        "vendor/syn/.cargo-checksum.json": json.dumps(body)
    }


@pytest.fixture
def root(tmp_path: Path) -> Path:
    write(
        tmp_path,
        {
            "lib/site-packages/Some_Name-1.0.dist-info/METADATA": "Name: Some_Name\nVersion: 1.0\n\nText\n",
            "app/node_modules/@s/alpha/package.json": '{"name": "@s/alpha", "version": "1.0.0"}',
            "app/node_modules/@s/alpha/dist/package.json": '{"type": "module"}',
            "app/node_modules/.pnpm/plain@2/node_modules/plain/package.json": '{"name": "plain", "version": "2.0.0"}',
            "app/node_modules/.modules.yaml": "x",
            "usr/share/METADATA": "Name: nothing",
        }
        | vendored(CRATE),
    )
    return tmp_path


def test_an_image_that_holds_what_the_contract_names(root: Path) -> None:
    assert differences(root, WANTED) == ()
    assert differences(root, WANTED[1:]) == ("pypi some-name@1.0 is not in the contract",)
    more = LockedPackage(ecosystem="npm", package="absent@1.0.0", integrity=SUM)
    assert differences(root, (*WANTED, more)) == ("npm absent@1.0.0 is not in the image",)


@pytest.mark.parametrize(
    ("files", "said"),
    [
        (
            {"app/node_modules/more/package.json": '{"name": "more", "version": "1"}'},
            "npm more@1 is not in the contract",
        ),
        ({"app/node_modules/more/index.js": ""}, "npm more cannot be read"),
        ({"app/node_modules/more/package.json": '{"name": "more"}'}, "npm more cannot be read"),
        ({"app/node_modules/more/package.json": "[]"}, "npm more cannot be read"),
        ({"x/more-1.dist-info/RECORD": ""}, "pypi more-1.dist-info cannot be read"),
        ({"x/more-1.dist-info/METADATA": "Name: more\n"}, "pypi more-1.dist-info cannot be read"),
        ({"x/more-1.egg-info/PKG-INFO": "Name: more\n"}, "pypi more-1.egg-info cannot be read"),
        ({"x/more-1.egg-info": ""}, "pypi more-1.egg-info cannot be read"),
        ({"x/more.egg-link": ""}, "pypi more.egg-link cannot be read"),
        ({"vendor/syn/src/lib.rs": "pub fn y() {}\n"}, "cargo syn cannot be read"),
        ({"vendor/syn/build.rs": "fn main() {}\n"}, "cargo syn cannot be read"),
        ({"vendor/syn/.cargo-checksum.json": "{}"}, "cargo syn cannot be read"),
        (vendored(CRATE, package="b" * 64), "cargo syn@2.0.1 has other bytes"),
        (vendored(CRATE, package=None), "cargo syn@2.0.1 has other bytes"),  # type: ignore[arg-type]
    ],
)
def test_what_the_contract_does_not_say_is_named(root: Path, files: dict[str, str], said: str) -> None:
    write(root, files)
    assert said in differences(root, WANTED)


def test_a_crate_that_lacks_a_file(root: Path) -> None:
    (root / "vendor/syn/src/lib.rs").unlink()
    assert "cargo syn cannot be read" in differences(root, WANTED)
