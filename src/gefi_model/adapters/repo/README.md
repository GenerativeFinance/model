# Repository index (#9)

One commit of GeFi, as a local SQLite database that answers *where is it*, *what depends on it* and *what changed*.
It reads Git objects only, never a working tree, and it never runs GeFi code outside the pinned upstream parser.

```bash
export GEFI_MODEL_PRODUCT_REPO=/path/to/gefi      # a local clone, used read only
uv run gefi-model index build                     # the commit in contracts/gefi-lock.json, or --sha <40 hex>
uv run gefi-model locate runRunwayCalculation
uv run gefi-model impact 'platform/packages/calc/src/index.ts#runRunwayCalculation' --certainty likely
uv run gefi-model impact 'table:training_rounds'
uv run gefi-model diff-index <old sha> <new sha>  # both must have been built
uv run gefi-model history --of runRunwayCalculation       # also --pull N, --issue N, --since <sha>
uv run gefi-model map packages                            # or cloudflare, drift, models [--model GF-M19]
uv run gefi-model index status
uv run gefi-model index rollback
```

## Who does what

| Part | Source |
|---|---|
| Symbols, imports, calls, routes, migrations | GeFi's own `platform/ci/intelligence/repo_index`, run from the pinned clone by `upstream/bridge.py`. It is not copied here: GeFi is proprietary and this repository is public. |
| JavaScript | The upstream TypeScript scanner, with four suffixes added for that one process. Upstream leaves 567 such files unparsed. |
| Markdown, YAML, JSON, TOML, shell | `extract.py`: headings, top-level keys and workflow jobs, by text only |
| Canonical, transitional, legacy and so on | `overlay.py`, from `service-ownership.csv` at the indexed commit (ADR-0001). Every file records the rule that placed it. |
| Text search | SQLite FTS5 over positions. The database holds no source text; readers fetch it from Git by blob id. |

Tree-sitter is optional. If `tree_sitter` and `tree_sitter_typescript` are installed, class methods get symbols of their
own (707 are missing without it, although their text is indexed with the class). `index status` says which was used.
SCIP is not used: about 100 TypeScript edges stay unresolved, too few to justify a second indexer.

## Reading the results

- **Edge status.** `resolved` was followed by the parser. `lexical` is matching text: HTTP paths, document links, table
  names. `unresolved` could not be followed and is always listed. `external` is a package.
- **Certainty.** An impact chain is as strong as its weakest step: `proven` (every step resolved), `likely` (some step is
  matching text), `possible` (only the file or the collection is shared). No result means *no known dependant*.
- **Class.** Canonical code ranks above its legacy twin. A legacy result always names the canonical owner.
- **Staleness.** Asking for a commit other than the published one is refused (`index_stale`).
- **Withheld.** Credentials, sealed evaluation files and evidence JSON are listed by name, and their text is not indexed.

## Maps and history

These are computed from Git and the index when they are asked for. The index format did not change for them.

| Command | Answers | Does not claim |
|---|---|---|
| `map packages` | npm, Cargo and Python manifests, packages of the same commit that depend on each other, cycles, imports that no manifest above the file declares | An undeclared import is a lead: a tool may hoist it. Python imports are not compared, because module and distribution names differ. |
| `map cloudflare` | Wrangler files: entry file, bindings by environment, migrations, code that names a binding, names missing from an environment | `live_state` is always `not_observed`. Values of variables and resource ids are never shown. A name in `not_in_file` may be a secret or a mistake. |
| `history` | Commits of a file or symbol, the pull request that landed each, issues that messages name | GitHub is not read, so whether an issue is open is unknown. A commit that touched a line is not a cause; `investigate` replays for that. |
| `map drift` | Documents naming a file that was removed or moved, with the commit and pull request, and texts that lean on undecided records | A path that never existed is counted apart. It may be a plan or another repository. |
| `map models` | Each financial model with code, contracts, evaluation, dependencies, tests and gaps, and the digest check of each file named | Approval, rights to data, or a definition the product does not have. |

A shallow clone cannot show where a file came from. The answer then has `complete: false`, and `introduced` stays empty.

### GeFi at `c0d3d940b27e82f99ed7cac1f90758b67ee6a17b`, full clone, 2026-12-26

- 50 manifests, 54 internal dependencies, no cycle. 7 imported packages have no declaration above the importing file.
- 8 Wrangler files, all readable.
- 7,423 commits and 1,612 pull requests known from merge or squash subjects. History loads in 0.2 s, one question takes
  0.01 to 0.2 s.
