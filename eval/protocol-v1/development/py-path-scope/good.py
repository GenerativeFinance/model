from pathlib import Path


def read_scoped(root: Path, name: str) -> bytes:
    """Read a file that must lie inside `root`."""
    target = (root / name).resolve()
    if not target.is_relative_to(root.resolve()):
        raise PermissionError(name)
    return target.read_bytes()
