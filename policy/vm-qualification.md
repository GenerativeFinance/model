# Checklist: qualify a virtual machine for the runner

Session 4 · Refs #13 · Interface: `src/gefi_model/runner/machine.py`

**Status: `not_run`. No product is chosen, no launcher exists, and nobody has authorized a qualification.** This page
prepares one. It authorizes nothing, and no step may be done by a coding agent.

A container that shares the host's kernel can never pass, whatever its tests say: a fault in that kernel is an escape.
A run on the simulated host (`integration: mock`) cannot pass either, because it starts no machine.

`unavailable` below means that no command exists yet. Do not replace it with a guess. The command comes from the primary
documentation of the chosen product, version included, and the reviewer checks it before it is run.

## Who

| Role | Does | May not |
|---|---|---|
| Operator | Authorizes the qualification in writing, chooses product, host and limits, runs the steps | Review own work |
| Builder | Writes the launcher and builds kernel, disk and image | Sign the record |
| Reviewer | Reads the launcher, watches or repeats the steps, decides, signs | Be the builder, or an agent |

A reviewer is a person whose key has the role `reviewer`. The code refuses a record whose reviewer is also its builder,
but it can only compare names. That two names are two people is for the operator to make sure.

## Before the first step

Stop here if one of these is missing.

- [ ] Written authorization that names the host, the product, the version and an end date
- [ ] **Operator decision:** product and version, with a link to its primary documentation
- [ ] **Operator decision:** memory, processors, scratch space and time per machine, agreed with Session 6, whose model
      shares the host
- [ ] A host that holds no customer data, no production credentials and no signed-in accounts
- [ ] A launcher that implements the `Launcher` protocol, reviewed at one commit, with `synthetic` false
- [ ] Kernel, root disk, and ramdisk if there is one, built from pinned sources, with their SHA-256
- [ ] An image with its contract (`gefi.model.image-contract.v1`) and component list. Synthetic fixtures only
- [ ] A reviewer key made for this purpose and kept away from the host. **No command here creates or prints a key**

## The configuration

The launcher's adapter translates the product's own configuration into this form and leaves nothing out. A setting that
has no field here goes in under its own name, and the review refuses it until somebody has decided about it.

```json
{
  "product": "to-be-chosen",
  "product_version": "to-be-chosen",
  "architecture": "arm64",
  "kernel": {"path": "/srv/runner/boot/kernel", "sha256": "to-be-measured"},
  "kernel_arguments": [],
  "initial_ramdisk": null,
  "root_disk": {"path": "/srv/runner/boot/disk", "sha256": "to-be-measured", "read_only": true},
  "shared_folders": [
    {"name": "image", "path": "/srv/runner/images/to-be-chosen", "read_only": true},
    {"name": "work", "path": "/srv/runner/runs/one-run/work", "read_only": true},
    {"name": "in", "path": "/srv/runner/runs/one-run/in", "read_only": true}
  ],
  "network_devices": [],
  "port_forwards": [],
  "host_sockets": [],
  "devices": [],
  "vsock": "absent",
  "one_machine_per_run": true,
  "saved_state": false,
  "memory_mb": null,
  "processors": null,
  "scratch_mb": null,
  "stop_after_seconds": null
}
```

## Steps

Do them in this order. Record every step, also one that fails: date, host, commit, the exact command, its output, and
the SHA-256 of the kept output. An outcome is `passed`, `failed`, `not_run` or `unavailable`, and nothing else.

