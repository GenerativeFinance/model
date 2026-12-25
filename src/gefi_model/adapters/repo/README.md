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

## Generations

A build goes to a private directory, is checked, and is published by one rename of `CURRENT`. A crash leaves the old
index in place. The last three generations are kept. Each has a receipt with file digests, and a damaged one is refused
and never used as the base of the next build. An incremental build reuses upstream records by blob id and rebuilds all
edges, so its logical digest equals that of a clean build.

## Measured on GeFi

Four shared cores, two builds running at once, commit `a81d26931d59006789e1157a0260df00c39da205`, 2026-12-24.

| Measure | Result |
|---|---|
| Files, of which reused from `216806077166c27c332005395f1b3e62cac7b17a` | 11,618 / 11,357 |
| Clean build | 68 s |
| Incremental build | 63 s |
| Clean and incremental logical digests | identical (`a14b043956f90473…`) |
| Database size | 77 MB |

Most of the time goes to the upstream parser, which re-reads every blob to check its digest. Record reuse saves little,
so incremental indexing is correct here but not much faster. Repeat it with `index build --clean` in a second
`GEFI_MODEL_STATE_DIR` and compare `logical_digest`.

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
