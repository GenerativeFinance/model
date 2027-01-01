# Session C inventory follow-up

Refs #65, #66, #67, #68, #69, #122. Pagination checks current policy and withholds out-of-scope coverage metadata.
Incremental scans validate scope and time before reuse, and ambiguous Worker traffic splits remain unknown. Archive
recovery applies the current revocation floor before serving and retires cached readers on close. See the [GeFi comparison,
synthetic benchmarks and host handoff](inventory-follow-up.md). Independent acceptance and authorized provider
qualification are pending.

# Session C handoff, wave 7

Refs #121, #122, #9, #11, #15, #23, #38, #65, #66, #67, #69. Branch `cf/w7-c-product-intelligence`, on top of
`cf/w6-c-financial-knowledge-graph` at `0c8de31777ddbeb80129c7f18b09c56efdbaa696` ([PR 140](https://github.com/GenerativeFinance/model/pull/140)). `integration: mock`: no
live account and no real research source was read, and nobody independent has reviewed this.

## New

| Part | Where | Evidence |
| --- | --- | --- |
| The product's model register at two commits, with five states for each version and a crosswalk for other lanes | [register.py](../../../../src/gefi_model/adapters/repo/register.py), `register` | `test_register.py`, [repository-graph.md](repository-graph.md) |
| Uses that no import states: paths in strings, module names, moved files | [adapters/repo](../../../../src/gefi_model/adapters/repo/README.md) | `test_links.py`, `hard_cases.py` |
| An investigation as a cited task that separates symptom, likely cause and reproduced cause | [proposal.py](../../../../src/gefi_model/diagnosis/proposal.py), `investigate --proposal` | `test_causes.py` |
| CI evidence with a part missing is never a pass | [explain.py](../../../../src/gefi_model/adapters/ci/explain.py) | `test_ci.py` |
| The owner of the sources is asked at every use of a kept brief | [kept.py](../../../../src/gefi_model/retrieval/kept.py) | `test_kept.py` |
| Replacing an archive after a revocation, in steps that can be repeated | [archive-operations.md](archive-operations.md) | `compaction.test.ts` |
| workers.dev, preview addresses, public address, custom domains and CORS of buckets | [exposure.ts](../../storage/read/exposure.ts), [workers/read](../../workers/read/index.ts) | `exposure.test.ts` |
| HSTS, hosts of a firewall rule, target of a CNAME | [edge/read](../../edge/read/index.ts), [expression.ts](../../edge/read/expression.ts) | `exposure.test.ts` |

## New facts in the inventory

| Field | Meaning | When it is absent |
| --- | --- | --- |
| `worker.workers_dev`, `worker.preview_urls` | On or off | Not read. Never "off" |
| `r2_bucket.public_address` | The r2.dev address is on. The address itself is dropped, because it holds an id | Not read. Never "private" |
| `r2_bucket.public_domains` | How many custom domains are on, with those of other zones | The list was not read in full |
| `r2_bucket.cors` | For each rule `any`, `pattern` or `listed`, and the methods. `[]` means no rules | Not read |
| `zone.hsts` | `disabled`, or `enabled` with `max_age=` and flags | Not read, or `hsts` was not asked for |
| `security_policy.scopes` | For each rule `all`, `hosts:…`, `within:…`, `unlisted`, `unknown` | Rules not read |
| link `points_to` | A CNAME leads to this record or Pages project | See the unresolved list |

`within` means that only some requests to the hosts match. `unlisted` means that a host is not in the inventory, so it is
not named. Only a target inside a granted zone can be `missing`. A `pages.dev` name outside the account stays `unknown`.

## For the others

| Session | Offered or needed |
| --- | --- |
| A | The four reads in `PROPOSED_OPERATIONS` are your proposals and stay closed. A test fails if the paths differ. Once a person accepts one, add its transport entry, and the host names it in `confirmedOperations`. R2 answers for the default jurisdiction only |
| B | `from-inventory.ts` can fill `preview_urls`, `dev_url`, `custom_domains`, `cors`, `hsts`, `hosts` and `target` from the table above. Please decide what each means for a finding. An absent field must stay `null`, and `within` does not protect a whole host |
| D | `evidenceRecord` is unchanged. [The synthetic crosswalk](../../../../tests/repo/data/register-crosswalk.mock.json) shows the form of a real one |
| E | `Shelf` in `kept.py` takes a callable that returns your `gefi.model.rights-state.v1` ([PR 144](https://github.com/GenerativeFinance/model/pull/144)). It refuses on `denied`, on `unavailable`, on a stale answer and for a reader without a needed clearance. The view behind a brief has to be frozen for `retrieval`. The crosswalk joins experiments to versions; skip rows with `ambiguous` |
| F | The simulator has no zone setting `security_header`, so `hsts` is off unless asked for. After it is added, pass `hsts: true` in `mcp/handlers.ts` |

## Rollback

Each part is one commit and can be reverted alone. Snapshots written before stay readable. Snapshots with `points_to` or the
new fields are refused by older code, so keep the old archive until the new code stays. The first comparison across the
change shows `points_to` links as added, although the records did not change.

## Limits and open checks

- All checks ran on `60b15d5cc42f07e994f193584c8d397656e8a2b0`: 4,208 Python and 1,651 connector tests passed.
- `test_two_processes_make_one_result_twenty_five_times` fails now and then, also with the code of `main`: 8 of 40 runs. In
  `ops/publish.py` the process that wins the lock may not be the one that made the file, and then nobody removes it.
- `not_run`: reads of a real account, the four proposed reads against the provider, real research sources, independent review.
- `not_run`: the kept briefs in one process with Session E's store. It was tried by hand against `27ab581` in a temporary merge.
- A rule expression with `not`, `ne`, `xor`, two conditions on the host or a raw string is `unknown`.
- Compaction names what it cannot erase. It says nothing about storage media.

# Session C handoff, wave 6

Refs #65, #66, #67, #68, #69 here, and #9, #11, #15, #23, #35, #38 for the Python side. Branch
`cf/w6-c-financial-knowledge-graph`, based on `main` at `862463b16c0d1efc61406a0e97e96f60c8fbd441`, which has [PR 108](https://github.com/GenerativeFinance/model/pull/108)
and [PR 113](https://github.com/GenerativeFinance/model/pull/113). `integration: mock`: no live account and no real research
source was read, and nobody independent has reviewed this. Older handoffs follow below.

## Source pins

| Source | Pin |
| --- | --- |
| `GenerativeFinance/gefi`, read only | `61d787a315a1883012273075efe56de12951be94` |
| Session A's runtime, read as text before it was merged | `42b3328` ([PR 128](https://github.com/GenerativeFinance/model/pull/128)) |
| `main` of this repository, merged in | `4c9f476c974109ff6f2253f5543d0bc2fff55165`, with the wave 6 work of Sessions A, B, D and E |
| Session D's join of inventory and versions, read as text | `origin/cf/w5-d-release-and-quant` ([PR 109](https://github.com/GenerativeFinance/model/pull/109)) |

## New

| Part | Where | Evidence |
| --- | --- | --- |
| All 92 models followed from definition to code, API, pages, tests and host, with every missing link named | [financial.py](../../../../src/gefi_model/adapters/repo/financial.py), `map implementations` | `test_questions.py` |
| Questions about code: where, which API, who shows it, data, tests, host, changes, issues | [questions.py](../../../../src/gefi_model/adapters/repo/questions.py), `where` | 27 questions in `data/engineering.json` |
| Bounded context for six kinds of specialist. `context.research(library, scope)` brings a cited brief into it | [context.py](../../../../src/gefi_model/retrieval/context.py), `context` | `test_context.py` |
| Research retrieval that reads terms, formulas, units and revisions | [retrieval](../../../../src/gefi_model/retrieval/README.md) | `test_research.py`, `test_terminology.py` |
| Causes ranked by what a test loads, cutoff, replay plan, failed tests from logs, stale documents | [diagnosis](../../../../src/gefi_model/diagnosis), `investigate --plan`, `ci-log`, `map drift` | `test_causes.py` |
| Index checked against itself and its commit | [consistency.py](../../../../src/gefi_model/adapters/repo/consistency.py), `map consistency` | `test_consistency.py` |
| Another catalogue held against the product | `map implementations --against rows.csv` | `test_consistency.py` |
| One resource with entrances, data, serving version, logs, reach of a change and what was not read | [infrastructure.ts](../../inventory/infrastructure.ts), `history.pictureAt` | `infrastructure.test.ts` |
| What served when, with rollbacks | `history.servingChanges` | `infrastructure.test.ts` |
| Evidence records for plans, and a check before use | [evidence.ts](../../inventory/evidence.ts) | `infrastructure.test.ts` |
| Hiding told from erasing, and an archive written anew without a resource | [archive.ts](../../inventory/archive.ts), `dispositionOf`, `eraseInto` | `infrastructure.test.ts` |
| Inventory answers as records for a specialist's context | [context.ts](../../inventory/context.ts), `context --inventory` | both test files |

Removed: `inventory/posture.ts`. Session B's `posture/from-inventory.ts` is the only converter. On our test estates both gave
the same items. They differed in the coverage label, in one denied read and in how a binding outside the profile is shown.

## For the others

| Session | Offered or needed |
| --- | --- |
| A | `Assembler.package` and `sources` in `retrieval/context.py` give the `sources` of `gefi.model.specialist-request.v1`. Pass `kinds`, because an undeclared kind is refused |
| B | The false `dns-origin-leak` for stand-in addresses, which we reported, is fixed in `6429552`. The words in `effects` did not change |
| D | `evidenceRecord(history, subject, at)` has the caller's handle, version, chain, configuration, serving versions, `valid_until` and `reasons`. Use it only when `reasons` is empty, and call `recheckEvidence` right before acting. Version names of the provider are not in it: `release/evidence.ts` still needs them from the host |
| E | `catalogue_table` and `evidence` in `financial.py` for the specialist catalogue. 28 of 92 rows are accepted by Session E's reader, 64 are staged because the product declares several versions. `Library.admitted` takes an `Admission` callable, which should wrap `release_terms`, and asks it again at display |
| F | `evidence.ts` and `context.ts` are drafts (`.draft1`). No tool answers with them yet |

## After the review by Session F

Session F read `7ce7117` and reported seven cases in [issue 152](https://github.com/GenerativeFinance/model/issues/152). All were right, and each is a test now.

- The owner of a source is asked where every reader of the library starts. A refused source gives no hit, no side of a conflict,
  no replacement and no support for a quote. One test calls every public reader after a withdrawal.
- Inventory records are `gefi.cloudflare.context-records.draft3` with `valid_until` and `project`. A package compares it with its own time, by
  default the clock. Files of `draft1` are refused.
- Rights to research count at the time of the package, not at the time the reader was made.
- Text in strings and between JSX tags counts as code when changes are compared.
- Reading a CI log takes time in line with its length.

## Erasure

A revocation hides and can be undone. `eraseInto` needs a revocation first and writes a new file. The receipt names what is
**not** erased: the old file, its copies, earlier answers and the resource at Cloudflare. The host deletes the old file and
its backups. All digests change, so evidence that names the old chain is reported as `other_history`. Names of an erased
resource can still occur in what stays, and `names_left` counts them. Owners recorded under another key than the inventory
ref have to be named in `owners`.

## Limits and open checks

- All checks ran on the merge with `main`: 4,096 Python and 1,627 connector tests passed.
- `not_run`: reads of a real account, real research sources, independent review, use of the context by a model.
- The model graph follows links that are written down. Status says that parts are connected, not that a result is right.
- The repository holds no list of 168 proposals or 140 extensions. They are reported as short, and none was made up.
- No read exists for tail consumers and alert policies. A picture says so under `monitoring`.
- The index format is now `gefi-model-index/2`. An older index is refused and has to be built again.

# Session C handoff, wave 5

Refs #65, #66, #67, #68, #69 here, and #3, #9, #11, #15, #23, #35, #38 for the Python side. Branch `cf/w5-c-knowledge-graph`, based
on `main` at `3a1b415` with [PR 108](https://github.com/GenerativeFinance/model/pull/108) merged into it.
`integration: mock`: no live account was read, and no independent reviewer has accepted anything. Older handoffs follow below.

## New

| Part | Where | Evidence |
| --- | --- | --- |
| History that survives a restart, with a chain that shows tampering, truncation and rollback | [archive.ts](../../inventory/archive.ts) | `archive.test.ts` |
| What serves traffic now, apart from what was uploaded last | [serving.ts](../../inventory/serving.ts) | `archive.test.ts`, `source.test.ts` |
| Input for the posture rules, replaced in wave 6 | `inventory/posture.ts` | `posture.test.ts` |
| Coverage by product, with 16 products that nobody reads yet | [report.ts](../../inventory/report.ts) | `posture.test.ts` |
| 10,000 to 100,000 resources | [bench-archive.ts](../../tests/C/bench-archive.ts) | [evaluation.md](evaluation.md) |
| Packages, Wrangler files, Git history, stale documents, model map | [adapters/repo](../../../../src/gefi_model/adapters/repo/README.md) | `tests/repo/test_graph.py` |
| Research retrieval and cited briefs | [retrieval](../../../../src/gefi_model/retrieval/README.md) | `tests/repo/test_research.py` |

## For the others

| Session | Offered or needed |
| --- | --- |
| A | `INSPECT` still has no view for the ten kinds named in wave 4 |
| A | Reads for Session B's rules need new registry rows: the preview address of a Worker, and the public address, custom domains and CORS of a bucket |
| B | A ruleset now has `effects`, one entry for each rule beside `actions`: `skips:<phases>`, `acts`, `logs_only`, `none` or `unknown`. Which TLS setting failed is not recorded: an attribute for it made a failed read look like a change. HSTS and the existence of CNAME targets are still not recorded. `actions`, `selectors` and `content_digest` did not change |
| B | `postureInput` builds `gefi.cloudflare.posture-snapshot.v2`. `left_out` and `limits` say what it could not fill. Tokens, environments and dependencies are always `absent`, and five sections are never complete |
| D | `resourceEvidence(history, ref, at)` gives the snapshot digest, version and revision of a resource. Act only on `usable: true` |
| E | `gefi-model map models` is repository evidence for the catalogue. It confirms 92 definitions and finds no list of 168 or 140. The research library needs sources that Session E admitted |
| F | `workerSourceHandler` still has to be registered, and the host must enable `workers.scripts.content` |
| 1 | `gefi.model.analyst-brief` and the research library are drafts. Registering them needs files in `schemas/` |

## Limits and open checks

- Revoking a scope hides its data and does not erase it from the archive file. Erasure means deleting the file.
- One process holds the archive. After a failed write it stops answering until it is opened again.
- `not_run`: any read of a real account, any real research source, independent review, a check of `postureInput` by
  Session B (its merged rules do run on it in `posture.test.ts`), plans run on `resourceEvidence` by Session D.
- A snapshot taken before `effects` existed differs from the next one in that attribute, so rulesets show up once as drift.
- No new relation kinds were added to the inventory in this wave. The coverage report names what is missing.

# Session C handoff, wave 4

Refs #65, #66, #67, #68, #69; prepares #35, #36, #37, #38. Branch `cf/w4-c-resource-provenance`, based on `main` at `26e2416`.
`integration: mock`: nothing here qualifies a live service, and no independent reviewer has accepted it. The handoff of
[wave 2](#session-c-handoff-wave-2) follows below and describes its own state.

## Status

| Work package | State | Evidence |
| --- | --- | --- |
| Discovery, `cf_worker_source` | Done with mock data. No tool is wired to it yet, see session F | `source.test.ts`, `storage.test.ts` |
| Identities | Done. Equal to Session B's keys for 11 shared kinds. Plans need [PR 99](https://github.com/GenerativeFinance/model/pull/99) | `identities.test.ts` |
| GeFi estate | Done from files of one commit | [gefi-estate.md](gefi-estate.md) |
| Provenance bridge | Done with synthetic records. It writes the store's record formats and is not connected to a running store | `provenance.test.ts` |
| Specialist relations | Design and mapping done. All 92 profiles are blocked by missing records | [gefi-estate.md](gefi-estate.md) |
| History | Done in memory. A lasting store is the host's choice | `history.test.ts` |
| 50,000 resources | Done | [evaluation.md](evaluation.md) |

## Run

```bash
npm ci
```

```bash
GEFI_REPO=<clone of gefi> KNOWLEDGE_PYTHON=<python with gefi_model> node --test tests/C/*.test.ts tests/C/gefi/*.test.ts
```

Without the two variables, five tests are skipped and say why.

## Not run

| Check | State | Reason |
| --- | --- | --- |
| Any read of a real Cloudflare account | `not_run` | Forbidden |
| Independent review | `not_run` | An agent of this session reviewed the code and found 15 groups of defects. All are fixed and tested. That is not an independent review |
| Plans that take `ref_` handles | `unavailable` | Session D's change is in an open pull request |
| Drive research behind #35 | `not_run` | Private. Nothing was read or copied |
| Is a script download the active version or the newest upload? | Unverified | The handler therefore requires both to be one version |
| Order of WAF phases, several consumers for one queue | Unverified | As in wave 2 |

One quote in the estate may occur more than once in its file. The note then links to the first place.

## For the others

| Session | Needed |
| --- | --- |
| A | `INSPECT` has no view for ten kinds: Durable Object namespace, Vectorize index, AI model, AI gateway, workflow, container, Worker domain, gateway rule, API operation, registration. Our blind spot for buckets has the name used in [PR 101](https://github.com/GenerativeFinance/model/pull/101) |
| B | Nothing new. Source reads still need one approval for each Worker |
| D | `planInventory` fits the `Inventory` port. It has no version digests, so `versions()` raises `unavailable` |
| E | `eventsOf` and `driftBetween` can feed incident timelines |
| F | Register `workerSourceHandler` in `mcp/handlers.ts`, and let the host enable `workers.scripts.content` |
| Knowledge and specialist owners | The four decisions in [gefi-estate.md](gefi-estate.md). The [crosswalk fixture](../../tests/C/gefi/crosswalk.synthetic.json) shows the records. No code outside this session's paths was written |

# Session C handoff, wave 2

Refs #65, #66, #67, #68, #69; parent #50. Branch `cf/c-discovery`, based on `main` at
`3ce8c2f`. `integration: mock` throughout: this cannot qualify a live service, and no independent reviewer has accepted it.

There was no earlier `cf/c-discovery` implementation to continue. The branch started from `main` in this session.

## Run

Node 22.18 or newer runs the TypeScript directly. From `connectors/cloudflare`:

```bash
node --test tests/C/*.test.ts
```

```bash
GEFI_REPO=<clone of GenerativeFinance/gefi> node --test tests/C/gefi/reconcile.test.ts
```

```bash
node --expose-gc tests/C/bench.ts
```

Type checks need Session A's `package.json` and `tsconfig.json`, which are not on this branch.

## Acceptance criteria

| Issue | Criterion | State | Evidence |
| --- | --- | --- | --- |
| #65 | No foreign results, counts, cursors, joins or cache entries. 10,000 resources without loss or duplicates. Explicit coverage on denial | Met with synthetic data | `scale.test.ts`, `graph.test.ts` |
| #66 | Trace route to version to build, or name the missing link. Git configuration never claims a deployment. No secret values or raw bindings | Met with synthetic data | `workers.test.ts`, `intent.test.ts` |
| #67 | Migration status unknown without a ledger. No arbitrary SQL, bodies, key values, message pulls or reads outside the prefix | Met with synthetic data | `storage.test.ts` |
| #68 | Five families report typed states. No inference, lookup, start, spawn, prompt capture or paid action | Met with synthetic data | `compute.test.ts` |
| #69 | Effective policy only with all inputs. No restricted details, credentials or identities | Met with synthetic data | `edge.test.ts` |
| all | Failure controls with a captured result, and unavailable integrations explained | Met | [transcripts.md](transcripts.md), next table |

The issues stay open. They also ask for an independent reviewer, and none has looked at this yet.

## Not run

| Check | State | Reason |
| --- | --- | --- |
| Any read of a real Cloudflare account | `not_run` | Forbidden in this wave. Whether the documented answers match reality is therefore open |
| `invoke` with these handlers | `not_run` | #48 forbids running unreviewed branch code. Types and answers were checked instead, see below |
| Session F's simulator, Session B's gate | `not_run` here | Same reason. Session F published `tests/F/integration/c-discovery.test.ts`, which drives this scan through its simulator at `d9503d8`. The code has changed since, so Session F should run it again. Its result is Session F's evidence, not ours |
| Product state against intent (`compareIntent` for GeFi) | `unavailable` | Needs a scan |
| Order of the WAF phases | From a search result of Cloudflare's phase list | The documentation host is not reachable from here. A reviewer should compare `ORDERED_PHASES` with the page |
| Repeat of the review below by someone independent | `not_run` | The reviewer was an agent of this session |
| May a queue have several consumers? | Unverified | The model allows any number |

## Adversarial review

An agent of this session, which had not written the code, tried to break it. It reported 14 groups of defects and
three minor ones. All are fixed except one point, which was kept on purpose: a Pages project still shows its custom hostnames
when their zone was not granted. `tests/C/review.test.ts` covers the serious ones and most of the others. Fixed without a test
of their own: class exports by name, wildcard routes as hostnames, and matching by service in `compareIntent`. The serious
ones were:

- one malformed record made a resource look deleted;
- a renamed environment made the whole estate look deleted;
- a domain showed the name of a Worker outside the grant;
- a ruleset reference could land in another zone;
- a zone that could not be read was missing without a gap.

This is not the independent review that the issues ask for.

## For the other sessions

| Session | Read as text at | Contact point |
| --- | --- | --- |
| A | `390a8808a2795341b05838192d5ac0b50a4fe437` | `inventoryHandlers` fits `ToolHandlers`. Type-checked against `contracts/v1` with A's own compiler settings, and 313 answers validated against the generated JSON Schemas with Ajv. No code of A was run |
| B | `8d60734f81a4bb6c8f99f791a776da09023ee325` | Two gaps. `PolicyPort` in `inventory/ports.ts` asks one yes or no question for each read and each resource, so B's gate needs a small adapter. `posture/model.ts` wants its own snapshot shape, which nobody has agreed with us yet |
| D | `06e11795c1ab9a5af31b783df99db419938a57de` | `plans/plan.ts` describes an `Inventory` port. We can supply `ref`, `kind`, `region` and `dependents`. We do not know `manager`, `revision` as a number, or secret revisions. `affectedBy` can fill `blastRadius` |
| E | `6fdcb78db7a9b1d2baa9a83c2a627dd130366443` | Wants an adapter for `retry_inventory_read`. A repeated `runScan` does that. Not connected |
| F | `0eb111e98cf4b6ba72d4f18b466d5ea52984c2e7` | All 49 provider paths, methods, permissions and paging modes agreed with the simulator's table at `62c806d`. Since then only query names and one S3 label changed there. `r2.objects` (S3) is extra here |

Connect the handlers like this:

```ts
handlers: inventoryHandlers({ load, failure: (reason) => new ConnectorError(reason), maxAgeMs: 3_600_000 })
```

`load` returns the newest snapshot and the scope it was scanned under. An answer covers only resources that the host put into
the context, by the context's own handles.

To scan through a real transport, map `ProviderRequest { operation, path, query }` to HTTP:

- `d1.schema` sends a template id. The transport puts in the fixed statement `SCHEMA_STATEMENT`. No SQL comes from a caller.
  Session B reviewed template `sqlite_schema/2` and will allow exactly that body when this path is connected to its policy.
- `workers.source` returns `{ content_type, bytes }`.
- `r2.objects` needs its own read-only S3 principal, bound to the bucket.
- Answers arrive without the Cloudflare envelope. `info` holds the paging data.

## Limits

- Names in source code and in the workflow are found by text patterns. Computed names are missed.
- Hostnames join to DNS records only on an exact match. Wildcards stay unlinked.
- Rate limits, retries and credentials belong to Session A's transport. A scan stops a collection at the first failed page.
- A snapshot lives in memory and is rebuilt for each scan. Nothing is stored or scheduled here.
- An ambiguous service binding makes every answer about Workers in that account `partial`, even where a person could rule it out.

## Inventory capacity and restore follow-up

Refs #65 and #122. The [capacity report](inventory-capacity.md) records synthetic graph and history costs at four sizes,
pagination and incremental recovery regressions, and the authority-floor transaction and rollback test.

The [inventory evidence report](inventory-evidence-freshness.md) records bounded authorization for coverage gaps,
historical Worker and Pages evidence expiry, backup restoration under the current authority floor, and scale measurements.
