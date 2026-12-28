# Review of the engineering pull requests

## Branches of wave 7, 2026-12-27

AI agents read them. **This is not an approval.** Commits and results are in [report.md](report.md).

| Branch | Session | Read for the reviewer: begin here |
| --- | --- | --- |
| `claude/sweet-ride-oaxj3x` | F | `plugins/specialists.py` and `controller/consult.py`: can a stopped task ask or send twice? `mcp/http.ts`: can anything but a test start it? |
| [159](https://github.com/GenerativeFinance/model/pull/159) | A | `routing/runtime.py`, `verify` and `_authorize`: can an answer of another model pass? |
| [156](https://github.com/GenerativeFinance/model/pull/156) | B | `runner/harness.py`, `publish`: can a test write the report of another? `ops/publish.py` for the lock, `audit/review.ts`: does it refuse a sound ledger of an older version? |
| [160](https://github.com/GenerativeFinance/model/pull/160), contains 140 | C | `retrieval/research.py`, `verify`: does anything of a withdrawn source remain (issue 152)? Then `inventory/compaction.ts` |
| [143](https://github.com/GenerativeFinance/model/pull/143) | D | `evaluation/forecast/harness.py`: a gain needs every registered quarter (issue 153), then `resampling.py` |
| [149](https://github.com/GenerativeFinance/model/pull/149) | D | `release/engine.ts`, `allowed`, and `release/journal.ts` for a lost line of the owner |
| [157](https://github.com/GenerativeFinance/model/pull/157), contains 155 | D | Whether the second derivation is really independent of the first. Both are by software |
| [148](https://github.com/GenerativeFinance/model/pull/148) | E | `knowledge/rights.py`: does a kept answer end with everything behind it (issue 150)? Then `pairing.py` |
| [154](https://github.com/GenerativeFinance/model/pull/154) | E | `automation/store.ts`: two processes, one budget |

## Branches of wave 6, 2026-12-27

AI agents read them. **This is not an approval.** Commits and results are in [report.md](report.md).

| Branch | Session | Read for the reviewer: begin here |
| --- | --- | --- |
| [115](https://github.com/GenerativeFinance/model/pull/115), merged | A | Two lines of documentation |
| [128](https://github.com/GenerativeFinance/model/pull/128), merged | A | `routing/runtime.py`: can a figure without a source leave it? `transport/preflight.ts` |
| [138](https://github.com/GenerativeFinance/model/pull/138), merged | B | `audit/review.ts` and `policy/ledger.ts`: does the comparison notice each table? `runner/` for the simulated host |
| [139](https://github.com/GenerativeFinance/model/pull/139), merged | B | `ops/publish.py`: can a run delete or replace what another one made? |
| `cf/w6-c-financial-knowledge-graph` | C | `retrieval/context.py`: is a gap ever silent? `inventory/` for the archive without a revoked resource |
| [136](https://github.com/GenerativeFinance/model/pull/136), contains 109, merged | D | `release/restore.ts`: can an environment open while something is unexplained? `evaluation/specialist/studies.py` |
| [135](https://github.com/GenerativeFinance/model/pull/135), merged | E | `knowledge/offer.py` for a tenant's rights, `automation/store.ts` for damage to the file |
| [137](https://github.com/GenerativeFinance/model/pull/137) | F | `controller/peers.py` and `trace.py`, `adapters/github/forge.py`, `evaluation/marketplace.py`, `mcp/evidence.ts` |

## Pull requests of wave 5, merged

An agent read them. **This is not an approval.** The heads and test results are in [report.md](report.md).

| PR | Session | Read for the reviewer: begin here |
| --- | --- | --- |
| [108](https://github.com/GenerativeFinance/model/pull/108) | C | One escaping error in a schema query. Small and complete. Also contained in 113 |
| [109](https://github.com/GenerativeFinance/model/pull/109) | D | `evaluation/replay.py` and `synthetic.py`, where two ways to a false pass were found and repaired. `changes/state/` for the queue rule |
| [110](https://github.com/GenerativeFinance/model/pull/110) | E | `knowledge/datasets.py` and `offer.py`, which decide on a tenant's rights |
| [111](https://github.com/GenerativeFinance/model/pull/111) | F | `controller/publication.py` (can it send twice?), `controller/patch.py`, `evaluation/marketplace.py` (can an unqualified model appear?) |
| [112](https://github.com/GenerativeFinance/model/pull/112) | A | `routing/finance.py` for figures in a draft, `adapters/inference` for private data |
| [113](https://github.com/GenerativeFinance/model/pull/113) | C | `inventory/archive.ts` for history over a restart, `retrieval/research.py` for citations |
| [114](https://github.com/GenerativeFinance/model/pull/114) | B | `policy/connector.ts` and `policy/ledger.ts`. It changes the ledger file's format |

## Pull requests of wave 4, kept as a record

State on 2026-12-25. All are merged since. An agent wrote this, and Session F is the author of PR 33.

| PR | Head | Content | State |
| --- | --- | --- | --- |
| [33](https://github.com/GenerativeFinance/model/pull/33) | `29001b8` | Local models: profiles, adapters, routing, capacity | CI green. Hardware and model results are `not_run` or simulated, and it says so. Written by Session F, so somebody else has to review it |
| [99](https://github.com/GenerativeFinance/model/pull/99) | `f4434ca` | D, first part | Draft. Contained in this branch |
| [100](https://github.com/GenerativeFinance/model/pull/100) | `6a630fd` | CI job for the connector | Both jobs green. Not yet a required check. Weakens nothing: it only adds a job |
| [101](https://github.com/GenerativeFinance/model/pull/101) | `3a45651` | A | Draft. Contained here |
| [102](https://github.com/GenerativeFinance/model/pull/102) | `1cf9806` | E | Draft. Contained here. The three failures of F's tests that it reports are fixed |
| [103](https://github.com/GenerativeFinance/model/pull/103) | `28ceb70` | D, lifecycle. Based on a branch that joins B, F and the first part | Draft. Contained here |

## Wave 2, kept as a record

The text below describes 2026-12-24. Those pull requests are merged.

Session F read these pull requests, their descriptions and the parts that the connector touches, on 2026-12-24. **This is
not an approval.** An agent wrote it, and Session F is also the author of PR 33. None of the pull requests has an
independent review by a person.

### Dependency order

```text
main 3ce8c2f
├── 27 foundation, contracts
│   ├── 28 controller ── 29 TypeScript review ── 30 supervised repair
│   ├── 31 knowledge and adaptation
│   ├── 32 repository index and diagnosis
│   ├── 33 local inference, routing, capacity
│   └── 86 broker ── 87 supervisor ── 88 protocol review ── 89 reliability ── 90 operations
└── 91 connector core (A)
    ├── 93 security (B)          imports the types of 91
    ├── 95 discovery (C)         no import; its types are checked against 91
    ├── 94 operations (D)        no import of any other branch
    ├── 92 monitoring (E)        imports the types of 91, reads formats of 89 and 90
    └── 96 integration (F)       imports 91, tests all of them
```

The connector does not need PR 27 to 90 to build or test. It shares formats with them, listed below.

### What each one gives, and its limits for the connector

| PR | Head | Interface that the connector meets | Limit |
| --- | --- | --- | --- |
| [27](https://github.com/GenerativeFinance/model/pull/27) | `1a7c8fa` | `gefi.model.tool-request.v1`, `tool-result.v1`, stable error codes, `ownership.toml` | Freezes the contracts on merge. Has no owner entry for `connectors/cloudflare/` |
| [28](https://github.com/GenerativeFinance/model/pull/28) | `3ff0ea8` | Task journal, leases, human decision | Principals are claimed names. Planner and executor are mocks |
| [29](https://github.com/GenerativeFinance/model/pull/29) | `f3dd325` | none | Found 8 of 26 and 2 of 13 blind cases |
| [30](https://github.com/GenerativeFinance/model/pull/30) | `242a036` | Review packet that stops at a person | Author had seen the fix. `integration: mock` |
| [31](https://github.com/GenerativeFinance/model/pull/31) | `3b9c4f1` | none | Also edits `ownership.toml` |
| [32](https://github.com/GenerativeFinance/model/pull/32) | `a4721bc` | Citations by commit, path and line | Also edits `ownership.toml` |
| [33](https://github.com/GenerativeFinance/model/pull/33) | `611f74b` | Local model adapter that `LocalModelHost` could call | No real model was run. Also edits `ownership.toml` |
| [86](https://github.com/GenerativeFinance/model/pull/86) | `d6f4068` | Grants, approvals, canonical digests. Session B's match byte for byte | HMAC keys: whoever verifies can also sign. No capability for Cloudflare |
| [87](https://github.com/GenerativeFinance/model/pull/87) | `7fb9f90` | none yet. Real Wrangler or Terraform runs would need it | Namespace prototype only |
| [88](https://github.com/GenerativeFinance/model/pull/88) | `c3cc7a4` | none | |
| [89](https://github.com/GenerativeFinance/model/pull/89) | `c9555a3` | Release review format, read by Session E | Records only. Never says that a live system matches |
| [90](https://github.com/GenerativeFinance/model/pull/90) | `737f7b9` | Limits, usage, halt status and trust register, read by Sessions B, D and E | Its closed list of systems has no `cloudflare` |

### Merge risks

- PRs 91 to 96 write separate folders and merge without conflicts.
- PRs 31, 32 and 33 each edit `ownership.toml`. Merge them one after another and resolve that file with Session 1.
- PRs 29, 30 and 87 to 90 build on the head before them. Merging out of order brings unreviewed code along.
- No pull request adds `connectors/cloudflare/` to `ownership.toml`, and root CI does not run the connector's tests. Issue 48
  forbids both changes here, so an owner has to decide them after the merge.
