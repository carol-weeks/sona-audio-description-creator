#!/usr/bin/env bash
# Sona Audio Description Creator for Windows, built on Linux:
#   nix-shell -p curl unzip zip nsis imagemagick nodejs --run windows/build.sh
# Makes windows/build/SonaAudioDescriptionCreator-Setup.exe and SonaAudioDescriptionCreator-Windows.zip.
# Copyright (C) 2026 Carol and Josh (jhdrummer3). GNU AGPL v3 or later.
set -euo pipefail
cd "$(dirname "$0")"
P=SonaAudioDescriptionCreator
EV=45.4.1                                   # Electron version
CACHE=${ELECTRON_CACHE_DIR:-cache}          # Electron download
TOOLS=${AD_TOOLS_CACHE:-cache/tools}        # the helper programs' downloads
VERSION=$(sed -n 's/.*"version": "\([^"]*\)".*/\1/p' app/package.json)
mkdir -p "$CACHE" "$TOOLS"; rm -rf build; mkdir -p build/$P

get() {   # get URL FILE SHA256: download once, and check it every time
  [ -f "$2" ] || { curl -fL --retry 3 -o "$2.part" "$1"; mv "$2.part" "$2"; }
  echo "$3  $2" | sha256sum -c - >/dev/null || { echo "Checksum wrong for $2"; exit 1; }
}
EZ=electron-v$EV-win32-x64.zip
EURL=https://github.com/electron/electron/releases/download/v$EV
[ -f "$CACHE/$EZ" ] || { curl -fL --retry 3 -o "$CACHE/$EZ.part" $EURL/$EZ; mv "$CACHE/$EZ.part" "$CACHE/$EZ"; }
curl -fsSL -o "$CACHE/SHASUMS256.txt" $EURL/SHASUMS256.txt
(cd "$CACHE" && grep -F "*$EZ" SHASUMS256.txt | sha256sum -c - >/dev/null)
# ffmpeg (GPL build by BtbN), whisper.cpp (MIT) and Piper (MIT), the same programs the Sona version uses.
FF=ffmpeg-n8.1-latest-win64-gpl-shared-8.1
curl -fsSL -o "$TOOLS/ffmpeg-checksums.sha256" https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/checksums.sha256
get https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/$FF.zip "$TOOLS/$FF.zip" "$(grep " $FF.zip\$" "$TOOLS/ffmpeg-checksums.sha256" | cut -d' ' -f1)"
get https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-x64.zip "$TOOLS/whisper-bin-x64.zip" ecca07b277d943e9b9f4712856a144b857271a6b333104e511e1988e80db582b
get https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_windows_amd64.zip "$TOOLS/piper_windows_amd64.zip" f3c58906402b24f3a96d92145f58acba6d86c9b5db896d207f78dc80811efcea

D=build/$P
unzip -q "$CACHE/$EZ" -d $D
mv $D/electron.exe $D/$P.exe
mv $D/LICENSE $D/LICENSE.electron.txt
rm -f $D/resources/default_app.asar
cp ../LICENSE $D/LICENSE.txt
mkdir -p $D/resources/app $D/resources/tools/licenses
cp -r app/main.js app/describer.js app/preload.js app/package.json app/package-lock.json app/www $D/resources/app/
(cd $D/resources/app && npm ci --omit=dev --no-audit --no-fund --silent)
T=$D/resources/tools
W=$(mktemp -d)
unzip -q "$TOOLS/$FF.zip" "$FF/bin/ffmpeg.exe" "$FF/bin/ffprobe.exe" "$FF/bin/*.dll" "$FF/LICENSE.txt" -d "$W"
cp "$W/$FF"/bin/* $T/; cp "$W/$FF/LICENSE.txt" $T/licenses/ffmpeg-LICENSE.txt
unzip -q "$TOOLS/whisper-bin-x64.zip" "Release/whisper-cli.exe" "Release/*.dll" -d "$W"
cp "$W"/Release/whisper-cli.exe "$W"/Release/whisper.dll "$W"/Release/ggml*.dll "$W"/Release/SDL2.dll $T/
unzip -q "$TOOLS/piper_windows_amd64.zip" -d $T
rm -rf "$W"
printf 'whisper.cpp: MIT License, https://github.com/ggml-org/whisper.cpp\nPiper: MIT License, https://github.com/rhasspy/piper\nffmpeg: GPL, see ffmpeg-LICENSE.txt, https://github.com/BtbN/FFmpeg-Builds\n' > $T/licenses/README.txt
magick -size 256x256 xc:'#6a2c91' -fill white -gravity center -pointsize 110 -annotate 0 'AD' -define icon:auto-resize=256,64,48,32,16 $D/resources/app/icon.ico
(cd build && zip -qr9 $P-Windows.zip $P)
makensis -V2 -DSRC=build/$P -DOUT=build/$P-Setup.exe -DVERSION=$VERSION -NOCD installer.nsi
ls -l build/*.exe build/*.zip
