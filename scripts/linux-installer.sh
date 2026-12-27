#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Sona Audio Description Creator Linux installer. Download it from the GitHub release page, then run:
#   bash SonaAudioDescriptionCreator-Linux-Installer.sh
# It downloads the newest Sona Audio Description Creator for Linux and installs it for you, with a menu entry.
# It works on Arch, Debian, Ubuntu, Fedora and NixOS (Sona), and asks for your password with sudo
# only if something the app needs is missing (it says what it installs first).
# The same installer serves every app of Josh and Carol; it looks at what it downloaded and installs
# it the right way: with Nix on Sona and NixOS, with the app's own install script, as a ready-made
# program, as a GJS (GTK) app, or as a Python GTK app.
set -euo pipefail
APP=sona-audio-description-creator
NAME="Sona Audio Description Creator"
REPOS="sona-groop/sona-audio-description-creator carol-weeks/sona-audio-description-creator jhdrummer3/sona-audio-description-creator jhdrummer3/sona-audio-description-creator-carol"
DATA=${XDG_DATA_HOME:-$HOME/.local/share}
BIN=$HOME/.local/bin
say() { printf '%s\n' "$*"; }
die() { say "Error: $*" >&2; exit 1; }
[ "$(uname -s)" = Linux ] || die "this installer is for Linux. Windows and Android versions are on the release page."
command -v curl >/dev/null || die "curl is missing. Install curl, then run this again."
command -v tar >/dev/null || die "tar is missing. Install tar, then run this again."
WORK=$(mktemp -d "${TMPDIR:-/tmp}/$APP-install.XXXXXX")
trap 'rm -rf "$WORK"' EXIT

family() { [ -r /etc/os-release ] && (. /etc/os-release; echo " ${ID:-} ${ID_LIKE:-} ") || echo " "; }
is_nixos() { [ -e /etc/NIXOS ] || grep -qx 'ID=nixos' /etc/os-release 2>/dev/null; }
SUDO_SET=0
need() {   # need "arch pkgs" "debian pkgs" "fedora pkgs": install them with the system's package manager
  local fam pm pkgs
  fam=$(family)
  case $fam in
    *" arch "*) pm="pacman -Sy --needed --noconfirm"; pkgs=$1 ;;
    *" debian "*|*" ubuntu "*) pm="apt-get install -y"; pkgs=$2 ;;
    *" fedora "*|*" rhel "*) pm="dnf install -y"; pkgs=$3 ;;
    *) say "This Linux is not one this installer knows. If $NAME does not start, install: $2"; return 0 ;;
  esac
  [ -n "$pkgs" ] || return 0
  if [ $SUDO_SET = 0 ]; then
    if [ "$(id -u)" = 0 ]; then SUDO=""
    elif { : </dev/tty; } 2>/dev/null; then SUDO="sudo"
    else SUDO="sudo -n"; fi
    SUDO_SET=1
    case $pm in apt-get*) $SUDO apt-get update -qq || true ;; esac
  fi
  say "$NAME needs some programs. Installing them with the system's package manager (it may ask for your password):"
  say "  $pkgs"
  # shellcheck disable=SC2086
  $SUDO $pm $pkgs || say "Some of them could not be installed; $NAME may still work."
}

# ---- 1. download the newest Linux download, else the newest source ------------------------------
# (The starter in a Linux download sets APP_SOURCE to its own folder: then nothing is downloaded.)
got=""
if [ -n "${APP_SOURCE:-}" ] && [ -d "$APP_SOURCE" ]; then
  got=local
  mkdir -p "$WORK/x"; cp -a "$APP_SOURCE"/. "$WORK/x/"
fi
if [ -z "$got" ]; then
for repo in $REPOS; do
  page=$(curl -fsSL --retry 2 "https://api.github.com/repos/$repo/releases/latest" 2>/dev/null) || continue
  url=$(printf '%s' "$page" | grep -o '"browser_download_url": *"[^"]*"' | sed 's/.*"\(http[^"]*\)"/\1/' \
        | grep -i -E 'linux[^/]*\.(tar\.gz|tgz)$' | grep -v -i -E 'arm|aarch' | head -1 || true)
  if [ -z "$url" ]; then
    tag=$(printf '%s' "$page" | grep -o '"tag_name": *"[^"]*"' | head -1 | sed 's/.*"\([^"]*\)"$/\1/' || true)
    [ -n "$tag" ] && url="https://github.com/$repo/archive/refs/tags/$tag.tar.gz"
  fi
  [ -n "$url" ] || continue
  say "Downloading $NAME from GitHub ($repo)."
  curl -fsSL --retry 3 -o "$WORK/app.tar.gz" "$url" && { got=$repo; break; }
done
if [ -z "$got" ]; then
  for repo in $REPOS; do
    curl -fsSL --retry 3 -o "$WORK/app.tar.gz" "https://github.com/$repo/archive/HEAD.tar.gz" 2>/dev/null && { got=$repo; break; }
  done
