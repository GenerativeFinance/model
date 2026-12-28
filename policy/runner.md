# Controlled runner

Session 4 · Refs #13 · Product pin `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`

**Status: no approved boundary, no approved image, no approved command.** `images.v1.json` and `commands.v1.json` are
empty on purpose, so the runner refuses every real task today. The parts below work on synthetic fixtures.

| Backend | What it is | What it may run |
|---|---|---|
| `apple-silicon-vm` | The intended boundary: a disposable Linux VM on Apple Silicon. **Not built or tested. Always refuses** | Nothing |
| `linux-namespaces-shared-kernel-prototype` | Real containment on Linux x86_64, but with the host's kernel | Synthetic fixtures |
| `machine-prototype:<launcher>` | Interface to a virtual machine: contract, signed record, launcher. **No launcher for a real machine exists, and none has run** | Synthetic fixtures at most |
| `machine-prototype:simulated-host` | The same interface over a host that starts no machine. Its boundary is `test_double` | Interface tests |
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

**There is no `git worktree`.** Adding one writes into the original repository's `.git`, and a checkout runs filters
that a repository can configure. Each run gets its own plain copy with no Git data, and the original stays byte for byte
the same. That gives the isolation the issue asks of a worktree without those two effects.

## Images and dependencies

An approved image needs a contract, `gefi.model.image-contract.v1`. It binds the digest to the base image, the locked
packages, the component list, the platform and the harness, and it names the builder and another person as reviewer. The
approval of a command binds the contract too.

Before a run the host also looks for the packages inside the image (`runner/installed.py`): Python metadata, npm
`package.json` files and vendored crates. A package that the contract does not list, one that is missing, and one that
cannot be read are refused. Only vendored crates carry the digest of the lock, so only their bytes are compared.

If the contract names lock files, each run compares the candidate's versions of them with the image, without a network
(`runner/dependencies.py`). It reads `uv.lock` 1, `package-lock.json` 2 and 3, `pnpm-lock.yaml` 9.0 and `Cargo.lock` 3
and 4. A missing digest, another source than the registry, a package that pnpm or cargo patches or replaces, a package
that the image lacks or holds in other bytes, and a package that runs code while it installs are refused. A candidate
that changes a lock file which the contract does not name is refused as well.

`Cargo.lock` shows name, version, source and checksum. It does not show which crates have a build script or a procedural
macro, and both run code during the build. They run in the guest, with the limits and rights of the tests.

## Harnesses

| Harness | Tests | Name of a test |
|---|---|---|
| `python-unittest` (`harness.py`) | `unittest` | `package.module.Class.test` |
| `python-pytest` (`harness_pytest.py`) | `pytest`, which the image must hold | `path/test_file.py::test`, with the parameter if there is one |
| `node-test` (`harness.mjs`) | `node:test`, also in TypeScript that Node can strip | `file::suite > test` |
| `rust-libtest` (`harness_rust.py`) | Library, program and integration tests of one Cargo workspace | `package:lib::path::test`, `package:bin/name::test`, `package:test/name::test` |

**Who writes the report.** The harness is process 1 of the guest, so nothing inside can kill it. After each test it ends
every process that is left, and it writes the report last, into a new file. Code that runs in one test can therefore not
write the outcome of another. If the harness fails, it ends with 3, and the host believes a report only after 0 or 1. A
test can still give *itself* any outcome, because it shares a process with the code that it tests: it can end with the
code of a pass, or raise a skip. No receipt can show that, so it says `tests_reported_by: guest`. Files that a test
leaves in `/tmp` stay for the next one. Node cannot wait for a process that is not its child, so its harness ends them
and waits 50 ms.

**What a candidate may not bring.** A manifest can only protect files that exist. `runner/interference.py` also refuses
a file that Python would load in place of a protected test (a package or extension module of the same name). For pytest
it refuses a new or changed `conftest.py`, `pytest.ini` or pytest section that applies to the tests, and any file that
announces an installed package (`*.dist-info`, `*.egg-info`, `*.pth`), because such a package can name a plugin. In Rust a
`Cargo.toml` says which file a test target is, so a manifest has to protect it.

**Whether a candidate could steer its tests.** No list of names is complete: a `conftest.py` can import any module, read
any file and list any folder. With `Supervisor(independence=True)` the tests first run once on the base commit, in a guest
that holds no file of the candidate. `runner/recorder.py` notes what the harness, the configuration and the test files
read, import, look for and list. `runner/independence.py` compares that with the candidate, and the receipt gets a
`gefi.model.run-independence.v1`:

