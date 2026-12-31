# Mapping to GeFi's engineering contracts

The bridge in `contracts/v1/gefi.ts` projects `gefi.model.tool-request.v1` and `gefi.model.tool-result.v1` documents.
Python's `ToolRequest` and `ToolResult` in `src/gefi_model/contracts/tools.py` define the outer envelopes. The connector
validates arguments with the same tool definitions used by its dispatch and generator. The bridge performs no I/O.

## Request: `gefi.model.tool-request.v1` to a tool call

| Controller field | Use here |
| --- | --- |
| `tool`, `tool_version` | Known tool and controller version `"cloudflare.v1"`. Standalone hosts can still read legacy `"1"` |
| `arguments` | The tool's closed v1 input, including a complete connector envelope. Python MCP hosts fill their own connector fields via `Binding` |
| `principal.id`, `fencing_token` | Compared with the host's values. The document only claims them |
| `issued_at`, `expires_at` | The request must be inside them |
| `capability` | The host supplies the set. Controller v1 uses `infra_read` for reads and `infra_plan` for plan, validate and incident draft |
| `read_paths`, `write_paths` | Empty lists, or omitted to use the Python defaults. Other values are refused |
| `idempotency_key` | A request identity for the controller. A change, job stop or incident submission is refused on this path |
| `budget`, `task_id`, `plan_digest`, `step_id` | For the host, when it makes the context and reserves the budget |

## Result to `gefi.model.tool-result.v1`

| Connector | Controller | Reason |
| --- | --- | --- |
| `ok` | `succeeded` | |
| `partial` | `failed`, code `coverage_incomplete` | A controller must not take part of the data for all of it |
| `invalid`, `denied`, `stale`, `conflict` | `refused` | |
| `unavailable`, `rate_limited` | `unavailable` | May be tried again |
| `timeout` | `timed_out`, or `cancelled` | |
| `unknown_effect` | `failed`, not retryable | `unavailable` would invite a second attempt at a change that may have happened |
| `internal` | `failed` | |

The bridge preserves `mock` integration and maps a `live` connector result to `integrated`. A connector result stays
inline up to 256 KiB. Larger results carry the audit reference and digest. Artifact size, output usage and digest are
computed from the same UTF-8 bytes. Partial coverage remains a failed controller result with reviewable evidence.

## Policy decisions and receipts

| Broker (pull request 86) | Connector |
| --- | --- |
| Grant digest | `authorizationRef` |
| Grant's action list | `operations` in `Allowed` |
| Receipt | Two audit records: decision and outcome |
| `network: "denied"` | No equivalent. The broker cannot grant a Cloudflare call today |

## Open decisions for people

1. Independently review the profile, operation allowlist and authority used by any live host.
2. Keep the approved provider account and its network access outside the model session.

Offline checks compare failure and success mappings, canonical JSON bytes, and generated v1 tool manifests. Session F
owns the Python MCP projection and its partial-result parity follow-up. The bridge
requires a trusted host to construct context and supply authorization. A live controller run is `not_run`.

The product's infrastructure reference keeps the definitions, validators and dry-run planner outside the deployable
workspace. It uses its own product contracts. [Pinned product reference](https://github.com/GenerativeFinance/gefi/blob/a81d26931d59006789e1157a0260df00c39da205/infrastructure/cloudflare/intelligence/README.md#L1-L42)