- 4 references to removed or moved files in 4 documents, two of them canonical. 158 unresolved paths never existed there.
- 92 models, 150 declarations. 1,160 named files have the digest their record states and none differs; 13 records state no
  digest. No model has a named owner, 21 have no declared version, 45 no experiment, and 68 leave a data requirement open.
- The reported **92 originals are confirmed** by four lists that agree. The reported **168 proposals and 140 extensions
  are not verifiable** in the product repository: it holds no list of them.

## Links that no import states

Since format `gefi-model-index/3` there are two more kinds of `lexical` edge. `file-ref` is a text in code that names
exactly one file of the commit, from the place of the code or from a folder above it. `module-ref` is a module started
by name, as in `python -m a.b` or `import_module("a.b")`. Two files that fit give no edge. Both make an impact `likely`,
never `proven`.

Uses are also followed through a renamed re-export, a default export, `export * as`, a Python star import and a grouped
Rust `use a as b`. A citation follows a file that was renamed and edited only if the cited text stands in one place.

GeFi at `61d787a315a1883012273075efe56de12951be94`, 2026-12-27, one build on four shared cores:

- 2,287 `file-ref` edges, 1,211 of them from tests, and 17 `module-ref` edges. The author read a random 14 and all 17
  against the source, and each named the intended file.
- Clean build 75 s. The next commit, `1ed6cbe`, built on it in 53 s. All consistency rules hold for both.
- 27 of 27 engineering questions right, 33 to 53 ms at the median and 1.1 to 1.9 s at the 95th percentile. The slow ones read
  the whole model register. It was 0.6 s before the register was part of an answer.
- Two sets of invented multi-file cases. Before the repairs the first found 7 of 13 uses and none wrong. The second was scored
  once after that repair: 9 of 12 uses, and 1 of 6 non-uses named wrongly. Both are complete now, so they are regression
  tests and no longer a measure. The author of the code wrote both.

## Generations

A build goes to a private directory, is checked, and is published by one rename of `CATALOGUE.json`. That file is the only
pointer. It names the published generation, the earlier ones that are kept (three by default) and the digest of each
receipt. A stop at any moment leaves the old state or the new one.

| Question | Answer |
|---|---|
| Can a reader lose its index? | No. A connection holds a shared lock on the folder of its generation until it is closed. A build removes a folder only under an exclusive lock, and names those that have to stay in `in_use`. The next build removes them. |
| What if the generation goes while a reader opens it? | The reader looks at the catalogue again. Without a wanted commit it gets the new one. With one it gets `index_stale`, never another commit. |
| What does a reader check? | The seal of the catalogue, that the receipt is the published one, the digest of each file, and that the database itself names the same commit and digest. |
| What after a stopped build? | Nothing to do. The next build removes the unfinished folder. A finished folder that was not published is not offered. |
| What with a damaged catalogue? | Readers and `rollback` refuse it (`index_corrupt`). A build of the wanted commit replaces it and removes nothing in that run. |
| Two builds at once? | The second is refused with `index_busy`, or waits as long as `Store(wait=…)` says. |
| A full disk? | `index_write_failed`. What was published stays. |

`index rollback` publishes the newest earlier generation that passes its checks. `index rollback --sha <commit>` publishes
exactly that commit or refuses, and changes nothing when it is asked twice. `index status` lists the size of each
generation and whether somebody reads it. Folders that the store did not make are never touched.

A rebuild can produce the same logical digest with a different parser or repair a damaged copy. If the usual generation
name is occupied, the replacement gets a fresh name derived from its sealed receipt. The catalogue can keep pointing
at the previous generation until publication, even for the same commit. A reader that already holds the previous
generation's lease can finish there. Pruning keeps directories whose receipt does not identify them as an index.

**Older stores.** `CURRENT` and `HISTORY` are still read. The first build or rollback replaces them. An index of an
earlier format is refused with `index_version` until `index build` has run once, which then reads everything. Code from
before this change then answers `index_missing` and builds anew; its readers hold no lock, so do not run both versions
on one store.

**Limits.** The locks are `flock` on a local disk. Network file systems are not supported. A process that ignores the locks,
or a person who deletes a folder, is not stopped, but what is left is refused and not served.

## What a build reuses

