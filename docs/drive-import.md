# Drive import

Issue [#8](https://github.com/GenerativeFinance/model/issues/8). Code: `src/gefi_model/adapters/drive`. Rules for what
may be used after import: [data-policy.md](data-policy.md).

The importer copies approved research files into a private local index and answers searches with an exact citation. It
only reads: the client has no method that could change a file, a folder or a permission.

## What has and has not been run

| Check | State |
|---|---|
| Synthetic Drive: scope, rights, refresh, interruption, withdrawal, hostile files | Tested in CI |
| Speed and memory of an import, up to 100,000 generated pieces | Measured in one container, see [What an import costs](#what-an-import-costs) |
| Live client: request shape, errors, paging, redirects | Tested in CI against recorded shapes only |
| PDF parsing | Tested locally with `pypdf` 6. Skipped in CI until `pypdf` is an optional dependency |
| Import from the live GeFi folder | `not_run`. No Drive API credential with `drive.readonly` is available |

Everything imported from a fixture reports `integration: mock`. It cannot satisfy a live gate, and an alias that was
filled from a fixture refuses a live reader. Use a new alias.

## Try it

State must be outside any Git worktree, in a directory that only you can enter. Anything else is refused and left as it
is. See [private files](data-policy.md#private-files).

```bash
export GEFI_MODEL_STATE_DIR="$HOME/.local/state/gefi-model"
```

```bash
(umask 077 && mkdir -p "$GEFI_MODEL_STATE_DIR/knowledge/scopes")
```

Create `knowledge/policy.json`, `knowledge/guard.json` and `knowledge/scopes/notes.json` below that directory.
`tests/drive/test_cli.py` writes a working set. The evaluation custodian makes the guard file with
`HoldoutGuard.seal(...).dump()`. It holds a key, so treat it as private.

```bash
uv run gefi-model drive-sync --source notes --fixture tests/drive/fixture --dry-run
```

A dry run reads metadata only and records nothing. Next, import once so that the revisions are known. Every file is
refused at this point, because no right has been granted. A rights officer then records decisions:

```bash
uv run gefi-model drive-rights rights.json
```

```bash
uv run gefi-model drive-sync --source notes --fixture tests/drive/fixture
```

The output leaves out titles, file IDs and digests. `--private` shows them. For the live service, replace `--fixture`
with `--live` and give a short-lived `drive.readonly` access token on standard input. The token is not stored or logged.

## Operator readiness

Run the offline check before requesting access to the approved GeFi research collection. It checks private local
configuration and opens no network connection.

```bash
uv run gefi-model drive-readiness --source notes
```

Add `--fixture tests/drive/fixture` for a synthetic metadata report. An authorized operator can use `--live` and supply
the approved collection's short-lived `drive.readonly` token on standard input. The report lists counts by supported media
type, unsupported or unavailable formats, eligible documents, eligible documents with retrieval rights, and refusal codes.
It omits file IDs, names, excerpts, scope identifiers and digests. The process exits 1 if it cannot complete the metadata
check. After a successful check, inspect `status` and `blockers` even when the process exits 0.

1. Obtain the custodian's approved root, allowed folders and exclusions, and keep the scope file in private state.
2. Confirm that the token has the read-only Drive scope and can list the approved root. Resolve any
   `folder_inaccessible` result with the custodian. Check the effective scope if `drive_oauth_scope_missing` is reported.
3. Confirm encrypted private storage using the volume check or the rights officer's attestation. Install the optional
   PDF parser on the approved host if the report lists PDF documents.
4. Record storage and indexing rights for each exact revision and retrieval rights for files meant to answer queries.
   Review the remaining refusal counts, then rerun the report.

Existing databases are opened read-only. The preview refuses old migrations and existing sidecars, and it does not
recover a journal or create WAL files. A clean private database opened in the application's rollback-journal mode is
needed for preview. Confirm the application database state before retrying.

Every readiness report says `ingestion: not_run`. `metadata_ready` means the metadata checks and local preconditions
passed for the eligible documents. Content parsing, protected-content review, download integrity and import publication
require a separately authorized import.

## Scope

A scope file names one root and every folder that may be opened.

```json
{"alias": "notes", "root": "<folder id>", "folders": {"<folder id>": "all"}, "files": [], "excluded": []}
```

- `all` accepts the files directly in a folder. `listed` accepts only those in `files`.
- A folder that is not in the list is reported by name and never opened.
- Shortcuts are never followed. The manifest says whether the target was already in scope.
- `excluded` comes from the evaluation custodian and wins over everything else.

Each import remembers the scope that it used. A narrower scope takes effect at the next import without further steps. A
scope that allows anything more is refused with `scope_widened` before Drive is asked, until a rights officer accepts it:

```bash
uv run gefi-model drive-scope --source notes
```

This shows the digest of the new scope and in which way it allows more. After the officer has read the scope file:

```bash
uv run gefi-model drive-scope --source notes --accept <digest> --officer <rights officer>
```

The decision holds for one import, from the last scope to exactly this one. After an upgrade from a version that did not
record scopes, the first import asks for the same decision (`scope_not_recorded`).

## One import

1. **Discover.** List the allowed folders and record each file's metadata. A file that is gone or no longer allowed stops
   being served now, before anything else is read.
2. **Check rights.** Storage and indexing must both be granted for this exact revision. If not, no bytes are read. This is
   decided again at every import, also for files that did not change.
3. **Read and parse.** Compare size and digest with the metadata, parse in a separate process, and refuse the whole file
   if it overlaps protected evaluation content. Finished files are staged, so a retry does not read them again. Text of
   an unchanged revision is kept when the extraction version and any upstream digest still match. It is compared with
   the guard again if the custodian has a new one. The next sync discards abandoned staged files that lost permission
   or whose revision, scope or extraction version no longer matches.
   If Google refuses the download of one file, only that file is refused: `source_flagged_by_drive` (Google calls it
   malware or spam, and the import never overrides that), `source_too_large` (more than Google exports),
   `source_not_downloadable` or `source_gone`. A quota, a rate limit or a reason this version does not know stops the
   import, and the previous generation stays, without the files that step 1 stopped.
   Partial HTTP bodies and inconsistent duplicate metadata stop the attempt as provider errors. A definite refusal,
   including a digest mismatch, makes that exact Drive revision stale immediately, even if another request later fails.
4. **Check again.** Verify the current metadata of accepted files and the path from each folder to the configured
   root. A file from a listing that names a different parent, or a file whose folder moved out of scope, is refused.
   Newly read files also get a metadata check before the body is opened. Folder checks are shared within each pass.
5. **Publish.** In one index transaction, remove and add only the files that differ. Recheck rights and renew the
   research freshness of verified revisions at the end of publication. A metadata-only listing or an interrupted
   download cannot extend the prior freshness window. A retry at the same timestamp records no duplicate freshness
   events. A dry run checks metadata and permissions without certifying the file body or extending freshness.

A repeat with the same result keeps the same generation and manifest. Two imports at once cannot overwrite each other:
the second one to finish gets `concurrent_import`. So does an import whose text was purged or cleared meanwhile. Run it
again.

`DriveIndex.generation(alias)` names what answers now. Its `identity` differs when the content, the scope, the admission
policy, the guard or the previous generation differs. It is private, like the scope, and never part of a public manifest.

The index and the research store use separate transactions. A crash after the research commit and before the index
commit leaves the prior index generation and may retain renewed freshness for revisions whose content, final scope and
rights were checked. A definite denial can already have made the old revision unavailable. The index remembers the
research audit head at publication. If the restored research copy lacks that head, answers stop with
`research_store_older_than_import` until the next import. Detecting loss of a later withdrawal requires retaining a
trusted checkpoint from after that withdrawal.

### What an import costs

Measured on 2026-12-28 in one container with generated files of 100 pieces each. Before means the version that replaced
the whole alias. The largest lock is how long other programs had to wait for the index.

| Pieces | What changed | Time, before | Time, now | Largest lock, before | Largest lock, now | Rows written, before | Rows written, now |
|---|---|---|---|---|---|---|---|
| 1,000 | Nothing | 0.25 s | 0.01 s | 3 ms | 3 ms | 1 | 1 |
| 1,000 | One file edited | 0.39 s | 0.09 s | 96 ms | 22 ms | 16,087 | 1,614 |
| 10,000 | Nothing | 4.8 s | 0.05 s | 21 ms | 21 ms | 1 | 1 |
| 10,000 | One file edited | 7.0 s | 0.17 s | 2.7 s | 62 ms | 160,574 | 1,613 |
| 10,000 | One file revoked | 6.9 s | 0.09 s | 2.6 s | 49 ms | 160,169 | 1,206 |
| 100,000 | Nothing | not finished | 0.45 s | not finished | 142 ms | not finished | 1 |
| 100,000 | One file edited | not finished | 0.77 s | not finished | 357 ms | not finished | 1,616 |
| 100,000 | One file revoked | not finished | 0.65 s | not finished | 289 ms | not finished | 1,206 |

Not finished: the old version was stopped after 27 minutes, before it had printed its result for 100,000 pieces.

A first import of 10,000 pieces took 6.1 s (before 6.8 s) and of 100,000 pieces 70 s, with one lock of 5.5 s at its end.
Memory peaked at 54 MB for 10,000 pieces (before 62 MB) and at 88 MB for 100,000. The text of one file is in memory at
a time, but the metadata of all files is.

The current implementation makes additional metadata requests to verify folder ancestry before and after downloads.
The benchmark reports metadata requests, parser calls, database sizes, peak RSS and index write costs. Repeat it with:

```bash
uv run python tests/drive/benchmark_import.py 1000 10000 100000
```

The follow-up synthetic run against model revision `ba8182486fbc04d1fcf0ba896c5049e3fc1bb476` measured
the cost of these extra scope checks on the same generated workload.

| Chunks | First import, main / candidate | Unchanged, main / candidate | One file edited, main / candidate | Candidate first import peak RSS / database size |
|---|---|---|---|---|
| 1,000 | 0.435 / 0.764 s | 0.009 / 0.018 s | 0.066 / 0.056 s | 40 MiB / 2.0 MiB |
| 10,000 | 3.987 / 4.360 s | 0.049 / 0.033 s | 0.130 / 0.086 s | 43 MiB / 18.0 MiB |
| 100,000 | 38.939 / 47.946 s | 0.309 / 0.303 s | 0.566 / 0.439 s | 73 MiB / 183.1 MiB |

At 100,000 chunks, metadata calls rose from 2,002 to 3,006 for the first import and from 1,002 to 1,004 for an unchanged
refresh. At each size an unchanged refresh parsed zero files and wrote one index row. Editing one file parsed one file.
Both implementations wrote the same number of index rows and occupied the same database space in these runs. Single runs
on a shared cloud instance include timing variation and exclude network latency.

The freshness checks were replayed against model revision `699019d6e04992da2be629201796fd5bb1ca2e40` on
disk-backed temporary storage. The clock stayed fixed between refreshes so this measures duplicate writes.

| Synthetic chunks | First import, baseline → candidate | Unchanged refresh, baseline → candidate | One file edited, baseline → candidate | Unchanged research rows written | Edited research rows written |
|---|---:|---:|---:|---:|---:|
| 1,000 | 2.890 → 1.831 s | 0.177 → 0.049 s | 0.364 → 0.453 s | 20 → 0 | 24 → 2 |
| 10,000 | 36.444 → 21.800 s | 0.161 → 0.058 s | 0.330 → 0.236 s | 200 → 0 | 204 → 2 |
| 100,000 | 303.370 → 184.410 s | 3.235 → 0.695 s | 2.430 → 1.019 s | 2,000 → 0 | 2,004 → 2 |

Both versions parsed zero files on an unchanged refresh and one file on an edit. At 100,000 chunks the candidate
peaked at 77 MiB RSS and used 182.4 MiB across the two databases after the edit, compared with 78 MiB and 183.7 MiB.
Freshness windows that advance with time still require writes for verified revisions. All elapsed times were measured
on a shared host running other checks and exclude live Drive latency.

## Locations and formats

| Format | Read as | Location in a citation |
|---|---|---|
| Google Docs, Markdown | Markdown | heading anchor and line range |
| Google Sheets, XLSX | saved cell values | sheet and cell range |
| CSV | text | cell range |
| DOCX | text | heading and paragraph number |
| PDF | text layer | page |

Formulas are never evaluated or copied, only their saved results. Dates in XLSX appear as serial numbers. Scanned PDF
pages have no text and give nothing. Spreadsheet extraction rejects duplicate cell and row coordinates, invalid shared
string indexes and coordinates outside Excel's sheet limits. The next sync reparses previously indexed spreadsheet
revisions to apply these checks. Existing citations keep their IDs when the extracted text and location are unchanged.

## Refresh and withdrawal

A file leaves the index at the next import when it is deleted, moved out of scope, put in the bin, no longer
downloadable, or no longer granted. Claims that cite a file are stale from
the moment an import refuses it for any reason. List a file under one alias only, or the aliases will undo each other.

Search does not wait for the next import. Each hit is checked against current rights, revocations,
freshness and the custodian's guard. If
Drive cannot be reached, the last import keeps answering until it is older than `fresh_hours`, and then stops.

Callers that cache an answer must register it with `ResearchStore.register_derivative`, using the hit's `source_node` as
parent. The cache is then invalid as soon as the source is.

### How a search works

A search reads matches from best to worst in pages of 200 to 4,000 and stops when it has enough. Rights come first: the
limit counts only what may be used now. A source that was denied once is left out of the later pages. Two searches of the
same state give the same order.

- **One state.** All text comes from one import. An import that finishes meanwhile waits for the search. If a right, a claim
  or a source changes while a search runs, the search starts again, and after three times it refuses with
  `rights_changed_during_search`.
- **Other places.** When the same text lies in several places, the hit names up to 100 more in `also_at`. If there are
  still more, `more_places` is true. Show that to the reader. A place that may not be used is neither named nor counted.
- **Memory.** Search keeps one page of matches and one entry for each checked source. A source rights lookup reads only
  document and import metadata. Search fetches chunk text after that check passes.
- **Citation lookup.** A trace reads one index snapshot and retries if the research audit head changes before return.

Measured on 2026-12-28 with generated files of 100 pieces each and ten results. Before means the search that visited every
match. Times are the 95th percentile of ten repeated searches, or of two for those marked *.

| Pieces | Search | Time, before | Time, now | SQL statements, before | SQL statements, now | Python memory, before | Python memory, now |
|---|---|---|---|---|---|---|---|
| 1,000 | Broad | 303 ms | 10 ms | 1,001 | 29 | 0.3 MB | 0.1 MB |
| 1,000 | Broad, everything denied | 30 ms | 8 ms | 1,001 | 14 | 0.2 MB | 0.1 MB |
| 10,000 | Broad | 3.5 s* | 31 ms | 10,001 | 33 | 2.5 MB | 0.1 MB |
| 10,000 | Broad, everything denied | 371 ms | 81 ms | 10,001 | 105 | 2.5 MB | 0.4 MB |
| 100,000 | Broad | 35.8 s* | 0.3 s | 100,001 | 33 | 26 MB | 0.1 MB |
| 100,000 | Broad, everything denied | 4.2 s* | 1.4 s | 100,001 | 1,006 | 26 MB | 1.9 MB |
| 100,000 | One word that one file has | 32 ms | 5 ms | 101 | 24 | 0.1 MB | 0.1 MB |

The first search after opening took about as long as the repeated ones. The process grew by 2 MB at 100,000 pieces, before
by 51 MB. Repeat it with:

```bash
uv run python tests/drive/benchmark_search.py 1000 10000
```

A follow-up against the already-paged search in `ba8182486fbc04d1fcf0ba896c5049e3fc1bb476` measured full chunk
row reads separately. An all-denied query read 10, 100 and 1,000 chunk rows at 1,000, 10,000 and 100,000 chunks on
main, and zero at all three sizes after the change. Index SQL statement counts stayed at 14, 105 and 1,006. Working
memory growth at 100,000 chunks was 9 MiB in both processes. Search latency varied across runs.

To go back to the search that visits every match, put the body of `tests/drive/search_reference.py` into
`DriveIndex.find`. The stored data stays as it is. The tests compare both on random collections.

### Erase withdrawn text

```bash
uv run gefi-model drive-purge
```

This erases the text of every file that was revoked, or that may no longer be stored or indexed. It reads nothing from
Drive. A file that is only stale keeps its text, because the next import may confirm it. To erase the citing claims and
the title as well, revoke with `ResearchStore.revoke(..., purge=True)` first.

`tests/drive/test_withdrawal.py` is the drill: it looks for the withdrawn text in the raw bytes of both databases.
Backups, snapshots and blocks that a disk has retired are outside its reach.

## Encryption

Measured on 2026-12-26 with Python's SQLite 3.45.1 and a synthetic 34 MB full-text index: the text is readable in the
file, and this SQLite has no encryption built in.

| Option | Covers | Cost | Assessment |
|---|---|---|---|
| Encrypted volume (LUKS, FileVault) | All files and journals on that volume, and swap if it lies there | None in code | **Required for live imports** |
| Encrypted directory (gocryptfs) | Files in the directory | A mount per session | Accepted as well |
| SQLCipher | Database and journal | A native dependency and a key to keep | Only if several users share a machine |
| Encrypt columns in Python | Text columns | Breaks full-text search, which needs the words | Rejected |
| Encrypt the whole file, work in memory | File at rest | Copying took 38 ms out and 17 ms back. No recovery after a crash | Rejected |

`drive-sync --live` therefore refuses with `encryption_not_shown` unless one of these holds:

- Linux shows that the state directory is on dm-crypt, or on an encrypting filesystem.
- `knowledge/encryption.json` holds a rights officer's statement:
  `{"method": "filevault", "attested_by": "<rights officer>", "expires_at": "2027-01-01T00:00:00Z"}`.

A statement is not proof, and `knowledge-status` shows it as `attested`. Whoever can write that file can also make the
statement, so it guards against forgetting, not against an attacker.

## Hostile files

- Archives are limited in size and entry count before anything is expanded. Macros, DTDs, external sheets and duplicate
  entries are refused.
- The parser runs with no environment variables, limited CPU time and memory, and hooks that refuse network access, new
  processes and file writes. **This is a guard, not a sandbox.** It runs as the same user, and native code could get
  around the hooks. Use it only for files from approved folders until the isolated runner of issue #5 is available.
- Text that looks like an instruction to a model, and hidden text (comments, hidden rows, columns, sheets and runs), is
  held back until a reviewer clears that exact text.
  The patterns will miss some. The real protection is that document text is only ever returned as cited data, and no code
  here acts on it.

## Limits

- The databases are not encrypted by this code. See [Encryption](#encryption).
- After a right is withdrawn, text stops being served at once. Its bytes go when `drive-purge` or the next import runs.
- Files with the same title or content are reported as conflicts and never merged.
- Images and comments are not imported. Tracked changes in DOCX are read as if accepted, and marked `tracked_change`.
- A file deleted before it had any right leaves no trace here; claims citing it last until `fresh_hours` pass.

## Undo

An older version of this code refuses a newer `drive.db` with `store_schema_newer_than_code`. To go back, delete `drive.db`
and import again.

Delete the state directory's `drive.db` to remove all imported text. `research.db` holds decisions and the audit trail,
so keep it. To withdraw one source, call `ResearchStore.revoke` with `source:<file id>`.

## Word tables and equations

For a rectangular DOCX table, each row has a range such as `T1!A2:C2`, where `T1` is the first table in the document.
Columns retain their physical positions, including blank cells. A single first row explicitly marked as a Word header
supplies labels to later rows. The extractor does not infer a header from bold text or a first data row. Merged cells,
nested tables, irregular row layouts and tracked table edits fall back to paragraph citations marked
`table_layout_unresolved`. Prose outside tables keeps its original paragraph numbering.

Native Word equations are retained as inert Office Math XML. This keeps fraction, subscript and other structural markup
with the surrounding paragraph. Nothing evaluates or interprets the equation. Google Docs are still exported as
Markdown, and evidence in a format that drops an equation or its structure needs another authorized source.

The importer checks both the rendered excerpt and the original word sequence against the holdout guard. After a guard
change the new DOCX extraction must be verified from source bytes before search and trace can serve it again. The next
successful sync replaces older DOCX extractions even when the file revision is unchanged. The cache for other formats
keeps its existing version. In a long row the citation can identify a fragment rather than the whole row.

`DriveIndex.claim_evidence` prepares a private `ClaimEvidence` record from the exact complete chunk returned by trace.
It records the source revision, opaque chunk identifier, quote digest and stance using the existing knowledge contract.
Callers supply the expected integration class. `confirm_claim_evidence` rechecks the citation at review time and on
reuse. It rejects withdrawn citations, changed digests and mock/live mismatches. The handoff refuses unresolved table
layout and partial structured rows or equations. Existing storage and indexing rights govern ingestion. Retrieval rights
govern this handoff. An independently reviewed admission and separate use rights still govern each specialist package.
Keep the citation and source data in private state and export only the package's public summary.

```bash
PYTHONPATH=tests uv run python -m drive.benchmark_word 100 1000 10000
```

This replay generates ten fictional DOCX files at each size, imports them, repeats the unchanged import, searches for
known rows and revises one file. It records counts, timing and memory from the local process. Provider latency and live
research coverage require an authorized connection.

The comparison starts at model commit `a9b092be2666ca94630866321841e7b743fd895a`. Times below are wall time on
the shared Linux runner while other checks were running. Disk includes the two private databases after the first
import. Each arm found all 20 sampled rows and reproduced the trace of each returned chunk. Zero baseline hits
and all 20 structured hits included the explicit cash-column label.

| Invented rows | First import, baseline / structured | Unchanged refresh | Single-file edit | Initial disk | Peak RSS |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 0.541 / 0.283 s | 0.019 / 0.006 s | 0.148 / 0.027 s | 272 / 396 KiB | 39 / 38 MiB |
| 1,000 | 1.981 / 2.792 s | 0.058 / 0.015 s | 0.107 / 0.520 s | 404 / 1,592 KiB | 39 / 41 MiB |
| 10,000 | 10.319 / 24.406 s | 0.035 / 0.058 s | 2.282 / 3.746 s | 1,688 / 13,884 KiB | 45 / 48 MiB |

At 10,000 rows, 20 searches took 92 / 104 ms and publication produced 230 / 10,020 chunks. A separately citable
row and its column labels cost more disk space and index writes than a flattened paragraph group. An unchanged
refresh parsed zero files in both arms. One edited file parsed once in both arms.

Exact citation lookup now uses the existing `(alias, chunk_id)` index once per candidate alias. At eight aliases and
100,000 synthetic chunk rows, the lookup SQL for a hit in the last alias fell from 400,018 to 72 SQLite instructions.
An absent citation fell from 400,010 to 61. The full trace still checks current rights, scope freshness and the holdout
under an index snapshot. The lookup preserves first-alias ordering and skips quarantined chunks.
