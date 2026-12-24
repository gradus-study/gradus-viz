#!/usr/bin/env bash
# Run the service tests and every package test tree with one pytest process.
# ci/run.sh is the full check; this is the quick one.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"

paths=("$ROOT/services/viz-service/src")
for src in "$ROOT"/packages/*/src; do
  [ -d "$src" ] && paths+=("$src")
done
export PYTHONPATH="$(IFS=:; echo "${paths[*]}")${PYTHONPATH:+:$PYTHONPATH}"

targets=()
[ -d "$ROOT/services/viz-service/tests" ] && targets+=("$ROOT/services/viz-service/tests")
if [ "${VIZ_RUN_PACKAGE_TESTS:-1}" = "1" ]; then
  for tests in "$ROOT"/packages/*/tests; do
    [ -d "$tests" ] && targets+=("$tests")
  done
fi

if [ "${#targets[@]}" -eq 0 ]; then
  echo "no test directories found" >&2
  exit 1
fi

echo "PYTHONPATH=$PYTHONPATH"
exec "$PYTHON" -m pytest -q "${targets[@]}"
