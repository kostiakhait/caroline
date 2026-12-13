#!/bin/bash
# Builds the runtime of the macOS app for one architecture: everything Caroline needs ships inside Caroline.app.
#
#   mac/provision_runtime.sh <install_root> [arm64|x86_64]
#
# <install_root> is the app's Resources folder (or any folder that has backend-py/ in it). Produces:
#   runtime/python  runtime/codex  runtime/java  runtime/signal-cli  runtime/ffmpeg  runtime/git
#   browsers/ (Playwright's Chromium)   art/whisper-model/ (local speech recognition)
# x86_64 on an Apple Silicon Mac runs under Rosetta. Downloads are kept in $CAROLINE_DOWNLOADS (verified by sha256).
# A part that is already in place at the right version is left alone. SKIP_SPEECH_MODEL=1 leaves the speech model out (RoCat).
set -euo pipefail

[ "$(uname)" = "Darwin" ] || { echo "macOS only"; exit 1; }
[ "$#" -ge 1 ] || { echo "usage: $0 <install_root> [arm64|x86_64]"; exit 1; }
ROOT="$(cd "$1" && pwd)"
ARCH="${2:-$(uname -m)}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REQUIREMENTS="$HERE/../backend-py/requirements-mac.txt"
DOWNLOADS="${CAROLINE_DOWNLOADS:-$HOME/Library/Caches/CarolineBuild}"
mkdir -p "$DOWNLOADS" "$ROOT/runtime" "$ROOT/art"

PBS_RELEASE=20261003
PY_VERSION=3.12.15
CODEX_VERSION=0.172.0
# signal-cli 0.14.9 is compiled for Java 25.
JRE_VERSION=25.0.5.1_2
SIGNAL_VERSION=0.14.9
GIT_TAG=v2.56.1
GIT_BUILD=238326e

case "$ARCH" in
  arm64)  PY_ARCH=aarch64; PY_SHA=316a463172740e71d8dca1f2730784e325f3f720941137b5d674d5801a632213; CODEX_SHA=cce65e6b13dad10a7992e1607e52376d37a1f3c2dea53d8ee3c0c42367d07b4b; JRE_ARCH=aarch64; JRE_SHA=70adbb3ce5cf924c8b60dd84272fdd5fba6d021014aa0c1f5cf66a198bd270c5; GIT_ARCH=arm64; GIT_SHA=a882ec6882416b57d212a22bac845ae27944f96cf73453a864f6a12c17863a79 ;;
  x86_64) PY_ARCH=x86_64;  PY_SHA=a8fd7a91852f19b6d959793ef41fad048631ccb2a334a9ecdf573255298f7978; CODEX_SHA=d4dce25421a0e33620a7a1e95c6a903a0cd9a56087cedfcb8239d4ec3330541c; JRE_ARCH=x64;     JRE_SHA=fac7e81bba96b45cfc3381dbc8bbca6ffd129e3e30aed70493245b61dde7d639; GIT_ARCH=x64;   GIT_SHA=3fdb0c2f102fe0273d64b5d5fb77315c19f2b4648a154593723cb9ed98f2bc7d ;;
  *) echo "unknown architecture $ARCH"; exit 1 ;;
esac
RUN=(arch "-$ARCH")

# fetch <url> <sha256|-> <file name>   (prints the local path)
fetch() {
  local url="$1" sha="$2" out="$DOWNLOADS/$3"
  if [ -f "$out" ] && { [ "$sha" = "-" ] || echo "$sha  $out" | shasum -a 256 -c - >/dev/null 2>&1; }; then
    echo "$out"; return
  fi
  echo "--- downloading $3" >&2
  curl -fL --retry 5 --retry-all-errors -C - -o "$out.part" "$url" >&2
  if [ "$sha" != "-" ]; then
    echo "$sha  $out.part" | shasum -a 256 -c - >&2 || { rm -f "$out.part"; echo "checksum mismatch: $3" >&2; exit 1; }
  fi
  mv "$out.part" "$out"
  echo "$out"
}

# have <dir> <version>: the part is complete at this version (the marker is written last)
have() { [ -f "$1/.version" ] && [ "$(cat "$1/.version")" = "$2" ]; }
done_() { echo "$2" > "$1/.version"; }

echo "== python $PY_VERSION ($ARCH)"
PY="$ROOT/runtime/python"
if ! have "$PY" "$PY_VERSION-$PBS_RELEASE-$ARCH"; then
  f="cpython-$PY_VERSION+$PBS_RELEASE-$PY_ARCH-apple-darwin-install_only.tar.gz"
  t=$(fetch "https://github.com/astral-sh/python-build-standalone/releases/download/$PBS_RELEASE/$f" "$PY_SHA" "$f")
  rm -rf "$PY"; tar -xzf "$t" -C "$ROOT/runtime"
  done_ "$PY" "$PY_VERSION-$PBS_RELEASE-$ARCH"
fi
echo "== python packages"
"${RUN[@]}" "$PY/bin/python3" -m pip install -q --disable-pip-version-check -r "$REQUIREMENTS"

echo "== ffmpeg"
mkdir -p "$ROOT/runtime/ffmpeg"
cp "$("${RUN[@]}" "$PY/bin/python3" -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')" "$ROOT/runtime/ffmpeg/ffmpeg"
chmod +x "$ROOT/runtime/ffmpeg/ffmpeg"

