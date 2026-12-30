"""An archive that the connector's TypeScript code signed, read by Python code that shares nothing with it.

The fixture was made once with a synthetic key whose private half was thrown away. integration: mock
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from gefi_model.canonical import canonical_bytes, digest, sha256_hex
from gefi_model.policy import archive
from gefi_model.policy.signing import OpenSsl

from .test_signing import _usable

FIXTURE = Path(__file__).with_name("fixtures") / "audit-archive"
ABOUT = json.loads((FIXTURE / "about.json").read_text("utf-8"))
KEYS = {ABOUT["key_id"]: bytes.fromhex(ABOUT["public_key"])}
EVENTS = "chain-demo-gefi.jsonl"
pytestmark = pytest.mark.skipif(not _usable(), reason="needs OpenSSL 3 at /usr/bin/openssl")


def check(folder: Path, keys: dict[str, bytes] = KEYS, noted: str = ABOUT["noted"]) -> list[str]:
    return [f"{item.kind} {item.about}" for item in archive.check_archive(folder, keys, noted, OpenSsl())]


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return Path(shutil.copytree(FIXTURE / "archive", tmp_path / "archive"))


def test_whole(folder: Path) -> None:
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    assert check(folder) == []
    assert before == {path.name: path.read_bytes() for path in folder.iterdir()}


def _swap(path: Path, old: bytes, new: bytes) -> None:
    raw = path.read_bytes()
    assert old in raw
    path.write_bytes(raw.replace(old, new, 1))


def _link(folder: Path) -> None:
    (folder / EVENTS).rename(folder.parent / "elsewhere")
    (folder / EVENTS).symlink_to(folder.parent / "elsewhere")


@pytest.mark.parametrize(
    ("damage", "expected"),
    [
        (lambda f: _swap(f / EVENTS, b"demo-gefi-agent", b"demo-gefi-agenT"), [f"file {EVENTS}"]),
        (lambda f: (f / EVENTS).write_bytes((f / EVENTS).read_bytes()[:-200]), [f"file {EVENTS}"]),
        (lambda f: (f / "checkpoints.jsonl").unlink(), ["file checkpoints.jsonl"]),
        (lambda f: (f / "more.txt").write_text("x"), ["file more.txt"]),
        (_link, [f"file {EVENTS}"]),
        (lambda f: (f / "manifest.json").unlink(), ["manifest manifest.json"]),
        (lambda f: _swap(f / "manifest.json", b':"mock"', b':"sandbox"'), ["manifest manifest.json"]),
        (lambda f: (f / "manifest.json").write_text('{"body":1}'), ["manifest manifest.json"]),
        (lambda f: (f / "manifest.json").write_text("[" * 100000), ["manifest manifest.json"]),
    ],
)  # fmt: skip
def test_damage(folder: Path, damage: Callable[[Path], object], expected: list[str]) -> None:
    damage(folder)
    assert check(folder) == expected


def test_key_and_noted_digest(folder: Path) -> None:
    assert check(folder, {}) == ["manifest manifest.json"]
    assert check(folder, {ABOUT["key_id"]: bytes(range(32))}) == ["manifest manifest.json"]
    assert check(folder, {ABOUT["key_id"]: bytes(32)}) == ["manifest manifest.json"]  # Not usable as a key.
    assert check(folder, noted="0" * 64) == ["manifest not the one that was noted"]


def test_command(folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    arguments = [str(folder), ABOUT["key_id"], ABOUT["public_key"], ABOUT["noted"]]
    assert archive.main(arguments) == 0
    assert json.loads(capsys.readouterr().out) == {"state": "passed", "problems": []}
    (folder / EVENTS).unlink()
    assert archive.main(arguments) == 1
    assert json.loads(capsys.readouterr().out) == {"state": "failed", "problems": [{"kind": "file", "about": EVENTS}]}
    assert archive.main(arguments[:3]) == 2


class _Accepts(OpenSsl):
    """Stands for a host whose key somebody else has: every signature is good. Only the contents still speak."""

    def __init__(self) -> None:
        """The real one refuses a program that accepts everything, so this one does not start any."""

    def verify(self, public: bytes, message: bytes, signature: bytes) -> bool:
        return True


def test_a_host_that_signs_again_is_caught_by_its_checkpoints(folder: Path) -> None:
    lines = [json.loads(line) for line in (folder / EVENTS).read_text("utf-8").splitlines()]

    def refit(events: list[dict[str, object]]) -> list[str]:
        raw = b"".join(canonical_bytes(event) + b"\n" for event in events)
        (folder / EVENTS).write_bytes(raw)
        manifest = json.loads((FIXTURE / "archive" / "manifest.json").read_text("utf-8"))
        body = manifest["body"]
        chain = next(item for item in body["chains"] if item["chain"] == "demo-gefi")
        chain.update(events=len(events), head=digest(events[-1]))
        file = next(item for item in body["files"] if item["name"] == EVENTS)
        file.update(sha256=sha256_hex(raw), bytes=len(raw))
        (folder / "manifest.json").write_bytes(canonical_bytes(manifest))
        found = archive.check_archive(folder, KEYS, digest(body), _Accepts())
        return [f"{item.kind} {item.about}" for item in found]

    assert refit(lines) == []
    assert refit(lines[:2]) == ["cut demo-gefi"]
    assert refit([lines[0], *lines[2:]]) == ["chain demo-gefi"]
    anew: list[dict[str, object]] = []
    for event in lines:
        anew.append({**event, "previous": digest(anew[-1]) if anew else None, "actor": "somebody"})
    assert refit(anew) == ["rewritten demo-gefi"]


def test_a_count_begins_at_zero_and_a_place_in_a_chain_at_one() -> None:
    head = {"chain": "demo", "seq": 1, "digest": "a" * 64}
    assert archive._heads([head]) == {"demo": (1, "a" * 64)}
    assert archive._count(0) == 0
    for value in (-1, True, 1.0, "1", None):
        with pytest.raises(archive._Bad):
            archive._count(value)
    with pytest.raises(archive._Bad):
        archive._heads([{**head, "seq": 0}])


def test_a_chain_without_events_is_not_listed(folder: Path) -> None:
    manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    manifest["body"]["chains"][0]["events"] = 0
    (folder / "manifest.json").write_bytes(canonical_bytes(manifest))
    found = archive.check_archive(folder, KEYS, digest(manifest["body"]), _Accepts())
    assert [f"{item.kind} {item.about}" for item in found] == ["manifest manifest.json"]


def test_conflicting_signed_checkpoints_cannot_replace_the_first_head() -> None:
    host = archive._Host(KEYS, _Accepts())
    lines = (FIXTURE / "archive" / "checkpoints.jsonl").read_bytes().splitlines()
    first = json.loads(lines[0])
    head = first["body"]["heads"][0]
    later = {
        **first["body"],
        "previous": digest(first["body"]),
        "seq": 2,
        "heads": [{**head, "digest": "0" * 64}],
    }
    raw = b"\n".join((lines[0], canonical_bytes({**first, "body": later}))) + b"\n"
    with pytest.raises(archive._Bad):
        archive._points(raw, host)


def test_same_checkpoint_head_can_be_confirmed() -> None:
    signed: dict[str, dict[int, str]] = {}
    head = {"demo": (1, "a" * 64)}
    archive._remember(signed, head)
    archive._remember(signed, head)
    assert signed == {"demo": {1: "a" * 64}}
