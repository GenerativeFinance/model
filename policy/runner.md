# Controlled runner

Session 4 · Refs #13 · Product pin `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`

**Status: no approved boundary, no approved image, no approved command.** `images.v1.json` and `commands.v1.json` are
empty on purpose, so the runner refuses every real task today. The parts below work on synthetic fixtures.

| Backend | What it is | What it may run |
|---|---|---|
| `apple-silicon-vm` | The intended boundary: a disposable Linux VM on Apple Silicon. **Not built or tested. Always refuses** | Nothing |
| `linux-namespaces-shared-kernel-prototype` | Real containment on Linux x86_64, but with the host's kernel | Synthetic fixtures |
| `machine-prototype:<launcher>` | Interface to a virtual machine: contract, signed record, launcher. **No launcher for a real machine exists, and none has run** | Synthetic fixtures at most |
| `test-double` | Runs nothing and invents an answer | Interface tests |

A backend below the VM reports `integration: mock`, so nothing built on it can qualify.

## A run

1. The host checks the boundary. A weak or unproven one refuses before a ticket is spent.
2. The ledger redeems the single-use ticket and checks grant, epoch, halt, candidate and command again.
3. The supervisor checks the test manifest digest, each protected test file, the image digest on disk, its contract, and
   the lock files against the packages in the image.
4. It copies the granted files from Git objects into a new folder and writes the candidate over them.
5. The guest runs one command from the catalogue. The supervisor polls for cancel, halt, revocation, expiry and limits.
6. Everything the guest started is killed, files are collected, and the folder is removed.
7. The receipt is written to the journal, outside the guest.

**There is no `git worktree`.** Adding one writes into the original repository's `.git`, and a checkout runs filters that
a repository can configure. Each run gets its own plain copy with no Git data, and the original stays byte for byte the
same. That gives the isolation the issue asks of a worktree without those two effects.

## Images and dependencies

An approved image needs a contract, `gefi.model.image-contract.v1`. It binds the digest to the base image, the locked
packages, the component list, the platform and the harness, and it names the builder and another person as reviewer. The
approval of a command binds the contract too.

If the contract names lock files, each run compares the candidate's versions of them with the image, without a network
(`runner/dependencies.py`). It reads `uv.lock` 1, `package-lock.json` 2 and 3 and `pnpm-lock.yaml` 9.0. A missing digest,
another source than the registry, a package that pnpm patches, a package that the image lacks or holds in other bytes, and a package that runs code
while it installs are refused. A candidate that changes a lock file which the contract does not name is refused as well.

## Harnesses

| Harness | Tests | Name of a test |
|---|---|---|
| `python-unittest` (`harness.py`) | `unittest` | `package.module.Class.test` |
| `node-test` (`harness.mjs`) | `node:test`, also in TypeScript that Node can strip | `file::suite > test` |

Each named test gets a process of its own. Ending early is not a pass. Neither is an error after
the test, for example in an `after` hook or in a promise that nobody waited for. A test that is absent, or whose name
occurs twice, is `not_run`. In Node a top-level name also starts tests of the same name inside a suite, but their result is not used.

## Evidence

- The run journal is a hash chain. An edited, reopened or removed run stops the supervisor. Only a head that was noted
  elsewhere shows a cut end or a journal that was written anew, so note `journal.head()` outside this host. A journal
  from before the chain is taken over once, and its links say `adopted`.
- `ArtifactStore` keeps artifacts by digest and compares them again when they are read.
- `verify_run` compares a receipt with the grant, ticket, candidate, tests, image contract, artifacts, log and journal.
  It answers `verified`, `contradicted` or `incomplete`. A fact that nobody supplied never counts as agreement.
  `verified` means that the records agree, not that the tests were honest.

## Guarantees

`prove()` tries to break each guarantee on the host before the first run. An escape counts as contained only if it fails
inside and works outside. If any proof is missing, the run is refused with `containment_unproven`.

