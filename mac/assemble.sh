#!/bin/bash
# Puts the application's own files (everything but the runtime, which provision_runtime.sh builds) into
# <install_root>, the app's Resources folder: the same layout the Windows and Linux packages have.
#
#   mac/assemble.sh <install_root>
set -euo pipefail
[ "$#" -eq 1 ] || { echo "usage: $0 <install_root>"; exit 1; }
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mkdir -p "$1"
ROOT="$(cd "$1" && pwd)"
BACKEND="$SRC/backend-py"

# The service keys are not in git; a release cannot be built without them.
[ -f "$BACKEND/app/sw_service_keys_local.py" ] || { echo "missing $BACKEND/app/sw_service_keys_local.py"; exit 1; }

rm -rf "$ROOT/backend-py" "$ROOT/wwwroot" "$ROOT/SplashBanners"
mkdir -p "$ROOT/backend-py/camerlengo" "$ROOT/SplashBanners"
rsync -a --exclude __pycache__ "$BACKEND/app" "$BACKEND/skills-src" "$ROOT/backend-py/"
curl -fsSL -o "$ROOT/backend-py/ferret-skills.zip" https://ferret3d.com/help/skills/ferret-skills.zip
cp "$BACKEND/run_server.py" "$BACKEND/supervisor.py" "$BACKEND/VERSION" "$BACKEND/requirements-mac.txt" "$ROOT/backend-py/"
for f in AI Cache Logger JSONStorage Microagent Config; do
  cp "$BACKEND/camerlengo-vendor-stubs/$f.py" "$ROOT/backend-py/camerlengo/"
done
rsync -a "$SRC/Windows/Caroline/wwwroot/" "$ROOT/wwwroot/"
cp "$SRC/Windows/CarolineInstaller/Assets/Banners/"*.png "$ROOT/SplashBanners/"
echo "assembled into $ROOT"
