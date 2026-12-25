# Contributing

## Branches and pull requests

- Branch from `main`, one issue per branch, and keep each pull request small enough to review in one sitting.
- Every pull request needs a review by someone other than its author. Nobody approves their own work.
- Stay in the paths your session owns ([ownership.toml](ownership.toml)). A test checks that each path has one owner.
- Describe what you ran, what you did not run, and what remains open.

## Changing a contract

Published `v1` contracts are frozen. Any change to the accepted documents or to their bytes is breaking, including a
new optional field, because every field must be present. Add a `v2` type next to `v1` instead, and keep parsing `v1`.
Discuss it in an issue first, since all sessions depend on these types. `tests/contract` holds golden digests that fail
if v1 moves.

After adding a contract, run `uv run gefi-model schema write` and commit the generated file.

## Tests

| Directory | Purpose |
|---|---|
| `tests/unit` | One module, no I/O beyond a temporary directory |
| `tests/contract` | Golden documents, schemas and digests |
| `tests/integration` | Several modules together, with mocks labelled as mocks |
| `tests/security` | Negative tests: escapes, forged identities, injected instructions |

A test that needs the product repository is marked `requires_gefi` and is skipped in CI. Point
`GEFI_MODEL_PRODUCT_REPO` at a read-only clone to run it. Never add a test that needs a secret or the network.
