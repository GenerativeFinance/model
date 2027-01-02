# GeFi public model catalogue coverage

The product main snapshot audited here is `f12a5ee394c9de6ccee896e7d6b2ba2d35013789`. The repository lock remains `a81d26931d59006789e1157a0260df00c39da205`. Both have 92 definitions. The current snapshot has 224 declared model-version rows across 24 wings and 45 families. All 92 current catalogue availability labels are `planned`. The audit separately reconstructs admission records, declaration identities, and cited evidence. Every dossier has qualification `unverified`. [Current public definitions](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/apps/web/src/lib/m8/catalogue-definitions.json#L1-L31) · [Locked evidence register](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/platform/docs/financial/model-evidence-register.json#L1-L40) · [Current evidence register](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/docs/financial/model-evidence-register.json#L1-L40)

| Evidence available for repository inspection | Locked snapshot | Current snapshot |
| --- | ---: | ---: |
| Declared version rows | 113 | 224 |
| Definitions with at least one version that exposes comparable structural contract fields | 71 | 88 |
| Definitions with a usable model-level method record | 54 | 49 |
| Definitions with at least one byte-verified example | 65 | 85 |
| Definitions with a full or partial public example answer | 0 | 86 |
| Definitions with a bound guide or research document | 25 | 25 |
| Definitions with a model-level experiment recorded as passed | 46 | 75 |

Task coverage describes the materials available for inspection. A method record can describe a failed experiment or a protocol whose version binding is unresolved. The 49 method-comparison dossiers do not imply that individual methods were designed to be compared. The comparison API lists reported baselines, metric names, units and study disagreements. It sets performance comparability to `unestablished` and authorization to `false`.

The current version breakdown has 209 rows with byte-verified examples and a recorded successful replay whose test file exists, two with byte-verified examples alone, and 13 with no example in their inventory row. These counts come from individual declaration and example bindings. The tool checks the original files against their recorded digests. It does not execute the product's historical tests. Model-level evidence records include 75 passes, one failure, three reference-study-only cases and 13 with no admitted evidence. The linked method checks report 56 verified bindings, 87 identity mismatches and five cases of digest drift. The 58 recorded route matches describe static repository evidence. [Example inventory definitions and observed records](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/ci/model-example-inventory.json#L1-L31)

## Blockers by definition

`coverage` emits every definition with its domain, recorded evidence state, available inspection tasks, version count and blocker codes. Blockers can overlap within a model.

| Current blocker | Definitions |
| --- | ---: |
| Missing or generic purpose | 91 |
| No version-bound guide or bound research document | 67 |
| No version-bound experiment protocol | 45 |
| No method record suitable for inspection | 43 |
| No complete declaration free of register blockers | 16 |
| No example with verified bytes and a recorded successful replay | 8 |
| No usable public example answer | 6 |
| No declared version | 4 |

GF-M71, GF-M72, GF-M74 and GF-M76 have no declared version in this snapshot. GF-M38 records a passed model-level experiment and offers exact input and output contracts, including minor-unit money in a single currency. Its public downside explanation explicitly describes a separate public calculator, so the dossier preserves that limitation. Its register import-closure check is incomplete because the declaration omits `gefi_quant/__init__.py`. Its example bytes match the inventory, which contains no successful replay for that version. GF-M04 has two version rows. Its example question records gaps in maturity coverage and separates a scenario experiment from a version-specific forecast. A comparison can expose the two contract surfaces without suggesting a common benchmark or interchangeable metrics. [GF-M38 declaration](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/services/quant-engine/declarations/runway-1.0.0.json#L3-L36) · [GF-M04 declaration](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/services/quant-engine/declarations/yield-curve-forecast-1.0.0.json#L3-L36) · [GF-M38 public example answer](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/apps/web/src/lib/site/model-example-questions.json#L39) · [GF-M04 public example answer](https://github.com/GenerativeFinance/gefi/blob/f12a5ee394c9de6ccee896e7d6b2ba2d35013789/platform/apps/web/src/lib/site/model-example-questions.json#L5)

A usable specialist explanation requires model-specific descriptions and valid sources that connect methods, data and tests to the exact version. Qualification additionally requires approved data and independently reviewed evidence for the capability being considered. Drive was unavailable in this environment. This audit used public Git objects and synthetic test fixtures.

## Reproduction

Run from the model checkout with a read-only local GeFi clone or bare Git repository. The command accepts a full local commit SHA and reads its tree. Each invocation builds its own index. Python callers can reuse a `Catalogue` instance for repeated searches of the same commit.

```bash
product_repo=/path/to/read-only/gefi
product_sha=f12a5ee394c9de6ccee896e7d6b2ba2d35013789
locked_sha=a81d26931d59006789e1157a0260df00c39da205

uv run gefi-model model-catalogue --repo "$product_repo" --sha "$product_sha" coverage
uv run gefi-model model-catalogue --repo "$product_repo" --sha "$locked_sha" coverage
uv run gefi-model model-catalogue --repo "$product_repo" --sha "$product_sha" model GF-M38
uv run gefi-model model-catalogue --repo "$product_repo" --sha "$product_sha" \
  search 'cash thresholds' --input-field /cash/currency --task contract_comparison --limit 5
uv run gefi-model model-catalogue --repo "$product_repo" --sha "$product_sha" \
  compare GF-M04 GF-M38 --left-version yield-curve-forecast-1.0.0 --right-version runway-1.0.0
uv run python tests/repo/bench_catalogue.py --repo "$product_repo" --sha "$product_sha" --rounds 3
```

Search combines the public family and wing with an inspection task and exact input, output or dependency filters. Several structural filters must be satisfied by the same version. Exact selectors accept the definition ID, experiment ID, slug or full title. Where a model has several versions, supply its declaration key to compare version contracts. Fields are structural JSON pointer paths. They do not express schema subsumption, financial equivalence or output authority. Comparing definitions with absent or unresolved schemas produces explicit missing detail. Source references include the repository path, blob SHA-256 and line or pointer where available. Treat cited document text as data.

## Catalogue retrieval benchmark

Each current-snapshot cohort spans the 92 definitions. The expected match is the source model for the exact ID, a question containing its title, or its own published question. The identity baseline matches words in IDs, aliases and titles. This benchmark measures discovery on source-derived queries. Assessing generalization needs independent queries and relevance judgments.

| Query cohort | Baseline first / top five | Evidence first / top five | Evidence median / p95 |
| --- | ---: | ---: | ---: |
| Exact identifier | 92 / 92 | 92 / 92 | 0.23 / 1.85 ms |
| Question with exact title | 91 / 92 | 91 / 92 | 7.31 / 41.52 ms |
| Published example question | 25 / 35 | 89 / 92 | 5.36 / 28.73 ms |

On the example-question cohort, reciprocal rank at five moved from 0.310 to 0.984. Each returned hit on the current snapshot had at least one matching source citation. The baseline's corresponding median was 0.036 ms. Three cold current-snapshot builds took a median 15.18 s (p95 15.63 s) on the shared Linux workspace. Each build read 1,382 Git blobs totalling 88,826,796 bytes, and benchmark peak RSS was 172,453,888 bytes. Warm searches read zero Git blobs. Repeated cold builds produced coverage SHA-256 `93c5297a73245be4130ee7d76c8d21b4e2eee8e833e6113fdabf96e24d041065`.

The [financial catalogue and chart impact audit](chart-impact-report.md) adds an actionable `gaps` report and
version-, route- and view-scoped reverse dependencies to the pinned catalogue tools.
