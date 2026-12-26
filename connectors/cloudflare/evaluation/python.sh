#!/bin/sh
# Every check of the connector's Python files. Run it from the root of the repository, after `uv sync` and `npm ci`.
set -eu
own=connectors/cloudflare
uv run ruff check --config $own/evaluation/ruff.toml $own
uv run ruff format --check --config $own/evaluation/ruff.toml $own
uv run mypy --config-file $own/evaluation/mypy.ini $own/clients $own/evaluation
GEFI_MODEL_SRC="$PWD/src" uv run python -B $own/tests/F/clients_test.py
# GEFI_INFERENCE_TREE, a checkout of the inference branch, adds the tests with its session. They are skipped without it.
GEFI_MODEL_SRC="$PWD/src" uv run python -B $own/tests/F/agent_test.py
uv run python -B $own/tests/F/decisions_test.py
