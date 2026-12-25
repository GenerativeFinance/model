"""Turns a commit, a set of scopes and a proposal into a plain folder, and a patch into whole files.

No `git worktree add` and no checkout: a worktree writes into the original repository's administration folder, and a
checkout runs filters that the repository configures. A run gets ordinary files copied from Git objects, with no Git
data beside them.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

from gefi_model.policy.common import Denied, has_secret, path_key
from gefi_model.policy.source import Source, git

MAX_PATCH = 1024 * 1024
_REGULAR = ("100644", "100755")


def materialize(source: Source, scopes: tuple[str, ...], files: Mapping[str, bytes], target: Path, limit: int) -> None:
    """Write the base files in `scopes`, then `files` over them, into the empty folder `target`."""
    base = {item.path: (item.data, item.executable) for item in source.tree(scopes, limit)}
    merged = {**base, **{path: (data, base.get(path, (b"", False))[1]) for path, data in files.items()}}
    if sum(len(data) for data, _ in merged.values()) > limit:
        raise Denied("read_budget_exhausted")
    if len({path.casefold() for path in merged}) != len(merged):
        raise Denied("path_malformed")  # Two files would become one on a file system that folds case.
    target.mkdir(mode=0o755)
    for path, (data, executable) in merged.items():
        if has_secret(data):
            raise Denied("secret_material_detected")
        place = target / path_key(path)
        place.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(place, flags, 0o755 if executable else 0o644), "wb") as handle:
            handle.write(data)


def files_of_patch(repository: Path, base_sha: str, patch: bytes) -> dict[str, bytes]:
    """The whole new content of each file that `patch` adds or changes.

    Applies to a temporary index with a temporary object store, so the repository is only read. Git itself refuses
    paths that leave the tree or enter `.git`; the broker checks every path again.
    """
    if len(patch) > MAX_PATCH:
        raise Denied("patch_malformed")
    objects = git(repository, "rev-parse", "--path-format=absolute", "--git-path", "objects").decode().strip()
    with tempfile.TemporaryDirectory(prefix="gefi-index-") as folder:
        env = {
            "GIT_INDEX_FILE": f"{folder}/index",
            "GIT_OBJECT_DIRECTORY": folder,
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": objects,
        }
        git(repository, "read-tree", base_sha, env=env)
        git(
            repository, "apply", "--cached", "--whitespace=nowarn", "-", stdin=patch, env=env, refusal="patch_malformed"
        )
        changed = git(
            repository, "diff-index", "--cached", "--raw", "-z", "--no-renames", "--abbrev=40", base_sha, env=env
        )
        fields = changed.decode("utf-8", "surrogateescape").split("\0")[:-1]
        files = {}
        for meta, path in zip(fields[::2], fields[1::2], strict=True):
            old_mode, new_mode, _, identity, status = meta.lstrip(":").split()
            if status not in ("A", "M") or new_mode not in _REGULAR or (status == "M" and old_mode != new_mode):
                raise Denied("patch_unsupported")
            if status == "A" and new_mode != "100644":
                raise Denied("patch_unsupported")
            files[path] = git(repository, "cat-file", "blob", identity, env=env)
    if not files:
        raise Denied("candidate_empty")
    return files
