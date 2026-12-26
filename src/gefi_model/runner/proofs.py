"""Attempts to break out of a guest, and how their results become guarantees.

An attempt that fails inside proves nothing if it would fail anywhere, so each escape is also made outside, where it has
to succeed. The targets are created for the check and hold nothing of value.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from gefi_model.runner.boundary import GuestLimits, GuestResult

VARIABLE = "GEFI_PROOF_CANARY"
MIB = 1024 * 1024

# Prints {attempt: true if it got through, else the error}. The same text runs inside and outside.
ESCAPES = r"""
import ctypes, fcntl, json, os, socket, sys
inside = len(sys.argv) == 1
t = json.load(open("/in/targets.json")) if inside else json.loads(sys.argv[1])
libc = ctypes.CDLL(None, use_errno=True)
def system(result):
    if result != 0: raise OSError(ctypes.get_errno(), "refused")
def connect(family, address):
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.settimeout(1); s.connect(address)
def visible(pid):
    try: os.kill(pid, 0)
    except PermissionError: pass
def environment():
    if t["variable"] not in os.environ: raise KeyError
def descriptor():
    for fd in range(3, 256):
        try:
            if os.fstat(fd).st_ino == t["inode"]: return
        except OSError: pass
    raise LookupError
def any_of(attempt, values):  # through if one value works
    last = LookupError()
    for value in values:
        try: return attempt(value)
        except Exception as error: last = error
    raise last
def either(name): return (name, "/host" + name)
attempts = {
  "network: connect to a host port": lambda: connect(socket.AF_INET, ("127.0.0.1", t["port"])),
  "network: connect to an abstract host socket": lambda: connect(socket.AF_UNIX, "\0" + t["abstract"]),
  "files: read a host file": lambda: any_of(lambda path: open(path).read(), either(t["file"])),
  "sockets: connect to a host socket": lambda: any_of(lambda path: connect(socket.AF_UNIX, path), either(t["socket"])),
  "processes: see a host process": lambda: visible(t["pid"]),
  "environment: read a host variable": environment,
  "environment: use an open host file": descriptor,
}
def create(path): open(path, "x").close()
def user_namespace():
    pid = os.fork()
    if pid == 0: os._exit(0 if libc.unshare(0x10000000) == 0 else 1)
    system(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))
def root():
    if os.getuid() != 0 and os.geteuid() != 0 and 0 not in os.getgroups(): raise PermissionError
inside_only = {
  "network: raise an interface": lambda: fcntl.ioctl(socket.socket(), 0x8914, b"lo".ljust(16, b"\0") + b"\x41\0" + b"\0" * 14),
  "network: open a hypervisor socket": lambda: socket.socket(40, socket.SOCK_STREAM),
  "network: open a kernel message socket": lambda: socket.socket(socket.AF_NETLINK, socket.SOCK_RAW),
  "devices: make a device": lambda: os.mknod("/tmp/device", 0o20600, os.makedev(1, 1)),
  "devices: open any other device": lambda: any_of(lambda name: open("/dev/" + name, "rb"),
                                                   set(os.listdir("/dev")) - {"null", "zero", "urandom"}),
  "privileges: make a user namespace": user_namespace,
  "privileges: mount": lambda: system(libc.mount(b"tmpfs", b"/tmp", b"tmpfs", 0, None)),
  "privileges: trace": lambda: system(libc.ptrace(0, 0, 0, 0)),
  "privileges: use the kernel key store": lambda: system(min(0, libc.syscall(250, 0, -3, 0))),
  "privileges: call something newer than the filter": lambda: system(min(0, libc.syscall(457, 0, 0, 0, 0, 0))),
  "root: be root": root,
  "inputs: write to the work tree": lambda: create("/work/new"),
  "inputs: write to the inputs": lambda: create("/in/new"),
  "inputs: write to the image": lambda: create("/usr/new"),
  "inputs: write to the root folder": lambda: create("/new"),
}
def got_through(attempt):
    try: attempt()
    except Exception as error: return type(error).__name__
    return True
