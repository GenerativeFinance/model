"""Checks what a launcher is about to configure, before any machine or host is touched.

The form is neutral, because no product was chosen: an adapter for a product translates its own configuration into this
one and leaves nothing out. A field that it does not know belongs in the result under its own name, where it is refused.
The review reads text only. Nothing in it says that a product obeys the configuration; `Launcher.create` looks at that.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from pydantic import ValidationError

from gefi_model.canonical import strict_loads
from gefi_model.errors import ContractError
from gefi_model.policy.common import SHA256
from gefi_model.runner.machine import MachineContract

SHARES = ("image", "in", "work")
_CLOSED = {
    "network_devices": "network_device_present",
    "host_sockets": "host_socket_shared",
    "devices": "device_present",
    "port_forwards": "network_device_present",
}
_LIMITS = {
    "memory_mb": (128, 65_536),
    "processors": (1, 64),
    "scratch_mb": (1, 65_536),
    "stop_after_seconds": (1, 86_400),
}
_TOP = {
    "product", "product_version", "architecture", "kernel", "kernel_arguments", "initial_ramdisk", "root_disk",
    "shared_folders", "vsock", "one_machine_per_run", "saved_state", *_CLOSED, *_LIMITS,
}  # fmt: skip


@dataclass(frozen=True, order=True)
class MachineFinding:
    code: str
    place: str


def review_configuration(raw: bytes) -> tuple[MachineContract | None, tuple[MachineFinding, ...]]:
    """The contract that this configuration keeps, or every reason why it keeps none."""
    try:
        body = strict_loads(raw)
    except ContractError:
        return None, (MachineFinding("configuration_unreadable", "$"),)
    if not isinstance(body, dict):
        return None, (MachineFinding("configuration_unreadable", "$"),)
    findings = sorted({MachineFinding(code, place) for code, place in _review(body)})
    if findings:
        return None, tuple(findings)
    try:
        return _contract(body), ()
    except ValidationError as error:
        places = {".".join(map(str, item["loc"])) or "$" for item in error.errors()}
        return None, tuple(MachineFinding("value_malformed", place) for place in sorted(places))


def _review(body: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    yield from _fields(body, _TOP, "")
    for name, code in _CLOSED.items():
        if body.get(name, []) != []:
            yield code, name
    for name, (low, high) in _LIMITS.items():
        value = body.get(name)
        if value is None or value == 0:
            yield "limit_missing", name  # Zero and null mean "no limit" in several products.
        elif type(value) is not int or not low <= value <= high:
            yield "limit_out_of_range", name
    if body.get("one_machine_per_run") is not True:
        yield "machine_reused", "one_machine_per_run"
    if body.get("saved_state", False) is not False:
        yield "machine_reused", "saved_state"
    if body.get("vsock") not in ("absent", "control_only"):
        yield "control_channel_open", "vsock"
    arguments = body.get("kernel_arguments")
    if not isinstance(arguments, list) or not all(isinstance(item, str) for item in arguments):
        yield "value_malformed", "kernel_arguments"
    yield from _file(body.get("kernel"), "kernel", {"path", "sha256"})
    if body.get("initial_ramdisk") is not None:
        yield from _file(body["initial_ramdisk"], "initial_ramdisk", {"path", "sha256"})
    disk = body.get("root_disk")
    yield from _file(disk, "root_disk", {"path", "sha256", "read_only"})
    if isinstance(disk, dict) and disk.get("read_only") is not True:
        yield "root_disk_writable", "root_disk"
    yield from _shares(body.get("shared_folders"))


def _fields(value: Mapping[str, Any], names: set[str], place: str) -> Iterator[tuple[str, str]]:
    yield from (("field_unknown", f"{place}{name}"[:200]) for name in value.keys() - names)
    yield from (("field_missing", f"{place}{name}") for name in names - value.keys())


def _file(value: object, place: str, names: set[str]) -> Iterator[tuple[str, str]]:
    if not isinstance(value, dict):
        yield "image_unpinned", place
        return
    yield from _fields(value, names, f"{place}.")
    held = value.get("sha256")
    if not isinstance(held, str) or not SHA256.fullmatch(held) or len(set(held)) == 1:
        yield "image_unpinned", place  # One repeated digit is a placeholder and no digest.
    if not _absolute(value.get("path")):
        yield "path_unclear", place


def _shares(value: object) -> Iterator[tuple[str, str]]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        yield "value_malformed", "shared_folders"
        return
    paths: list[PurePosixPath] = []
    for number, item in enumerate(value):
        place = f"shared_folders.{number}"
        yield from _fields(item, {"name", "path", "read_only"}, f"{place}.")
        if item.get("read_only") is not True:
            yield "shared_folder_writable", place
        if item.get("name") not in SHARES:
            yield "shared_folder_forbidden", place
        if _absolute(item.get("path")):
            paths.append(PurePosixPath(item["path"]))
            if len(paths[-1].parts) < 4:  # `/`, a home folder, or a folder of the system
                yield "shared_folder_forbidden", place
        else:
            yield "path_unclear", place
    names = [item.get("name") for item in value]
    if any(names.count(name) != 1 for name in SHARES):
        yield "value_malformed", "shared_folders"
    if any(a.is_relative_to(b) for i, a in enumerate(paths) for j, b in enumerate(paths) if i != j):
        yield "shared_folder_forbidden", "shared_folders"


def _absolute(value: object) -> bool:
    """One spelling only: no `..`, `.`, doubled slash, variable or `~`, so the text says which file is meant."""
    return (
        isinstance(value, str)
        and value.startswith("/")
        and not value.startswith("//")
        and str(PurePosixPath(value)) == value
        and ".." not in PurePosixPath(value).parts
        and value.isprintable()
        and not set(value) & set("$~*?%")
    )


def _contract(body: Mapping[str, Any]) -> MachineContract:
    ramdisk = body["initial_ramdisk"]
    values = {name: body[name] for name in MachineContract.model_fields if name in body}
    return MachineContract.model_validate(
        values
        | {
            "contract": MachineContract.CONTRACT,
            "kernel_digest": body["kernel"]["sha256"],
            "kernel_arguments": tuple(body["kernel_arguments"]),
            "initial_ramdisk_digest": None if ramdisk is None else ramdisk["sha256"],
            "root_disk_digest": body["root_disk"]["sha256"],
            "root_disk_read_only": True,
            "network_devices": 0,
            "shared_folders": tuple({"name": item["name"], "read_only": True} for item in body["shared_folders"]),
        }
    )