| Guarantee | Control in the Linux prototype |
|---|---|
| No network | Empty network namespace. Only Unix and IP sockets can be created, so a hypervisor socket cannot |
| No host files, sockets, processes, environment | New root from the image, new process namespace, empty environment, closed descriptors |
| No devices | Private `/dev` with `null`, `zero` and `urandom` |
| No new privileges, non-root | User 1000 inside and 65534 outside, no capabilities, `no_new_privs`, system-call filter. Calls newer than Linux 6.7 are absent |
| Read-only inputs | Image, work tree and inputs are mounted read-only |
| CPU, memory, processes | Control groups for the whole run |
| Storage | Fixed-size `/tmp` and `/out` that disappear with the run. No cache is shared between runs |
| Wall time, output, artifacts | Enforced by the host. An excess refuses all artifacts |

The tests switch each control off in turn and require the refusal.

## Compared with GeFi pull request 1997

I reproduced its escape check at `febe4429d732435a0947e9a6a73a0f5075d68393`: state `contained`, 19 attempts failed inside
and 10 worked outside. It is unmerged, and it states its own limits: shared kernel, no system-call filter, no process
limit, and `/usr` readable. This prototype closes the last three. **The shared kernel remains**, so neither can certify
the boundary.

## Limits

- A kernel fault in the prototype is an escape. It must not run a real patch.
- The harness runs as the same user as the code under test. Hostile code can lie about its own tests. The host rejects a
  report that is incomplete or disagrees with the exit code, and protects the test files. An independent replay and a
  reviewer remain necessary. Code that merely ends the process early, even with status 0, counts as failed.
- The harnesses cover Python `unittest` and `node:test`. GeFi's Vitest, Rust and pytest suites need one of their own, and
  every suite needs an approved image.
- `pnpm-lock.yaml` 9.0 does not say which packages run code while they install. There the check relies on the contract's
  statement that install scripts were disabled.
- The lock check trusts the package list in the contract. It does not look for the packages inside the image.
- The image is hashed before each run. A local administrator could change it between the hash and the start.
- Patches that delete, rename, or change the mode of a file are refused.
- `/proc` is not mounted, so tools that need it fail.

## Before the VM may run anything

Each item needs evidence from the intended Mac and a reviewer who did not write the runner.

- [ ] A named VM product and version, with its own kernel per run and no shared folder that is writable
- [ ] The same proofs as above, run inside that VM and including hypervisor sockets and shared folders
- [ ] No network device, or evidence that the one present reaches nothing
- [ ] Teardown shown after cancel, supervisor crash, host sleep and host restart
- [ ] CPU, memory and disk limits agreed with Session 6, which shares the machine with the model
- [ ] A dependency image built from locked sources, with an SBOM, a digest and an approval in `images.v1.json`
- [ ] Numerical parity between arm64 and x86_64 for any test that compares floating-point results

`runner/machine.py` states what a launcher has to satisfy: a machine contract with fixed kernel and disk digests, no
network device and no writable shared folder, a record that a reviewer signed for that contract, host and launcher, a
look at the real machine before each start, and a check that it is gone afterwards. Its strongest boundary is
`uncertified_vm`, which still runs only synthetic fixtures. It was tested with a launcher that starts nothing. A run in
a real machine is `unavailable`: this work had no hypervisor.

Until then `AppleVirtualMachine` raises `isolation_unavailable`. I found no primary source confirming the options needed
to switch networking off or drop root in Apple's `container` tool, so no command line is proposed here.

## Commands

```bash
uv run pytest tests/isolation/test_runner.py
```

```bash
uv run pytest tests/isolation/test_containment.py tests/isolation/test_cleanup.py tests/isolation/test_interruption.py tests/isolation/test_node.py
```

The second needs Linux x86_64, root and version 1 control groups. Elsewhere it is skipped, and a skip is not a pass.
GitHub's hosted runners skip it.

## Recovery and withdrawal

Starting a supervisor ends whatever an earlier one left running and closes those runs as `run_interrupted`. Their tickets
stay spent. This was tested by killing the supervisor at eight points of a run, and during its proofs. To withdraw the runner, engage the halt and remove entries from `commands.v1.json`: a changed entry voids its
approvals.
