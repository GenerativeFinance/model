"""Guest images: a folder tree with one digest, what a reviewer accepted about it, and the list that may run."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, ClassVar, Literal, Self

from pydantic import Field, model_validator

from gefi_model.canonical import digest, sha256_hex
from gefi_model.contracts import Contract
from gefi_model.contracts.common import Digest, Identifier, RepoPath
from gefi_model.policy.common import SHA256, Denied, exact_keys, matching
from gefi_model.policy.grants import parse_as
from gefi_model.profiles.operations.release import PackageId
from gefi_model.runner.dependencies import LockedPackage, sbom_packages
from gefi_model.runner.installed import differences

MOUNT_POINTS = ("dev", "in", "out", "tmp", "work")
Status = Literal["approved", "synthetic_fixture"]
Harness = Literal["python-unittest", "python-pytest", "node-test", "rust-libtest"]
_MACHINES = {"x86_64": "linux/amd64", "aarch64": "linux/arm64", "arm64": "linux/arm64"}


def host_platform() -> str | None:
    """The guest platform that this machine can run without translating instructions."""
    return _MACHINES.get(platform.machine())


class ImageContract(Contract):
    """What a reviewer accepted: these bytes, from this base and these packages, for this platform and harness."""

    CONTRACT: ClassVar[str] = "gefi.model.image-contract.v1"
    contract: Literal["gefi.model.image-contract.v1"] = "gefi.model.image-contract.v1"

    image_id: Identifier
    image_digest: Digest = Field(description="Digest of the unpacked tree, as `tree_digest` computes it.")
    status: Status
    platform: Literal["linux/amd64", "linux/arm64"]
    base: Annotated[str, Field(max_length=300, pattern=r"^[^\s@]+@sha256:[0-9a-f]{64}$(?!\n)")] = Field(
        description="What it was built from, named by digest. A tag is not accepted."
    )
    harness: Harness
    packages: Annotated[tuple[LockedPackage, ...], Field(max_length=5000)]
    omitted: Annotated[tuple[PackageId, ...], Field(max_length=5000)] = Field(
        description="Locked packages that the image leaves out on purpose, for example for another platform."
    )
    locks: Annotated[tuple[RepoPath, ...], Field(max_length=16)] = Field(
        description="Lock files whose packages the image holds. A run compares them again."
    )
    install_scripts: Literal["disabled"] = Field(description="The builder ran no code of a package while installing.")
    sbom_digest: Digest
    built_by: Identifier
    reviewed_by: Identifier | None

    @model_validator(mode="after")
    def _independent(self) -> Self:
        if (self.status == "approved") != (self.reviewed_by is not None):
            raise ValueError("an approved image names its reviewer, and a fixture has none")
        if self.reviewed_by is not None and self.reviewed_by.casefold() == self.built_by.casefold():
            raise ValueError("the builder cannot review the image")
        names = [(item.ecosystem, item.package) for item in self.packages]
        if len(set(names)) != len(names):
            raise ValueError("a package is listed twice")
        if self.packages and not self.locks:
            raise ValueError("packages need a lock file that names them")
        return self

    def matches_sbom(self, raw: bytes) -> bool:
        """The component list is the reviewed one and names exactly the packages of this contract."""
        listed = {(item.ecosystem, item.package) for item in self.packages}
        return sha256_hex(raw) == self.sbom_digest and sbom_packages(raw) == listed


def tree_digest(root: Path) -> str:
    """Covers every name, kind, executable bit, link target and byte. Refuses devices, sockets and pipes."""
    entries: list[list[str]] = []
    for folder, folders, files in os.walk(root):
        for name in sorted([*folders, *files]):
            path = Path(folder, name)
            mode, relative = path.lstat().st_mode, path.relative_to(root).as_posix()
            if stat.S_ISLNK(mode):
                entries.append([relative, "link", os.readlink(path)])
            elif stat.S_ISDIR(mode):
                entries.append([relative, "folder", ""])
            elif stat.S_ISREG(mode):
                kind = "program" if mode & 0o111 else "file"
                with path.open("rb") as handle:
                    entries.append([relative, kind, hashlib.file_digest(handle, "sha256").hexdigest()])
            else:
                raise Denied("image_not_approved")
    return digest({"contract": "gefi.model.image-tree.v1", "entries": sorted(entries)})


def fingerprint(root: Path) -> str:
    """Changes when anything below `root` is written, replaced or renamed, even if it is put back afterwards.

    The system sets the change time of an entry, and only somebody who can set the clock or write the disk directly
    can choose it. Cheap, because nothing is read.
    """
    entries: list[list[int | str]] = []
    for folder, folders, files in os.walk(root):
        for path in (Path(folder), *(Path(folder, name) for name in (*folders, *files))):
            held = path.lstat()
            entries.append([str(path), held.st_dev, held.st_ino, held.st_mode, held.st_size, held.st_ctime_ns])
    return digest(sorted(entries, key=lambda entry: str(entry[0])))


@dataclass(frozen=True)
class Image:
    digest: str
    status: Status
    reviewed_by: str | None
    contract: ImageContract | None = None


class ImageRegistry:
    """`path_of` tells where each image lies on this host. The digest, not the place, is what is approved."""

    def __init__(self, images: Mapping[str, Image], path_of: Mapping[str, Path]) -> None:
        for image in images.values():
            matching(image.digest, SHA256)
            if (image.status == "approved") != (image.reviewed_by is not None):
                raise Denied("image_not_approved")
            if (held := image.contract) is not None and (held.image_digest, held.status, held.reviewed_by) != (
                image.digest,
                image.status,
                image.reviewed_by,
            ):
                raise Denied("image_contract_mismatch")
        self._images, self._paths = dict(images), dict(path_of)

    @classmethod
    def load(cls, policy: Path, path_of: Mapping[str, Path]) -> ImageRegistry:
        body = exact_keys(json.loads(policy.read_text("utf-8")), ("contract", "images"), "image_not_approved")
        if body["contract"] != "gefi.model.images.v1":
            raise Denied("image_not_approved")
        images = {}
        for name, entry in body["images"].items():
            exact_keys(entry, ("digest", "status", "reviewed_by", "contract"), "image_not_approved")
            contract = parse_as(ImageContract, entry["contract"], "image_contract_mismatch")
            images[name] = Image(entry["digest"], entry["status"], entry["reviewed_by"], contract)
        return cls(images, path_of)

    def get(self, name: str) -> Image | None:
        return self._images.get(name)

    def place(self, name: str) -> Path:
        path = self._paths.get(name)
        if path is None or not path.is_dir():
            raise Denied("image_not_approved")
        return path

    def verified(self, name: str) -> Path:
        """Hash the image as it is on disk now. Only a listed digest passes, and a reviewed one needs its contract."""
        image, path = self._images.get(name), self._paths.get(name)
        if image is None or path is None:
            raise Denied("image_not_approved")
        if image.contract is None:
            if image.status == "approved":
                raise Denied("image_contract_mismatch")
        elif image.contract.platform != host_platform():
            raise Denied("image_contract_mismatch")
        if not path.is_dir() or tree_digest(path) != image.digest:
            raise Denied("image_not_approved")
        if image.contract is not None and differences(path, image.contract.packages):
            raise Denied("image_contract_mismatch")
        return path
