# Job reliability and release evidence profile

Session 4 · Refs #20 · Product pin `GenerativeFinance/gefi@a81d26931d59006789e1157a0260df00c39da205`

Two read-only reviews. Neither can provision, deploy, run a workflow or reach a network, and a test checks that.

```bash
uv run gefi-model job-review cases/jobs/captured/stale-finalization.json
uv run gefi-model release-review cases/jobs/releases/clean.json
```

| Command | Exit code 1 | Never says |
|---|---|---|
| `job-review` | A recorded decision breaks a rule | That a platform is reliable |
| `release-review` | Nothing positive can be said | That a live system matches, or is ready |

## Who decides what

Each action has one authority. A record from anyone else is `wrong_authority` and changes nothing.

| Authority | Decides | Does not show |
|---|---|---|
| Job database, one transaction per decision | Cap, admission, claim, lease, stage, cancellation, publication, costs, settlement | That the result's bytes exist |
| Object store | That bytes were stored, read back or removed | That a result was accepted |
| Supervisor | That a worker stopped | The job's stage |
| Queue | That a message was sent | That a job was claimed |
| Provider | What it invoices | What the job settled for |
| Placement owner | The approved region | – |
| Worker | Nothing. Its report is a claim | – |

Each authority has its own sequence, and clocks of two authorities are never compared. A decision names the outside facts
that it used in `relies_on`. The order of events in the file means nothing.

`deliveries` is 1 only if the database accepted a result **and** the object store has its bytes. A cost that nobody
recorded is null, never zero.

## Evidence

| Set | What | Class |
|---|---|---|
| `captured/`, 16 traces | Answers of GeFi's real coordinator, output store and spend cap on PostgreSQL 16 | Mock: the queue, supervisor, object store, prices and placement are stand-ins |
| Random sequences, not committed | 240 traces of 36 commands each. The replay agreed with every answer | Mock, as above |
| `cases.v1.json`, 81 cases | The 16 as they are, and 65 altered copies | Mock |
| `releases/clean.json`, and altered copies in the tests | Synthetic release evidence | Mock |

The captures used pull requests 1924 and 1933 merged locally. GeFi's own 25 tests of the three parts passed on that
merge. **At the pin nothing in the running platform calls this code**, so it says nothing about a live system. Both runs
used Node 22, while the product names Node 24. The author of the rules also wrote the cases.

To capture again, install GeFi's `platform/` dependencies and create an empty local database for each run:

```bash
tsx cases/jobs/capture.mts <platform folder> postgres://<user>@127.0.0.1:5432/<empty>_test <output folder> [<seed> <count>]
```

```bash
GEFI_MODEL_PRODUCT_REPO=/path/to/gefi GEFI_MODEL_JOB_TRACES=<random traces> uv run pytest tests/isolation/test_jobs.py
```

## Found on the way

For the product's owners. Nothing was changed there. Each row cites entries of [`sources.v1.json`](sources.v1.json).

| Observation | Sources |
|---|---|
| **A redrive reserves the approved funds without a slot.** Pull request 1922 checks the policy again on a redrive, and in 1933 that check also reserves. The document says that a job gets both or neither. It shows only when the two are combined: see `expired-dispatch` | `redrive-checks-policy`, `policy-check-reserves`, `funds-and-slot` |
| Such a reservation does not expire with its quote. The job can be claimed later without a new approval | `policy-check-reserves` |
| The deploy job builds again. It does not deploy the bytes that `verify` checked | `deploy-rebuilds` |
| The deploy's health check does not name a version, so a green deploy does not show which version answers. The version read-back exists as code, and the workflow does not call it | `health-has-no-version`, `readback-names-version` |
| Workflow service images use tags, such as `postgres:16`. Actions are pinned to commits | `service-image-by-tag`, `action-pins` |
| No recovery exercise has run, and the recovery targets are hypotheses | `no-recovery-exercise`, `recovery-targets` |

## Limits

- `proposals` lists what a person could do. Nothing carries it out.
- Refusals over capacity, rights or budget are taken as recorded, because a trace does not hold those facts.
- A trace covers one job. Limits across jobs, such as the shared budget, are not replayed.
- Signatures are not checked. The review compares records with each other, and a consistent forgery passes.
- The workflow scan reads lines, not YAML. It reports a value that it does not understand as mutable.
- The storage trial in pull request 1921 was read, not replayed. It keeps PostgreSQL as the reference.
