#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Build lilchat.app (arm64) with the frozen SearXNG inside it, then sign it.
#
#   ./build_app.sh                 ad-hoc signature (runs on this Mac)
#   SIGN_IDENTITY="Developer ID Application: …" ./build_app.sh
#                                  Developer ID, hardened runtime, and — with
#                                  NOTARY_PROFILE set — notarized and stapled
#
# SIGN_IDENTITY and NOTARY_PROFILE come from the environment only. No
# certificate, password or team id is stored in this repository.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

BUNDLE_ID="${LILCHAT_BUNDLE_ID:-com.nickmimic.lilchat}"
VERSION="${LILCHAT_VERSION:-0.2.0}"
BUILD_NUMBER="${LILCHAT_BUILD:-$VERSION}"
SIGN_IDENTITY="${SIGN_IDENTITY:-}"
NOTARY_PROFILE="${NOTARY_PROFILE:-}"
ENTITLEMENTS="lilchat.entitlements"
PY=".venv/bin/python"

if [ ! -x "$PY" ]; then
  echo "No .venv found. One-time setup:"
  echo "  uv venv --python 3.12 .venv"
  echo "  uv pip install --python .venv/bin/python pywebview pyinstaller pymupdf pyobjc-framework-Vision"
  exit 1
fi

"$PY" - <<'EOF'
import sys, webview
print(f"building with Python {sys.version.split()[0]}, pywebview {getattr(webview, '__version__', '6.x')}")
EOF

# The licence travels in the bundle; the notices name what ships.
for f in LICENSE THIRD_PARTY_NOTICES.txt; do
  [ -f "$f" ] || { echo "missing $f — it is shipped inside the app"; exit 1; }
done

# Nothing ships that fails its own tests. LILCHAT_PREBUILD lets
# test_release defer the bundle-identity checks to the fresh bundle built
# below (needed when this release changes the version number).
if ! LILCHAT_PREBUILD=1 ./run_tests.sh; then
  echo
  echo "Tests failed — refusing to build. Run ./run_tests.sh to see the details."
  exit 1
fi

# The search engine is a second frozen target; build it when it is missing.
if [ ! -x dist/searxng/searxng ]; then
  echo "No frozen SearXNG in dist/searxng — running ./build_searxng.sh (a few minutes)."
  ./build_searxng.sh
fi

if [ ! -f lilchat.icns ] || [ make_icon.py -nt lilchat.icns ]; then
  echo "drawing lilchat.icns …"
  "$PY" make_icon.py
fi

# Keep dist/searxng: it is the other target's output.
rm -rf build dist/lilchat dist/lilchat.app

LILCHAT_BUNDLE_ID="$BUNDLE_ID" LILCHAT_VERSION="$VERSION" LILCHAT_BUILD="$BUILD_NUMBER" \
  "$PY" -m PyInstaller --noconfirm --clean lilchat.spec

# The engine goes in Resources, next to chat.html, so Contents/MacOS keeps
# exactly one executable.
APP="dist/lilchat.app"
mkdir -p "$APP/Contents/Resources/searxng"
cp -R dist/searxng/. "$APP/Contents/Resources/searxng/"

# Signing, inside-out: every nested Mach-O first, then the bundle. An ad-hoc
# signature needs no certificate and is what an arm64 Mac accepts locally; a
# Developer ID signature adds the hardened runtime and a secure timestamp.
if [ -n "$SIGN_IDENTITY" ]; then
  SIGNER="$SIGN_IDENTITY"
  echo "Signing with Developer ID: $SIGN_IDENTITY (hardened runtime)"
  OPTS=(--options runtime --entitlements "$ENTITLEMENTS")
else
  SIGNER="-"
  echo "Signing ad-hoc (no certificate; fine on this Mac, not for other people)"
  OPTS=()
fi

sign_dir() {
  local dir="$1" count=0
  while IFS= read -r -d '' f; do
    if file -b "$f" | grep -q "Mach-O"; then
      # bash 3.2 (the macOS default) treats an empty "${arr[@]}" as unbound
      codesign --force --sign "$SIGNER" ${OPTS[@]+"${OPTS[@]}"} "$f"
      count=$((count + 1))
    fi
  done < <(find "$dir" -type f -print0)
  echo "  signed $count binaries in ${dir#"$APP"/}"
}

sign_dir "$APP/Contents/Resources/searxng"
sign_dir "$APP/Contents/Frameworks"

codesign --force --deep --sign "$SIGNER" ${OPTS[@]+"${OPTS[@]}"} --identifier "$BUNDLE_ID" "$APP"

echo
echo "Built: $(pwd)/$APP  ($(du -sh "$APP" | cut -f1))"
codesign --verify --deep --strict --verbose=2 "$APP" 2>&1 | tail -3
codesign -dv --verbose=2 "$APP" 2>&1 | grep -E "Identifier|TeamIdentifier|Signature|Runtime" | sed 's/^/  /'

if [ -n "$NOTARY_PROFILE" ] && [ -n "$SIGN_IDENTITY" ]; then
  echo
  echo "Notarizing with keychain profile: $NOTARY_PROFILE"
  ZIP="dist/lilchat-notarize.zip"
  ditto -c -k --keepParent "$APP" "$ZIP"
  xcrun notarytool submit "$ZIP" --keychain-profile "$NOTARY_PROFILE" --wait
  xcrun stapler staple "$APP"
  rm -f "$ZIP"
  xcrun stapler validate "$APP"
  echo "Stapled."
fi

# Now that the bundle is current, check its identity, its licence files and
# that the notices name everything inside it.
echo
if ! "$PY" tests/test_release.py; then
  echo
  echo "Release checks failed — the bundle does not match its own identity or notices."
  exit 1
fi

# Launch the bundle once with a stub model: a build that starts but cannot
# stream a reply is not a build worth handing over.
echo
if ! "$PY" tests/smoke_built_app.py; then
  echo
  echo "Smoke test failed — the built app does not stream a reply."
  exit 1
fi

echo
echo "Run it with:  open $APP"
echo "Disk image:   ./release.sh --dmg-only"