A build starts from a copy of the published index, after its bytes were checked, and keeps three kinds of row apart.

| Rows | Found by | Made again when |
|---|---|---|
| Lines, links, headings, jobs (`facts`) | Blob and language, so a renamed or copied file keeps them | The bytes are new, or the rules changed |
| Symbols, units and search entries | Path, blob, status and the digest of the upstream symbols | Any of the four differs |
| Files, owners, edges, routes, tables, decisions | The whole commit | Every time |

- **The rules** are a digest of `build.py`, `extract.py`, `overlay.py`, `members.py`, `reconcile.py`, SQLite, Python and
  Tree-sitter. If it differs, nothing is reused. A different upstream parser gets a fresh export. Local path rows can be
  reused when that export reports the same symbols for the same bytes and local rules.
- **Withheld files** remain in the Git inventory with a withheld status. The adapter excludes their paths before calling
  the upstream parser, so the exported records cannot contain their symbols. Previously built generations retain their
  old contents. Use a separate store and a clean build when moving from an older checkout with sensitive index data.
- **Duplicate blobs** are read and decoded together in bounded batches. Symbols and search units still retain their
  individual paths and citations. File modes and blob IDs on returned records must match the pinned Git tree.
- **Upstream exports** must match the pinned schemas, commit and tree, and verify against their wire digests. The routes
  export must also name the graph it was built from.
- **What leaves the index leaves the file.** Removed words are merged away and freed pages are overwritten. The search table
  holds no text, so the words are read from Git once more. If that blob is gone from the clone, the build starts clean.
- The same commit with the same rules and parser verifies the published files once and reads its record count from the
  verified receipt. An older receipt without the count falls back to counting its export. `--clean` builds from nothing.
- `work` in the answer of `index build` says what was kept, what was read, and why: `added`, `removed`, `bytes`, `symbols`
  (upstream found other ones) and `eligibility` (now withheld, or no longer).

Clean and incremental builds have the same logical digest. The digest does not see row numbers, so the tests also compare
search results with their scores and the citations. This found that SQLite's own delete for such tables shifts every score.

## Measured

`tests/repo/bench_index.py` makes synthetic histories and prints JSON (`integration: mock`; the parser is a stand-in). Local
part of one build, without the parser, four shared cores, 2026-12-28. "Before" is the code at `917e50a`.

| Files | Change | Blobs read, before → now | Seconds, before → now | Peak MiB, before → now |
|---|---|---|---|---|
| 1,000 | first build | 1,002 → 1,002 | 0.26 → 0.28 | 38 → 39 |
| 1,000 | none, new commit | 1,002 → 1 | 0.29 → 0.11 | 38 → 38 |
| 1,000 | one file edited | 1,002 → 3 | 0.28 → 0.11 | 38 → 38 |
| 1,000 | one file renamed | 1,002 → 3 | 0.24 → 0.11 | 38 → 38 |
| 1,000 | one file removed | 1,001 → 2 | 0.26 → 0.10 | 38 → 38 |
| 1,000 | ownership changed | 1,002 → 1 | 0.28 → 0.10 | 38 → 38 |
| 10,000 | first build | 10,002 → 10,002 | 2.51 → 3.02 | 91 → 98 |
| 10,000 | none, new commit | 10,002 → 1 | 2.64 → 0.92 | 92 → 102 |
| 10,000 | one file edited | 10,002 → 3 | 2.65 → 0.98 | 92 → 102 |
| 10,000 | one file renamed | 10,002 → 3 | 2.60 → 0.97 | 91 → 102 |
| 10,000 | one file removed | 10,001 → 2 | 2.46 → 0.98 | 91 → 102 |
| 10,000 | ownership changed | 10,002 → 1 | 2.38 → 0.91 | 92 → 102 |
| 50,000 | first build | 50,002 → 50,002 | 12.88 → 15.22 | 321 → 353 |
| 50,000 | none, new commit | 50,002 → 1 | 12.58 → 5.11 | 321 → 372 |
| 50,000 | one file edited | 50,002 → 3 | 13.11 → 5.21 | 321 → 372 |
| 50,000 | one file renamed | 50,002 → 3 | 13.59 → 5.25 | 321 → 372 |
| 50,000 | one file removed | 50,001 → 2 | 12.75 → 6.12 | 321 → 372 |
| 50,000 | ownership changed | 50,002 → 1 | 13.26 → 5.31 | 321 → 372 |