echo "== chromium"
# Playwright picks the browser by the machine's processor, not by the process: on Apple Silicon even an x86_64 build
# would get the arm64 browser. Say which one the app being built needs; a browser of the other one is removed.
HOST=mac15-arm64; [ "$ARCH" = x86_64 ] && HOST=mac15
if [ -n "$(find "$ROOT/browsers" -maxdepth 2 -name "*-mac-$([ "$ARCH" = x86_64 ] && echo arm64 || echo x64)" 2>/dev/null)" ]; then rm -rf "$ROOT/browsers"; fi
PLAYWRIGHT_HOST_PLATFORM_OVERRIDE=$HOST PLAYWRIGHT_BROWSERS_PATH="$ROOT/browsers" "${RUN[@]}" "$PY/bin/python3" -m playwright install chromium

echo "== codex $CODEX_VERSION"
CODEX="$ROOT/runtime/codex"
if ! have "$CODEX" "$CODEX_VERSION-$ARCH"; then
  f="codex-app-server-package-$PY_ARCH-apple-darwin.tar.gz"
  t=$(fetch "https://github.com/openai/codex/releases/download/rust-v$CODEX_VERSION/$f" "$CODEX_SHA" "$CODEX_VERSION-$f")
  rm -rf "$CODEX"; mkdir -p "$CODEX"; tar -xzf "$t" -C "$CODEX"
  done_ "$CODEX" "$CODEX_VERSION-$ARCH"
fi

echo "== java $JRE_VERSION"
JAVA="$ROOT/runtime/java"
if ! have "$JAVA" "$JRE_VERSION-$ARCH"; then
  f="OpenJDK25U-jre_${JRE_ARCH}_mac_hotspot_$JRE_VERSION.tar.gz"
  t=$(fetch "https://github.com/adoptium/temurin25-binaries/releases/download/jdk-25.0.5.1%2B2/$f" "$JRE_SHA" "$f")
  rm -rf "$JAVA" "$ROOT/runtime/java.tmp"; mkdir -p "$ROOT/runtime/java.tmp"
  tar -xzf "$t" -C "$ROOT/runtime/java.tmp"
  mv "$ROOT/runtime/java.tmp"/*/Contents/Home "$JAVA"; rm -rf "$ROOT/runtime/java.tmp"
  done_ "$JAVA" "$JRE_VERSION-$ARCH"
fi

echo "== signal-cli $SIGNAL_VERSION"
SIGNAL="$ROOT/runtime/signal-cli"
if ! have "$SIGNAL" "$SIGNAL_VERSION"; then
  f="signal-cli-$SIGNAL_VERSION.tar.gz"
  t=$(fetch "https://github.com/AsamK/signal-cli/releases/download/v$SIGNAL_VERSION/$f" c32b87f587198cbd277c9d71228716ee6047ee2b63e8e88728e8280d9407d65a "$f")
  rm -rf "$SIGNAL" "$ROOT/runtime/signal.tmp"; mkdir -p "$ROOT/runtime/signal.tmp"
  tar -xzf "$t" -C "$ROOT/runtime/signal.tmp"
  mv "$ROOT/runtime/signal.tmp/signal-cli-$SIGNAL_VERSION" "$SIGNAL"; rm -rf "$ROOT/runtime/signal.tmp"
  done_ "$SIGNAL" "$SIGNAL_VERSION"
fi

echo "== git $GIT_TAG"
GIT="$ROOT/runtime/git"
if ! have "$GIT" "$GIT_TAG-$ARCH"; then
  f="dugite-native-$GIT_TAG-$GIT_BUILD-macOS-$GIT_ARCH.tar.gz"
  t=$(fetch "https://github.com/desktop/dugite-native/releases/download/$GIT_TAG/$f" "$GIT_SHA" "$f")
  rm -rf "$GIT"; mkdir -p "$GIT"; tar -xzf "$t" -C "$GIT"
  done_ "$GIT" "$GIT_TAG-$ARCH"
fi

# SKIP_SPEECH_MODEL=1: the host (RoCat) does not carry the model; local speech recognition is off until it is there
MODEL="$ROOT/art/whisper-model"
if [ -z "${SKIP_SPEECH_MODEL:-}" ]; then
echo "== speech recognition model"
URL=https://downloader.multi-portal.org/apps/caroline/models/whisper-distil-large-v3.zip
MSHA=$(curl -sfL --retry 5 "$URL.sha256" | grep -oE '[0-9a-fA-F]{64}' | head -1)
[ -n "$MSHA" ] || { echo "no checksum for the speech model"; exit 1; }
if ! have "$MODEL" "$MSHA"; then
  t=$(fetch "$URL" "$MSHA" whisper-distil-large-v3.zip)
  rm -rf "$MODEL"; mkdir -p "$MODEL"; unzip -q "$t" -d "$MODEL"
  done_ "$MODEL" "$MSHA"
fi
fi

echo "== check"
"${RUN[@]}" "$PY/bin/python3" -c 'import fastapi, uvicorn, claude_agent_sdk, playwright, faster_whisper, Quartz, ApplicationServices, AppKit, mss; print("python packages ok")'
"${RUN[@]}" "$CODEX/bin/codex-app-server" --version
"${RUN[@]}" "$ROOT/runtime/ffmpeg/ffmpeg" -hide_banner -version | head -1
"${RUN[@]}" "$JAVA/bin/java" -version 2>&1 | head -1
# run the way app/signal_channel.py runs it: the bundled java, not the launcher script
"${RUN[@]}" "$JAVA/bin/java" --enable-native-access=ALL-UNNAMED -classpath "$SIGNAL/lib/*" org.asamk.signal.Main --version
"${RUN[@]}" "$GIT/bin/git" --version
[ -z "${SKIP_SPEECH_MODEL:-}" ] && [ -f "$MODEL/model.bin" ] && echo "speech model ok"
echo "runtime ready in $ROOT ($ARCH)"
