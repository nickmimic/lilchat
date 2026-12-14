#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Freeze the SearXNG that ships inside lilchat.app into dist/searxng/.
#
# Uses the pinned checkout (SEARXNG_SRC, default ~/searxng/src) and its own
# virtualenv, so the search engine's dependency versions are exactly the ones
# upstream pins — lilchat's venv stays free of Flask, lxml and curl_cffi.
#
# The commit is recorded in searxng_build.json, which build_app.sh copies into
# the bundle and Settings -> About displays.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

SRC="${SEARXNG_SRC:-$HOME/searxng/src}"
VENV="${SEARXNG_VENV:-$HOME/searxng/venv}"
PY="$VENV/bin/python"

if [ ! -d "$SRC/searx" ]; then
  echo "No SearXNG source at $SRC. Set SEARXNG_SRC to a checkout of"
  echo "https://github.com/searxng/searxng (the commit is recorded in the notices)."
  exit 1
fi
if [ ! -x "$PY" ]; then
  echo "No SearXNG virtualenv at $VENV (expected: uv venv + the pinned requirements)."
  exit 1
fi

COMMIT="$(git -C "$SRC" rev-parse HEAD)"
SHORT="$(git -C "$SRC" rev-parse --short HEAD)"
VERSION="$(git -C "$SRC" describe --tags --always 2>/dev/null || echo "$SHORT")"
DIRTY=""
if [ -n "$(git -C "$SRC" status --porcelain 2>/dev/null)" ]; then
  DIRTY="-dirty"
  echo "WARNING: $SRC has uncommitted changes; the bundle is not the pinned commit."
fi

echo "Freezing SearXNG $SHORT$DIRTY from $SRC"

# A frozen SearXNG cannot ask git anything, so give it the version it should
# report (settings -> About, /config) instead of the "1.0.0" fallback.
cat > "$SRC/searx/version_frozen.py" <<EOF
# SPDX-License-Identifier: AGPL-3.0-or-later
# Written by lilchat's build: the source revision this binary contains.
VERSION_STRING = "$VERSION$DIRTY"
VERSION_TAG = "$VERSION"
DOCKER_TAG = "$VERSION"
GIT_URL = "https://github.com/searxng/searxng"
GIT_BRANCH = "$(git -C "$SRC" rev-parse --abbrev-ref HEAD)"
EOF

rm -rf dist/searxng build/searxng-work

SEARXNG_SRC="$SRC" "$PY" -m PyInstaller --noconfirm --clean \
  --distpath dist --workpath build/searxng-work \
  searxng.spec

rm -f "$SRC/searx/version_frozen.py"

# Strip what a search server never needs at run time: pip/setuptools pulled in
# by build hooks, and the bytecode caches of the source tree we ship as files.
rm -rf dist/searxng/_internal/setuptools dist/searxng/_internal/pip \
       dist/searxng/_internal/wheel
find dist/searxng -name "__pycache__" -type d -prune -exec rm -rf {} + 2>/dev/null || true

# What the app shows in About, and what the notices name.
cat > dist/searxng/searxng_build.json <<EOF
{
  "name": "searxng",
  "version": "$VERSION",
  "commit": "$COMMIT",
  "dirty": ${DIRTY:+true}${DIRTY:-false},
  "source": "https://github.com/searxng/searxng",
  "license": "AGPL-3.0-or-later",
  "built": "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
EOF

echo
echo "Frozen: $(pwd)/dist/searxng ($(du -sh dist/searxng | cut -f1))"
echo "Commit: $COMMIT"