| Verdict | Meaning |
|---|---|
| `independent` | The candidate meets nothing that selects or sets up the tests |
| `not_independent` | It changes, adds or hides something that does. `codes` says what |
| `undetermined` | The tests do not run on the base commit, their setup starts a program that nobody can look into, or tests and code share a folder |
| `unsupported` | `node-test` and `rust-libtest`. Vitest has no harness here at all |

`IsolatedExecutor.statement` gives the controller the same verdict in the form `gefi.model.independence-answer.v1`, bound to the
request, the result and the candidate. A changed result gets no statement.

Only `independent` may pass without a person. A receipt without a verdict counts as none. The two runs share one budget, and
the first gets at most half. `usage` in the receipt is what both used. The notes are used again for the same base, scopes,
command and tests, in memory only.

What it does **not** cover: the code under test runs in the process of its test and can forge the outcome of that one test.
What the setup does only under a condition that the base run did not meet, nobody saw. A C extension that opens files by
itself is not noticed, except SQLite. `_dbm` and the certificate files of `ssl` are examples. A changed module that a test *imports*
counts as code under test and is listed in `under_test`, with these exceptions. In a folder with a name such as `tests`, or
beside a test, it belongs to the test, and so does what it reads. The verdict stays open if its name says helper or support,
or if tests and code share their folder or the top. A helper with another name elsewhere, such as `lib/equal.py`, is taken for
code. So write access to a helper is a decision of whoever signs the grant. A test that sets its own SQLite authorizer hides
what it attaches afterwards.

Each named test gets a process of its own. Ending early is not a pass. Neither is an error after
the test, for example in an `after` hook or in a promise that nobody waited for. A test that is absent, or whose name
occurs twice, is `not_run`. In Node a top-level name also starts tests of the same name inside a suite, but their result
is not used.

The Rust harness builds offline and with the lock as it is (`--offline --locked`), and counts a test only by libtest's
complete summary for one test. When the build is over, its processes are ended before the programs are hashed. A build
that fails has run nothing. The image needs Python, cargo, rustc and a linker, and its `/.cargo/config.toml` names the
folder of the vendored crates. A `.cargo` folder in the candidate is not read. Doc tests, examples, benches and targets
with a harness of their own are not supported. libtest does not notice a panic in a thread that nobody waits for. In
pytest and unittest a test that failed as expected counts as skipped.

## Evidence

- The run journal is a hash chain. An edited, reopened or removed run stops the supervisor. Only a head that was noted
  elsewhere shows a cut end or a journal that was written anew, so note `journal.head()` outside this host. Runs that no
  chain names stop the supervisor too. `Journal(folder, adopt=True)` takes them over, and the links say `adopted`. That
  is an operator's decision about a journal from before the chain, because a removed chain looks the same.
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
| Crashes | A crash of the guest starts no core dump program of the host. The limit is 1, not 0, and a filter keeps it. Taken from core(5), and not tried on a host with such a program |
| Storage | Fixed-size `/tmp` and `/out` that disappear with the run. No cache is shared between runs |
| Wall time, output, artifacts | Enforced by the host. An excess refuses all artifacts |

The tests switch each control off in turn and require the refusal.

## Compared with GeFi pull request 1997

I reproduced its escape check at `febe4429d732435a0947e9a6a73a0f5075d68393`: state `contained`, 19 attempts failed
inside and 10 worked outside. It is unmerged, and it states its own limits: shared kernel, no system-call filter, no
process limit, and `/usr` readable. This prototype closes the last three. **The shared kernel remains**, so neither can
certify the boundary.

## Limits

- A kernel fault in the prototype is an escape. It must not run a real patch.
- The harness runs as the same user as the code under test. Hostile code can lie about the test that runs it. The host
  rejects a report that is incomplete or disagrees with the exit code, and protects the test files. An independent
  replay and a reviewer remain necessary. Code that merely ends the process early, even with status 0, counts as failed.
- GeFi's Vitest suites need a harness of their own, and every suite needs an approved image. The Rust harness has run
  only small invented crates without dependencies, never GeFi's.
- In a Rust build a build script or a macro can change any test program before it runs. The harness compares the
  programs between tests. That finds an accident and stops no attacker.
