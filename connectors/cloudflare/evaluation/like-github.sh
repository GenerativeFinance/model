#!/bin/sh
# The Python suites as GitHub's `check` job sees them, and the judgement of `evidence.py`. Run it before a push.
# GitHub's runners start no contained guest. A stronger computer runs those tests and does not notice that they would be
# skipped there. So this takes the rights away that a guest needs. It needs root and `setpriv`, and changes nothing else.
set -eu
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
[ "$(id -u)" = 0 ] && command -v setpriv >/dev/null || { echo "not_run: needs root and setpriv" >&2; exit 3; }
unset GEFI_MODEL_PRODUCT_REPO GEFI_TINY_MODELS GEFI_LLAMA_SERVER GEFI_MLX_PYTHON
python=${PYTHON:-.venv/bin/python}
weaker="setpriv --bounding-set=-sys_admin,-setuid,-setgid,-setpcap --inh-caps=-all"
# A shell makes its background jobs ignore an interrupt, and some tests send one. GitHub runs them in the foreground.
hear="import os, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL); os.execvp(sys.argv[1], sys.argv[1:])"
rest=
for folder in tests/*/; do
  name=$(basename "$folder")
  case $name in isolation | evaluation | repo | fixtures | __pycache__) ;; *) rest="$rest tests/$name" ;; esac
done
running=
part() {
  $weaker "$python" -c "$hear" "$python" -m pytest -q -p no:cacheprovider -o junit_family=xunit1 --junitxml="$out/$1.xml" $2 >"$out/$1.txt" 2>&1 &
  running="$running $1:$!"
}
part isolation tests/isolation
part evaluation tests/evaluation
part repo tests/repo
part rest "$rest"
failed=0
for entry in $running; do
  wait "${entry##*:}" || { failed=1; tail -30 "$out/${entry%%:*}.txt"; }
done
"$python" connectors/cloudflare/evaluation/evidence.py ci --pytest "$out"/*.xml || failed=1
exit $failed
