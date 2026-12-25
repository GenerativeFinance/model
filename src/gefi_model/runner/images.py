"""Guest images: a folder tree with one digest, and the list of digests that may run."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from gefi_model.canonical import digest
from gefi_model.policy.common import SHA256, Denied, exact_keys, matching

MOUNT_POINTS = ("dev", "in", "out", "tmp", "work")
Status = Literal["approved", "synthetic_fixture"]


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


@dataclass(frozen=True)
class Image:
    digest: str
    status: Status
    reviewed_by: str | None


class ImageRegistry:
    """`path_of` tells where each image lies on this host. The digest, not the place, is what is approved."""

    def __init__(self, images: Mapping[str, Image], path_of: Mapping[str, Path]) -> None:
        for image in images.values():
            matching(image.digest, SHA256)
            if (image.status == "approved") != (image.reviewed_by is not None):
                raise Denied("image_not_approved")
        self._images, self._paths = dict(images), dict(path_of)

    @classmethod
    def load(cls, policy: Path, path_of: Mapping[str, Path]) -> ImageRegistry:
        body = exact_keys(json.loads(policy.read_text("utf-8")), ("contract", "images"), "image_not_approved")
        if body["contract"] != "gefi.model.images.v1":
            raise Denied("image_not_approved")
        return cls({name: Image(**entry) for name, entry in body["images"].items()}, path_of)

    def get(self, name: str) -> Image | None:
        return self._images.get(name)

    def verified(self, name: str) -> Path:
        """Hash the image as it is on disk now. Only a listed digest passes."""
        image, path = self._images.get(name), self._paths.get(name)
        if image is None or path is None or not path.is_dir() or tree_digest(path) != image.digest:
            raise Denied("image_not_approved")
        return path
