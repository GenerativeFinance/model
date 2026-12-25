# GeFi model

A supervised, local-first engineering assistant for [GenerativeFinance/gefi](https://github.com/GenerativeFinance/gefi).
It gives engineers cited answers, bounded patch proposals and independently replayed evidence. A person decides
what happens next. It does not push, merge, deploy, spend money or make financial decisions.

The programme is tracked in [issue #1](https://github.com/GenerativeFinance/model/issues/1).
Current progress and blockers are in [docs/STATUS.md](docs/STATUS.md).

## Quick start

You need [uv](https://docs.astral.sh/uv/). It installs Python 3.12 if necessary.

```bash
uv sync --locked
uv run gefi-model doctor
uv run gefi-model validate tests/fixtures/contracts/valid/*.json
uv run pytest
```

After the first `uv sync`, everything works offline, without secrets and without a product checkout.

## What is here

| Path | Contents |
|---|---|
| `src/gefi_model/contracts/` | Versioned, closed, immutable wire contracts |
| `src/gefi_model/ports.py` | Protocols between modules: index, knowledge, executor, evaluator, inference, planner |
| `src/gefi_model/policy/` | Checks across documents: budgets, scope, identity, independence |
| `src/gefi_model/plugins/` | Drop-in commands and contracts |
| `schemas/` | JSON Schemas generated from the contracts |
| `pilots/repair-01/` | The first supervised repair ([docs](docs/repair-01.md)) |
| `cases/ts/` | Synthetic TypeScript defects, each with a corrected twin ([docs](docs/typescript-specialist.md)) |
| `ownership.toml` | Which session owns which path |
| `docs/adr/` | Architecture decisions |

## Contracts

`Task`, `Plan`, `ToolRequest`, `ToolResult`, `ExecutionReceipt`, `ReviewReceipt`, `EvidenceReference` and
`QualificationReceipt` are at v1. Every document names its contract, has every field written out, and is identified
by the SHA-256 of its canonical bytes. Anything else is refused with a stable reason code.

Receipts bind digests, but they are not signatures. Compare a receipt with a digest you hold independently.

## Working on this repository

Read [CONTRIBUTING.md](CONTRIBUTING.md). Coding agents must also read [AGENTS.md](AGENTS.md).
Report security problems as described in [SECURITY.md](SECURITY.md).
