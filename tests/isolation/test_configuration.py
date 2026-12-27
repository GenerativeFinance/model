"""Machine configurations as text. No path here exists, and nothing is started."""

from __future__ import annotations

import copy
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from gefi_model.runner.configuration import review_configuration

Json = dict[str, Any]
ROOT = Path(__file__).resolve().parents[2]
K, D = "0123456789abcdef" * 4, "fedcba9876543210" * 4
RUN = "/srv/runner/runs/run-1"
GOOD: Json = {
    "product": "synthetic-vm",
    "product_version": "1.2.3",
    "architecture": "arm64",
    "kernel": {"path": "/srv/runner/boot/kernel", "sha256": K},
    "kernel_arguments": ["root=/dev/vda", "ro"],
    "initial_ramdisk": None,
    "root_disk": {"path": "/srv/runner/boot/disk", "sha256": D, "read_only": True},
    "shared_folders": [
        {"name": "image", "path": "/srv/runner/images/one", "read_only": True},
        {"name": "work", "path": f"{RUN}/work", "read_only": True},
        {"name": "in", "path": f"{RUN}/in", "read_only": True},
    ],
    "network_devices": [],
    "port_forwards": [],
    "host_sockets": [],
    "devices": [],
    "vsock": "absent",
    "one_machine_per_run": True,
    "saved_state": False,
    "memory_mb": 1024,
    "processors": 2,
    "scratch_mb": 512,
    "stop_after_seconds": 600,
}


def found(body: object) -> list[tuple[str, str]]:
    contract, findings = review_configuration(json.dumps(body).encode())
    assert (contract is None) == bool(findings)
    return [(item.code, item.place) for item in findings]


def changed(path: str, value: object) -> Json:
    body = copy.deepcopy(GOOD)
    *above, last = path.split(".")
    place: Any = body
    for name in above:
        place = place[int(name) if name.isdigit() else name]
    place[last] = value
    return body


def test_a_closed_configuration_becomes_the_contract_it_keeps() -> None:
    contract, findings = review_configuration(json.dumps(GOOD).encode())
    assert findings == ()
    assert contract is not None
    assert (contract.kernel_digest, contract.root_disk_digest, contract.initial_ramdisk_digest) == (K, D, None)
    assert contract.kernel_arguments == ("root=/dev/vda", "ro")
    assert (contract.memory_mb, contract.processors, contract.scratch_mb) == (1024, 2, 512)
    other, _ = review_configuration(
        json.dumps(changed("initial_ramdisk", {"path": "/srv/runner/boot/ramdisk", "sha256": K})).encode()
    )
    assert other is not None
    assert other.initial_ramdisk_digest == K
    assert other.digest() != contract.digest()