fi
[ -n "$got" ] || die "could not download $NAME from GitHub. Check the internet connection and try again."
mkdir -p "$WORK/x"
tar xzf "$WORK/app.tar.gz" -C "$WORK/x"
fi
S=$WORK/x
if [ "$(ls -A "$S" | wc -l)" = 1 ] && [ -d "$S/$(ls -A "$S")" ]; then S=$S/$(ls -A "$S"); fi

desktop_entry() {   # desktop_entry EXEC : the app's own menu entry (or a new one), pointing at EXEC
  local exec=$1 src icon=""
  mkdir -p "$DATA/applications" "$DATA/icons/hicolor/256x256/apps"
  src=$(find "$S" -maxdepth 2 -name '*.desktop' 2>/dev/null | head -1)
  for c in $(find "$S" -maxdepth 3 \( -name 'icon-512.png' -o -name '*.svg' -o -name "$APP.png" -o -name 'icon*.png' \) 2>/dev/null | head -3); do
    icon=$c; break
  done
  if [ -n "$icon" ]; then
    case $icon in *.svg) mkdir -p "$DATA/icons/hicolor/scalable/apps"; cp "$icon" "$DATA/icons/hicolor/scalable/apps/$APP.svg" ;;
                  *) cp "$icon" "$DATA/icons/hicolor/256x256/apps/$APP.png" ;; esac
  fi
  if [ -n "$src" ]; then
    sed -e "s|^Exec=.*|Exec=$exec|" -e "s|^TryExec=.*||" ${icon:+-e "s|^Icon=.*|Icon=$APP|"} "$src" > "$DATA/applications/$APP.desktop"
  else
    printf '[Desktop Entry]\nType=Application\nName=%s\nExec=%s\nIcon=%s\nTerminal=false\nCategories=Game;Education;\n' \
      "$NAME" "$exec" "$APP" > "$DATA/applications/$APP.desktop"
  fi
  command -v update-desktop-database >/dev/null && update-desktop-database "$DATA/applications" 2>/dev/null || true
}
finish() {
  say "Installed. Open $NAME from the menu, or run: $1"
  case ":$PATH:" in *":$BIN:"*) ;; *) say "Note: $BIN is not on your PATH, so use the menu or the full path." ;; esac
  exit 0
}

# ---- 2. Sona and NixOS: build with Nix --------------------------------------------------------
if command -v nix-build >/dev/null && { is_nixos || [ -n "${USE_NIX:-}" ]; } && { [ -f "$S/default.nix" ] || [ -f "$S/package.nix" ]; }; then
  say "Nix found. Building $NAME with Nix."
  if [ -f "$S/default.nix" ]; then OUT=$(nix-build -Q "$S" --no-out-link)
  else OUT=$(nix-build -Q -E "(import <nixpkgs> {}).callPackage $S/package.nix {}" --no-out-link); fi
  NIX="nix --extra-experimental-features nix-command"
  if [ -f "$HOME/.nix-profile/manifest.json" ] && command -v nix >/dev/null; then
    $NIX profile remove "$APP" >/dev/null 2>&1 || true
    $NIX profile add "$OUT" 2>/dev/null || $NIX profile install "$OUT"
  else
    nix-env -i "$OUT" >/dev/null
  fi
  finish "$(ls "$OUT/bin" 2>/dev/null | head -1)"
fi
is_nixos && die "on NixOS (Sona) $NAME needs a Nix build file, and this download has none. Use Daily Updater, or ask for a Nix build."

# ---- 3. the app's own Linux installer ---------------------------------------------------------
if [ -f "$S/scripts/build-linux.sh" ]; then
  say "Running $NAME's own Linux installer."
  (cd "$S" && bash scripts/build-linux.sh)
  exit $?
fi
for s in install.sh scripts/install.sh install-local.sh; do
  if [ -f "$S/$s" ] && ! grep -q 'nix-build\|nix build\|nix-shell\|nix profile' "$S/$s"; then
    say "Running $NAME's own installer ($s)."
    (cd "$S" && bash "$s")
    exit $?
  fi
done

D=$DATA/$APP-program
install_folder() { rm -rf "$D.new"; mkdir -p "$D.new" "$BIN"; cp -a "$S"/. "$D.new"/; rm -rf "$D"; mv "$D.new" "$D"; }

