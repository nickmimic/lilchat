#!/bin/bash
# Build lilchat.app (arm64). The result is unsigned except for an ad-hoc
# signature, which is enough to run it on this Mac.
#
# Phase 4 replaces the last step with Developer ID signing + notarization.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

BUNDLE_ID="${LILCHAT_BUNDLE_ID:-com.example.lilchat}"
PY=".venv/bin/python"

if [ ! -x "$PY" ]; then
  echo "No .venv found. One-time setup:"
  echo "  uv venv --python 3.12 .venv"
  echo "  uv pip install --python .venv/bin/python pywebview pyinstaller"
  exit 1
fi

# Keep the build dependency-free at runtime: only stdlib + pywebview.
"$PY" - <<'EOF'
import sys, webview
print(f"building with Python {sys.version.split()[0]}, pywebview {getattr(webview, '__version__', '6.x')}")
EOF

# Nothing ships that fails its own tests.
if ! ./run_tests.sh; then
  echo
  echo "Tests failed — refusing to build. Run ./run_tests.sh to see the details."
  exit 1
fi

# The icon is generated, not checked in as a binary: redraw it if missing.
if [ ! -f lilchat.icns ] || [ make_icon.py -nt lilchat.icns ]; then
  echo "drawing lilchat.icns …"
  "$PY" make_icon.py
fi

rm -rf build dist

LILCHAT_BUNDLE_ID="$BUNDLE_ID" "$PY" -m PyInstaller --noconfirm --clean lilchat.spec

# Ad-hoc signature: required on Apple Silicon, no certificate involved.
codesign --force --deep --sign - --identifier "$BUNDLE_ID" dist/lilchat.app

echo
echo "Built: $(pwd)/dist/lilchat.app"
codesign --verify --deep --strict --verbose=2 dist/lilchat.app 2>&1 | tail -3

# Launch the bundle once with a stub model: a build that starts but cannot
# stream a reply is not a build worth handing over.
echo
if ! "$PY" tests/smoke_built_app.py; then
  echo
  echo "Smoke test failed — the built app does not stream a reply."
  exit 1
fi

echo
echo "Run it with:  open dist/lilchat.app"
