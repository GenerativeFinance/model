#!/bin/sh
# Every check of the connector's Python files. Run it from the root of the repository, after `uv sync` and `npm ci`.
set -eu
own=connectors/cloudflare
# Without a cache: the order of imports can change although the file did not.
uv run ruff check --no-cache --config $own/evaluation/ruff.toml $own
uv run ruff format --check --config $own/evaluation/ruff.toml $own
uv run mypy --config-file $own/evaluation/mypy.ini $own/clients $own/evaluation
GEFI_MODEL_SRC="$PWD/src" uv run python -B $own/tests/F/clients_test.py
# The inference adapter is part of this repository, so the tests with its session run as well.
GEFI_INFERENCE_TREE="$PWD" GEFI_MODEL_SRC="$PWD/src" uv run python -B $own/tests/F/agent_test.py
uv run python -B $own/tests/F/decisions_test.py
