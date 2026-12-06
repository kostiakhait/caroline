#!/bin/bash
# Builds Caroline.app: the Swift shell, the visual-mode renderer, the application files and the provisioned runtime.
#   mac/build_app.sh <runtime root made by provision_runtime.sh> <output folder> [arm64|x86_64] [signing identity]
# Without an identity the app is signed ad hoc (for this machine only).
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
root="$1"; out="$2"; arch="${3:-arm64}"; identity="${4:--}"
mkdir -p "$out"; out="$(cd "$out" && pwd)"   # signing steps change folder
rid=osx-arm64; [ "$arch" = x86_64 ] && rid=osx-x64
version="$(tr -d '[:space:]' < "$repo/backend-py/VERSION")"
# the stamp is the releasing machine's local time: a release built over the network passes it in
build="${CAROLINE_BUILD:-$(date +%Y%m%d%H%M)}"
app="$out/Caroline.app"
res="$app/Contents/Resources"

"$repo/mac/assemble.sh" "$root"
rm -rf "$app"
mkdir -p "$app/Contents/MacOS" "$res"
swiftc -O -swift-version 5 -target "$arch-apple-macos14.0" "$repo"/mac/shell/*.swift -o "$app/Contents/MacOS/Caroline"
sed -e "s/@VERSION@/$version/" -e "s/@BUILD@/$build/" "$repo/mac/shell/Info.plist" > "$app/Contents/Info.plist"
for part in backend-py wwwroot SplashBanners runtime browsers art; do
  if [ -e "$root/$part" ]; then ditto "$root/$part" "$res/$part"; fi
done
find "$res/backend-py" -name __pycache__ -type d -prune -exec rm -rf {} +
export PATH="$HOME/.dotnet:$PATH" DOTNET_CLI_TELEMETRY_OPTOUT=1
dotnet publish "$repo/vendor/XcfaRenderer/Bridge/XcfaBridge.csproj" -c Release -f net8.0 -r "$rid" --self-contained true \
  -p:RuntimeIdentifier="$rid" -o "$res/runtime/xcfa" -v quiet --nologo

icon="$repo/Windows/Caroline/Resources/icon.png"
set_dir="$(mktemp -d)/Caroline.iconset"; mkdir -p "$set_dir"
for size in 16 32 128 256 512; do
  sips -z $size $size "$icon" --out "$set_dir/icon_${size}x${size}.png" >/dev/null
  sips -z $((size * 2)) $((size * 2)) "$icon" --out "$set_dir/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$set_dir" -o "$res/Caroline.icns"
sips -z 36 36 "$icon" --out "$res/MenuBar.png" >/dev/null

# Inside out: every Mach-O file first, then the bundles, then the app.
entitlements="$repo/mac/shell/Caroline.entitlements"
options=(--force --sign "$identity")
[ "$identity" != - ] && options+=(--options runtime --timestamp --entitlements "$entitlements")
# Native libraries packed in jars (signal-cli's): Apple's notary opens the archives and wants these signed too.
if [ "$identity" != - ]; then
  find "$res/runtime" -type f -name '*.jar' -print0 | while IFS= read -r -d '' jar; do
    names="$(unzip -Z1 "$jar" | grep -E '\.(dylib|jnilib)$' || true)"
    [ -n "$names" ] || continue
    unpacked="$(mktemp -d)"
    echo "$names" | while IFS= read -r name; do
      unzip -q "$jar" "$name" -d "$unpacked"
      codesign "${options[@]}" "$unpacked/$name"
      (cd "$unpacked" && zip -q "$jar" "$name")
    done
    rm -rf "$unpacked"
  done
fi
find "$res" -type f \( -perm -u+x -o -name '*.dylib' -o -name '*.so' -o -name '*.node' \) -print0 |
  while IFS= read -r -d '' file; do
    if file -b "$file" | grep -q Mach-O; then codesign "${options[@]}" "$file" >/dev/null 2>&1 || echo "could not sign $file"; fi
  done
find "$res" -depth \( -name '*.app' -o -name '*.framework' \) -type d -print0 |
  while IFS= read -r -d '' bundle; do codesign "${options[@]}" "$bundle" >/dev/null 2>&1 || echo "could not sign $bundle"; done
codesign "${options[@]}" "$app"
echo "$app $version ($build)"
