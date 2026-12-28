#!/bin/sh
# Every check of the connector's Python files. Run it from the root of the repository, after `uv sync` and `npm ci`.
set -eu
own=connectors/cloudflare
# Without a cache: the order of imports can change although the file did not.
uv run ruff check --no-cache --config $own/evaluation/ruff.toml $own
uv run ruff format --check --config $own/evaluation/ruff.toml $own
uv run mypy --config-file $own/evaluation/mypy.ini $own/clients $own/evaluation
# `-v` names the reason of every skipped test, which evaluation/evidence.py reads.
# The files share nothing, so they run at the same time. Each one's output is shown whole, and any failure counts.
# The inference adapter is part of this repository, so the tests with its session run as well.
export GEFI_INFERENCE_TREE="$PWD" GEFI_MODEL_SRC="$PWD/src"
logs=$(mktemp -d)
trap 'rm -rf "$logs"' EXIT
running=
for name in clients agent decisions evidence marketplace offer shelf; do
  uv run python -B "$own/tests/F/${name}_test.py" -v >"$logs/$name" 2>&1 &
  running="$running $name:$!"
done
failed=0
for entry in $running; do
  name=${entry%%:*}
  wait "${entry##*:}" || failed=1
  echo "== $name"
  cat "$logs/$name"
done
exit $failed
