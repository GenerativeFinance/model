# Session C handoff, wave 5

Refs #65, #66, #67, #68, #69 here, and #3, #9, #11, #15, #23, #35, #38 for the Python side. Branch `cf/w5-c-knowledge-graph`, based
on `main` at `3a1b415` with [PR 108](https://github.com/GenerativeFinance/model/pull/108) merged into it.
`integration: mock`: no live account was read, and no independent reviewer has accepted anything. Older handoffs follow below.

## New

| Part | Where | Evidence |
| --- | --- | --- |
| History that survives a restart, with a chain that shows tampering, truncation and rollback | [archive.ts](../../inventory/archive.ts) | `archive.test.ts` |
| What serves traffic now, apart from what was uploaded last | [serving.ts](../../inventory/serving.ts) | `archive.test.ts`, `source.test.ts` |
| Input for the posture rules | [posture.ts](../../inventory/posture.ts) | `posture.test.ts` |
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
