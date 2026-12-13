#!/bin/bash
# Runs every suite in tests/ against a throwaway data dir and prints a summary.
# build_app.sh calls this and refuses to build when anything fails.
set -u
cd "$(dirname "$0")" || exit 1

PY=".venv/bin/python"
[ -x "$PY" ] || PY="python3"

pass=0
fail=0
failed=""
total_asserts=0

for t in tests/test_*.py; do
  [ -e "$t" ] || continue
  name=$(basename "$t" .py)
  log="/tmp/lilchat-test-${name}.log"
  if "$PY" "$t" >"$log" 2>&1; then
    n=$(grep -c '^PASS ' "$log")
    total_asserts=$((total_asserts + n))
    printf '  ok    %-28s %3d checks\n' "$name" "$n"
    pass=$((pass + 1))
  else
    n=$(grep -c '^FAIL ' "$log")
    printf '  FAIL  %-28s %3d failed  (%s)\n' "$name" "$n" "$log"
    grep '^FAIL ' "$log" | head -5 | sed 's/^/        /'
    fail=$((fail + 1))
    failed="$failed $name"
  fi
done

echo
if [ "$fail" -eq 0 ]; then
  echo "tests: $pass suite(s) passed, $total_asserts checks"
  exit 0
fi
echo "tests: $fail suite(s) failed:$failed"
exit 1
