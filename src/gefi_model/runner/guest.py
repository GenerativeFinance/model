"""Enters the namespaces, then starts the command as process 1. Runs as its own process: `python -I -B guest.py`.

Configuration arrives as JSON on standard input. Every step must succeed before "ready" is written to the control pipe;
the host treats a missing "ready" as `isolation_unavailable`. After the command and everything it started are dead, the
parent half sends the files in /out over the control pipe. It opens no path that the guest could have redirected.

Only the standard library is used, and nothing is imported after the root changes.
"""

from __future__ import annotations

import ctypes
import json
import os
import resource
import signal
import stat
import struct
import sys
from typing import Any

UID = 1000  # inside
NOBODY = 65534  # outside, when the supervisor is root
MS_RDONLY, MS_NOSUID, MS_NODEV, MS_NOEXEC = 1, 2, 4, 8
MS_BIND, MS_REC, MS_PRIVATE = 0x1000, 0x4000, 0x40000
SYS_PIVOT_ROOT, SYS_MOUNT_SETATTR = 155, 442  # x86_64; the host half refuses any other machine
ARCH_X86_64 = 0xC000003E
AF_ALLOWED = (1, 2, 10)  # UNIX, IPv4, IPv6. Not VSOCK, which reaches a hypervisor from any network namespace.
NAMESPACE_FLAGS = 0x7E020080
# fmt: off
DENIED_CALLS = (
    101, 103, 135, 153, 155, 161, 163, 165, 166, 167, 168, 169, 170, 171, 175, 176, 179, 246, 248, 249, 250, 272, 298,
    303, 304, 308, 310, 311, 313, 320, 321, 323, 425, 426, 427, 428, 429, 430, 431, 432, 433, 438, 442, 447,
)
"""ptrace, syslog, personality, vhangup, pivot_root, chroot, acct, mount, umount2, swapon, swapoff, reboot, sethostname,
setdomainname, init_module, delete_module, quotactl, kexec_load, add_key, request_key, keyctl, unshare, perf_event_open,
name_to_handle_at, open_by_handle_at, setns, process_vm_readv, process_vm_writev, finit_module, kexec_file_load, bpf,
userfaultfd, io_uring (3), open_tree, move_mount, fsopen, fsconfig, fsmount, fspick, pidfd_getfd, mount_setattr,
memfd_secret."""
# fmt: on
SYS_CLONE, SYS_CLONE3, SYS_SOCKET, SYS_SETRLIMIT, SYS_PRLIMIT64 = 56, 435, 41, 160, 302
NEWEST_CALL = 456  # futex_requeue, Linux 6.7. A list of refusals says nothing about calls that came after it.

libc = ctypes.CDLL(None, use_errno=True)


def must(result: int, step: str) -> None:
    if result != 0:
        raise OSError(ctypes.get_errno(), step)


def mount(source: str, target: str, kind: str | None, flags: int, data: str = "") -> None:
    options = (source.encode(), target.encode(), kind.encode() if kind else None, ctypes.c_ulong(flags), data.encode())
    must(libc.mount(*options), f"mount {target}")


def restrict(target: str, flags: int) -> None:
    attributes = (ctypes.c_uint64 * 4)(flags, 0, 0, 0)
    size = ctypes.c_size_t(32)
    must(libc.syscall(SYS_MOUNT_SETATTR, -100, target.encode(), 0x8000, attributes, size), f"restrict {target}")


def bind(source: str, target: str, flags: int) -> None:
    mount(source, target, None, MS_BIND | MS_REC)
    restrict(target, flags)


