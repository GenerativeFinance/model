# Source, identity, history and data provenance

Refs #65, #66, #67; prepares #35, #36, #37, #38. `integration: mock`. Samples are in [transcripts-provenance.md](transcripts-provenance.md).

## Three permissions that never imply each other

| Permission | Who gives it | What it allows |
| --- | --- | --- |
| Metadata | The scope and `PolicyPort`, for each read | Names, settings and relations of assigned resources |
| Source and data plane | One approval for each Worker, database, namespace or bucket prefix. The host must also enable the source read | Comparing a digest, or reading key and object *metadata*. Never a value, a body or source text |
| Use of data | The knowledge store's rights decisions and a person's admission | Nothing here gives it. `judge` can only refuse or say `needs_admission` |

## `cf_worker_source`

`workerSourceHandler({ reviewed, load, failure, maxAgeMs })` downloads the script once, hashes each module and compares the set
with a build that a person reviewed. A complete match needs all of these: the reviewed record exists, all bytes are equal, and
the last scan read all versions and deployments and shows one version with all traffic, built from the reviewed commit.
`match` alone compares bytes. Rely on it only when `coverage.complete` is true; otherwise the answer is `partial` and names the gap. Source text never leaves the handler.

The connector lists `workers.scripts.content` as gated. Without `enabledOperations: ["workers.scripts.content"]` the answer is
`operation_disabled` and nothing is sent.

## One identity

Three names exist for one resource: the caller's handle, the inventory `ref_`, and the policy's resource key.
`identityReport(graph, scope, handles)` joins them and lists every problem: wrong environment, two handles for one resource,
two resources with one name, a resource assigned to nobody. A test compares the key with Session B's for all 11 kinds that
both know, in three projects.

- `planInventory` serves Session D's `Inventory` port. There `null` means "does not exist, may be created", so it is returned
  only when a complete read proves it. Everything else raises an error.
- **Buckets are never proven absent.** Cloudflare's list shows the default jurisdiction only. An assigned bucket that it lacks is
  reported as `default_jurisdiction_only`, the same name that Session A uses.

## History

```ts
const history = new History({ store: new MemoryStore(), maxAgeMs });
history.append(snapshot);                     // refuses an edited one, one of another project, and one with older reads than the last
history.stateAt(ref, "2026-03-01T00:00:00Z"); // present, unknown, absent or not_recorded
history.dependenciesAt(ref, time, "in");
history.driftBetween(from, to);
history.eventsOf(ref, asKnownAt);
history.revoke({ account: "acct-a" }, time);  // hides it for all times, also earlier ones

const { snapshot: next } = await runIncrement({ ...options, base: snapshot, accounts: ["acct-a"] }, adapters);
```

- A question about a time is answered from the last snapshot of that time or before. If there is none, the answer is `not_recorded`.
- A failed read makes a resource `unknown`. Only a complete read makes it `absent`, and the next failed read makes it `unknown` again.
- A revocation also hides what the resource contains: bindings, versions, builds, deployments and Durable Object namespaces.
- Run increments one after another, each from the newest version. A second one from the same base is refused as `stale`.
- `expired` says that the evidence was already older than the limit at the time asked about.
- An increment reads whole accounts. The others keep their own observation times, so old evidence stays old. A changed grant,
  policy or revocation is refused before any read, because it needs a full scan.
- `Ownership` keeps two times: when an owner became responsible, and when that was recorded.
- `MemoryStore` is the only store here. A lasting one implements `SnapshotStore`; every snapshot is verified when it is loaded.

## Datasets

`ProvenanceRegister` holds what the brief lists: identifier, source revision and digest, vintage, retrieval time, rights for each
purpose, jurisdiction, retention, transformations, projects, revocation and approved specialist use. `resources` links a revision
to inventory refs.

`judge(request)` walks the revision and everything it was derived from. Each input needs its own rights. The cutoff selects the data;
the rights are always those of today. A dataset of another project gets the same answer as one that does not exist. If a result has
such an input, the answer says `withheldInputs: true` without a name, and is valid only at the moment of asking.

| Refusal | Do |
| --- | --- |
| `dataset_unknown`, `no_revision_by_cutoff` | Register the revision. Do not take a later one instead |
| `right_absent` and other `right_` codes | Ask the rights officer. Bucket access is no substitute |
| `specialist_not_approved` | Ask the owner of the specialist |
| `jurisdiction_not_covered` | Stop. Moving the data is a decision for a person |
| Storage codes | Scan again. If the resource is gone, tell the owner of the data |

`needs_admission` goes to the knowledge store. `tests/C/gefi/admission.ts` writes its `source-revision.v1` and `rights-decision.v1`
records. 400 random cases got the same answer from this register and from that store.

[`crosswalk.synthetic.json`](../../tests/C/gefi/crosswalk.synthetic.json) is a fixture for others: one bucket, five invented
datasets, rights, approvals and twelve requests with their answers.

## Specialists

`mapSpecialists` builds relations from profiles that the product repository owns: version, engine, dataset, storage, evidence,
evaluation, owner. Each relation is `recorded`, `missing` or `conflicting`. Missing is never filled in. `readiness` answers
`blocked` with reasons or `needs_review`. It never says ready. `restingOn(map, type, id)` finds the profiles that a bucket, dataset or
engine supports.

## Failure, escalation, rollback

- `not_recorded` or `unknown` where you expected a state: look at `driftBetween` and the gaps of that snapshot, then scan again.
- `conflict` when a snapshot is loaded: the stored copy was changed. Keep it, tell the security owner, and continue from a good copy.
- Suspected leak or wrong revocation: revoke the account in `History` and the dataset in the register first, then escalate.
- **Roll back** by removing `cf_worker_source` from the host's handlers and by no longer calling `History`. Nothing at the provider changes.
  Whoever deletes stored snapshots also deletes the only evidence about past states.
