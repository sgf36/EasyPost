#!/usr/bin/env bash
# Fail when the bundled Qt needs a newer macOS than the app says it supports.
# PySide6 is not pinned, so a Qt update can raise the real minimum by itself.
set -euo pipefail
app="${1:?usage: verify_macos_minimum.sh <app bundle>}"
declared="$(/usr/libexec/PlistBuddy -c 'Print :LSMinimumSystemVersion' "$app/Contents/Info.plist")"
qt="$(find "$app" -type f -name QtCore -print -quit)"
[ -n "$qt" ] || { echo "::error::QtCore not found in $app"; exit 1; }
needed="$(xcrun vtool -show-build "$qt" | awk '$1=="minos"{print $2}' | sort -V | tail -1)"
[ -n "$needed" ] || { echo "::error::could not read the minimum macOS of $qt"; exit 1; }
echo "declared macOS $declared, Qt needs $needed"
if [ "$(printf '%s
%s
' "$declared" "$needed" | sort -V | tail -1)" != "$declared" ]; then
  echo "::error::Qt needs macOS $needed but the app declares $declared. Raise packaging/mas/Info.plist.additions and the website."
  exit 1
fi