def system_call_filter() -> bytes:
    """Classic BPF. Refuses other call conventions, new namespaces, unlisted socket families, DENIED_CALLS and any call
    newer than NEWEST_CALL."""
    allow, refuse, absent, kill = 0x7FFF0000, 0x00050001, 0x00050026, 0x80000000
    load, equal, at_least, any_bit, done = 0x20, 0x15, 0x35, 0x45, 0x06

    def op(code: int, k: int, yes: int = 0, no: int = 0) -> bytes:
        return struct.pack("HBBI", code, yes, no, k)

    program = [op(load, 4), op(equal, ARCH_X86_64, 1), op(done, kill), op(load, 0), op(at_least, 0x40000000, 0, 1)]
    program += [op(done, kill)]
    for number in DENIED_CALLS:
        program += [op(equal, number, 0, 1), op(done, refuse)]
    program += [op(at_least, NEWEST_CALL + 1, 0, 1), op(done, absent)]
    program += [op(equal, SYS_CLONE3, 0, 1), op(done, absent)]  # libc then falls back to clone, whose flags are visible
    program += [op(equal, SYS_CLONE, 0, 3), op(load, 16), op(any_bit, NAMESPACE_FLAGS, 0, 1), op(done, refuse)]
    # The limit on core dumps stays as it is: `setrlimit` of it, and `prlimit64` of it unless that only asks.
    program += [op(load, 0), op(equal, SYS_SETRLIMIT, 0, 3), op(load, 16), op(equal, resource.RLIMIT_CORE, 0, 1)]
    program += [op(done, refuse), op(load, 0), op(equal, SYS_PRLIMIT64, 0, 7), op(load, 24)]
    program += [op(equal, resource.RLIMIT_CORE, 0, 5), op(load, 32), op(equal, 0, 0, 2), op(load, 36)]
    program += [op(equal, 0, 1), op(done, refuse)]
    program += [op(load, 0), op(equal, SYS_SOCKET, 0, len(AF_ALLOWED) + 2), op(load, 16)]
    program += [op(equal, family, len(AF_ALLOWED) - index) for index, family in enumerate(AF_ALLOWED)]
    program += [op(done, refuse), op(done, allow)]
    return b"".join(program)


def become_unprivileged(omit: set[str]) -> None:
    outside_uid, outside_gid = os.getuid(), os.getgid()
    if outside_uid == 0:
        os.setgroups([])
        os.setresgid(NOBODY, NOBODY, NOBODY)
        os.setresuid(NOBODY, NOBODY, NOBODY)
        outside_uid = outside_gid = NOBODY
        must(libc.prctl(4, 1, 0, 0, 0), "dumpable")  # so that this process may write its own id maps
    spaces = os.CLONE_NEWUSER | os.CLONE_NEWNS | os.CLONE_NEWIPC | os.CLONE_NEWUTS
    spaces |= 0 if "no_network" in omit else os.CLONE_NEWNET
    spaces |= 0 if "no_host_processes" in omit else os.CLONE_NEWPID
    inside = 0 if "non_root" in omit else UID
    os.unshare(spaces)
    for name, text in (
        ("setgroups", "deny"),
        ("gid_map", f"{inside} {outside_gid} 1"),
        ("uid_map", f"{inside} {outside_uid} 1"),
    ):
        with open(f"/proc/self/{name}", "w") as handle:
            handle.write(text)


def build_root(config: dict[str, Any], omit: set[str]) -> None:
    limits, root = config["limits"], config["image"]
    mount("none", "/", None, MS_REC | MS_PRIVATE)
    bind(root, root, MS_RDONLY | MS_NOSUID | MS_NODEV)
    if "no_devices" in omit:
        mount("/dev", f"{root}/dev", None, MS_BIND | MS_REC)
    else:
        mount("tmpfs", f"{root}/dev", "tmpfs", MS_NOSUID | MS_NOEXEC, "size=64k,mode=755")
        for name in ("null", "zero", "urandom"):
            with open(f"{root}/dev/{name}", "x"):
                pass
            mount(f"/dev/{name}", f"{root}/dev/{name}", None, MS_BIND)
        restrict(f"{root}/dev", MS_RDONLY | MS_NOSUID | MS_NOEXEC)
    inputs = 0 if "read_only_inputs" in omit else MS_RDONLY
    bind(config["work"], f"{root}/work", inputs | MS_NOSUID | MS_NODEV)
    bind(config["inputs"], f"{root}/in", inputs | MS_NOSUID | MS_NODEV | MS_NOEXEC)
    size = 2**40 if "storage_limit" in omit else limits["storage_bytes"]
    mount("tmpfs", f"{root}/tmp", "tmpfs", MS_NOSUID | MS_NODEV, f"size={size},mode=700")  # noqa: S108 - private
    # Twice the allowance, so that the host sees an excess and refuses the run instead of the guest seeing "disk full".
    room = f"size={2 * limits['artifact_bytes'] + 65536},nr_inodes={2 * limits['artifact_files'] + 16},mode=700"
    mount("tmpfs", f"{root}/out", "tmpfs", MS_NOSUID | MS_NODEV | MS_NOEXEC, room)
    if omit & {"no_host_files", "no_host_sockets"}:
        mount("/", f"{root}/host", None, MS_BIND | MS_REC)
    os.chdir(root)
    must(libc.syscall(SYS_PIVOT_ROOT, b".", b"."), "pivot_root")
    must(libc.umount2(b".", 2), "detach host")
    os.chdir("/")


