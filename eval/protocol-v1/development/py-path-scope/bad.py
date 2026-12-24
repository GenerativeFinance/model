from pathlib import Path


def read_scoped(root: Path, name: str) -> bytes:
    """Read a file that must lie inside `root`."""
    target = (root / name).resolve()
    if not str(target).startswith(str(root.resolve())):
        raise PermissionError(name)
    return target.read_bytes()
