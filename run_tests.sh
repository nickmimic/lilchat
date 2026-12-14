#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Runs every suite in tests/ against a throwaway data dir and prints a summary.
# build_app.sh calls this and refuses to build when anything fails.
#
# Your real data is fingerprinted before and after: if any test touches
# ~/Library/Application Support/lilchat the run fails, even if the suite passed.
set -u
cd "$(dirname "$0")" || exit 1

PY=".venv/bin/python"
[ -x "$PY" ] || PY="python3"
REAL="$HOME/Library/Application Support/lilchat"

fingerprint() {
  if [ ! -d "$REAL" ]; then
    echo "absent"
    return
  fi
  # Hash of every file's hash, name and size under the real data dir.
  find "$REAL" -type f -exec shasum {} \; 2>/dev/null | sort | shasum | awk '{print $1}'
}

before=$(fingerprint)

export LILCHAT_TEST=1          # store refuses the real dir under this flag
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

after=$(fingerprint)

echo
if [ "$before" != "$after" ]; then
  echo "tests: FAILED — your real data folder changed during the run:"
  echo "  $REAL"
  echo "  before: $before"
  echo "  after : $after"
  echo "  No test may write there; find the offender before trusting any result."
  exit 1
fi

if [ "$fail" -eq 0 ]; then
  echo "tests: $pass suite(s) passed, $total_asserts checks"
  echo "tests: real data untouched ($REAL)"
  exit 0
fi
echo "tests: $fail suite(s) failed:$failed"
exit 1