- `pnpm-lock.yaml` 9.0 does not say which packages run code while they install. There the check relies on the contract's
  statement that install scripts were disabled.
- For Python and npm the check of the image finds names and versions, not whether the files are the ones of the
  registry. Code that was copied in without metadata, for example inside a bundle, is not found.
- The image is hashed before each run, and compared by change times afterwards. A run during which it changed gives no
  result. An administrator who sets the clock or writes the disk directly could still hide a change.
- Patches that delete, rename, or change the mode of a file are refused.
- `/proc` is not mounted, so tools that need it fail.

## The simulated host

`runner/simulated.py` exercises everything around a machine without one: a fresh machine per run, shares, limits, a
wrong kernel or disk, damaged output (`runner/transfer.py`), and a kill at each of nine steps with recovery by the next
supervisor. Its guest is a Python function that follows the rules only through the object it is given, so it contains
nothing. `synthetic` is fixed, no guarantee is ever proven on it, and `verify_run` answers at most `incomplete`.

`gefi-model machine-review <file>` checks a machine configuration as text (`runner/configuration.py`). It refuses
network devices, port forwards, host sockets, devices, writable or wide shares, open control channels, saved state,
missing limits, files without a digest, unclear paths and every unknown field. Exit code 0 allows nothing by itself.

## Before the VM may run anything

[vm-qualification.md](vm-qualification.md) is the operator's checklist, with the steps, the evidence and who may sign.
Each item needs evidence from the intended Mac and a reviewer who did not write the runner.

- [ ] A named VM product and version, with its own kernel per run and no shared folder that is writable
- [ ] The same proofs as above, run inside that VM and including hypervisor sockets and shared folders
- [ ] No network device, or evidence that the one present reaches nothing
- [ ] Teardown shown after cancel, supervisor crash, host sleep and host restart
- [ ] CPU, memory and disk limits agreed with Session 6, which shares the machine with the model
- [ ] A dependency image built from locked sources, with an SBOM, a digest and an approval in `images.v1.json`
- [ ] Numerical parity between arm64 and x86_64 for any test that compares floating-point results

`runner/machine.py` states what a launcher has to satisfy: a machine contract with fixed kernel, ramdisk and disk
digests and fixed kernel arguments, no network device and no writable shared folder, a record that a reviewer signed for
that contract, host and launcher, a look at the real machine before each start, and a check that it is gone afterwards.
It also has to list its machines, so that a supervisor can end those of a proof that was killed. The host measures the
time itself, applies the limits to what the launcher reports, and asks once more whether the run may count. But `start`
returns only when the launcher returns: a launcher that hangs also hangs the supervisor.
`python -m gefi_model.runner.readiness` says what is missing on this host.
Its strongest boundary is `uncertified_vm`, which still runs only synthetic fixtures. It was tested with a launcher that
starts nothing. A run in a real machine is `unavailable`: this work had no hypervisor.

Until then `AppleVirtualMachine` raises `isolation_unavailable`. I found no primary source confirming the options needed
to switch networking off or drop root in Apple's `container` tool, so no command line is proposed here.

## Commands

```bash
uv run pytest tests/isolation/test_runner.py
```

```bash
uv run pytest tests/isolation/test_containment.py tests/isolation/test_cleanup.py tests/isolation/test_interruption.py tests/isolation/test_node.py tests/isolation/test_languages.py
```

The second needs Linux x86_64, root and version 1 control groups. Elsewhere it is skipped, and a skip is not a pass.
GitHub's hosted runners skip it.

## Recovery and withdrawal

A cancel ends the open run of its request. One that arrives before the run is opened is kept, and that run does not
start. One that arrives after the end changes nothing. A run also ends when the host's clock is set back, because its
grant would otherwise last longer. A full disk gives no result: the guest ends, and the next supervisor closes the run.

Starting a supervisor ends whatever an earlier one left running and closes those runs as `run_interrupted`. Their
tickets stay spent. It does so only if the process that opened each run is certainly gone: the journal notes its number,
its start, its process namespace and the boot. If one may still live, for example beside a restored copy of the journal,
nothing is touched and the supervisor refuses with `supervisor_busy`. A run never takes over a group that exists already. This was tested by killing the supervisor at eight points of a run, and during its proofs. To
withdraw the runner, engage the halt and remove entries from `commands.v1.json`: a changed entry voids its approvals.
