# Connector clients and qualification follow-up

The audit started at `ba8182486fbc04d1fcf0ba896c5049e3fc1bb476`. The merged repository already supplied permission-filtered discovery, structured MCP results, the offline provider, a controller bridge, cumulative phase scoring and seven recovery drills.

| Issue | Verified locally | Remaining acceptance |
| --- | --- | --- |
| [#79](https://github.com/GenerativeFinance/model/issues/79) | Local stdio and loopback HTTP reject invalid messages and unsupported versions. An HTTP session uses the negotiated version, and a token that expires during upload cannot start a call. Closed sessions discard further requests. | Review a supported remote deployment, its authorization flow and its failure evidence. |
| [#80](https://github.com/GenerativeFinance/model/issues/80) | The Python connection serializes requests by refusing overlap. It bounds pending output, validates typed discovery, checks reply identities and preserves cancellation across delayed replies. Real client programs and scripted local proposals exercised the paths below. | An approved model that chooses calls and approved Apple Silicon running MLX. |
| [#81](https://github.com/GenerativeFinance/model/issues/81) | Allowed, refused and deliberately unusable replies are recorded per call. Fixtures cover 85 REST mappings, GraphQL and S3 listing, 87 of the 88 registered mappings and protocols. | An approved success fixture for entitled billing and independent comparison with real provider behavior. The billing fixture reports refusal and unavailability. |
| [#82](https://github.com/GenerativeFinance/model/issues/82) | The trusted report identity covers the phase summary and its scorecards. An unverified or changed report cannot produce a qualified connector receipt. | Independent protected cases, verified live measurements and a trusted evaluator output register. |
| [#83](https://github.com/GenerativeFinance/model/issues/83) | The setup guide exercises typed listing and a scoped denial without credentials. It describes the client-side version, cursor and reply checks. | A developer unfamiliar with the connector follows the setup independently. |
| [#85](https://github.com/GenerativeFinance/model/issues/85) | All eight scripted drills passed, including lost audit evidence, incompatible data and interrupted-client reconnection. | A second operator runs the tabletop without help and records who can authorize recovery. |
| [#130](https://github.com/GenerativeFinance/model/issues/130) | A later phase inherits earlier expiry. A supplied review only contributes an acceptance when its exact identity is present in the host's trusted register. Withdrawal, a missing predecessor, mock evidence and self-review block advancement. | Independent human review and a host-provided trust register backed by authenticated review records. |

## Client compatibility

Node v22.24.0 on Linux x86_64 served two versions of the same four-step transcript: capability discovery, inventory, a refused inspection and an allowed inspection. The provider was simulated in both. The core offers eight tools and the reference harness offers 18. Within each transcript, all clients that ran produced identical normalized statuses, refusal codes and data digests.

| Client | Version | Transport and result |
| --- | --- | --- |
| Python stdio bridge | 3.12.14 | Core and reference passed. The CLI transcript negotiated MCP 2025-11-25. The dedicated tests also negotiated 2025-06-18. |
| Claude Code | 2.1.358 | Both stdio transcripts passed using a loopback scripted API. |
| Codex CLI | 0.180.0 | Both stdio transcripts passed through direct app-server tool calls. |
| TypeScript MCP SDK | 1.32.3 | Both stdio transcripts passed with advertised output validation. Loopback HTTP passed on the reference server. |
| GeFi controller and local model host | Source at this review | Controller contract and scripted proposal checks ran against local fixtures. |
| MLX runtime and loaded weights | Unavailable | This host is Linux x86_64. Model-selected tool calls remain unmeasured. |

The standalone SDK and real client reports compare values and refusals under the same synthetic principal. `compared_clients` lists the successful transcripts used for comparison, and `identical_results` is unknown when fewer than two clients ran successfully. Remote transport compatibility and model tool-selection quality remain unmeasured. The GeFi product reference was read-only. Its planner documents pending approvals and a dry-run boundary. [GeFi intelligence README at `96a35c151c5744dc63264d3bea3863632e4413d5`](https://github.com/GenerativeFinance/gefi/blob/96a35c151c5744dc63264d3bea3863632e4413d5/infrastructure/cloudflare/intelligence/README.md#L21)

## Synthetic measurements

| Workload | Baseline p50 / p95 | Candidate p50 / p95 |
| --- | ---: | ---: |
| Cumulative scoring, 100 evidence rows | 8.751 / 33.998 ms | 3.158 / 8.380 ms |
| Cumulative scoring, 1,000 evidence rows | 79.244 / 164.892 ms | 24.445 / 51.772 ms |

The benchmark ran 40 paired repetitions at each size and alternated versions on one host. The record digests and qualified fixture outputs matched exactly. The fixture labels and approvals exist only inside the test. The candidate caches each canonical ordering key within a sort.

The full-stack evaluation recorded zero network attempts and reached no qualification phase. It matched 105/105 inventory cases, refused 1,000/1,000 cross-scope controls and matched 14/14 recovery cases. Synthetic 10,000-resource inventory measured 71 ms median and 100 ms p95. Full-stack call p95 was 51.5 ms for list, 48.0 ms for inspect and 37.8 ms for search. The 14 recovery cases measured 330.8 ms p95. No performance grade was assigned on this host.

## Reproduce

Run the TypeScript commands from `connectors/cloudflare` with Node 22.24.0 and the repository's Python environment. Set `GEFI_MODEL_TREES` and `GEFI_MODEL_SRC` to the checkout and its `src` directory, and `KNOWLEDGE_PYTHON` to the checkout's Python interpreter for joined tests.

```sh
node --test 'tests/F/**/*.test.ts'
node docs/runbooks/drill.ts
node evaluation/report.ts --subject=stack
git worktree add --detach /path/to/baseline ba8182486fbc04d1fcf0ba896c5049e3fc1bb476
npm --prefix /path/to/baseline/connectors/cloudflare ci --ignore-scripts
node tests/F/phases-bench.ts /path/to/baseline/connectors/cloudflare
```

From the repository root, run `./connectors/cloudflare/evaluation/python.sh`. With the pinned client binaries and an SDK installation already available, run the script below twice, once with `--core` and once without it. It starts the connector subprocess with an empty environment. Claude Code uses a local scripted API and Codex calls the MCP tools directly.

```sh
uv run python connectors/cloudflare/clients/real_clients.py --core \
  --node "$(command -v node)" --claude /path/to/claude --codex /path/to/codex \
  --sdk /path/to/sdk-installation --out /path/to/client-results.json
```

After an interrupted client, reconcile the audited job through the [recovery runbook](../../docs/runbooks/interrupted-client.md). The [phase reference](../../docs/reference/phases.md) describes the two trusted inputs an independent qualifier must provide. No rehearsal approves an operation or qualifies the connector for production.
