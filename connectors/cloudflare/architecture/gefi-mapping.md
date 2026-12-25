# Mapping to GeFi's engineering contracts

The code is `contracts/v1/gefi.ts`. It maps documents and starts nothing. Compared with pull request 27 (contracts), 28
(controller) and 86 (capability broker) in GenerativeFinance/model, at `242a036` and the branch `claude/s04-05-broker`.

## Request: `gefi.model.tool-request.v1` to a tool call

| Controller field | Use here |
| --- | --- |
| `tool`, `tool_version` | One of the 18 tools, version `"1"` |
| `arguments` | The tool's `input`, validated again |
| `principal.id`, `fencing_token` | Compared with the host's values. The document only claims them |
| `issued_at`, `expires_at` | The request must be inside them |
| `capability` | Must be one the host names. **The controller has no Cloudflare capability yet** |
| `read_paths`, `write_paths` | Must be empty |
| `idempotency_key` | Not used for reads. Changing tools are refused on this path: the document has no approval |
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

`integration` stays `mock` for a mock and becomes `integrated` only for `live`, which this version refuses. The complete
result is in `output`, or only its digest when it is larger than the controller allows.

## Policy decisions and receipts

| Broker (pull request 86) | Connector |
| --- | --- |
| Grant digest | `authorizationRef` |
| Grant's action list | `operations` in `Allowed` |
| Receipt | Two audit records: decision and outcome |
| `network: "denied"` | No equivalent. The broker cannot grant a Cloudflare call today |

## Open decisions for people

1. Add a read-only Cloudflare capability to the controller, or keep the connector separate.
2. If it is added, decide which broker grant allows network access and to which hosts.

Checked: the Python `ToolResult` contract accepts all 45 mapped samples, one per reason plus a success, and Python's canonical
JSON gives the same bytes. Not checked: a real controller run, which is `not_run` because the capability is missing.