@pytest.mark.parametrize(
    ("path", "value", "code"),
    [
        ("shared_folders.1.read_only", False, "shared_folder_writable"),
        ("shared_folders.1.read_only", "yes", "shared_folder_writable"),
        ("shared_folders.1.read_only", 1, "shared_folder_writable"),
        ("shared_folders.0.name", "home", "shared_folder_forbidden"),
        ("shared_folders.0.path", "/", "shared_folder_forbidden"),
        ("shared_folders.0.path", "/home/person", "shared_folder_forbidden"),
        ("shared_folders.0.path", RUN, "shared_folder_forbidden"),
        ("shared_folders.0.path", f"{RUN}/work", "shared_folder_forbidden"),
        ("shared_folders.0.path", f"{RUN}/work/../../x", "path_unclear"),
        ("shared_folders.0.path", "~/images/one/two", "path_unclear"),
        ("shared_folders.0.path", "/srv/$HOME/images/one", "path_unclear"),
        ("shared_folders.0.path", "/srv//images/one/two", "path_unclear"),
        ("shared_folders.0.path", "//srv/images/one/two", "path_unclear"),
        ("shared_folders.0.path", "/srv/images/one/two/", "path_unclear"),
        ("shared_folders.0.path", "/srv/images/one\n/two", "path_unclear"),
        ("shared_folders.0.path", "srv/images/one/two", "path_unclear"),
        ("shared_folders.0.path", None, "path_unclear"),
        ("shared_folders.0.cache", "always", "field_unknown"),
        ("shared_folders", GOOD["shared_folders"][:2], "value_malformed"),
        ("shared_folders", [*GOOD["shared_folders"], GOOD["shared_folders"][0]], "value_malformed"),
        ("shared_folders", {}, "value_malformed"),
        ("shared_folders", ["/srv"], "value_malformed"),
        ("network_devices", [{"mode": "nat"}], "network_device_present"),
        ("network_devices", [{"mode": "none"}], "network_device_present"),
        ("network_devices", None, "network_device_present"),
        ("network_devices", 0, "network_device_present"),
        ("port_forwards", ["8080:80"], "network_device_present"),
        ("host_sockets", ["/run/agent.sock"], "host_socket_shared"),
        ("devices", ["clipboard"], "device_present"),
        ("vsock", "open", "control_channel_open"),
        ("vsock", ["absent"], "control_channel_open"),
        ("one_machine_per_run", False, "machine_reused"),
        ("one_machine_per_run", 1, "machine_reused"),
        ("saved_state", "/srv/state", "machine_reused"),
        ("saved_state", 0, "machine_reused"),
        ("memory_mb", None, "limit_missing"),
        ("memory_mb", 0, "limit_missing"),
        ("memory_mb", True, "limit_out_of_range"),
        ("memory_mb", "1024", "limit_out_of_range"),
        ("memory_mb", 64, "limit_out_of_range"),
        ("memory_mb", 10**6, "limit_out_of_range"),
        ("processors", 0, "limit_missing"),
        ("processors", 65, "limit_out_of_range"),
        ("scratch_mb", -1, "limit_out_of_range"),
        ("stop_after_seconds", None, "limit_missing"),
        ("kernel", "latest", "image_unpinned"),
        ("kernel.sha256", "latest", "image_unpinned"),
        ("kernel.sha256", "0" * 64, "image_unpinned"),
        ("kernel.sha256", K + "\n", "image_unpinned"),
        ("kernel.path", "kernel", "path_unclear"),
        ("kernel.url", "https://example.invalid", "field_unknown"),
        ("kernel_arguments", "ro", "value_malformed"),
        ("kernel_arguments", [1], "value_malformed"),
        ("kernel_arguments", [""], "value_malformed"),
        ("initial_ramdisk", {"path": "/srv/runner/boot/ramdisk"}, "image_unpinned"),
        ("root_disk", None, "image_unpinned"),
        ("root_disk.sha256", None, "image_unpinned"),
        ("root_disk.read_only", False, "root_disk_writable"),
        ("architecture", "riscv", "value_malformed"),
        ("product", "", "value_malformed"),
        ("rosetta", True, "field_unknown"),
    ],
)
def test_every_open_door_is_named(path: str, value: object, code: str) -> None:
    findings = found(changed(path, value))
    assert code in [item[0] for item in findings], findings
    assert any(place.startswith(path.split(".")[0]) for _, place in findings)


@pytest.mark.parametrize("name", GOOD)
def test_a_field_that_is_left_out_is_no_default(name: str) -> None:
    body = {key: value for key, value in GOOD.items() if key != name}
    assert ("field_missing", name) in found(body)


@pytest.mark.parametrize("path", ["kernel.path", "root_disk.read_only", "shared_folders.2.path"])
def test_a_field_inside_that_is_left_out_is_no_default(path: str) -> None:
    body = changed(path, None)
    above, _, last = path.rpartition(".")
    place: Any = body
    for name in above.split("."):
        place = place[int(name) if name.isdigit() else name]
    del place[last]
    assert ("field_missing", path) in found(body)


def test_all_faults_are_reported_at_once() -> None:
    body = changed("memory_mb", 0) | {"network_devices": [1], "more": 1}
    assert found(body) == [
        ("field_unknown", "more"), ("limit_missing", "memory_mb"), ("network_device_present", "network_devices"),
    ]  # fmt: skip


@pytest.mark.parametrize("raw", [b"", b"[]", b"1", b"\xff", b'{"a": 1, "a": 2}', b'{"memory_mb": 1.5}'])
def test_text_that_is_no_configuration(raw: bytes) -> None:
    contract, findings = review_configuration(raw)
    assert contract is None
    assert [item.code for item in findings] == ["configuration_unreadable"]


def template() -> str:
    text = (ROOT / "policy/vm-qualification.md").read_text("utf-8")
    block = re.search(r"```json\n(.*?)```", text, re.DOTALL)
    assert block is not None
    return block[1]


def test_the_template_of_the_checklist_is_refused_until_it_is_filled_in(tmp_path: Path) -> None:
    body = json.loads(template())
    assert body.keys() == GOOD.keys()
    assert {code for code, _ in found(body)} == {"image_unpinned", "limit_missing"}
    for name in ("memory_mb", "processors", "scratch_mb", "stop_after_seconds"):
        assert body[name] is None, "a limit is a decision of the operator"
    body |= {name: GOOD[name] for name in ("memory_mb", "processors", "scratch_mb", "stop_after_seconds")}
    body["kernel"]["sha256"], body["root_disk"]["sha256"] = K, D
    assert found(body) == []

    place = tmp_path / "machine.json"
    for text, status, said in ((template(), 1, "limit_missing: memory_mb"), (json.dumps(body), 0, "machine_digest: ")):
        place.write_text(text)
        argv = [sys.executable, "-m", "gefi_model", "machine-review", str(place)]
        done = subprocess.run(argv, capture_output=True, text=True, check=False)
        assert (done.returncode, said in done.stdout) == (status, True), done.stderr
