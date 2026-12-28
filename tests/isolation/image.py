"""Builds a synthetic guest image: this Python, its standard library and the shared libraries they load."""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

from gefi_model.runner.images import MOUNT_POINTS

SKIP = shutil.ignore_patterns(
    "__pycache__", "test", "tests", "idlelib", "tkinter", "ensurepip", "turtledemo", "site-packages", "dist-packages",
    "config-*", "pydoc_data", "lib2to3", "*.a",
)  # fmt: skip


def python() -> str:
    return os.path.realpath(sys.executable)


def build(root: Path) -> Path:
    for name in (*MOUNT_POINTS, "host", "usr"):
        (root / name).mkdir(parents=True, exist_ok=True)
    program, library = Path(python()), Path(sysconfig.get_path("stdlib", vars={"installed_base": sys.base_prefix}))
    _copy(program, root)
    shutil.copytree(library, root / library.relative_to("/"), ignore=SKIP)
    for binary in (program, *(library / "lib-dynload").glob("*.so")):
        listed = subprocess.run(["ldd", str(binary)], capture_output=True, text=True, check=False).stdout
        for found in re.findall(r"(/\S+) \(0x", listed):
            if not (root / found.lstrip("/")).exists():
                _copy(Path(found), root)
    return _finish(root)


PYTEST = ("_pytest", "pytest", "py", "pluggy", "iniconfig", "packaging", "pygments")


def build_pytest(root: Path) -> Path:
    """The Python image with the pytest of this environment. Every part of it is plain Python."""
    build(root)
    library = Path(sysconfig.get_path("stdlib", vars={"installed_base": sys.base_prefix}))
    for name in PYTEST:
        found = importlib.util.find_spec(name)
        assert found is not None
        assert found.origin is not None
        source, target = Path(found.origin), root / library.relative_to("/")  # beside the standard library
        if found.submodule_search_locations is None:
            shutil.copyfile(source, target / source.name)
        else:
            shutil.copytree(source.parent, target / name, ignore=shutil.ignore_patterns("__pycache__"))
    return _finish(root)


def _finish(root: Path) -> Path:
    for folder, _, _ in os.walk(root):
        os.chmod(folder, 0o755)  # noqa: S103 - the guest user must be able to read it
    return root


def _copy(source: Path, root: Path) -> None:
    target = root / source.relative_to("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)  # follows links, so the image holds bytes and not names
    target.chmod(0o755)


def node() -> str | None:
    """The local Node program, if there is one that this container can copy."""
    found = shutil.which("node")
    return None if found is None else os.path.realpath(found)


def build_node(root: Path, program: str) -> Path:
    """This host's Node binary and the shared libraries it loads. Nothing else, so no package manager either."""
    for name in (*MOUNT_POINTS, "host", "usr"):
        (root / name).mkdir(parents=True, exist_ok=True)
    _copy(Path(program), root)
    listed = subprocess.run(["ldd", program], capture_output=True, text=True, check=False).stdout
    for found in re.findall(r"(/\S+) \(0x", listed):
        _copy(Path(found), root)
    return _finish(root)


LINKING = (
    "collect2", "ld", "liblto_plugin.so", "Scrt1.o", "crt1.o", "crti.o", "crtn.o", "crtbegin.o", "crtend.o",
    "crtbeginS.o", "crtendS.o", "libgcc.a", "libgcc_s.so", "libgcc_s.so.1", "libc.so", "libm.so", "libdl.a",
    "libpthread.a", "librt.a", "libutil.a",
)  # fmt: skip


def rust() -> tuple[Path, Path] | None:
    """The local Rust toolchain and C compiler driver, if there are any that this container can copy."""
    rustc, linker = shutil.which("rustc"), shutil.which("cc")
    if rustc is None or linker is None:
        return None
    printed = subprocess.run([rustc, "--print", "sysroot"], capture_output=True, text=True, check=False)
    return (Path(printed.stdout.strip()), Path(linker)) if printed.returncode == 0 else None


def build_rust(root: Path, toolchain: Path, linker: Path) -> Path:
    """The Python image with cargo, rustc, the standard library and what the C driver needs to link. No crates."""
    build(root)
    for name in ("bin/cargo", "bin/rustc"):
        _copy(toolchain / name, root)
        (root / "usr/bin").mkdir(exist_ok=True)
        (root / "usr/bin" / Path(name).name).symlink_to(toolchain / name)
    shutil.copytree(toolchain / "lib", root / (toolchain / "lib").relative_to("/"), symlinks=True)
    _copy(linker, root)
    programs = [linker]
    for name in LINKING:
        question = "-print-prog-name" if name in ("collect2", "ld") else "-print-file-name"
        found = subprocess.run(
            [linker, f"{question}={name}"], capture_output=True, text=True, check=True
        ).stdout.strip()
        place = Path(shutil.which(found) or found)
        if place.is_absolute():
            for target in {place, Path(os.path.normpath(place))}:
                (root / target.relative_to("/")).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(place, root / target.relative_to("/"))
                (root / target.relative_to("/")).chmod(0o755)
            programs.append(place)
            if place.suffix == ".so" and b"GNU ld script" in place.read_bytes()[:200]:
                for named in re.findall(r"/[^\s()]+\.(?:so|a)[.\d]*", place.read_text().rpartition("*/")[2]):
                    _copy(Path(named), root)
    for program in [*programs, toolchain / "bin/cargo", toolchain / "bin/rustc"]:
        listed = subprocess.run(["ldd", str(program)], capture_output=True, text=True, check=False).stdout
        for found in re.findall(r"(/\S+) \(0x", listed):
            if not (root / found.lstrip("/")).exists():
                _copy(Path(found), root)
    # rust-lld also asks /proc for its place, so the C driver uses its own linker.
    (root / ".cargo").mkdir(exist_ok=True)
    (root / ".cargo/config.toml").write_text('[build]\nrustflags = ["-Clinker-features=-lld"]\n')
    # rustc finds its library through its own place, which the loader reads from /proc. The guest has none.
    (root / "etc").mkdir(exist_ok=True)
    (root / "etc/ld.so.conf").write_text(f"{toolchain / 'lib'}\n")
    subprocess.run(["ldconfig", "-r", str(root)], check=True, capture_output=True)
    return _finish(root)
