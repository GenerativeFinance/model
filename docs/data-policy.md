# Data policy: what may influence an answer

Status: Proposed · Refs #4 · Product pin `a81d26931d59006789e1157a0260df00c39da205`

Research can inform an answer, a repair or an experiment only after someone other than its author has admitted it, for a
use that its source allows. The amount of research collected is not evidence of anything.

## Five systems

Each system has its own SQLite file, stamped with its type. A file opened as the wrong system is refused.

| System | Holds | Leaves by | Module |
|---|---|---|---|
| Research | Sources, rights, claims, decisions | `ResearchStore.serve`, with standing and citations | `knowledge/research.py` |
| Repository | Locations of symbols at one exact commit | Lookup at that commit only | `knowledge/memory.py` |
| Task memory | Notes of one task, for at most 7 days | An AI-generated candidate claim, never directly | `knowledge/memory.py` |
| Experience | Repair lessons and their receipts | See [lesson-review.md](lesson-review.md) | `experience/` |
| Evaluation | Protected tasks and answers | Never. Others see opaque references and a yes/no guard | `knowledge/holdout.py` |

The evaluation session keeps the tasks and answers. This repository defines only the reference and the guard.

## Kinds of claim stay apart

| Kind | Proof required | Served as |
|---|---|---|
| Research proposal | None beyond its citations | `proposal` |
| Accepted decision | Authority and digest of the decision record | `accepted_decision` |
| Implementation fact | Repository, commit, path and blob | `implementation_fact` |
| Reproduced result | Receipt and the executor's identity | `independently_reproduced` |

Every kind except a proposal written or imported by a person needs a separate verification before admission. Anything
AI-generated needs one too, whatever its kind. After verification a proposal is still served as a proposal.

## Who does what

`AdmissionPolicy` lists four roles, and nobody may hold two: producers, verifiers, reviewers and rights officers. Even
if roles are reassigned later, an author can never verify or review their own claim, and an executor can never verify
their own result. Names are compared without case. Changing the policy makes earlier decisions stale. Callers must authenticate people; this code does not.

## Rights

Six rights are decided one at a time, for one source revision, with a basis and an expiry. They match the product's
[`store/rights.py`](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/ci/intelligence/store/rights.py).

| Use named in #4 | Rights needed |
|---|---|
| Storage | storage |
| Embedding | storage, index |
| Retrieval | storage, index, rag |
| Export | storage, redistribution |
| Training | storage, training |

- Absent, unknown, denied and expired all mean no. Each has its own reason code.
- Being able to open a link is not a basis for a right, and the contract cannot express it as one.
- A claim with several sources, or derived from other claims, has only the rights that all of them have.
- A new revision starts with no rights.
- A decision older than the current one is refused, so sending an old grant again cannot undo a denial.

## What stops a claim

These are checked on every read, so nothing depends on an update having reached every copy.

| Event | Effect |
|---|---|
| Right denied or expired, source not rechecked in time | Withheld until fixed. Changed rights also need a new review |
| New source revision | Claims on the old revision stop |
| Open contradiction | Both sides are withheld. An accepted decision keeps standing, marked contested, against mere research |
| Lost contradiction, refutation | Withheld |
| Superseded | Withheld, with everything derived from it. Only a decision can replace a decision, and a proposal replaces only a proposal |
| Text becomes protected evaluation content, or the guard is missing | Withheld |
| Revoked | Withheld with every descendant: claims, chunks, caches, lessons, datasets, models |

Revocation can also purge the text, at once or later. `revoke` refuses an unknown item. After restoring an older
backup, use `block_unseen` for items that were withdrawn since and that the backup does not hold. A tombstone keeps the digest, the cause and the time. Unrelated records are untouched.
A cache must register its parents and call `node_problems` before each use. `epoch` changes with every recorded event that
could remove something. Expiry and a new policy are not events, so checking `epoch` alone is not enough.

## Audit

Every change appends one event that names its predecessor's digest. The events hold codes and digests, not research text.
Editing an event breaks the chain. Removing the newest events does not, so record `audit_head` somewhere else and pass it
to `verify_audit`.

## Master Register

`knowledge/register.py` reads an export with the 22 resource and 13 evidence columns of the product's register contract.
It never writes to the sheet.

| Column | Becomes |
|---|---|
| Agent, Wave, Source file, Entry ID | Record identity. The first two with the Entry ID are not unique in the live sheet |
| Official URL, Version / revision, License | Exact-match key for merge proposals |
| The five rights columns | `unknown`, whatever the cell says. A rights officer decides |
| Verification, Acquisition | Kept as text. They do not advance any state |
| Everything else | Kept as written, for the reviewer |

Rows with a formula, a missing identity, a wrong width or a conflicting identity are set aside with a reason. No row is
dropped silently. Matching rows become proposals that a reviewer decides; similar titles never do. The six merges in the
product's review packet remain open decisions.

On 2026-12-24 a read of the live register found no resource with a verified right for any use. Under this policy, nothing
from it can be admitted yet.

## Mapping to the product's transitions

| Product `knowledge/admission.py` | Here |
|---|---|
| submit | `submit`, always a candidate |
| review, admit | `verify` by a verifier, then `decide` by a reviewer |
| retire with a successor | `decide` on a claim that lists `supersedes` |
| retire | `revoke` |
| attest | Not implemented. There is no release that needs it |

## Limits

- Files are private to the user (mode 0600) and refused inside a Git worktree. They are not encrypted by this code. Use an
  encrypted volume.
- The holdout guard finds copies and close edits (half of the five-word windows). A protected text needs at least three
  words; protect shorter answers by digest or family. It does not find paraphrases or
  translations.
- Purging clears the database file. It cannot reach backups or copies that someone else made.
- Principals are names, not proofs of identity.

## Check it

```bash
uv run pytest tests/knowledge
```

To withdraw this module, delete its state directory and revert the pull request. No other module stores its data.