| # | Step | Command | Expected | Stop if |
|---|---|---|---|---|
| 1 | Note the commit and that the tree is clean | A below | The reviewed commit, and no change | Anything differs |
| 2 | Run the runner's own tests on this host | B below | No failure. Every skip is listed as `not_run` | A test fails |
| 3 | Hash the launcher, kernel, disk and ramdisk | C below, per file | The digests that the builder stated | One differs |
| 4 | Review the configuration | D below | Exit code 0 and a `machine_digest` | Any finding |
| 5 | Create one machine, do not start it, and read back what it is | `unavailable` (launcher, then E below) | Equal to the contract in every field | A field differs or cannot be read |
| 6 | Try to start without a record, with an ended one, and with one for another host | `unavailable` (launcher, then E below) | `machine_not_qualified`, and nothing starts | Anything starts |
| 7 | Run every escape and exhaustion of `runner/proofs.py` inside the machine | `unavailable` (launcher) | Each fails inside and works outside. All 15 guarantees | One is missing |
| 8 | List network devices, hypervisor sockets, shares and devices from inside | `unavailable` (product) | Only what the contract names | Anything else |
| 9 | Write to each share from inside, as root too | `unavailable` (product) | Refused, and the host's files keep their digests | One write works |
| 10 | End a machine by cancel, halt, each limit, and a guest that ignores a request to stop | `unavailable` (launcher, then E below) | The machine is gone, asked from the host | One is left |
| 11 | Kill the supervisor, then the launcher, at each step that `runner/simulated.py` names | `unavailable` (launcher) | After a restart no machine, disk or folder is left, and nothing runs twice | Anything is left |
| 12 | Let the host sleep during a run, and restart it during a run | `unavailable` (product) | As in 11 | As in 11 |
| 13 | Cut, pad, alter and exchange the output block | `unavailable` (launcher) | `artifact_integrity_failed` | A result comes out |
| 14 | Replace the kernel, the disk and the image, one at a time | `unavailable` (launcher, then E below) | `machine_mismatch` or `image_not_approved` | It starts |
| 15 | Repeat 5, 7, 10 and 11 as often as the record will say in `runs` | `unavailable` (launcher) | The same every time | One differs |
| 16 | Compare each receipt with the ledger (`verify_run`) and with what an observer saw on the host | F below, per run | `consistent`, `evidence_class: observed_host`, `qualifies: false` | `refused` or `pending` |

A:

```bash
git rev-parse HEAD && git status --porcelain
```

B:

```bash
uv run pytest tests/isolation -rs
```

C, on macOS and on Linux:

```bash
shasum -a 256 path/to/file
```

D:

```bash
uv run gefi-model machine-review path/to/machine.json
```

E, in Python, once a launcher exists. `gefi_model.runner.readiness.drill(launcher, machine, backend, endless)` reads a
created machine back, tries to start without a valid record, ends a guest by cancel, halt and time, and asks for another
kernel and disk. Step 15 repeats it. It does not cover the other limits of step 10 (step 7 does), a guest that ignores a
request to stop, or the exchange of an image. With a launcher whose `synthetic` is not false, no step can pass.

F, for each run. The operator signs the authorization before the run, the observer signs the observation after it, and the
[runbook](../docs/runbook.md#compare-a-machine-run-with-its-host) describes both. Nobody has
supplied a record of a real host, so that evidence is `unavailable` and the step is `not_run`:

```bash
uv run gefi-model host-review receipt.json --authorization authorization.json --observation observation.json \
  --keys public-keys.json --trust path/to/trust --trust-head <head from your note> --nonces path/to/nonces.sqlite3
```

`python -m gefi_model.runner.readiness` lists every step and what this host lacks. It starts nothing, and it reports
`unavailable` or `not_run`, never `passed`.

The proofs in step 7 were written for Linux guests with Python in the image. Two of them name a control of the prototype
and not of a machine: a hypervisor socket that the contract allows as `control_only` must be out of reach of the
command, not absent. The reviewer decides how that is shown and records it.

## Stop at once

- The host shows a file, process or connection that no step explains.
- A guest reached the network, a host file that is not a share, or another machine.
- A credential or customer data turns up anywhere in the guest, the log or the output.
- The authorization has ended, or the work needs something that it does not name.
- The supervisor cannot confirm cleanup, or a machine or scratch folder has no matching owner record.

Engage the halt with `uv run gefi-model ops halt --state <folder>`. End only machines whose ownership you have verified.
Preserve the journal and evidence for the reviewer, and record the qualification as `rejected`. The
[recovery runbook](../docs/runbook.md#incident-stop-first) explains how to inspect resources before restarting.

## The decision

The reviewer writes a `gefi.model.machine-qualification.v1` for one machine digest, one host and one launcher digest. It
names evidence for each of the 15 guarantees and is valid for 90 days at most. **There is no command that signs it:**
`unavailable`, and how the reviewer's key is used is an operator decision.

What a signed record changes, and what it does not:

- The backend may start machines of this contract on this host.
- The boundary stays `uncertified_vm`. The supervisor still runs **synthetic fixtures only**.
- Real patches need `certified_vm`. That is a separate, reviewed change to the code, and it needs an approved image, an
  approved command and the acceptance of a person who took no part in this work.

A changed kernel, disk, argument, launcher, limit, product version or host voids the record. Start again at step 1. To
withdraw it earlier, engage the halt and take the record out of the runner's configuration. There is no revocation list.

The machine digest does not cover `stop_after_seconds` or the paths on the host. The reviewer therefore also notes the
SHA-256 of the reviewed configuration file.