# ---- 4. a ready-made program (an executable file at the top) -----------------------------------
prog=""
for f in "$S"/*; do
  [ -f "$f" ] && [ -x "$f" ] && head -c 4 "$f" 2>/dev/null | grep -q 'ELF' && { prog=$(basename "$f"); break; }
done
if [ -n "$prog" ]; then
  [ "$(uname -m)" = x86_64 ] || die "$NAME's Linux program is for 64-bit Intel and AMD computers (x86_64)."
  need "dbus speech-dispatcher alsa-lib libpulse" "libdbus-1-3 libstdc++6 speech-dispatcher libasound2t64 libpulse0" \
       "dbus-libs libstdc++ speech-dispatcher alsa-lib pulseaudio-libs"
  # Ubuntu and older Debian call the sound library libasound2.
  case $(family) in *" debian "*|*" ubuntu "*) dpkg -s libasound2t64 >/dev/null 2>&1 || need "" "libasound2" "" ;; esac
  install_folder
  printf '#!/bin/sh\ncd "%s" && exec "./%s" "$@"\n' "$D" "$prog" > "$BIN/$APP"
  chmod +x "$BIN/$APP"
  desktop_entry "$BIN/$APP"
  finish "$BIN/$APP"
fi

# ---- 5. a GJS (GTK) app: linux/main.js ------------------------------------------------------------
if [ -f "$S/linux/main.js" ]; then
  gjs -c 'imports.gi.versions.Gtk = "3.0"; imports.gi.Gtk; imports.gi.versions.Gst = "1.0"; imports.gi.Gst;' >/dev/null 2>&1 \
    || need "gjs gtk3 gst-plugins-base gst-plugins-good python espeak-ng speech-dispatcher" \
            "gjs gir1.2-gtk-3.0 gir1.2-gstreamer-1.0 gstreamer1.0-plugins-base gstreamer1.0-plugins-good python3 espeak-ng speech-dispatcher" \
            "gjs gtk3 gstreamer1-plugins-base gstreamer1-plugins-good python3 espeak-ng speech-dispatcher"
  install_folder
  printf '#!/bin/sh\nexec gjs "%s/linux/main.js" "$@"\n' "$D" > "$BIN/$APP"
  chmod +x "$BIN/$APP"
  desktop_entry "$BIN/$APP"
  finish "$BIN/$APP"
fi

# ---- 6. a Python GTK app ---------------------------------------------------------------------------
main="" run=""
for c in "$S/${APP//-/_}.py" "$S/$APP.py" "$S/main.py"; do [ -f "$c" ] && { main=$c; break; }; done
[ -n "$main" ] || main=$( (grep -l '__main__' "$S"/*.py 2>/dev/null || true) | head -1)
if [ -n "$main" ]; then run="python3 \"\$D/$(basename "$main")\""
elif [ -f "$S/${APP//-/_}/__main__.py" ]; then main=$S/${APP//-/_}/__main__.py; run="python3 -m ${APP//-/_}"; fi
if [ -n "$main" ]; then
  A="python python-gobject gtk3 gst-plugins-base gst-plugins-good espeak-ng speech-dispatcher"
  B="python3 python3-gi gir1.2-gtk-3.0 gir1.2-gstreamer-1.0 gstreamer1.0-plugins-base gstreamer1.0-plugins-good espeak-ng speech-dispatcher"
  C="python3 python3-gobject gtk3 gstreamer1-plugins-base gstreamer1-plugins-good espeak-ng speech-dispatcher"
  uses() { grep -r -q -E --include='*.py' "$1" "$S" 2>/dev/null; }
  uses '^ *(import|from) numpy' && { A="$A python-numpy"; B="$B python3-numpy"; C="$C python3-numpy"; }
  uses '^ *(import|from) enchant' && { A="$A python-pyenchant hunspell-en_us"; B="$B python3-enchant hunspell-en-us"; C="$C python3-enchant hunspell-en-US"; }
  uses '^ *(import|from) speechd' && { A="$A python-speechd"; B="$B python3-speechd"; C="$C python3-speechd"; }
  uses '^ *(import|from) (PIL|Image)' && { A="$A python-pillow"; B="$B python3-pil"; C="$C python3-pillow"; }
  uses '^ *(import|from) requests' && { A="$A python-requests"; B="$B python3-requests"; C="$C python3-requests"; }
  uses '^ *(import|from) cairo' && { A="$A python-cairo"; B="$B python3-gi-cairo"; C="$C python3-cairo"; }
  uses 'WebKit2' && { A="$A webkit2gtk-4.1"; B="$B gir1.2-webkit2-4.1"; C="$C webkit2gtk4.1"; }
  uses "require_version\\(['\"]Notify" && { A="$A libnotify"; B="$B gir1.2-notify-0.7"; C="$C libnotify"; }
  uses "require_version\\(['\"]Gst" || uses 'gi.repository import.*Gst' || true
  python3 -c 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk' >/dev/null 2>&1 \
    && ! uses '^ *(import|from) (numpy|enchant|speechd|PIL|requests)' || need "$A" "$B" "$C"
  install_folder
  run=${run//\$D/$D}
  printf '#!/bin/sh\ncd "%s" && exec %s "$@"\n' "$D" "$run" > "$BIN/$APP"
  chmod +x "$BIN/$APP"
  desktop_entry "$BIN/$APP"
  finish "$BIN/$APP"
fi

die "$NAME has no Linux version this installer can set up. Look on the release page for other versions."