Median of three builds for 1,000 and 10,000 files, a single build for 50,000. With so few runs a 95th percentile would only be
the slowest one, so none is given; at 10,000 files the slowest changed build took 1.01 s.

Clean builds became about a fifth slower in this set of very small files, because the facts are written too. The number of
blobs is the same.

GeFi itself, `1ed6cbe` on top of `61d787a`, 13,240 files with the real parser:

| | Before | Now |
|---|---|---|
| First build at `61d787a`, whole | 66.2 s | 57.2 s |
| Next build at `1ed6cbe`, whole | 52.5 s | 41.2 s |
| Same commit again | 52.0 s | 0.4 s |
| Next build, local part alone | – | 4.4 s, of 16.7 s for a clean one |
| Blobs read by the local part | all 6,299 | 179 |
| Opening, median and 95th percentile of 40 | 107 and 112 ms | 108 and 114 ms |
| Two generations on disk | 234 MiB | 243 MiB |

One run each, both programs at the same time. The writer lock is held for the whole build (41.1 s here), which only delays
other builders. Readers never wait for it: the step that they can see takes 0.9 ms.

The parser is the owner's code and reads the whole commit for its graph. That is now nearly all of the time, and it is a
global cost: no record of a single file avoids it. What is saved there is one of two passes over the same TypeScript text.

## Limits

- Method calls on values are not followed, only calls of imported names. Dynamic imports with a computed path are
  `unresolved`.
- A page and an API route are linked by the path text. A value that travels through the database is `possible` at best.
- `possible` can be broad: `createApp` registers every route, so most API tests are a possible dependant of any handler.
- GeFi has no CODEOWNERS file. Owners are the module roles in `service-ownership.csv`, not people.

## Tests

`uv run pytest tests/repo` builds a synthetic product. Without a GeFi clone it uses `tests/repo/upstream_double.py`, a
small stand-in for the upstream parser; the same tests also run against the real parser when `GEFI_MODEL_PRODUCT_REPO` is
set. CI has no clone, so there the real half is skipped, which means `not_run`.

## Consistency

```bash
uv run gefi-model map consistency --sha <commit>
```

Seventeen rules that every correct index satisfies, among them: each edge ends in a file of the commit, each called function
is defined where the edge points, and each file has the blob of the commit. The first run on GeFi at `61d787a` found 908 of 24,166
resolved calls that pointed to an `index.ts` instead of the file that defines the function, so walks through the code stopped
there. The index now points to the definition and keeps the way (`through …/index.ts`). All rules hold since. A clean build
of that commit took 47 s and an unchanged one 41 s.

### Reusing SQLite content indexes

The checked private copy already has indexes for symbols and search units. SQLite maintains those indexes when an
incremental build changes their rows. Rebuild the graph and table indexes for the commit because those rows are
replaced as a whole. A clean build still creates all indexes after loading the rows. The trace regression verifies
that an incremental build skips the four content-index rebuilds and still matches a clean build.

```bash
uv run python tests/repo/bench_index.py --files 1000 10000 50000 --rounds 1 --changes same_commit same edit
uv run python tests/repo/bench_index.py --files 10000 --rounds 3 --changes same_commit same edit
```

The 1k, 10k and 50k synthetic runs used the upstream parser double (`integration: mock`). All nine reuse paths
matched a clean build of their target. At 50k files, an unchanged tree read one local blob and extracted zero new
facts. One edit read three local blobs and extracted one new fact. The corresponding peak RSS was 365 and 366 MiB.
In the single 50k one-edit observation, total time fell from 21.65 s to 20.32 s and the SQLite index stage went
from 200 to 135 ms. The unchanged-tree total was slower (16.29 to 21.52 s) while the index stage fell from 128 to
95 ms. Full runs and parser times varied with load.

Across three 10k trials, the one-edit median was 3.76 to 3.51 s (slowest 4.16 to 3.55 s). The index stage in the
final trial was 30 to 15 ms. The unchanged-tree median moved from 3.73 to 3.43 s. Three trials are insufficient for
a reliable p95. The commit-wide graph, files and ownership work still run on each new commit. These measurements
use Linux shared workers with the two code revisions, whose rule digests differ. Clean/incremental parity is
checked within each revision. An existing generation with the former rule digest rebuilds once before reuse.
Rolling back the implementation keeps publication atomic and also changes the rule digest.
