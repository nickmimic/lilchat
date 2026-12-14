#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# One release, end to end: tests, build, disk image, checksum.
#
#   ./release.sh              tests + build + dmg + checksum
#   ./release.sh --dmg-only   wrap the app already in dist/ (no rebuild)
#
# It never publishes anything by itself. If the `gh` CLI is installed it offers
# to create the GitHub release, and does so only after you type yes.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

VERSION="${LILCHAT_VERSION:-0.1.0}"
ARCH="arm64"
APP="dist/lilchat.app"
DMG="dist/lilchat-${VERSION}-${ARCH}.dmg"
SUM="${DMG}.sha256"
DMG_ONLY=0
[ "${1:-}" = "--dmg-only" ] && DMG_ONLY=1

if [ "$DMG_ONLY" -eq 0 ]; then
  ./build_app.sh
else
  [ -d "$APP" ] || { echo "No $APP — run ./build_app.sh first."; exit 1; }
fi

# ── the disk image ────────────────────────────────────────────────────────
STAGE="build/dmg"
rm -rf "$STAGE"
mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"

# No .DS_Store, no resource forks: a clean image with one folder look.
xattr -cr "$STAGE/lilchat.app" 2>/dev/null || true
rm -f "$STAGE/.DS_Store"

rm -f "$DMG" "$SUM"
hdiutil create \
  -volname "lilchat ${VERSION}" \
  -srcfolder "$STAGE" \
  -fs HFS+ \
  -format UDZO \
  -imagekey zlib-level=9 \
  -ov \
  "$DMG" > /dev/null

shasum -a 256 "$DMG" | awk -v name="$(basename "$DMG")" '{print $1 "  " name}' > "$SUM"

# Verify the image really mounts and carries the app + the shortcut.
MOUNT="$(mktemp -d /tmp/lilchat-dmg.XXXXXX)"
hdiutil attach "$DMG" -nobrowse -readonly -mountpoint "$MOUNT" > /dev/null
HAVE_APP=0; [ -d "$MOUNT/lilchat.app" ] && HAVE_APP=1
HAVE_LINK=0; [ -L "$MOUNT/Applications" ] && HAVE_LINK=1
hdiutil detach "$MOUNT" > /dev/null
rmdir "$MOUNT" 2>/dev/null || true
if [ "$HAVE_APP" -ne 1 ] || [ "$HAVE_LINK" -ne 1 ]; then
  echo "DMG check failed: app=$HAVE_APP applications-link=$HAVE_LINK"
  exit 1
fi

echo
echo "lilchat $VERSION ($ARCH)"
printf "  %-42s %s\n" "app" "$(du -sh "$APP" | cut -f1)  ($APP)"
printf "  %-42s %s\n" "dmg" "$(du -sh "$DMG" | cut -f1)  ($DMG)"
printf "  %-42s %s\n" "sha256" "$(cat "$SUM")"
codesign -dv --verbose=2 "$APP" 2>&1 | grep -E "Identifier|TeamIdentifier|Signature" | sed 's/^/  /'

# ── publishing, only on request ───────────────────────────────────────────
TAG="v${VERSION}"
echo
if command -v gh > /dev/null 2>&1; then
  echo "Release notes are drafted in RELEASE_NOTES.md."
  echo "Publishing would run:"
  echo "  gh release create $TAG \"$DMG\" \"$SUM\" --title \"lilchat $VERSION\" --notes-file RELEASE_NOTES.md"
  read -r -p "Create the GitHub release $TAG now? [y/N] " answer
  if [ "$answer" = "y" ] || [ "$answer" = "Y" ]; then
    gh release create "$TAG" "$DMG" "$SUM" \
      --title "lilchat $VERSION" \
      --notes-file RELEASE_NOTES.md
    echo "Published $TAG."
  else
    echo "Nothing published. Upload later with the command above."
  fi
else
  echo "gh is not installed, so nothing can be published from here. To release by hand:"
  echo "  1. https://github.com/nickmimic/lilchat/releases/new?tag=$TAG"
  echo "  2. Upload $DMG and $SUM"
  echo "  3. Paste RELEASE_NOTES.md as the description"
fi