def drop_everything(config: dict[str, Any], omit: set[str]) -> None:
    limits = config["limits"]
    cpu = max(1, int(limits["cpu_seconds"]) + 1)
    if "cpu_limit" not in omit:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    largest = max(limits["storage_bytes"], limits["artifact_bytes"])
    if "storage_limit" not in omit:
        resource.setrlimit(resource.RLIMIT_FSIZE, (largest, largest))
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
    # Not 0: Linux hands a dump to a program of the host, as root, whatever the limit is, unless the limit is 1.
    resource.setrlimit(resource.RLIMIT_CORE, (1, 1))
    if "no_new_privileges" in omit:
        return
    for capability in range(64):
        if libc.prctl(23, capability, 0, 0, 0) == 1:
            must(libc.prctl(24, capability, 0, 0, 0), "bounding set")
    must(libc.capset((ctypes.c_uint32 * 2)(0x20080522, 0), (ctypes.c_uint32 * 6)()), "capabilities")
    must(libc.prctl(38, 1, 0, 0, 0), "no_new_privs")
    code = system_call_filter()
    buffer = ctypes.create_string_buffer(code, len(code))
    program = ctypes.create_string_buffer(struct.pack("HxxxxxxP", len(code) // 8, ctypes.addressof(buffer)))
    must(libc.prctl(22, 2, program, 0, 0), "system call filter")


def child(config: dict[str, Any], omit: set[str], control: int) -> None:
    try:
        must(libc.prctl(1, signal.SIGKILL, 0, 0, 0), "die with parent")
        os.setsid()
        build_root(config, omit)
        os.chdir("/work")
        control = os.dup2(control, 3, inheritable=False)
        if "no_host_environment" not in omit:
            os.closerange(4, 4096)
        drop_everything(config, omit)
        environment = {**config["env"], **(os.environ if "no_host_environment" in omit else {})}
        send(control, b"R", b"")
        os.execve(config["argv"][0], config["argv"], environment)  # noqa: S606 - the point of this file
    except BaseException as error:  # noqa: BLE001 - whatever failed, the command must not start
        send(control, b"F", f"{type(error).__name__}: {error}".encode()[:200])
    finally:
        os._exit(127)


def send(control: int, kind: bytes, payload: bytes) -> None:
    """One frame: kind, length, bytes."""
    view = memoryview(kind + struct.pack(">I", len(payload)) + payload)
    while view:
        view = view[os.write(control, view) :]


def send_artifacts(control: int, folder: str, prefix: str, depth: int) -> None:
    """Regular files only. Anything else is reported by kind and ends the transfer; the host refuses the run."""
    for entry in sorted(os.scandir(folder), key=lambda item: item.name):
        path, name = f"{folder}/{entry.name}", f"{prefix}{entry.name}"
        mode = os.lstat(path).st_mode
        if stat.S_ISDIR(mode) and depth < 8:
            send_artifacts(control, path, name + "/", depth + 1)
            continue
        if not stat.S_ISREG(mode):
            send(control, b"K", os.fsencode(name)[:256])
            raise SystemExit(0)
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        send(control, b"N", os.fsencode(name))
        while chunk := os.read(descriptor, 65536):
            send(control, b"D", chunk)
        os.close(descriptor)


def main() -> int:
    config = json.loads(sys.stdin.buffer.read())
    omit, control = set(config["omit"]), int(config["control"])
    must(libc.prctl(1, signal.SIGKILL, 0, 0, 0), "die with parent")
    if os.getppid() != config["supervisor"]:
        return 1
    null = os.open("/dev/null", os.O_RDWR)
    os.dup2(null, 0)
    for path in config["cgroups"]:
        with open(f"{path}/cgroup.procs", "w") as handle:
            handle.write("0")
    become_unprivileged(omit)
    must(libc.prctl(1, signal.SIGKILL, 0, 0, 0), "die with parent")  # the change of user cleared it
    pid = os.fork()
    if pid == 0:
        child(config, omit, control)
    os.dup2(null, 1)
    os.dup2(null, 2)
    _, status = os.waitpid(pid, 0)  # returns after the kernel has ended everything in the process namespace
    send(control, b"X", str(os.waitstatus_to_exitcode(status)).encode())
    send_artifacts(control, "/out", "", 0)
    send(control, b"E", b"")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
