#!/bin/bash
# Builds the release disk image of one architecture: Caroline.app (mac/build_app.sh), an Applications link, signed,
# notarized by Apple and stapled. Beside it, <image>.json: the entry tools/release.py puts into release-mac.json.
#
#   mac/make_dmg.sh <runtime root made by provision_runtime.sh> <output folder> <arm64|x86_64> <signing identity>
#
# Notarization: NOTARY_PROFILE (a notarytool keychain profile), or NOTARY_KEY (.p8), NOTARY_KEY_ID and NOTARY_ISSUER.
set -euo pipefail
[ "$#" -eq 4 ] || { echo "usage: $0 <runtime root> <output folder> <arm64|x86_64> <signing identity>"; exit 1; }
repo="$(cd "$(dirname "$0")/.." && pwd)"
root="$1"; out="$2"; arch="$3"; identity="$4"
[ "$identity" != - ] || { echo "a release needs a Developer ID identity"; exit 1; }
if [ -n "${NOTARY_PROFILE:-}" ]; then
  notary=(--keychain-profile "$NOTARY_PROFILE")
else
  notary=(--key "${NOTARY_KEY:?NOTARY_PROFILE or NOTARY_KEY}" --key-id "${NOTARY_KEY_ID:?}" --issuer "${NOTARY_ISSUER:?}")
fi
version="$(tr -d '[:space:]' < "$repo/backend-py/VERSION")"
image="$out/Caroline-$version-$arch.dmg"
stage="$out/dmg-$arch"

rm -rf "$stage" "$image" "$image.json"
mkdir -p "$stage"
"$repo/mac/build_app.sh" "$root" "$stage" "$arch" "$identity"
codesign --verify --deep --strict "$stage/Caroline.app"
ln -s /Applications "$stage/Applications"
hdiutil create -quiet -volname Caroline -srcfolder "$stage" -fs HFS+ -format ULFO "$image"
rm -rf "$stage"
codesign --force --sign "$identity" --timestamp "$image"

# notarytool exits 0 for a rejected submission too: the status is what counts
answer="$(xcrun notarytool submit "$image" "${notary[@]}" --wait --output-format json)"
echo "$answer"
if ! echo "$answer" | grep -q '"status" *: *"Accepted"'; then
  id="$(echo "$answer" | sed -n 's/.*"id" *: *"\([^"]*\)".*/\1/p')"
  [ -n "$id" ] && xcrun notarytool log "$id" "${notary[@]}"
  exit 1
fi
xcrun stapler staple "$image"
spctl --assess --type open --context context:primary-signature --verbose "$image"

sha="$(shasum -a 256 "$image" | cut -d' ' -f1)"
size="$(stat -f %z "$image")"
printf '{"platform": "macos-%s", "version": "%s", "file": "%s", "sha256": "%s", "size": %s}\n' \
  "$arch" "$version" "$(basename "$image")" "$sha" "$size" > "$image.json"
echo "$image ($size bytes)"