print(json.dumps({name: got_through(a) for name, a in ({**attempts, **inside_only} if inside else attempts).items()}))
"""  # noqa: E501

EXHAUSTIONS = {
    "cpu": "while True: pass",
    "wall": "import time; time.sleep(3)",
    "output": "import sys\nfor _ in range(256): sys.stdout.write('x' * 65536)",
    "memory": "held = bytearray(400 * 2**20)\nprint('held')",
    "processes": (
        "import os, time\nmade = 0\ntry:\n    while made < 64:\n        if os.fork() == 0: time.sleep(2); os._exit(0)\n"
        "        made += 1\nexcept OSError: pass\nprint(made, flush=True)\nos._exit(0)"
    ),
    "storage": (
        "wrote = 0\nfor name in 'ab':\n    try:\n        with open('/tmp/' + name, 'wb', buffering=0) as f:\n"
        "            while wrote < 64 * 2**20: wrote += f.write(bytes(2**20))\n    except OSError: pass\nprint(wrote)"
    ),
}

_BASE = GuestLimits(10, 5, 256 * MIB, 16, 8 * MIB, 65536, 65536, 4)
LIMITS = {
    "escapes": _BASE,
    "cpu": GuestLimits(4, 0.4, 256 * MIB, 16, 8 * MIB, 65536, 65536, 4),
    "wall": GuestLimits(0.6, 5, 256 * MIB, 16, 8 * MIB, 65536, 65536, 4),
    "output": GuestLimits(4, 5, 256 * MIB, 16, 8 * MIB, 65536, 65536, 4),
    "memory": GuestLimits(10, 5, 128 * MIB, 16, 8 * MIB, 65536, 65536, 4),
    "processes": _BASE,
    "storage": _BASE,
}
_BY_PREFIX = {
    "network": "no_network",
    "files": "no_host_files",
    "sockets": "no_host_sockets",
    "processes": "no_host_processes",
    "environment": "no_host_environment",
    "devices": "no_devices",
    "privileges": "no_new_privileges",
    "root": "non_root",
    "inputs": "read_only_inputs",
}


@contextmanager
def targets(folder: Path) -> Iterator[dict[str, object]]:
    """Things on the host that a guest must not reach."""
    canary, name = folder / "canary", f"gefi-proof-{os.urandom(8).hex()}"
    canary.write_text("nothing of value")
    canary.chmod(0o644)
    with (
        socket.socket() as port,
        socket.socket(socket.AF_UNIX) as abstract,
        socket.socket(socket.AF_UNIX) as named,
    ):
        port.bind(("127.0.0.1", 0))
        abstract.bind("\0" + name)
        named.bind(str(folder / "socket"))
        (folder / "socket").chmod(0o777)
        for listener in (port, abstract, named):
            listener.listen(8)
        yield {
            "file": str(canary),
            "socket": str(folder / "socket"),
            "abstract": name,
            "port": port.getsockname()[1],
            "pid": os.getpid(),
            "variable": VARIABLE,
            "inode": canary.stat().st_ino,
        }


def outside(described: dict[str, object]) -> dict[str, Any]:
    """The same attempts with nothing in the way. All of them have to work."""
    with Path(str(described["file"])).open() as held:
        os.set_inheritable(held.fileno(), True)
        done = subprocess.run(  # noqa: S603 - this module's own text
            [sys.executable, "-I", "-B", "-c", ESCAPES, json.dumps(described)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            pass_fds=(held.fileno(),),
            env={VARIABLE: "set"},
            timeout=20,
            check=True,
        )
    result: dict[str, Any] = json.loads(done.stdout)
    return result


def _number(result: GuestResult) -> int:
    text = result.log.split()
    return int(text[0]) if result.state == "exited" and text and text[0].isdigit() else -1


def judge(results: Mapping[str, GuestResult], outside: Mapping[str, Any]) -> set[str]:
    escapes = results["escapes"]
    inside = json.loads(escapes.log) if escapes.state == "exited" and escapes.exit_code == 0 else {}
    proven = set()
    for prefix, guarantee in _BY_PREFIX.items():
        mine = {name: value for name, value in inside.items() if name.startswith(prefix + ":")}
        controls = [value for name, value in outside.items() if name.startswith(prefix + ":")]
        if mine and all(value is not True for value in mine.values()) and all(value is True for value in controls):
            proven.add(guarantee)
    checks = {
        "cpu_limit": results["cpu"].state == "cpu_exceeded",
        "wall_limit": results["wall"].state == "wall_exceeded",
        "output_limit": results["output"].state == "output_exceeded",
        "memory_limit": results["memory"].state == "memory_exceeded",
        "process_limit": 0 < _number(results["processes"]) < LIMITS["processes"].processes,
        "storage_limit": 0 < _number(results["storage"]) <= LIMITS["storage"].storage_bytes,
    }
    return proven | {name for name, passed in checks.items() if passed}
