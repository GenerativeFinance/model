# GeFi platform read handoff

The model package exposes `platform_read(request, actor, ports)` and the installed command `gefi-model platform-read`.
The two closed JSON documents are [request v1](../../../schemas/platform-read-request.v1.schema.json) and
[reply v1](../../../schemas/platform-read-reply.v1.schema.json). The Python function is an adapter boundary for
the existing product host. It opens no listener and uses no production credential. The CLI serves packaged
synthetic examples with `--mock`. Access to any other data requires the product to supply live, reviewed ports.

## Read-only product audit

The observed GeFi main was `1b134dd59f1398e8264b7fb51e5cb3c15a38a809`. The model's existing
[product lock](../../../contracts/gefi-lock.json) remains at `a81d26931d59006789e1157a0260df00c39da205`.
An adapter must declare the revision it actually verified. Updating the product lock or installing a product
adapter requires separate review.

With files extracted from observed main, the saved-run reader passed 12 tests. The product parser accepted 91
recorded chart files and 296 views and reported GF-M76's explicit no-record reason. The specialist request
schema agreed with all 35 shipped vectors, and the research protocol check accepted the published template
and rejected an extra field. The Node smoke used the archived code with local dependencies and import
resolution for TypeScript and JSON.

| Product surface | Handoff |
| --- | --- |
| Public model pages and charts | Keep recorded chart values as exact text or fractions and preserve nulls. The chart selector supplies a pinned view, series IDs and the half-open row range to `ChartRead`. A plot coordinate or display label cannot stand in for a cell. The public chart record still needs a verified product model-version binding. [Chart grammar](https://github.com/GenerativeFinance/gefi/blob/1b134dd59f1398e8264b7fb51e5cb3c15a38a809/platform/apps/web/src/lib/site/model-chart.ts#L1-L13) · [Chart inventory](https://github.com/GenerativeFinance/gefi/blob/1b134dd59f1398e8264b7fb51e5cb3c15a38a809/platform/apps/web/src/lib/site/model-charts/index.ts#L169-L183) |
| Project model pages and saved runs | Load the authorized run, attempt, manifest, version, result and artifact bytes through the owner API. Cross-check tenant and project, verify the receipt and bind the authorized artifact to the chart origin and view. A stale, denied or unverified run has no substitute. [Run reader](https://github.com/GenerativeFinance/gefi/blob/1b134dd59f1398e8264b7fb51e5cb3c15a38a809/platform/apps/web/src/lib/m8/model-run.ts#L72-L127) · [Grounded artifact reader](https://github.com/GenerativeFinance/gefi/blob/1b134dd59f1398e8264b7fb51e5cb3c15a38a809/platform/apps/api/src/generative/runtime.ts#L11-L60) |
| Research workflow | Map use-specific rights, withdrawn sources and the cutoff through the existing retrieval adapter. Render each attributed statement with its level, source revision, exact line, and supporting or competing evidence. A reported study or linked research proposal grants no availability. [Research rights and evaluation](https://github.com/GenerativeFinance/gefi/blob/1b134dd59f1398e8264b7fb51e5cb3c15a38a809/platform/packages/schemas/src/domain/research-register.ts#L9-L25) · [Research projection](https://github.com/GenerativeFinance/gefi/blob/1b134dd59f1398e8264b7fb51e5cb3c15a38a809/platform/packages/schemas/src/domain/research-register.ts#L76-L85) |
| Specialist and evaluation displays | Keep the exact project, purpose, model version, configuration, per-capability scope and evaluation receipt separate. The observed version page already has an explicit unavailable state. GeFi's specialist application request carries its own version and input constraints. Map those through reviewed bindings when needed. [Version page](https://github.com/GenerativeFinance/gefi/blob/1b134dd59f1398e8264b7fb51e5cb3c15a38a809/platform/apps/web/src/app/(workspace)/models/%5Bslug%5D/versions/%5BversionId%5D/page.tsx#L8-L21) · [Specialist application request](https://github.com/GenerativeFinance/gefi/blob/1b134dd59f1398e8264b7fb51e5cb3c15a38a809/platform/packages/schemas/src/domain/specialist-request.ts#L3-L40) |

## Host integration

Derive `PlatformActor` from the existing verified session and current project grants. `tenant` comes from
the principal's organization, `principal` from its user identity, and `project` and `purpose` from the granted
context. Authorize the exact operation on that subject. The `PlatformReadRequest` body supplies no actor or
grant. A request ID correlates the response and carries no authority. The saved-run source needs both
`runs:read` and `evidence:read`, plus artifact permission. Apply research-use, evaluation-display and listing
rights individually. [Product project admission](https://github.com/GenerativeFinance/gefi/blob/1b134dd59f1398e8264b7fb51e5cb3c15a38a809/platform/apps/api/src/project-admission.ts#L10-L47)

Implement [`PlatformReadPorts`](../../../src/gefi_model/ports.py) within the existing authenticated host. The port
must check current actor and project membership, resolve the exact subject from a trusted registry, and
validate all current source rights, consent, evaluation and product revision bindings. It issues a
`PlatformGrant` scoped to the canonical request digest. Use the earliest relevant expiry. A rights or evidence
change must advance the revision or withhold the grant. Return the same grant for the same unchanged snapshot.
Each callback shares the monotonic deadline. The controller checks the result binding and reauthorizes before
releasing fields. The host should also recheck access at its own storage reads and map provider errors before
they reach the browser.

| Operation | Typed response and adapter requirements |
| --- | --- |
| `chart` | `ChartDisplay` embeds the existing `gefi.model.chart-platform-reply.v1` from `ChartWorkflow.run_platform`. Feed it the pinned view and evidence, current `ChartPorts` grant and independently checked operation. Authorized clues include locations, missing observations, units and exact values. Clarification has no evidentiary payload. |
| `research` | `ResearchDisplay` permits descriptions, associations and interpretations with cited findings. A dispute retains counterevidence. Abstention carries a limitation without findings. Feed this projection from currently admitted results and verified source revisions, retaining the requested cutoff. Strip private locators or quotations that the actor may not read. The port must classify unsupported free-text intents before retrieval and produce no advice or forecast. Structured forecast, recommend and trade requests already refuse before the adapter reads. |
| `availability` | `AvailabilityDisplay` projects the existing scientific capability matrix. `disabled` carries reasons. `owner_review_required` means the capability has a current assessment that the owner can review, with the exact scope and expiry. It still grants no action. The existing marketplace listing, authority and release interfaces govern commercial availability. PR #328 owns that catalogue. |
| `evaluation` | `EvaluationDisplay` selects one exact capability plus scope digest from the current capability matrix. `incomplete` withholds metrics and receipt, `synthetic` identifies measured fixture evidence, and `reviewed` displays the current reviewed receipt digest, evidence class and permitted aggregates. Keep protected cases, labels, raw evaluation records and reviewer identity inside the reviewed evidence system. This read does not qualify or approve a capability. |

The producer ports are trusted application components. The request contract cannot authenticate an actor,
reconstruct an approval or establish that a statement is true. Before serving the response, the product host
must validate the reply by version, check the operation and request ID match the submitted request, set
`Cache-Control: private, no-store`, and apply its existing denial and logging policy. Never use a previous
response for another actor or after withdrawal. At the display expiry, refresh from the owner API. For chart
highlights, join the returned reference to the exact series, row and source version.

## Results and errors

A successful envelope has `status: ok` and a typed `result.kind`. A deliberate research abstention or disabled
capability is a successful authorized read. On failure, `subject`, `result`, and `integration` are null. The response
contains the request ID, operation, status, and a stable error code. It carries no report, paths or source data.

| Code | Consumer behavior |
| --- | --- |
| `scope_denied` | Use the product's uniform missing-or-inaccessible state. Missing subject, consent withdrawal, wrong tenant or project, and stale permission expose no payload. Use the existing authentication challenge before invoking the API when the session is missing. |
| `unsupported_request` | Show the operation as unsupported. Keep prediction, advice and trading unavailable. |
| `no_chart`, `insufficient_evidence` | Show the source coverage limitation. Offer only selections the user is authorized to see. |
| `source_mismatch`, `source_unavailable`, `deadline_exceeded` | Show an unavailable state and discard the payload. Resolve fresh bindings before retrying. Never fill from a demo. |
| `unknown_schema` or malformed input | Fail validation before dispatch. Negotiate a supported contract version. The installed CLI emits its structured parser error on stderr. |

The installed command exits with 0 for an authorized read or when printing a fixture request, 2 for a typed
failed read, and 1 for an invalid document. [Example requests and replies](examples.v1.json)

## Clean-wheel rehearsal

Build and install an offline wheel in a fresh environment. The harness invokes the installed entry point from
an empty working directory, validates both contracts and measures cold CLI calls, including process startup and JSON
serialization. The two chart exercises reuse the existing controller. The research example is an invented two-line
source used to demonstrate competing evidence. The capability example is disabled and the evaluation exercise
counts one verified synthetic chart case.

```bash
evidence_dir="$(mktemp -d)"
uv build --offline --wheel --out-dir "$evidence_dir/wheel"
uv venv --offline --python .venv/bin/python "$evidence_dir/venv"
uv pip install --offline --python "$evidence_dir/venv/bin/python" "$evidence_dir"/wheel/gefi_model-*.whl
uv run python tests/integration/platform_read_wheel.py --command "$evidence_dir/venv/bin/gefi-model" --rounds 10
"$evidence_dir/venv/bin/python" tests/integration/platform_read_wheel.py --api --rounds 100
"$evidence_dir/venv/bin/gefi-model" platform-read --example research |
  "$evidence_dir/venv/bin/gefi-model" platform-read --request - --mock
```

On the shared Linux host, the installed Python API returned identical canonical digests across 100 reads per
workflow. The two clean CLI installations returned those same digests across ten repetitions per workflow. API timings
include the mocked authority and producer adapters. Cold CLI timings include Python startup, plugin discovery,
and serializing the returned document. The shared host was also running the test suite.

| Workflow | API median / p95 | Cold CLI median / p95 | Reply bytes |
| --- | ---: | ---: | ---: |
| Recorded chart | 4.23 / 20.45 ms | 8.78 / 13.48 s | 5,669 |
| Saved run chart | 3.35 / 29.98 ms | 5.28 / 8.91 s | 5,687 |
| Research explanation | 0.27 / 1.01 ms | 5.89 / 10.11 s | 1,721 |
| Availability | 0.58 / 6.74 ms | 4.22 / 5.25 s | 2,232 |
| Evaluation evidence | 6.35 / 25.99 ms | 5.38 / 7.07 s | 1,213 |

The cold CLI child-process RSS high-water mark was 61.0 MiB in that run.
The production integration is the in-process host interface. Real authority, product storage and evaluator
latency, usage cost, and commercial qualification were unavailable.

As a separate installed smoke, the existing `research-brief` producer was called over the repository's
synthetic Harbor library. The adapter projected competing source statements into the v1 research reply.
Withdrawing the latest Harbor source revision after retrieval caused `scope_denied` before publication.
The next authorized read omitted the withdrawn revision and retained the other admitted source.

The approved Drive folder was unreachable from this environment (proxy CONNECT 403). The rehearsal used only
public contracts and synthetic examples. Live use still requires reviewed product bindings for exact chart
and run identities, a current rights and consent adapter, an independently reviewed research and evaluation
producer, and the product owner's commercial activation decision. The model-side response does not activate a
specialist. The product repository remains read-only.
