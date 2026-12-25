# Decision: one reviewed connector SDK, offline first

Status: proposed, for issue #58. Needs a human review. Reviewed on 2026-12-24.

## Decision

GeFi's agents reach Cloudflare through one TypeScript package with 18 typed tools. Provider calls come from a fixed list
of reviewed operations. Reads use explicitly mapped REST. Changes use the official TypeScript SDK as a request builder.
The package sends, limits and reads every request itself. Live changes are refused. Live reads are off, and need a
configuration that a person authorized (`transport/remote.ts`).

TypeScript fits because the official SDK is typed there, and because product and Workers code are TypeScript too. The
Python controller stays as it is and gets a mapping, not a second implementation.

## Options

| Option | Use | Why |
| --- | --- | --- |
| Mapped REST | Reads | Two microseconds to build, envelope and errors stay visible, no extra dependency at run time |
| Official TypeScript SDK 7.5.0 | Building changes | Types check the bodies. Not used to send: it hides `success: false` in HTTP 200, reads error bodies without a limit, and takes settings from environment variables |
| GraphQL Analytics | Metrics | The only source for Worker and D1 metrics. Fixed query documents only |
| R2 S3 `ListObjectsV2` | Object names | Read-only object permission works only over S3. Signing stays outside the package |
| Wrangler | Release evidence | Its output file is read and checked. The package never starts it |
| Managed Cloudflare MCP servers | No | Broad tools and their own authorization. Our approval, budget and audit rules could not be enforced |
| Official Python SDK, `cf` CLI | No | Same API with fewer or no static types here. A CLI adds a process and parses text |
| Rust | No | No official typed client that covers these operations, and no measured need |
| Terraform, Pulumi | Not here | Good for owning desired state. They need state storage and wide credentials, so they stay a separate decision |

Statements about the managed servers, CLIs and infrastructure tools come from their documentation. None was run.

## Parts

```mermaid
flowchart LR
  Host[Host code] -->|authenticated context| Invoke
  Agent -->|tool and input| Invoke[transport/invoke]
  Invoke --> Contracts[contracts/v1]
  Invoke --> Tuples[registry]
  Invoke --> Policy[policy, budget, journal: B]
  Invoke --> Handlers[handlers: C, D, E]
  Handlers --> Gateway[transport/gateway]
  Gateway --> Adapters[REST, SDK, GraphQL, R2, Wrangler]
  Gateway --> Credentials[credential port: B]
  Gateway --> Transport[mock transport: F]
```

## One call

```mermaid
sequenceDiagram
  participant A as Agent
  participant I as invoke
  participant P as Policy
  participant J as Journal
  participant H as Handler
  participant G as Gateway
  participant T as Mock transport
  A->>I: tool, input
  I->>I: context, schema, handles, tuple, capability
  I->>P: authorize
  P-->>I: operations, limits, approval evidence
  I->>I: budget, idempotency key
  I->>J: decision
  I->>H: input, scope
  H->>G: registered operation
  G->>P: still current?
  G->>T: one bounded request
  T-->>G: answer
  G-->>H: untrusted value
  H-->>I: typed data
  I->>I: schema, redaction, schema, leak check, size
  I->>J: outcome
  I-->>A: result
```

**Trace, Pages inventory read.** `cf_list` with `pages_project` resolves to `pages.projects.list`. Policy is asked once, the
decision is recorded, one request is sent, projects that are not assigned are left out, and the outcome is recorded.

**Trace, rejected release.** `cf_deploy` with an approval handle that a model wrote. Policy has no approval evidence, so the
call ends with `approval_required`. The refusal is recorded, and no handler, credential or transport is reached.

Both traces are tests in `tests/A/handlers.test.ts`.

## Intended and observed state

Intended state lives in the repository and in approved plans, and is named by digest. Observed state comes from the
provider and carries a time, a revision and its gaps. A result never merges them: `cf_validate` compares them, and any
difference makes the plan stale. A partial read is never treated as proof that something is absent.

## Measurements

Node 22.24 on one Xeon core at 2.8 GHz, mock transport, no network. Run with `npm run build && npm run bench`.

| | Median |
| --- | --- |
| Full call with one mock request | about 0.2 ms |
| Refused call | about 0.04 ms |
| Build a read, REST map / official SDK | 0.002 ms / 0.56 ms |
| Load in a new process, connector / official SDK | 70 ms / 230 to 260 ms |

| | Mapped REST | Official SDK, sending itself | Managed MCP |
| --- | --- | --- | --- |
| Requests for one read | 1 | 1, plus hidden retries unless they are off | `not_run` |
| Permission | The operation's role | The same | OAuth scopes of the server |
| Audit | Decision and outcome per call | None | Outside our control |
| Portability | Any runtime with Node APIs | Node, Workers, browsers | Any MCP client |

Real latency, entitlements and the managed MCP transcript are `not_run`. They need an approved isolated account.

## Versions and ownership

- Contracts are version 1. A field may be added only as an optional output. Anything else is version 2, side by side.
- `contracts/v1/generated/manifest.json` holds a digest per tool, and `npm run generate:check` fails on an unplanned change.
- The provider API version is pinned in `registry/registry.ts`. The SDK would otherwise use today's date.
- `npm run registry:drift -- <clone of cloudflare/api-schemas>` compares the reviewed operations with a newer schema.
  A blocking change quarantines that operation only.
- An SDK upgrade must pass the test that compares all 51 reads with the REST map.
- Session A owns this package's contracts, registry and transport. The product repository is not a consumer.
- A second consumer needs an owner, its own project scope, a passed drift check and a reviewed release of this package.

## Deliberate limits

- Page state is in `coverage.nextCursor` for every tool, not inside each tool's data as issue #59 sketches it.
- `security` metrics are treated as sensitive, although #59 lists all metrics as `R`.
- A change needs its stored plan (`PlanPort`), a read of the present state in the same call, and `PolicyPort.beforeChange`
  directly before sending. A policy without that method cannot allow changes.
- `cf_apply` refuses to deploy. Releases have their own tool and approval.
- Stopping a job has no approval handle in its request, so policy must name the approval itself.
- `dbErrors` and queue history have no documented dataset and are refused.
- D1 metrics leave out requests that failed before SQL started, as Cloudflare documents.
- Worker metrics ask for `avg { sampleInterval }`. Cloudflare's documentation shows this field for another adaptive dataset, not
  for `workersInvocationsAdaptive`. Introspection has to confirm it before the first live query.
- Requests that may leave the machine are built by the official SDK and must equal the reviewed REST map.
- Bodies of `workers.versions.create` and `workers.settings.edit` are written here and not by the SDK, because the pinned schema
  asks for one JSON part. Modules are `files: [{ name, type, base64 }]`. No live upload has confirmed the format.
