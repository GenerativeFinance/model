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

## Private files

Issue [#188](https://github.com/GenerativeFinance/model/issues/188). Code: `knowledge/private.py`, used by every store.

A database is made empty with mode 0600 before SQLite opens it, so no byte of it was ever readable by another account.
Its journal, WAL and shared-memory files get the same mode. SQLite's temporary files stay in memory, because their usual
directory may lie on a disk that is not encrypted.

| Checked before every open | Refused with |
|---|---|
| The directory belongs to you and has no rights for others | `state_directory_foreign`, `state_directory_not_private` |
| Nobody else can rename an entry on the way to it. A sticky directory such as `/tmp` is fine | `state_parent_writable_by_others` |
| No links, except those that root made on the way | `state_path_is_link`, `state_file_is_link` |
| The file and its sidecars are plain files with one name, yours, mode 0600 or less | `state_file_unexpected`, `state_file_foreign`, `state_file_not_private` |
| No journal or WAL without its database | `state_sidecar_without_database` |
| The file is still the same after SQLite opened it | `state_path_changed` |
| It is outside any Git worktree | `state_inside_git_worktree` |
| It is a database, and not locked for longer than five seconds | `store_unreadable`, `store_busy` |

- Drive previews use read-only connections for existing databases. They verify the migration ledger without
  applying changes and refuse sidecars before opening a preview. An absent database is represented in memory.
- **A refusal changes nothing.** There is no automatic `chmod`: who could read a file until now is for you to judge.
- State from an earlier version usually passes. If `state_directory_not_private` appears, look at what lies there, then
  run `chmod 700` on that directory yourself.
- **To restore a copy**, put it into a new, empty private directory and give it mode 0600. Beside an old journal, SQLite
  would play that journal into the restored file.
- **Not covered:** root, other programs of the same user, access control lists, and network file systems that report
  another owner or mode. File modes are not encryption. See [Encryption](drive-import.md#encryption).

Other sessions own their stores and apply the same rules there. Two points are easy to miss:

- Do not open an existing database just to look at it. Closing any handle on it drops all SQLite locks that the process
  holds on that file.
- Ask whether the file is new again under the write lock, or two programs that start together will both create it.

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

## See the state

```bash
uv run gefi-model knowledge-status
```

It counts sources by freshness (`fresh`, `due_soon`, `stale`, `revoked`), claims by recorded state and by first reason
for being withheld, groups with the same content, and open contradictions by class. It also checks that each database
belongs to one system and that no evaluation data lies beside research.

| Class of contradiction | First step for the reviewer |
|---|---|
| `not_the_same_time` | Check whether both hold, each in its period |
| `revision_changed` | Read the current revision again |
| `decision_challenged` | Ask the owner of the decision |
| `weaker_kind` | Verify the proposal or reject it |
| `same_standing` | Have both checked independently |

The class is a reading order. Only a reviewer resolves a contradiction. `status.graph` gives sources, claims and
derivatives with their links, for a later knowledge graph. It names sources, so it is private, and each node says whether
it may be used now.

`status.release_terms` gives a reader of one revision, such as a retrieval library, what it has to respect: the digest,
when it was known, how long it is fresh, until when it may be read, and when it was withdrawn. Research sources have no
workspace, so that field is null and must not be read as shared.

## Specialist catalogue

`knowledge/catalogue.py` answers which research ID is which specialist (issue #35). The product owns the canonical IDs.

- Every source is an export of rows with seven fixed columns. Another column refuses the table, so an answer or a score
  cannot travel with an identity.
- Reported and never repaired: lookalike IDs, repeated or conflicting rows, sources that disagree, unknown parents,
  extension cycles, unclear versions and withdrawn parents. Records with the same title become proposals for a person.
- `reconcile` compares the claimed 92 originals, 168 proposals and 140 extensions with a complete export. Without one,
  the count is null and the state is `unavailable`. An export says which kinds it covers. **Present state:** the
  product's own list agrees with the 92 originals. No register of proposals or extensions has been read.
- `eligibility` is computed at each call. A profile has no field that could enable it. Anything not proven disables:
  identity, source rights, engine, datasets, contracts, tools, and an independent evaluation that is current and real.
  Its receipt must say that it passed, and name the exact runtime binding and the runtime profiles that were evaluated.
  This side cannot compare those digests with a running specialist. The runtime of session A does that.
  Every source behind the identity counts, also one that the profile does not cite.
- `knowledge/offer.py` answers for one tenant, model, version and purpose. `changes` names the later times at which an
  answer can change by itself, and `revision` changes with every write. An empty list grants nothing.
- Each version needs `version-terms.v1` from a rights officer who is not its author: licence, tenants, purposes and end.
  Without them the answer is `version_terms_missing`. `offer.evidence` collects the facts for a marketplace review. It
  cannot say approved or published. `users_of` names what depends on a dataset that was withdrawn.

### What the product records about each version

`gefi-model register --crosswalk` of session C exports the names and states of every version at one product commit. This
command joins them to the catalogue:

```bash
uv run gefi-model specialist-versions --map /tmp/map.json --crosswalk /tmp/crosswalk.json --repo ../gefi
```

- Names are joined only when they are equal. A proposal or extension with the name of a product model is reported as
  `proposal_uses_product_name` and does not become one.
- A version is `recorded` only when its declaration was verified, its experiment passed, all its files are there and its
  name stands for nothing else. Otherwise it is `unavailable`, with every reason. A route does not replace a record.
- **`recorded` is not an approval.** No file of the product records one, and an export that claims one is refused.
- `--previous` takes the export of an earlier commit and says what was added, is gone or changed.
- Counts go to stdout. The rows go to `<state dir>/library/versions.json`, because registers can name unpublished models.

On 2026-12-28, at product commit `1d9fd970`, it found 92 models and 151 versions. 17 versions are `recorded` and 134
`unavailable`: 121 have no passed experiment, 26 lack files and 2 share a name. **Of the 10 versions that the product
routes, 8 are `unavailable`.** Since `a81d2693`, 38 versions were added and none is gone.

The export is still a draft of session C ([pull request 160](https://github.com/GenerativeFinance/model/pull/160)). Another
format is refused.

### Specialist library

`knowledge/library.py` turns the product's records into one card for each definition. Run it again whenever the product
or a register changes:

```bash
uv run gefi-model map models --repo ../gefi > /tmp/map.json
```

```bash
uv run gefi-model specialist-library --map /tmp/map.json --repo ../gefi --previous experiments/adaptation/specialist-library.json
```

It prints counts and digests only. The cards, readable pages and the catalogue go to `<state dir>/library`, private to
the user. Add `--registers list.json` when a person who may read a register has exported it.

A card gives twelve sections, and each is stated, partly stated, not stated, not decided or contradicted. **What nobody
stated stays empty.** `qualified` is always false. `experiments/adaptation/specialist-library.json` has the counts for
one product commit: 92 definitions, 21 without an engine, no concepts and no rights for any.

`knowledge/assembly.py` puts one specialist together from admitted claims, declared engines and evaluation needs. It
names everything that is missing, and a withdrawn source, a changed engine or an expired right shows at the next call.

## Financial datasets

`knowledge/tabular.py` checks rows and selects views. `knowledge/datasets.py` admits them (issues #36 and #37).

| Use of data | Rights needed |
|---|---|
| Research, retrieval | storage, index, rag |
| Computation | storage, commercial |
| Export | storage, redistribution |
| Training | storage, training |

- One delivery is one file with its own source record. Its bytes must match the registered digest.
- A bad row is set aside with a reason. Whoever admits the delivery names the digest of the rows that were left out.
- Each dataset has one tenant and fixed purposes. For another tenant it looks as if it did not exist.
- A specialist's need is met only by data of the same tenant and purpose. A dated need also takes a frozen `received`
  view that is usable now. Synthetic data never meets a need, and a renewed right does not bring erased rows back.
- Amounts are decimal text in the one unit that the field allows. Two values for one moment give no value.
- A view fixes the cutoff, the purpose, the entities, fields and periods, and records digests, exclusions, missing,
  retracted and stale values. It holds no value itself.
- With basis `received`, only what was admitted before the cutoff counts, so nothing that comes later can change the
  view. With basis `published`, the source's own dates count. That is a reconstruction, and `replay` says when it changed.
- An input and its target are frozen apart and paired by lineage, see below.
- Withdrawal, an expired right, a changed permission or incomplete evidence each refuse the view when it is opened.

`dataset`, `view` and `profile` contracts are not in `schemas/` yet. That needs the workspace session's agreement.

### Pairing an input with its target

The same observation can arrive under another source, dataset, field or entity name, or inside derived data. `Pairing`
compares observations by what has been **stated and approved** about them, never by equal numbers:

- `SourceFamily`: which body of observations a source repeats, and whether it is first-hand or derived.
- `DatasetMeaning`: what every field of a dataset measures, which list its entity names come from, and the name of each
  entity in that list, also when it is the same.

A producer states it with the digest of the evidence, and another person approves it. A new approval replaces the old
one. Both belong to one tenant.

| Outcome | Reason | Meaning |
|---|---|---|
| Refused | `target_in_input` | The target observation is in the input, or in the data the input was made from |
| Refused | `target_derivable` | It follows from the input: by one or several totals together, or as data made only from known data |
| Refused | `target_not_later`, `roles_wrong`, `target_is_an_assumption` | As before |
| Refused | `view_unknown`, `derivative_revoked` and the other view reasons | The view is not usable, or not yours |
| Unverified | `family_missing`, `mapping_missing` | Nobody has approved a statement |
| Unverified | `origin_missing`, `origin_not_stated` | Statement and recorded origin of derived data disagree |
| Unverified | `entity_scheme_differs` | One family, but two lists of entity names |
| Unverified | `entity_not_stated` | An entity that the approved statement does not list, perhaps under an alias |
| Unverified | `derivable_across_families` | It would follow if the parts of a total came from several families |
| Unverified | `copy_not_stated` | The same record stands under two identities, so a statement is missing or wrong |
| Unverified | `target_origin_in_input` | A derived target was made partly from known data |
| Unverified | `lineage_cycle`, `lineage_too_deep` | The origins cannot be followed to their end |

Only `verified` is usable. `confirm` asks again before each use and refuses `pair_changed` after any correction,
withdrawal, right or lineage revision. The decision (`pair-decision.v1`) holds digests, counts and codes only.

Bindings from before this rule are `unverified`. `review` reports what the present rules say about them and writes
nothing. To go back, use no pair at all: an unproven pair is never a fallback for a refused one.

Limits: a copy with rescaled values **and** a wrongly approved family is not found. Neither is a period that was given
another date. Sums are followed only where the table rule states them. `experiments/adaptation/pairing-cases.v1.json`
holds a passing, an unverified and a refused example of each kind
(`uv run python tests/knowledge/pairing_cases.py` writes it again).

### One state of rights for every reader

`knowledge/rights.py` answers for one tenant, purpose and use whether a view, a specialist or something built from
knowledge (a brief, an answer, a cache) may be read now. The answer is a `rights-state.v1`.

| Field | Meaning |
|---|---|
| `state`, `reasons` | `allowed`, `denied` or `unavailable`. The last two always have a reason |
| `catalogue_sha256`, `research_head`, `data_head` | The one revision of all stores, policies and guards that was read |
| `evaluated_at`, `next_change` | From when, and the first moment at which it can change by itself |
| `needed_clearances` | What a reader must hold to see the fields behind an allowed answer |

- Ask `current` before **every** use of a kept answer. It is false after any write, at `next_change`, when the clock went
  back, for a reader without the clearances and when a store cannot be read. Then ask `state` again. A list of future
  dates alone would miss a withdrawal.
- `current` speaks only about the subject and the use in the record that it is given. **Key a cache on tenant, purpose,
  use and subject**, or an answer for one use is served for another.
- `unavailable` is not `denied`, and neither is an answer to serve. `changed_meanwhile` comes after three interrupted
  tries, `store_unavailable` at once. Ask again later.
- Derived data falls with every view that it was made from: when that data ends, is erased, loses a purpose or a right,
  or its permissions change. It serves no use that the terms of an origin leave out. Its own rows are not erased by this.
- A brief is judged by the nearest data behind it, exactly as that data would be if it were asked for itself. So a view
  and a brief on it agree, and a delivery that nobody admitted carries no brief.
- What another tenant owns looks as if it did not exist. `summary` is the only form for a reader outside the tenant.
- **Whose knowledge it is:** a source belongs to the tenant that loaded it as data, also for a brief that quotes the
  file directly or through a claim. A source that nobody loaded belongs to the project, and every tenant may use what
  rests on it. Private knowledge of one tenant therefore has to be loaded as data, or kept in a store of its own.
- `affected` names all that stands on a dataset. `narrow` lets a rights officer take purposes away, never add one.
- A withdrawal deletes no record of what was read before. A correction of a target leaves the input as it was.

`experiments/adaptation/rights-cases.v1.json` has the expected states of a whole chain before and after eight changes.
With 400 specialists and 1,000 observations, checking a kept answer took 1 ms (95th percentile) and none stayed stale.

### Data products

`knowledge/products.py` has seven kinds with a small standard table each: time series, statements, corporate finance,
market observations, scenario assumptions, research results and model evaluations. `data-product-terms.v1` fixes the uses,
the fields that need a clearance, the greatest age and how long a delivery is kept.

- The narrower of the owner's terms and the source's rights wins. Evaluation data never serves training or retrieval, and
  assumptions never serve training.
- Data made from other data names the views it came from, and a withdrawal reaches it. It inherits their restrictions.
- `history` shows each value with its corrections. `quality` counts without showing values. `dependents` names the views
  and datasets behind which a delivery stands.

```bash
uv run gefi-model data-quality-drill
```

The drill plants known defects in invented tables. The row checks set aside every wrong row of 12 kinds and no row of
good data. Two more kinds show only beside the history, see below. One author wrote the checks and the defects, so this
qualifies nothing. The result is in `experiments/adaptation/data-quality-drill.json`.

### Findings beside the history

A row that is proven wrong is set aside. A delivery that only **looks** wrong beside earlier data waits: `decide` refuses
`findings_not_acknowledged` until the reviewer names the `findings_digest`. No row is changed or removed, and the digest
changes when the history does. `waiting` lists all this without a value, and `inspect` names the records.

| Finding | What was seen |
|---|---|
| `scale_suspected` | All values of one unit and period are at least 32 times larger or smaller than those around them |
| `corporate_action_suspected` | All prices changed overnight by the same whole factor, from 2 to 20 |
| `correction_breaks_order`, `correction_breaks_total` | With the values that were not corrected, before or after it, the table no longer fits |
| `currency_not_in_origin` | Derived data has a currency that the views it was made from did not take |
| `period_irregular`, `period_gap` | A period does not follow the monthly, quarterly or yearly rhythm, or one is missing |
| `entity_missing`, `field_missing` | Someone or something from the last period is absent in the next one |
| `delivery_stale` | The newest period is older than the terms allow |

`restated` and `backfilled` are notes and hold nothing. `backfilled` rows claim to have been known earlier than data that
arrived before them, so a view with `basis: published` changes.

**Not seen:** a first delivery that is wrong as a whole, because nothing is there to compare it with
(`compared_with: 0`), and a wrong currency under the right label. **False alarms:** a merger can look like a wrong scale.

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

### Before an export is read

```bash
uv run gefi-model register-intake <private folder>
```

A person who may open a register exports it into a folder outside any Git worktree and writes `package.json` beside it:
the source ID, title, exact revision, dates, owner, domain, digest and row count of each file, and which registers were
expected. The command compares this with the bytes, with the last good package and between registers. It fetches
nothing, prints counts and codes, and keeps the report private.

- Problems: `file_absent`, `content_differs_from_statement`, `row_count_differs`, `revision_ambiguous`, `not_complete`,
  `same_revision_other_content`, `same_content_as_another`, `older_than_previous`, `exported_in_the_future`,
  `rows_unaccounted` and the codes of the readers.
- Rows whose identities become one name, such as the agents `team a` and `team_a`, are set aside as
  `ambiguous_identity`. A file in the folder that `package.json` does not describe keeps the package waiting.
- An expected register that did not come is `absent`. Its entries are unknown, not zero, and none is made up.
- `ready_for_review` is no admission. A rights officer and a reviewer still decide.
- Each domain has its own knowledge system: financial research, engineering knowledge, model evaluation and approved
  lessons. A file of evaluation data is not parsed here, because it belongs to the custodian.

**Present state:** no export has been provided. The 168 proposals and 140 extensions remain unverified.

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
  encrypted volume; a live import refuses otherwise. See [drive-import.md](drive-import.md#encryption).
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

## Point-in-time market observations

[`DatasetStore.market`](../src/gefi_model/knowledge/market.py) adds market tapes to the private dataset database.
The Python record types live in [`knowledge/market_records.py`](../src/gefi_model/knowledge/market_records.py).
A series fixes its provider, instrument, geography, unit, price basis, permitted uses and calendar revision. Its
definition is scoped to the authenticated tenant and project. A producer stages exact source bytes in
`gefi.market-tape.v1`, then a separate reviewer admits that particular digest. The registered tape carries the tenant,
project and series digest. Each source ID represents one immutable tape. Later financial vintages arrive in new tapes;
the research store's source revision still identifies the exact bytes within each tape.

A market value has an effective date, an optional reference-period start, and either a UTC publication instant or a
publication day in the series timezone. The store records receipt and admission separately. A value or event has a
vintage and a consecutive revision number within its observation key. Revised records retain their predecessor.
Observed and simulated records use separate keys. A revised target carries its revision and the full source record.

| Mode | Record selection | Eligible roles |
| --- | --- | --- |
| `as_received` | Publication and admission occurred by the requested cutoff. | Historical input, research, target |
| `as_published` | Reconstruct the vintage published by the cutoff using evidence admitted by the time of the read. | Research, target |
| `latest` | Use the latest admitted vintage known at read time for dates within the requested historical window. | Research and computation for research or targets |

The caller must supply a purpose and use allowed by the series, the corresponding `market:<mode>` clearance, and
current source rights. `market:adjusted` permits vendor-adjusted series and `market:simulated` permits the simulation
lane. Historical inputs require the observed lane and `as_received`. Simulation is available only in a mock store.
Target views are limited to research and computation. Experimental consumers must still establish input–target
independence. The legacy `Pairing` API accepts its own admitted dated-view IDs, so a market digest cannot stand in for
an independently verified pair.

### Calendars, amounts and events

The calendar supplies IANA timezone, weekdays, holidays and special closes. Daily market values become eligible at or
after the market's own close. A day-only release becomes available from the next local midnight in a day-resolution
request. Intraday requests omit a winning day-only revision, including when there was an earlier timestamped vintage.
Ambiguous and nonexistent local market clocks fail with `market_clock_ambiguous`. For reproducible replays, use the
same timezone database. A changed calendar definition needs a new revision and explicitly selected series.

Exact amounts use decimal strings. The FX helper returns the exact reciprocal as a rational number and reverses the
units. A rate names its tenor. Split ratios, per-share dividends, contract rolls and membership changes are separate
dated events. An announced event enters a window once it is both effective and known by the relevant cutoff.
Delisted instruments retain their historical values and membership events. Consumers can request the earlier membership
events needed for their starting state. Raw prices and vendor-adjusted prices have separate series identities. Adjusted
values require a declared adjustment horizon at or before publication. Provider-specific adjustments remain an
independent review responsibility. The store supplies event evidence and exact FX inversion. It applies no split,
dividend or roll adjustment to a price. Missing eligible sessions are explicit. Macro missing periods are source
records because macro releases use irregular schedules. There is no forward fill.

Use one provider per request. A second alias for the same provider's economic series and calendar revision is refused.
Cross-provider equivalence, a derived membership index, multi-asset alignment, exchange calendar certification,
subdaily trade bars and live provider adapters are downstream work. Experimental consumers can align closes and join
historical membership from the returned evidence under their own reviewed protocol.

### Replaying and withdrawing a window

Use `data.market.select(access, series_id, request)` to read a window. Keep `window.receipt` and call
`data.market.open(access, receipt)` just before use. The economic digest covers the selected records and missing
sessions. The authority digest binds the policy and the exact source tapes and rights decisions. A later event in the
same tape can leave historical financial values identical while changing the registered source evidence. When a chosen
source is withdrawn, a warm read fails with its current rights error, such as `source_revoked`. A changed selection or
set of decisions yields `market_window_changed`; an authority change during a read yields `market_authority_changed`
and the caller can retry. If necessary, an operator calls `data.market.purge_withdrawn(actor=...)` to erase stored
payloads while retaining revision positions. This keeps withdrawal from exposing an earlier revision as a fallback.
Downstream services must re-open receipts and apply their own retention policies to copied payloads.

For an upgrade, stop writes and keep backups of the private dataset and research stores. The dataset database adds one
transactional market-table migration. Roll back by restoring both backups into a fresh private directory and opening
them with the prior code. Preserve the upgrade snapshot until the operator reconciles any subsequent admissions or
withdrawals. Private database rollback must be coordinated with research-source withdrawal records.

### Public fixture and regression audit

[`market-fixture.v1.json`](../tests/knowledge/market-fixture.v1.json) contains ten invented windows for evaluation and
inference. It has `integration: mock`. SHA-256
`b0bbe3e22590c93847abe88c4c2b5700d6abde2b6e18b95541c042600d587316`. Generate the fixture with
`PYTHONPATH=tests uv run python -c 'import sys; from knowledge.market_cases import fixture_bytes; sys.stdout.buffer.write(fixture_bytes())'`.
Its example `macro_received` selects `200.10 index` from the first vintage of February 2026 after March 11 admission.
`macro_latest_target` selects the later `202.05 index` revision under explicit target permissions. The equity examples
include a holiday, missing close, split, dividend and delisting. The fixture establishes reproducibility of the local
contracts. Financial validity and live qualification require separate evidence.

The GeFi GF-M01 product reference validates series ID, geography, period, publication instant and vintage.
The file's Git blob `3511cb7f7072fe26cbdd7d03122637e56bdc18ce` is identical at the issue's pinned revision and at
the inspected product main. [Issue reference](https://github.com/GenerativeFinance/gefi/blob/cc38353703a7134e98afc50ff41cb3a9e31203db/platform/services/quant-engine/gefi_quant/macro_observed_releases.py#L1-L58) · [Inspected main](https://github.com/GenerativeFinance/gefi/blob/d7f1303ef4cdee6cedec6edd0f19c6379f534f38/platform/services/quant-engine/gefi_quant/macro_observed_releases.py#L1-L58)

The existing #133 and #151 regression suites cover aliased observations, joint total derivations, late corrections,
selected-row units, colliding intake labels, unlisted and duplicate files, future experiment records and withdrawal
across relabelled records. Missing mappings and derivation across unverified source families stay unverified in
legacy pairing. Legacy claim-only evidence without an assigned tenant still has project-wide scope under its separate
policy. The new market tapes require explicit tenant and project membership. Independent review of the earlier
scope decisions remains open. [#133](https://github.com/GenerativeFinance/model/issues/133) · [#151](https://github.com/GenerativeFinance/model/issues/151)


### Synthetic replay measurements

Run the two sizes as separate processes. The fixture uses 1,000 or 100,000 baseline records, one appended revision, and
a fixed 20-date query in a single series. The 100,000-record run uses ten series so unrelated records exercise the
store index. A full rebuild replays the same admitted tapes and authority history. Both the historical and latest
windows matched the incremental path exactly, including their receipts.

```bash
uv run python tests/knowledge/benchmark_market.py 1000
uv run python tests/knowledge/benchmark_market.py 100000
```

| Baseline records | Full initial | Independent full replay | One revision | Fresh connection p95 | Warm p95 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 268.57 ms | 437.67 ms | 15.52 ms | 16.727 ms | 11.946 ms |
| 100,000 | 18,321.24 ms | 16,530.19 ms | 16.11 ms | 3.909 ms | 2.752 ms |

| Baseline records | SQL candidate rows / selected | Dataset DB | Warm Python allocations, peak | Process peak RSS |
| ---: | ---: | ---: | ---: | ---: |
| 1,000 | 21 / 20 | 1,085,440 B | 94,070 B | 45,824 KiB |
| 100,000 | 21 / 20 | 72,617,984 B | 92,224 B | 71,028 KiB |

Cloud Linux x86_64, Python 3.12.14, SQLite 3.53.1 and local file-backed datasets. Measurements carry `integration: mock`.
Each latency distribution has 30 samples. Fresh connection timing includes opening SQLite and checking its migration
ledger with the host file cache in use. The dataset queries used two SQL statements and 1,339 SQLite VM steps per warm
read at both sizes. Rights lookups in the in-memory research authority are included in wall time. These runs
shared the host with tests, and their wall-time difference does not establish a size trend. Python allocation peaks
exclude SQLite native memory; process RSS includes the imports and both replays.
